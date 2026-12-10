"""可选的插件项目设置、保护声明及兼容检查，不改变普通插件的全局 config。"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..workspace.errors import WorkspaceError

if TYPE_CHECKING:
    from .manifest import Manifest

_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_OPTION = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
_TYPES = ("str", "enum", "bool")


def _valid_value(declaration: dict, value) -> bool:
    kind = declaration.get("type")
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "str":
        return isinstance(value, str)
    return kind == "enum" and isinstance(value, str) and value in declaration.get("choices", [])


def declaration_problems(contributes: dict) -> list[str]:
    """仅检查新增声明；旧清单缺省时不增加约束。"""
    errors: list[str] = []
    settings = contributes.get("settings", [])
    if not isinstance(settings, list):
        errors.append("contributes.settings 必须是列表")
        settings = []
    keyed: dict[str, dict] = {}
    for setting in settings:
        if not isinstance(setting, dict):
            errors.append("contributes.settings 每项必须是映射")
            continue
        key = setting.get("key")
        if not isinstance(key, str) or not _KEY.fullmatch(key) or key in keyed:
            errors.append("contributes.settings 的 key 必须合法且不重复")
            continue
        keyed[key] = setting
        kind = setting.get("type")
        if kind not in _TYPES:
            errors.append(f"项目设置 {key} 的 type 只能是 str、enum 或 bool")
        choices = setting.get("choices")
        if kind == "enum":
            invalid_shape = not isinstance(choices, list) or not choices
            if (invalid_shape or any(not isinstance(choice, str) or not choice for choice in choices) or len(set(choices)) != len(choices)):
                errors.append(f"项目设置 {key} 的 choices 必须是不重复的非空字符串列表")
                continue
        elif choices is not None:
            errors.append(f"项目设置 {key} 只有 enum 可以声明 choices")
        if not isinstance(setting.get("one_way", False), bool):
            errors.append(f"项目设置 {key} 的 one_way 必须是布尔值")
        elif setting.get("one_way") and kind != "enum":
            errors.append(f"项目设置 {key} 只有 enum 可以单向变更")
        if "default" not in setting or not _valid_value(setting, setting.get("default")):
            errors.append(f"项目设置 {key} 的 default 不符合声明类型")

    protection = contributes.get("protect")
    if "protect" in contributes and not isinstance(protection, dict):
        errors.append("contributes.protect 必须是一项映射")
    elif isinstance(protection, dict):
        dependency = protection.get("dependency")
        if not isinstance(dependency, str) or not _KEY.fullmatch(dependency):
            errors.append("protect.dependency 必须是合法的依赖名")
        source = protection.get("level_from")
        setting = keyed.get(source) if isinstance(source, str) else None
        if setting is None or setting.get("type") != "enum":
            errors.append("protect.level_from 必须指向本包 enum 项目设置")
        levels = protection.get("levels")
        if not isinstance(levels, dict) or any(value not in ("readonly", "retain") for value in levels.values()):
            errors.append("protect.levels 必须映射到 readonly 或 retain")
        elif setting is not None:
            choices = setting.get("choices")
            if (not isinstance(choices, list) or any(not isinstance(value, str) for value in choices)
                    or set(levels) != set(choices)):
                errors.append("protect.levels 必须覆盖全部设置取值且不包含额外取值")
        state_format = protection.get("state_format")
        if isinstance(state_format, bool) or not isinstance(state_format, int) or state_format < 1:
            errors.append("protect.state_format 必须是正整数")

    options = contributes.get("create_options", [])
    if not isinstance(options, list):
        errors.append("contributes.create_options 必须是列表")
        options = []
    seen: set[str] = set()
    commands = contributes.get("commands", [])
    commands = commands if isinstance(commands, list) else []
    declared_commands = {f"/{command}" for command in commands if isinstance(command, str)}
    for option in options:
        if not isinstance(option, dict):
            errors.append("contributes.create_options 每项必须是映射")
            continue
        option_id = option.get("id")
        if not isinstance(option_id, str) or not _OPTION.fullmatch(option_id) or option_id in seen:
            errors.append("create_options.id 必须合法且不重复")
        else:
            seen.add(option_id)
        if not isinstance(option.get("title"), str) or not option["title"].strip():
            errors.append("create_options.title 必须是非空字符串")
        if not isinstance(protection, dict) or option.get("dependency") != protection.get("dependency"):
            errors.append("create_options.dependency 必须等于 protect.dependency")
        if not isinstance(option.get("init"), str) or option["init"] not in declared_commands:
            errors.append("create_options.init 必须是本包声明的命令")
    return errors


def protection_compatibility(before: Manifest, after: Manifest) -> list[str]:
    """存在受保护依赖时的换版本检查；调用方另外检查有效批次及运行版本。"""
    previous, following = before.protection(), after.protection()
    if previous is None:
        return []
    if before.name != after.name or following is None:
        return ["项目存在本体继承关系，不能移除或替换所用插件"]
    issues = []
    for key in ("dependency", "level_from", "levels", "state_format"):
        if previous.get(key) != following.get(key):
            issues.append(f"保护声明 {key} 不兼容")
    new_settings = {item["key"]: item for item in after.settings()}
    for old in before.settings():
        new = new_settings.get(old["key"])
        if new is None or any(old.get(key, False if key == "one_way" else None)
                              != new.get(key, False if key == "one_way" else None)
                              for key in ("type", "choices", "one_way", "default")):
            issues.append(f"项目设置 {old['key']} 的含义或单向规则不兼容")
    return issues


def _path(manager, project_id: str) -> Path:
    manager.project_root(project_id)  # 沿用项目存在性与标识检查，不创建额外项目。
    key = hashlib.sha256(project_id.encode("utf-8")).hexdigest()
    return Path(manager.data_dir) / "pack-project-settings" / f"{key}.json"


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"format": 1, "packs": {}}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkspaceError("项目设置无法读取", 409, "project_settings_invalid") from exc
    if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("packs"), dict):
        raise WorkspaceError("项目设置格式不兼容", 409, "project_settings_invalid")
    return data


def _values(manifest: Manifest, record: dict) -> dict:
    values = {item["key"]: copy.deepcopy(item["default"]) for item in manifest.settings()}
    saved = record.get("values", {})
    if not isinstance(saved, dict) or any(key not in values for key in saved):
        raise WorkspaceError("项目设置格式不兼容", 409, "project_settings_invalid")
    values.update(saved)
    for item in manifest.settings():
        if not _valid_value(item, values[item["key"]]):
            raise WorkspaceError("项目设置与插件声明不兼容", 409, "project_settings_invalid")
    return values


def _record(data: dict, manifest: Manifest) -> dict:
    record = data["packs"].get(manifest.name, {})
    invalid_shape = (not isinstance(record, dict) or not isinstance(record.get('requests', {}), dict)
        or not isinstance(record.get('history', []), list))
    if (invalid_shape or type(record.get('revision', 0)) is not int or record.get('revision', 0) < 0):
        raise WorkspaceError("项目设置格式不兼容", 409, "project_settings_invalid")
    return record


def get(manager, project_id: str, manifest: Manifest) -> dict:
    """读取当前值，不写默认值、不产生 Git 迭代。"""
    with manager._project_lock(project_id):
        data = _load(_path(manager, project_id))
        record = _record(data, manifest)
        return {"values": _values(manifest, record), "revision": record.get("revision", 0)}


def update(manager, project_id: str, manifest: Manifest, values: dict, *, actor: str,
           request_id: str, initializing: bool = False) -> dict:
    """内部设置服务；入口先校验权限、插件锁及更新暂停。初始化仅供创建事务使用。"""
    from .repository import _atomic_write_json

    invalid_request = not isinstance(values, dict) or not isinstance(request_id, str)
    if invalid_request or not request_id or len(request_id) > 200:
        raise WorkspaceError("设置值或请求标识不合法", 400, "invalid_argument")
    if not isinstance(actor, str) or not actor:
        raise WorkspaceError("缺少操作者引用", 400, "invalid_argument")
    declarations = {item["key"]: item for item in manifest.settings()}
    if any(key not in declarations for key in values):
        raise WorkspaceError("存在未声明的项目设置", 400, "invalid_argument")
    for key, value in values.items():
        if not _valid_value(declarations[key], value):
            raise WorkspaceError("项目设置值不符合声明类型", 400, "invalid_argument", {"key": key})
    fingerprint = {"values": values, "actor": actor, "initializing": initializing}
    with manager._project_lock(project_id):
        path = _path(manager, project_id)
        data = _load(path)
        record = _record(data, manifest)
        requests = record.get("requests", {})
        if request_id in requests:
            prior = requests[request_id]
            if not isinstance(prior, dict) or "input" not in prior or not isinstance(prior.get("result"), dict):
                raise WorkspaceError("项目设置请求记录损坏", 409, "project_settings_invalid")
            if prior["input"] != fingerprint:
                raise WorkspaceError("请求标识已经用于其他操作", 409, "request_conflict")
            return copy.deepcopy(prior["result"])
        if initializing and record:
            raise WorkspaceError("项目设置已初始化", 409, "project_settings_initialized")
        previous = _values(manifest, record)
        next_values = {**previous, **values}
        if not initializing:
            for key, value in values.items():
                declaration = declarations[key]
                choices = declaration.get("choices", [])
                if declaration.get("one_way") and choices.index(value) < choices.index(previous[key]):
                    raise WorkspaceError("项目设置不允许反向切换", 409, "setting_one_way", {"key": key})
        changed = next_values != previous or initializing
        revision = record.get("revision", 0) + int(changed)
        result = {"values": next_values, "revision": revision, "changed": changed}
        history = list(record.get("history", []))
        if changed:
            history.append({"actor": actor, "at": time.time(), "before": previous, "after": next_values,
                            "request_id": request_id, "operation": "initialize" if initializing else "update"})
        data["packs"][manifest.name] = {
            "values": next_values, "revision": revision, "history": history,
            "requests": {**requests, request_id: {"input": fingerprint, "result": result}},
        }
        _atomic_write_json(path, data)
        return copy.deepcopy(result)
