"""Exercise the deployment patch chain and HTTP entry point with synthetic identities and documents."""

import asyncio
import base64
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT.parent / "deploy/compose/swarm/enterprise/patches/plugins"


@pytest.fixture(params=["compose", "lite"])
def enterprise_plugin(monkeypatch, request):
    pytest.importorskip("fastapi")
    git = shutil.which("git")
    if git is None:
        pytest.fail("Git is required to apply the enterprise plugin patches")
    git_path = Path(git).resolve()
    with TemporaryDirectory() as directory:
        target = Path(directory) / "kb-manager"
        target.mkdir()
        for source in (ROOT / "plugin/kb-manager").glob("*.*"):
            if source.suffix not in {".py", ".yaml"}:
                continue
            (target / source.name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        series = sorted(PATCHES.glob("*.patch"))
        if request.param == "lite":
            series.extend(sorted((PATCHES.parent / "lite-plugins").glob("*.patch")))
        for patch in series:
            for flags in (("--check",), ()):
                subprocess.run(  # NOSONAR(S4721) Resolved Git, fixed options and repository patches, no shell.
                    [git_path, "apply", *flags, patch], cwd=directory, check=True,
                )
        manifest = (target / "extension.yaml").read_text(encoding="utf-8").splitlines()
        assert "requires_transport: true" in manifest
        assert ("requires_sdk: false" in manifest) == (request.param == "lite")

        sdk = SimpleNamespace(ApplicationPluginExtension=object, FrontendContribution=object)
        monkeypatch.setitem(sys.modules, "agent_gateway.extensions.sdk", sdk)
        monkeypatch.setitem(sys.modules, "agent_gateway.common.tenant_key", SimpleNamespace(build_tenant_key=None))
        monkeypatch.setitem(sys.modules, "jiuwenswarm.trust.service", SimpleNamespace(get_service=None))
        spec = importlib.util.spec_from_file_location("synthetic_enterprise_plugin", target / "extension.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.trust.principal_of = AsyncMock(return_value={"user_id": "operator_a"})
        plugin = module.KbManagerPlugin()
        plugin._delegation.token = AsyncMock(return_value="synthetic")
        yield plugin, module


def test_da_http_round_trip(enterprise_plugin):
    from fastapi import FastAPI

    plugin, module = enterprise_plugin
    app = FastAPI()
    app.post("/rpc")(plugin.enterprise_rpc)
    headers = {f"X-{key}-Id": "synthetic" for key in ("cluster", "group", "bot", "user")}
    kb = {"id": "dap_demo", "name": "demo"}
    doc = {"id": "dap_file", "kb_id": kb["id"], "can_download": False}
    spaces = [{"space_id": "dap_default", "name": "demo"}]
    data = base64.b64encode(b"demo").decode("ascii")

    async def exercise():
        requests = []

        def gateway(request):
            assert request.headers.get(module.trust.DELEGATION_HEADER) == "synthetic"
            requests.append(request)
            return response

        async with (
            httpx.AsyncClient(base_url="https://example.com", transport=httpx.ASGITransport(app=app)) as browser,
            httpx.AsyncClient(base_url="https://example.org", transport=httpx.MockTransport(gateway),
                              event_hooks={"request": [module._stamp_delegation]}) as plugin._client,
        ):
            async def rpc(method, params, verb, path, reply):
                nonlocal response
                response = reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)
                res = await browser.post("/rpc", headers=headers, json={"method": method, "params": params})
                assert res.status_code == (response.status_code if response.is_error else 200)
                assert len(requests) == 1
                request = requests.pop()
                assert (request.method, request.url.path) == (verb, f"/v1/{path}")
                if not response.is_error:
                    assert res.json()["result"] == reply
                elif response.headers.get("content-type") == "application/json":
                    assert res.json()["error"] == response.json()["detail"]
                return request

            response = None
            await rpc("backends.list", {}, "GET", "backends", {"items": [{"id": "dap", "spaces": spaces}]})
            shares = "kbs/dap_demo/shares"
            kb_target = {"kb_id": kb["id"], "user_id": "synthetic", "group_id": "synthetic",
                         "tenant_id": "synthetic", "actor_id": "synthetic", "source": "admin"}
            request = await rpc("shares.list", kb_target, "GET", shares, {"assignments": []})
            assert not request.content and not request.url.query
            change = {"role_id": "reader", "version": 2, "remove": False}
            for kind, subject in (("group", "review"), ("all", "all"), ("user", "operator_b")):
                target = {"subject_type": kind, "subject_id": subject}
                for fields in (change, {**change, "remove": True}, {"remove": True}):
                    sent = await rpc("shares.change", {**kb_target, **target, **fields},
                                     "POST", shares, {"recorded": True})
                    assert json.loads(sent.content) == {**target, **fields}
            await rpc("shares.change", {**kb_target, **target, **change}, "POST", shares,
                      httpx.Response(409, json={"detail": "角色版本已变化"}))
            for selection in ({"space_id": spaces[0]["space_id"]}, {}):
                body = {"name": "demo", "backend": "dap", **selection}
                sent = await rpc("kbs.create", {**body, "platform_admin": True}, "POST", "kbs", kb)
                assert json.loads(sent.content) == body
            await rpc("upload.begin", {"kb_id": kb["id"], "file_name": "demo.txt", "file_size": 4},
                      "POST", "uploads", {"upload_id": "dap_upload", "part_size": 4, "part_count": 1})
            part = await rpc("upload.part", {"upload_id": "dap_upload", "index": 0, "data": data},
                             "PUT", "uploads/dap_upload/parts/0", {})
            assert part.content == b"demo"
            await rpc("upload.complete", {"upload_id": "dap_upload"}, "POST", "uploads/dap_upload/complete", doc)
            await rpc("docs.list", {"kb_id": kb["id"]}, "GET", "kbs/dap_demo/documents", {"items": [doc], "total": 1})
            search = await rpc("search", {"query": "demo", "kb_ids": [kb["id"]]}, "POST", "search",
                               {"items": [{"doc_id": doc["id"]}]})
            assert json.loads(search.content)["kb_ids"] == [kb["id"]]
            target = {"doc_id": doc["id"]}
            await rpc("docs.get", target, "GET", "documents/dap_file", doc)
            await rpc("docs.content", target, "GET", "documents/dap_file/content", "demo")
            for method in ("docs.file", "docs.file_range"):
                await rpc(method, target, "GET", "documents/dap_file/file", httpx.Response(404))
            await rpc("docs.get", target, "GET", "documents/dap_file", {**doc, "can_download": True})
            response = httpx.Response(200, content=b"demo")
            result = await browser.post("/rpc", headers=headers, json={"method": "docs.file", "params": target})
            assert result.json()["result"]["data"] == data
            assert requests.pop().url.path == "/v1/documents/dap_file/file"

    asyncio.run(exercise())
