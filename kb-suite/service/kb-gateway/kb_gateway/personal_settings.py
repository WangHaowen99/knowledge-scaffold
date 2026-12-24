from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import media, mineru
from .auth import AuthError, Principal
from .config import get_settings
from .registry import Backend, UpstreamError


class PersonalSettings:
    def __init__(self, principal: Principal):
        user = principal.user
        if not user or user.engine_binding:
            raise AuthError(403, "需要用户本人登录后设置")
        if not user.tenant or not user.user:
            raise AuthError(403, "需要用户本人登录后设置")
        identity = json.dumps([user.tenant, user.user], ensure_ascii=False).encode()
        self.directory = Path(get_settings().state_dir) / "users" / hashlib.sha256(identity).hexdigest()
        self.mineru = mineru.Store(self.directory)
        self.mineru_checks = mineru.Checks(self.directory)
        self.media = media.Store(self.directory)

    def preferences(self, backend: Backend, changes: dict | None = None, *, save: bool = False) -> dict:
        target = self.directory / f"preferences-{backend.id}.json"
        try:
            values = json.loads(target.read_text(encoding="utf-8"))
        except FileNotFoundError:
            values = {}
        if changes is not None:
            if not isinstance(changes, dict) or any(key not in {"parse_images", "parse_pdf", "video_audio"}
                                                    or not isinstance(value, bool) for key, value in changes.items()):
                raise UpstreamError(400, "bad_request", "请提交有效的个人解析选项")
            values.update(changes)
            if save:
                mineru._write_json(target, values)
        return values

    def parsers(self, backend: Backend) -> dict:
        selected = {"mineru": self.mineru.load(), **{kind: self.media.load(kind) for kind in media.KINDS}}
        active = {key: value for key, value in selected.items() if value and value["enabled"]}
        if active:
            active["options"] = self.preferences(backend)
        return active

    def status(self, kind: str, backends: list[Backend]) -> list[dict]:
        setting = self.mineru.load() if kind == "mineru" else media.masked(self.media.load(kind))
        return [dict(id=backend.id, label=backend.config.label, healthy=backend.healthy,
                     supported=backend.id == "dap", personal=True, enabled=bool(setting and setting["enabled"]))
                for backend in backends if backend.visible]
