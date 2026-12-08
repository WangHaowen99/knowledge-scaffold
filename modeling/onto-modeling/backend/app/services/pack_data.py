"""插件数据：按项目、按包存放，导入清单提供默认值，项目设置逐键选择独立目录或项目版本。

- 正式数据：独立模式在 `.ontology-state/packs/`；版本模式在 `.onto/data/`，经写入事务提交；
- 视图：两种模式都同步到助手副本 `.ontology-state/packs/`，只给包脚本读，改它不影响正式数据；
- 待确认方案：包脚本写在 `.ontology-state/packs-proposal/<包名>/<键>.json`（助手副本里，建不了副本时在项目工作区），
  页面读取时一并返回；用户点「应用」就是一次普通保存，点「放弃」就删掉。平台不判断方案内容，也不自动生效。

方案文件由智能体写、由后端读，读之前检查文件安全与 JSON 结构。正式数据与副本快照受写入守卫保护。
待确认方案始终独立存放；应用时按该数据键的 storage 保存。
"""

from __future__ import annotations

import json
import hashlib
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from ..kernel.artifacts.index import inside_no_links
from . import streams
from .packs import extensions
from .packs import manifest as mf
from .packs import registry
from .workspace.errors import WorkspaceError

STATE_DIR = ".ontology-state"
DATA_DIR = "packs"
PROPOSAL_DIR = "packs-proposal"
SUMMARY_MAX = 8 * 1024
EVENT = "pack_data.updated"

_log = logging.getLogger(__name__)


def data_rel(pack: str, key: str, storage: str = "independent") -> str:
    if storage == "versioned":
        return f".onto/data/{pack}/{key}.json"
    if storage != "independent":
        raise ValueError("未知的插件数据存放方式")
    return f"{STATE_DIR}/{DATA_DIR}/{pack}/{key}.json"


def proposal_rel(pack: str, key: str) -> str:
    return f"{STATE_DIR}/{PROPOSAL_DIR}/{pack}/{key}.json"


# ---------------------------------------------------------------------------
# 读文件
# ---------------------------------------------------------------------------


def _read_json(base: Path, rel: str) -> tuple[dict | None, bool]:
    """(内容, 有问题)。不存在返回 (None, False)；路径上有链接、不是普通文件或内容不是 JSON 对象返回 (None, True)。"""
    raw = Path(base) / rel
    if not raw.exists() and not raw.is_symlink():
        return None, False
    path = inside_no_links(base, rel)
    try:
        if path is None or not path.is_file():
            return None, True
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, True
    return (data, False) if isinstance(data, dict) else (None, True)


def _document(root: Path, pack: str, key: str, storage: str = "independent") -> dict:
    data, broken = _read_json(root, data_rel(pack, key, storage))
    if broken or data is None or not isinstance(data.get("revision"), int):
        # 坏文件按还没有数据处理：页面能照常打开，客户重新保存即可
        return {"revision": 0, "updated_at": None, "updated_by": None, "value": None}
    return {"revision": data["revision"], "updated_at": data.get("updated_at"),
            "updated_by": data.get("updated_by"), "value": data.get("value")}


def _existing_copy(root: Path) -> Path | None:
    from ..kernel.changesets.service import existing_copy

    return existing_copy(root)


def _proposal_bases(root: Path) -> list[Path]:
    copy = _existing_copy(root)
    return [copy, root] if copy is not None else [root]


def _proposal(root: Path, pack: str, key: str, revision: int) -> dict | None:
    """助手副本里的方案优先（正常情况），没有再看项目工作区（建不了副本时助手在那里跑）。"""
    for base in _proposal_bases(root):
        data, broken = _read_json(base, proposal_rel(pack, key))
        if broken or (data is not None and "value" not in data):
            return {"invalid": True}
        if data is None:
            continue
        summary = data.get("summary")
        if not isinstance(summary, dict) or len(json.dumps(summary, ensure_ascii=False).encode("utf-8")) > SUMMARY_MAX:
            summary = None
        base_revision = data.get("base_revision")
        base_revision = base_revision if isinstance(base_revision, int) else None
        return {"invalid": False, "base_revision": base_revision, "created_at": data.get("created_at"),
                "id": hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                "snapshot": data.get("snapshot"),
                "value": data.get("value"), "summary": summary, "stale": base_revision != revision}
    return None


# ---------------------------------------------------------------------------
# 写文件
# ---------------------------------------------------------------------------


def _write(manager, base: Path, rel: str, payload: bytes) -> None:
    parent = Path(rel).parent.as_posix()
    if inside_no_links(base, parent) is None and (Path(base) / parent).exists():
        raise WorkspaceError("插件数据目录不可用", 409, "conflict", {"path": rel})
    target = Path(base) / rel
    if target.is_symlink():
        target.unlink()
    manager._atomic_write(target, payload)


def _remove(base: Path, rel: str) -> None:
    target = Path(base) / rel
    parent = Path(rel).parent.as_posix()
    if (Path(base) / parent).exists() and inside_no_links(base, parent) is None:
        return  # 目录被换成了链接：不跟着删别处的文件
    if target.is_symlink() or target.is_file():
        target.unlink()


def _sync_view(manager, root: Path, pack: str, key: str, storage: str = "independent") -> None:
    """把正式数据覆盖到助手副本的视图（不比较时间）；还没有正式数据时删掉视图。
    副本有问题时只记日志：视图只给包脚本读，不能挡住页面读写正式数据。"""
    copy = _existing_copy(root)
    if copy is None:
        return
    rel = data_rel(pack, key)
    source = inside_no_links(root, data_rel(pack, key, storage))
    try:
        if source is not None and source.is_file():
            _write(manager, copy, rel, source.read_bytes())
        else:
            _remove(copy, rel)
    except (OSError, WorkspaceError):
        _log.warning("插件数据 %s/%s 没同步到助手副本", pack, key, exc_info=True)


def _publish(project_id: str, pack: str, key: str, revision: int, by: str) -> None:
    streams.publish_project(project_id, EVENT, {"pack": pack, "key": key, "revision": revision, "by": by})


# ---------------------------------------------------------------------------
# 对外
# ---------------------------------------------------------------------------


def _enabled_pack(manager, root: Path, pack: str):
    if not mf.NAME_RE.fullmatch(pack or ""):
        raise WorkspaceError("插件不存在", 404, "not_found")
    view = next((item for item in registry.desired_packs(manager, root) if item.name == pack), None)
    if view is None:
        raise WorkspaceError("本项目没有启用这个插件", 409, "pack_not_enabled")
    return view


def _settings_rel(pack: str) -> str:
    return f"{STATE_DIR}/pack-storage/{pack}.json"


def _storage_settings(root: Path, pack: str) -> dict:
    data, broken = _read_json(root, _settings_rel(pack))
    invalid_keys = not broken and data is not None and not isinstance(data.get('keys'), dict)
    check_values = not broken and data is not None and not invalid_keys
    invalid_values = check_values and any(value not in extensions.DATA_STORAGE_MODES for value in data['keys'].values())
    if broken or invalid_keys or invalid_values:
        raise WorkspaceError("插件数据存放设置无法读取", 409, "pack_data_storage_conflict")
    return data or {"keys": {}}


def versioned_data_key(parts: tuple[str, ...]) -> tuple[str, str] | None:
    """识别正式的版本化插件数据路径。"""
    if len(parts) != 4 or parts[:2] != (".onto", "data") or not parts[3].endswith(".json"):
        return None
    pack, key = parts[2], parts[3][:-5]
    if not mf.NAME_RE.fullmatch(pack) or not extensions.DATA_KEY_RE.fullmatch(key):
        return None
    return pack, key


def follows_project_rollback(root: Path, rel: str) -> bool:
    """历史版本化文件不能覆盖当前选择独立保存的数据；存放设置本身不回退。"""
    data_key = versioned_data_key(tuple(rel.split("/")))
    if data_key is None:
        return True
    pack, key = data_key
    configured = _storage_settings(root, pack)["keys"].get(key)
    if configured is not None:
        return configured == "versioned"
    return not (root / data_rel(pack, key)).exists()


def _configured_storage(root: Path, view, key: str) -> str:
    configured = _storage_settings(root, view.name)["keys"].get(key)
    if configured is not None:
        return configured
    # 克隆、备份或迁移会携带版本数据，但不携带本机设置；已有文件位置优先于新包默认值。
    existing = [mode for mode in extensions.DATA_STORAGE_MODES
                if (root / data_rel(view.name, key, mode)).exists() or (root / data_rel(view.name, key, mode)).is_symlink()]
    return existing[0] if len(existing) == 1 else extensions.data_storage(view.manifest, key)


def _check_declared(manager, root: Path, pack: str, key: str) -> str:
    if not mf.NAME_RE.match(pack or "") or not extensions.DATA_KEY_RE.match(key or ""):
        raise WorkspaceError("插件数据不存在", 404, "not_found")
    view = _enabled_pack(manager, root, pack)
    if key not in extensions.data_keys(view.manifest):
        raise WorkspaceError(f"{pack} 没有声明插件数据 {key}", 404, "not_found")
    storage = _configured_storage(root, view, key)
    if storage not in extensions.DATA_STORAGE_MODES:
        raise WorkspaceError("插件数据的存放方式不合法", 400, "invalid_argument")
    opposite = "independent" if storage == "versioned" else "versioned"
    old = root / data_rel(pack, key, opposite)
    if old.exists() or old.is_symlink():
        raise WorkspaceError("已有数据采用其他存放方式，请先完成数据迁移再切换配置", 409,
                             "pack_data_storage_conflict", {"storage": storage, "existing_storage": opposite})
    return storage


def storage_settings(manager, project_id: str, pack: str) -> dict:
    """用户设置只读取已经导入且启用的插件声明，不依赖插件源码位置。"""
    root = manager.project_root(project_id)
    with manager._project_lock(project_id):
        view = _enabled_pack(manager, root, pack)
        items = []
        for key in extensions.data_keys(view.manifest):
            storage = _check_declared(manager, root, pack, key)
            doc = _document(root, pack, key, storage)
            items.append({"key": key, "storage": storage, "default_storage": extensions.data_storage(view.manifest, key),
                          "revision": doc["revision"], "has_data": doc["revision"] > 0})
        return {"items": items, "readonly": bool(manager.get_project(project_id).get("archived"))}


def change_storage(manager, project_id: str, pack: str, key: str, *, storage, expected_storage, revision, actor: str) -> dict:
    """项目级覆盖默认值并搬迁现有数据；版本文件变化与保存失败回滚均经现有事务。"""
    from ..kernel.writepath import ChangeTx, Origin
    from .agent_sessions import manager as sessions
    from .session_host import command_tasks

    if storage not in extensions.DATA_STORAGE_MODES or expected_storage not in extensions.DATA_STORAGE_MODES:
        raise WorkspaceError("请选择合法的数据存放方式", 400, "invalid_argument")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise WorkspaceError("请重新读取数据设置", 400, "invalid_argument")
    root = manager.project_root(project_id)
    with manager._project_lock(project_id):
        current_storage = _check_declared(manager, root, pack, key)
        doc = _document(root, pack, key, current_storage)
        if current_storage != expected_storage or revision != doc["revision"]:
            raise WorkspaceError("数据或设置刚被修改，请刷新后重试", 409, "pack_data_conflict")
        if storage == current_storage:
            return storage_settings(manager, project_id, pack)
        if (sessions.workspace_busy(project_id) or command_tasks.query(project_id)
                or _proposal(root, pack, key, revision)):
            raise WorkspaceError("请先完成当前任务或处理待确认方案，再调整数据存放方式", 409, "pack_data_busy")
        if manager.get_project(project_id).get("archived"):
            raise WorkspaceError("项目已归档，只能查看", 409, "project_archived")
        source_rel, dest_rel = data_rel(pack, key, current_storage), data_rel(pack, key, storage)
        source = inside_no_links(root, source_rel)
        if source is None:
            raise WorkspaceError("插件数据路径不可用", 409, "conflict")
        settings_rel = _settings_rel(pack)
        settings = _storage_settings(root, pack)
        settings["keys"][key] = storage
        payload = (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        touched = [source_rel, dest_rel, settings_rel]
        snapshots = {}
        for rel in touched:
            path = inside_no_links(root, rel)
            if path is None or (path.exists() and not path.is_file()):
                raise WorkspaceError("插件数据路径不可用", 409, "conflict")
            snapshots[rel] = path.read_bytes() if path.is_file() else None
        data = snapshots.get(source_rel)
        if source.is_file() and _read_json(root, source_rel)[1]:
            raise WorkspaceError("数据文件无法解析，不能迁移", 409, "conflict")
        tx = None
        try:
            if data is not None:
                if not (root / ".git").exists():
                    raise WorkspaceError("项目版本库不可用", 409, "conflict")
                with ChangeTx(manager, project_id, Origin("plugin", actor), summary="调整插件数据存放方式") as tx:
                    if storage == "versioned":
                        tx.write(dest_rel, data)
                        _remove(root, source_rel)
                    else:
                        _write(manager, root, dest_rel, data)
                        tx.remove(source_rel)
                    _write(manager, root, settings_rel, payload)
                    tx.commit(f"plugin: 调整 {pack}/{key} 数据存放方式")
            else:
                _write(manager, root, settings_rel, payload)
        except BaseException:
            # 事务已提交时保持新位置和设置一致，不能因后续通知失败恢复旧文件。
            if tx is None or tx.result is None:
                for rel, saved in snapshots.items():
                    if saved is None:
                        _remove(root, rel)
                    else:
                        _write(manager, root, rel, saved)
            raise
        _sync_view(manager, root, pack, key, storage)
        result = storage_settings(manager, project_id, pack)
    _publish(project_id, pack, key, doc["revision"], actor)
    return result


def read(manager, project_id: str, pack: str, key: str) -> dict:
    """读插件数据：正式数据加待确认方案；顺带把正式数据同步到助手副本的视图（项目已归档时不同步）。"""
    root = manager.project_root(project_id)
    with manager._project_lock(project_id):
        storage = _check_declared(manager, root, pack, key)
        document = _document(root, pack, key, storage)
        if not manager.get_project(project_id).get("archived"):
            _sync_view(manager, root, pack, key, storage)
        return {**document, "storage": storage, "proposal": _proposal(root, pack, key, document["revision"])}


def write(manager, project_id: str, pack: str, key: str, *, revision, value, actor: str,
          clear_proposal: bool = False, proposal_id: str | None = None) -> dict:
    """保存插件数据：带版本号保存；版本号不一致回 409 并附当前值。「应用」方案就是带 clear_proposal 的保存。"""
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise WorkspaceError("revision 要是非负整数", 400, "invalid_argument", {"fields": {"revision": "integer"}})
    root = manager.project_root(project_id)
    with manager._project_lock(project_id):
        storage = _check_declared(manager, root, pack, key)
        current = _document(root, pack, key, storage)
        if current["revision"] != revision:
            raise WorkspaceError("插件数据刚在别处被修改", 409, "pack_data_conflict",
                                 {"current": {**current, "storage": storage,
                                              "proposal": _proposal(root, pack, key, current["revision"])}})
        if proposal_id is not None:
            proposal = _proposal(root, pack, key, current["revision"])
            invalid_proposal = not proposal or proposal.get('invalid')
            if (invalid_proposal or proposal.get('stale') or proposal.get('id') != proposal_id):
                raise WorkspaceError("待确认方案已变化，请重新生成或读取", 409, "pack_data_conflict")
            snapshot = proposal.get("snapshot")
            if snapshot:
                from .packs.page_bridge import entry_snapshot
                invalid_shape = not isinstance(snapshot, dict) or not isinstance(snapshot.get('kinds'), list)
                if (invalid_shape or any(kind not in mf.CORE_ENTITY_TYPES for kind in snapshot['kinds']) or snapshot.get('revision') != entry_snapshot(root, snapshot['kinds'])):
                    raise WorkspaceError("条目内容已变化，请重新生成方案", 409, "pack_data_conflict")
            value = proposal["value"]
        document = {
            "revision": revision + 1,
            "updated_at": datetime.fromtimestamp(time.time(), timezone.utc).isoformat(timespec="seconds"),
            "updated_by": actor,
            "value": value,
        }
        payload = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        rel = data_rel(pack, key, storage)
        if storage == "versioned":
            from ..kernel.writepath import ChangeTx, Origin
            if not (root / ".git").exists():
                raise WorkspaceError("项目没有版本库，不能保存版本化插件数据", 409, "conflict")
            # 同一项目锁可重入；路径登记确保提交失败恢复原文件，不夹带其他未提交修改。
            parent = inside_no_links(root, Path(rel).parent.as_posix())
            if parent is None or (root / rel).is_symlink():
                raise WorkspaceError("插件数据目录不可用", 409, "conflict")
            with ChangeTx(manager, project_id, Origin("plugin", actor), summary="保存插件数据") as tx:
                tx.write(rel, payload)
                tx.commit(f"plugin: 保存 {pack}/{key} 数据")
        else:
            _write(manager, root, rel, payload)
        _sync_view(manager, root, pack, key, storage)
        if clear_proposal:
            for base in _proposal_bases(root):
                _remove(base, proposal_rel(pack, key))
        proposal = _proposal(root, pack, key, document["revision"])
    _publish(project_id, pack, key, document["revision"], actor)
    return {**document, "storage": storage, "proposal": proposal}


def discard_proposal(manager, project_id: str, pack: str, key: str, *, actor: str) -> dict:
    """放弃待确认方案，正式数据不变。"""
    root = manager.project_root(project_id)
    with manager._project_lock(project_id):
        storage = _check_declared(manager, root, pack, key)
        for base in _proposal_bases(root):
            _remove(base, proposal_rel(pack, key))
        document = _document(root, pack, key, storage)
    _publish(project_id, pack, key, document["revision"], actor)
    return {**document, "storage": storage, "proposal": None}
