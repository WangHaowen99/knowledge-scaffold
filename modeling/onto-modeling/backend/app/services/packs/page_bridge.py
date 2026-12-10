"""包自带页面的受控能力：身份来自 UI 会话，数据不经任意路径代理。"""
from __future__ import annotations

import hashlib
from pathlib import Path

from ...kernel.artifacts.index import inside_no_links
from .. import pack_data, studio
from .ui import PackUiError

CAPABILITIES = {
    "entries.list": "entries.read", "entries.get": "entries.read",
    "data.get": "data", "data.save": "data", "data.apply": "data", "data.discard": "data",
    "commands.list": "commands", "commands.run": "commands", "files.download": "download",
}


def entry_files(root: Path, kinds: list[str]) -> list[dict]:
    return [doc for doc in studio._docs(root) if doc["kind"] in kinds]


def entry_snapshot(root: Path, kinds: list[str]) -> str:
    digest = hashlib.sha256()
    for doc in entry_files(root, kinds):
        digest.update(doc["path"].encode() + b"\0" + doc["file"].read_bytes() + b"\0")
    return digest.hexdigest()


def authorize(page: dict, method: str) -> None:
    required = CAPABILITIES.get(method)
    if required is None or required not in page.get("capabilities", []):
        raise PackUiError("forbidden", "页面未声明此项能力", 403)


def data_call(manager, project_id: str, view, method: str, params: dict, actor: str) -> dict:
    key = params.get("key")
    if not isinstance(key, str):
        raise PackUiError("invalid_argument", "必须指定插件数据键", 400)
    if method == "data.get":
        return pack_data.read(manager, project_id, view.name, key)
    if method == "data.discard":
        return pack_data.discard_proposal(manager, project_id, view.name, key, actor=actor)
    if method == "data.apply" and not isinstance(params.get("proposal_id"), str):
        raise PackUiError("invalid_argument", "必须指定正在预览的方案", 400)
    return pack_data.write(manager, project_id, view.name, key, revision=params.get("revision"),
                           value=params.get("value"), actor=actor, clear_proposal=method == "data.apply",
                           proposal_id=params.get("proposal_id") if method == "data.apply" else None)


def read_entries(root: Path, page: dict, method: str, params: dict) -> dict:
    from ...api.deps import iso

    docs = entry_files(root, page.get("read_kinds", []))
    if method == "entries.get":
        doc = next((doc for doc in docs if doc["name"] == params.get("key") and doc["kind"] == params.get("kind")), None)
        if doc is None:
            raise PackUiError("not_found", "条目不存在或未授权", 404)
        return {"key": doc["name"], "content": doc["file"].read_text(encoding="utf-8")}
    updated = studio.updates(root)
    items = []
    for doc in docs:
        text = doc["file"].read_text(encoding="utf-8")
        summary = studio._node_summary(doc, text)
        items.append({"key": doc["name"], "kind": doc["kind"], "name": summary["title"],
                      "description": summary["description"], "updated_at": iso(updated.get(doc["path"]))})
    return {"items": items, "snapshot": entry_snapshot(root, page.get("read_kinds", []))}


def download_body(root: Path, page: dict, params: dict) -> dict:
    allowed = {(doc["kind"], doc["name"]): doc["path"] for doc in entry_files(root, page.get("read_kinds", []))}
    items = params.get("items")
    if not isinstance(items, list) or not items:
        raise PackUiError("invalid_argument", "请选择要下载的条目", 400)
    selected = []
    for item in items:
        if not isinstance(item, dict):
            raise PackUiError("invalid_argument", "下载条目格式无效", 400)
        path = allowed.get((item.get("kind"), item.get("key")))
        if path is None or inside_no_links(root, path) is None:
            raise PackUiError("forbidden", "下载条目不存在或未授权", 403)
        selected.append({"path": path, "as": item.get("as") or Path(path).name})
    return {"name": params.get("name") or "条目.zip", "items": selected}
