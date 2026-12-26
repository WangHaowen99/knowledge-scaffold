"""Synthetic DA imports and delegated reads for the packaged user manual."""

import asyncio
import re
import shutil
import sqlite3
import sys
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from kb_gateway import manual_bundle, manuals, ops
from kb_gateway.auth import Principal
from kb_gateway.authz import AuthzNotFound
from kb_gateway.config import BackendConfig
from kb_gateway.ops import MANUAL_TITLE
from kb_gateway.registry import Backend, UpstreamError
from test_enterprise import create, delegated, enterprise


def test_bundle_cli_emits_only_the_digest(capsys):
    manual_bundle.main()
    captured = capsys.readouterr()
    assert captured.out == manuals.bundle()[0] + "\n"
    assert not captured.err


def test_installation_cli_logs_success(monkeypatch, capsys):
    install = AsyncMock()
    monkeypatch.setattr(manuals, "install", install)
    monkeypatch.setattr(sys, "argv", ["kb_gateway.manuals", "60"])
    manuals.main()
    install.assert_awaited_once_with(deployment=True, refresh=True, timeout=60)
    assert capsys.readouterr().out == "Manual installation verified\n"


def test_bundle_has_only_reviewed_chapters(tmp_path):
    digest, chapters = manuals.bundle()
    assert len(digest) == 64 and len(chapters) == 6
    assert [chapter.name for chapter in chapters] == [
        "01-快速上手.md", "02-知识问答与引用.md", "03-文档管理与检索.md",
        "04-解析组件配置.md", "05-文件格式速查.md", "06-常见问题.md",
    ]
    assert "点击「确定」" in chapters[1].data.decode()
    assert "使用手册的访问权限" in chapters[0].data.decode()
    for chapter in chapters:
        text = chapter.data.decode()
        assert chapter.probe in text
        assert not any(marker in text for marker in ("<!--", "://", "](", "![", "隐私", "数据", "客户", "账号"))
        obsolete = ("「分块」", "手册正在准备", "仅选目标文件夹", "第 09 篇", "完成率")
        assert not any(marker in text for marker in obsolete)
    source = tmp_path / "manual"
    shutil.copytree(manual_bundle.SOURCE, source)
    assert {p.name for p in source.iterdir()} == {c.name for c in chapters}
    (source / "extra.md").write_text("synthetic")
    with pytest.raises(ValueError, match="Unexpected"):
        manuals.bundle(source)
    (source / "extra.md").unlink()
    (source / chapters[0].name).write_text("# synthetic")
    with pytest.raises(ValueError, match="Unverified"):
        manuals.bundle(source)


def test_manual_references_follow_the_six_document_catalog():
    chapters = manuals.bundle()[1]
    titles = {chapter.name[:2]: chapter.name[3:-3] for chapter in chapters}
    for chapter in chapters:
        text = chapter.data.decode()
        assert text.splitlines()[0] == f"# {titles.get(chapter.name[:2])}"
        for number, title in re.findall(r"([0-9]{2})《([^》]+)》", text):
            assert titles.get(number) == title
    for number, title in list(titles.items())[1:]:
        assert f"{number}《{title}》" in chapters[0].data.decode()


def test_line_endings_do_not_trigger_an_upgrade(tmp_path):
    source = tmp_path / "manual"
    shutil.copytree(manual_bundle.SOURCE, source)
    original = manuals.bundle(source)
    for path in source.glob("*.md"):
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8", newline="\r\n")
    assert manuals.bundle(source) == original


class Provider:
    def __init__(self):
        self.libraries = {}
        self.files = {}
        self.mutations = 0
        self.lost = self.corrupt = False

    async def send(self, method, path, headers, **params):
        assert headers["X-Group-Id"] == headers["X-Tenant-Id"]
        if path == "/v1/kbs":
            key = f"dap_book{len(self.libraries)}"
            self.mutations += 1
            self.libraries[key] = {"id": key, "name": params["json"]["name"]}
            if self.lost:
                raise TimeoutError()
            return httpx.Response(201, json=self.libraries[key])
        if path == "/v1/search":
            key, = params["json"]["kb_ids"]
            query = params["json"]["query"]
            hits = []
            for row, content in self.files.values():
                if row["kb_id"] == key and query in content.decode():
                    hits.append({"doc_id": row["id"], "kb_id": key})
            return httpx.Response(200, json={"items": hits})
        _, _, kind, key, *rest = path.split("/")
        if kind == "documents":
            data = self.files[key][1]
            if rest == ["content"]:
                return httpx.Response(200, text=data.decode())
            return httpx.Response(200, content=b"changed" if self.corrupt else data)
        if not rest:
            return httpx.Response(200, json=self.libraries[key])
        if method == "GET":
            rows = [row for row, _ in self.files.values() if row["kb_id"] == key]
            return httpx.Response(200, json={"items": rows, "total": len(rows)})
        name, data, mime = params["files"]["file"]
        assert name.endswith(".md") and mime == "text/markdown"
        self.mutations += 1
        doc = f"dap_doc{len(self.files)}"
        row = {"id": doc, "kb_id": key, "file_name": name, "parse_status": "completed"}
        self.files[doc] = row, data
        return httpx.Response(201, json=row)


class Policy:
    def __init__(self):
        self.previous = None
        self.tenants = ["org_a", "org_b"]
        self.published = {}
        self.versions = {}

    async def manual_request(self, action, **body):
        if action == "publish":
            assert self.previous == body["previous"]
            additions = {item["tenant_id"]: item["kb_id"] for item in body["items"]}
            if body["digest"] != self.previous:
                assert set(additions) == set(self.tenants)
                self.published = {}
            self.published.update(additions)
            self.previous = body["digest"]
            self.versions[self.previous] = self.published
            return {"recorded": True}
        known = self.versions.get(body["digest"], {})
        active = body["digest"] == self.previous
        return {"previous": self.previous, "items": [
            {"tenant_id": tenant, "kb_id": known.get(tenant), "active": active and tenant in known}
            for tenant in self.tenants
        ]}


async def test_first_install_retry_and_later_organization(tmp_path):
    policy, provider = Policy(), Provider()
    with manuals.installation(tmp_path) as db:
        with pytest.raises(sqlite3.OperationalError), manuals.installation(tmp_path):
            pytest.fail("concurrent import entered the same journal")
        await manuals.reconcile(policy, provider, db)
        assert not provider.mutations
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert len(set(policy.published.values())) == 2 and len(provider.files) == 12
        original = dict(policy.published)
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert original == policy.published and provider.mutations == 14
        policy.tenants.append("org_c")
        await manuals.reconcile(policy, provider, db)
        assert len(set(policy.published.values())) == 3 and provider.mutations == 21


class TrackedProvider(Provider):
    def __init__(self):
        super().__init__()
        self.tenants = set()
        self.running = self.peak = self.searches = 0
        self.unavailable = None

    async def send(self, method, path, headers, **params):
        tenant = headers["X-Tenant-Id"]
        self.tenants.add(tenant)
        if tenant == self.unavailable:
            raise UpstreamError(422, "rejected", "synthetic rejection")
        self.running += 1
        self.peak = max(self.peak, self.running)
        self.searches += int(path == "/v1/search")
        try:
            await asyncio.sleep(0)
            return await super().send(method, path, headers, **params)
        finally:
            self.running -= 1


async def test_bounded_deployment_and_incremental_background_verification(tmp_path):
    policy, provider = Policy(), TrackedProvider()
    policy.tenants = [f"org_{index}" for index in range(100)]
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert 1 < provider.peak <= manuals.MAX_CONCURRENT_ORGANIZATIONS
        assert provider.searches == 600
        provider.peak = provider.searches = 0
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert 1 < provider.peak <= manuals.MAX_CONCURRENT_ORGANIZATIONS
        assert provider.searches == 600 and provider.mutations == 700
        provider.tenants.clear()
        provider.searches = 0
        policy.tenants.append("org_new")
        await manuals.reconcile(policy, provider, db)
        assert provider.tenants == {"org_new"}
        assert provider.searches == 6 and provider.mutations == 707
        assert len(policy.published) == 101
        provider.tenants.clear()
        await manuals.reconcile(policy, provider, db)
        assert not provider.tenants


async def test_new_organization_failure_does_not_block_another(tmp_path):
    policy, provider = Policy(), TrackedProvider()
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db, deployment=True)
        original = dict(policy.published)
        policy.tenants.extend(["org_c", "org_d"])
        provider.unavailable = "org_c"
        with pytest.raises(UpstreamError):
            await manuals.reconcile(policy, provider, db)
        assert set(policy.published) == {"org_a", "org_b", "org_d"}
        assert original.items() <= policy.published.items()
        provider.tenants.clear()
        provider.unavailable = None
        await manuals.reconcile(policy, provider, db)
        assert provider.tenants == {"org_c"}
        assert set(policy.published) == set(policy.tenants)


async def test_six_chapters_replace_the_previous_eight_on_an_existing_volume(tmp_path, monkeypatch):
    policy, provider = Policy(), Provider()
    old = [manual_bundle.Chapter(f"{n:02}-demo.md", b"# synthetic", "synthetic") for n in range(1, 9)]
    with monkeypatch.context() as patch, manuals.installation(tmp_path) as db:
        patch.setattr(manuals, "bundle", lambda: ("a" * 64, old))
        await manuals.reconcile(policy, provider, db, deployment=True)
        previous = set(policy.published.values())
        assert len(provider.files) == 16
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert previous.isdisjoint(policy.published.values())
        expected = {c.name for c in manuals.bundle()[1]}
        for library in policy.published.values():
            names = {doc["file_name"] for doc, _ in provider.files.values() if doc["kb_id"] == library}
            assert names == expected
        mutations = provider.mutations
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert provider.mutations == mutations


async def test_content_upgrade_on_existing_volume_is_atomic_and_reversible(tmp_path, monkeypatch):
    policy, provider = Policy(), Provider()
    source = tmp_path / "manual"
    shutil.copytree(manual_bundle.SOURCE, source)
    monkeypatch.setattr(manuals, "bundle", lambda: manual_bundle.bundle(source))
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db, deployment=True)
    previous = policy.published
    original_digest = policy.previous
    path, = source.glob("01-*.md")
    original = path.read_bytes()
    replacement = original.replace("本地副本".encode(), "本地文件副本".encode())
    assert original != replacement
    path.write_bytes(replacement)
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db)
        assert provider.mutations == 14  # Background work must not promote an unapproved version.
        provider.corrupt = True
        with pytest.raises(ValueError, match="differs"):
            await manuals.reconcile(policy, provider, db, deployment=True)
        assert policy.published == previous and policy.previous == original_digest
    provider.corrupt = False
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db, deployment=True)
        current = policy.published
        assert policy.previous != original_digest
        assert set(current) == set(previous) and set(current.values()).isdisjoint(previous.values())
        for library in current.values():
            files = [data for row, data in provider.files.values() if row["kb_id"] == library]
            assert len(files) == 6 and any("本地文件副本" in data.decode() for data in files)
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert provider.mutations == 28 and policy.published == current
        path.write_bytes(original)
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert provider.mutations == 28 and policy.published == previous and policy.previous == original_digest


@pytest.mark.parametrize("operation", ["library", "chapter"])
@pytest.mark.parametrize("failure", [
    httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, 422, 429, "request_not_sent",
])
async def test_definite_rejection_can_resume_after_reopening_receipts(tmp_path, operation, failure):
    policy, provider = Policy(), Provider()
    policy.tenants = ["org_a"]

    def reject(request):
        if failure == "request_not_sent":
            return httpx.Response(502, json={"error": {"code": failure, "message": "synthetic"}})
        if isinstance(failure, int):
            return httpx.Response(failure)
        raise failure("synthetic transport failure", request=request)

    config = BackendConfig("dap", "synthetic", "https://example.org", "", "", "dap_", True, False)
    async with httpx.AsyncClient(base_url=config.base_url, transport=httpx.MockTransport(reject)) as client:
        backend = Backend(config, client)
        job = AsyncMock()

        async def inject(method, path, **kwargs):
            if method == "POST" and (path == "/v1/kbs" if operation == "library" else len(provider.files) == 1):
                return await backend.send(method, path, **kwargs)
            return await provider.send(method, path, **kwargs)

        job.send.side_effect = inject
        with manuals.installation(tmp_path) as db, pytest.raises(UpstreamError):
            await manuals.reconcile(policy, job, db, deployment=True)
    assert not policy.published
    assert provider.mutations == (0 if operation == "library" else 2)
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert provider.mutations == 7 and len(provider.files) == 6
        assert set(policy.published.values()) == set(provider.libraries)


@pytest.mark.parametrize("failure", [502, 503, "backend_unavailable", httpx.ReadTimeout, httpx.WriteTimeout])
async def test_uncertain_transport_failure_keeps_receipt(tmp_path, failure):
    policy = Policy()
    policy.tenants = ["org_a"]

    def uncertain(request):
        if failure == "backend_unavailable":
            return httpx.Response(502, json={"error": {"code": failure, "message": "request_not_sent"}})
        if isinstance(failure, int):
            return httpx.Response(failure)
        raise failure("synthetic transport failure", request=request)

    transport = Mock(side_effect=uncertain)
    config = BackendConfig("dap", "synthetic", "https://example.org", "", "", "dap_", True, False)
    async with httpx.AsyncClient(base_url=config.base_url, transport=httpx.MockTransport(transport)) as client:
        backend = Backend(config, client)
        with manuals.installation(tmp_path) as db:
            with pytest.raises(UpstreamError):
                await manuals.reconcile(policy, backend, db, deployment=True)
            with pytest.raises(ValueError, match="Unconfirmed"):
                await manuals.reconcile(policy, backend, db, deployment=True)
    transport.assert_called_once()


async def test_unconfirmed_creation_is_never_repeated(tmp_path):
    policy, provider = Policy(), Provider()
    provider.lost = True
    with manuals.installation(tmp_path) as db:
        with pytest.raises(TimeoutError):
            await manuals.reconcile(policy, provider, db, deployment=True)
    with manuals.installation(tmp_path) as db:
        with pytest.raises(ValueError, match="Unconfirmed"):
            await manuals.reconcile(policy, provider, db, deployment=True)
    assert provider.mutations == 1 and not policy.published


async def test_recovery_only_archives_selected_unpublished_attempt(tmp_path, caplog):
    policy, provider, output = Policy(), Provider(), Mock()
    policy.tenants = ["org_a"]
    provider.lost = True
    with manuals.installation(tmp_path) as db:
        with pytest.raises(TimeoutError):
            await manuals.reconcile(policy, provider, db, deployment=True)
    name = provider.libraries["dap_book0"]["name"]
    assert name in caplog.text and "org_a" not in caplog.text
    with manuals.installation(tmp_path) as db:
        await manuals.review_pending(policy, db, output)
        assert name in str(output.info.call_args_list)
        assert "org_a" not in str(output.info.call_args_list)
        with pytest.raises(ValueError, match="not pending"):
            await manuals.review_pending(policy, db, output, "unknown")
        digest, _ = manuals.bundle()
        policy.versions[digest] = {"org_a": "dap_book0"}
        with pytest.raises(ValueError, match="already registered"):
            await manuals.review_pending(policy, db, output, name)
        policy.versions.clear()
        await manuals.review_pending(policy, db, output, name)
        with pytest.raises(ValueError, match="not pending"):
            await manuals.review_pending(policy, db, output, name)
        assert provider.mutations == 1
    provider.lost = False
    with manuals.installation(tmp_path) as db:
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert policy.published == {"org_a": "dap_book1"}
        assert provider.libraries["dap_book1"]["name"] != name
        assert db.execute("SELECT count(*) FROM receipts WHERE job LIKE 'abandoned:%'").fetchone() == (1,)


@pytest.mark.parametrize("args", [["--pending"], ["--abandon-pending", "synthetic"]])
def test_receipt_commands_do_not_start_installation(monkeypatch, args):
    review = AsyncMock()
    monkeypatch.setattr(manuals, "manage_receipts", review)
    monkeypatch.setattr(manuals, "install", Mock(side_effect=AssertionError))
    monkeypatch.setattr(sys, "argv", ["kb_gateway.manuals", *args])
    manuals.main()
    review.assert_awaited_once()
    assert review.await_args.args[1] == (args[1] if len(args) > 1 else None)


async def test_bad_original_prevents_partial_publication(tmp_path):
    policy, provider = Policy(), Provider()
    provider.corrupt = True
    with manuals.installation(tmp_path) as db:
        with pytest.raises(ValueError, match="differs"):
            await manuals.reconcile(policy, provider, db, deployment=True)
        assert not policy.published
        provider.corrupt = False
        await manuals.reconcile(policy, provider, db, deployment=True)
        assert provider.mutations == 14


async def test_manual_access_rejects_missing_ids_before_routing(monkeypatch):
    gateway = Mock()
    monkeypatch.setattr(ops, "state", Mock(return_value=gateway))
    reader = Principal("synthetic", frozenset(), manual_id="dap_demo")
    access = {"role": "reader", "actions": ["read", "download"]}
    for kb in ({}, {"id": None}, {"id": ""}, {"id": 1}):
        with pytest.raises(AuthzNotFound):
            await ops.with_enterprise_access(reader, kb, access)
    gateway.registry.route.assert_not_called()
    gateway.registry.route.return_value = Mock(enterprise_managed=True, features={"documents.file", "ingest.file"})
    gateway.authz.documents = AsyncMock(return_value=Mock(restricted=False))
    info = await ops.with_enterprise_access(reader, {"id": "dap_demo"}, access)
    assert info["name"] == MANUAL_TITLE and info["features"] == ["documents.file"]
    gateway.authz.documents.assert_awaited_once_with(reader, "dap_demo", [])


def test_reader_can_download_without_mutating_provider(enterprise):
    build, policy, providers = enterprise
    with build() as client:
        kb = create(client)
        policy.manual_id = kb
        client.app.state.gateway.authz.settings.manual_enabled = True
        policy.readers.add((("org_a", "operator_b"), kb))
        viewer = delegated("operator_b")
        path = f"/v1/kbs/{kb}"
        info = client.get(path, headers=viewer).json()
        assert info["name"] == MANUAL_TITLE and info["system_kind"] == "user_manual"
        assert info["access"]["role"] == "reader" and set(info["access"]["actions"]) == {"read", "download"}
        assert client.get("/v1/kbs", headers=viewer).json()["items"][0]["name"] == MANUAL_TITLE
        selection = "/v1/sessions/sess-1/knowledge-context"
        assert client.put(selection, headers=viewer, json={"kbs": [{"kb_id": kb}]}).status_code == 200
        assert client.get(selection, headers=viewer).json()["kbs"][0]["name"] == MANUAL_TITLE
        assert client.get(f"{path}/documents", headers=viewer).json()["items"][0]["can_download"]
        assert client.get("/v1/documents/dap_d1/file", headers=viewer).status_code == 200
        for headers in [viewer, delegated()]:
            assert client.delete(path, headers=headers).status_code == 404
            assert client.patch(path, json={"name": "changed"}, headers=headers).status_code == 404
            upload = client.post(f"{path}/documents", files={"file": ("sample.md", b"test")}, headers=headers)
            assert upload.status_code == 404
            assert client.post("/v1/documents/dap_d1/reprocess", headers=headers).status_code == 404
        assert kb in providers["dap"].kbs
