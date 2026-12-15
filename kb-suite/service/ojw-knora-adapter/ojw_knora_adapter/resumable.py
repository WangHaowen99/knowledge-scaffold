"""Disk-backed OJW sessions. Only an explicit client retry can reuse an upload."""
import asyncio
import hashlib
import json
import os
import re
import time
from pathlib import Path

from kb_provider_kit import ProviderError
from kb_provider_kit.uploads import UploadStore, SESSION_TTL_S


locks = [asyncio.Lock() for index in range(64)]


def lock_for(value):
    return locks[hash(value) % len(locks)]


class FileBody:
    def __init__(self, source):
        self.source = source

    async def __aiter__(self):
        with self.source.open("rb") as stream:
            while True:
                data = await asyncio.to_thread(stream.read, 1024 * 1024)
                if not data:
                    break
                yield data


def atomic(path: Path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value), encoding="utf-8")
    temp.replace(path)


class ResumableStore(UploadStore):
    def resume_key(self, body):
        options = body.get("process_overrides") or {}
        token = options.get("resume_id") if isinstance(options, dict) else None
        if not token:
            return None
        if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{32}", token):
            raise ProviderError(400, "bad_request", "续传标识无效")
        identity = [body.get("_owner"), body.get("kb_id"), body.get("folder_path") or "", token]
        return self.ids.out(hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32])

    def begin(self, body, max_bytes):
        upload_id = self.resume_key(body)
        if not upload_id:
            return super().begin(body, max_bytes)
        folder = self._dir(upload_id)
        if folder.exists() and folder.stat().st_mtime < time.time() - SESSION_TTL_S:
            self.drop(upload_id)
        if not (folder / "meta.json").exists():
            fresh = super().begin(body, max_bytes)
            self._dir(fresh["upload_id"]).rename(folder)
        meta = self._meta(upload_id)
        file_changed = (
            meta["file_size"] != body.get("file_size")
            or meta["file_name"] != body.get("file_name")
            or meta["sha256"] != str(body.get("sha256") or "").lower()
        )
        if file_changed or meta["file_size"] > max_bytes:
            raise ProviderError(409, "upload_changed", "续传文件与原文件不一致")
        os.utime(folder, None)
        hashes = {}
        for index in range(meta["part_count"]):
            part = folder / f"{index:06d}"
            if part.exists():
                hashes[str(index)] = hashlib.sha256(part.read_bytes()).hexdigest()
        return {"upload_id": upload_id, "part_size": self.part_size, "part_count": meta["part_count"],
                "received": hashes, "accepted": (folder / "done.json").exists()}

    def put(self, upload_id, index, data):
        meta = self._meta(upload_id)
        folder = self._dir(upload_id)
        if not 0 <= index < meta["part_count"] or len(data) != min(self.part_size, meta["file_size"] - index * self.part_size):
            raise ProviderError(400, "bad_part", "分片编号或大小不符合约定")
        target = folder / f"{index:06d}"
        if (folder / "done.json").exists() or (folder / "session.json").exists():
            if target.exists() and target.read_bytes() == data:
                return {"upload_id": upload_id, "index": index, "size": len(data)}
            raise ProviderError(409, "upload_changed", "文件已提交，请重新选择文件")
        temp = target.with_suffix(".part")
        with temp.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(target)
        return {"upload_id": upload_id, "index": index, "size": len(data)}

    def assemble_file(self, upload_id):
        meta, path = super().assemble_file(upload_id)
        if not meta["sha256"]:
            with path.open("rb") as stream:
                meta["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        return meta, path

    def receipt(self, upload_id, name):
        folder = self._dir(upload_id)
        if not folder.is_dir() or folder.stat().st_mtime < time.time() - SESSION_TTL_S:
            raise ProviderError(404, "not_found", "上传会话不存在或已过期")
        path = folder / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def finish(self, upload_id, result):
        folder = self._dir(upload_id)
        atomic(folder / "done.json", result)
        for item in folder.iterdir():
            if item.name.isdecimal() or item.name == "assembled":
                item.unlink(missing_ok=True)
