"""Load the demo knowledge base 换热站运维知识库 through kb-gateway (``./kbsuite.sh seed-onto``).

``python seed_kb.py [FILES_DIR]`` (default: ``files/`` next to this script, written by ``build.py``):

- creates the knowledge base unless one with that name exists (``POST /v1/kbs``; KBS_DEMO_KB_BACKEND picks a
  kb-gateway backend id, default the gateway's default backend);
- uploads each file the knowledge base does not have yet, keeping its folder: ``files/运行规程/一次网/x.pdf`` goes up
  as ``x.pdf`` with ``folder_path=运行规程/一次网`` (multipart ``POST /v1/kbs/{kb_id}/documents``, the field the
  knowledge-base page's folder upload sets). A document with the same folder and file name is already there, and so
  is a file the backend refuses as ``duplicate`` (same content).

Safe to repeat. Parsing is asynchronous: the knowledge-base page shows the progress.

Runs on the deployment network with the plugin key (KBS_PLUGIN_KEY of keys.env: manage, ingest, retrieve). With
the trust layer on (KBGW_TRUST_MODE=required) that key needs a user's delegation token, so it only says what to
upload on the knowledge-base page.

Environment: KBGW_URL (http://kb-gateway:8080), KBS_PLUGIN_KEY, KBS_DEMO_KB_BACKEND (optional), KBGW_TRUST_MODE
(off). Needs httpx only. Nothing secret is printed.
"""

from __future__ import annotations

import os
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

from kb_content import KB_DESCRIPTION, KB_NAME  # noqa: E402

# kb-gateway's largest page of documents
PAGE = 500
TIMEOUT = httpx.Timeout(120.0, connect=10.0)
MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
OK, FAILED = 0, 1


class SeedError(RuntimeError):
    pass


@dataclass(frozen=True)
class LocalFile:
    folder: str
    name: str
    path: Path

    @property
    def key(self) -> tuple[str, str]:
        return self.folder, self.name

    @property
    def shown(self) -> str:
        return f"{self.folder}/{self.name}" if self.folder else self.name


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def local_files(root: Path) -> list[LocalFile]:
    """Every file under ``root`` but hidden ones, by folder (relative, '/'-separated) and name."""
    found = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if not path.is_file() or any(part.startswith(".") for part in relative.parts):
            continue
        folder = "" if relative.parent == Path(".") else relative.parent.as_posix()
        found.append(LocalFile(_nfc(folder), _nfc(path.name), path))
    return found


def _segment(value: str) -> str:
    return quote(value, safe="")


def _error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    error = body.get("error") if isinstance(body, dict) else None
    return str(error.get("code") or "") if isinstance(error, dict) else ""


def _check(response: httpx.Response, what: str) -> Any:
    if response.status_code >= 400:
        code = _error_code(response)
        raise SeedError(f"{what}: HTTP {response.status_code} {code}".rstrip())
    return response.json() if response.content else None


def _items(payload: Any) -> list[dict]:
    raw = payload.get("items") if isinstance(payload, dict) else payload
    return [item for item in raw or [] if isinstance(item, dict)]


def find_kb(gateway: httpx.Client) -> dict | None:
    for kb in _items(_check(gateway.get("v1/kbs"), "knowledge base list")):
        if kb.get("name") == KB_NAME:
            return kb
    return None


def ensure_kb(gateway: httpx.Client, backend: str, write: Callable[[str], Any]) -> dict:
    found = find_kb(gateway)
    if found is not None:
        write(f"kb-gateway: {KB_NAME} exists\n")
        return found
    body: dict[str, Any] = {"name": KB_NAME, "description": KB_DESCRIPTION}
    if backend:
        body["backend"] = backend
    response = gateway.post("v1/kbs", json=body)
    if response.status_code == 409:
        # created meanwhile by someone else
        found = find_kb(gateway)
        if found is not None:
            return found
    created = _check(response, f"creating {KB_NAME}") or {}
    if not created.get("id"):
        raise SeedError(f"creating {KB_NAME}: no id in the answer")
    write(f"kb-gateway: {KB_NAME} created ({created.get('backend') or backend or 'default backend'})\n")
    return created


def existing_documents(gateway: httpx.Client, kb_id: str) -> set[tuple[str, str]]:
    """(folder, file name) of every document of the knowledge base."""
    present: set[tuple[str, str]] = set()
    offset = 0
    while True:
        payload = _check(gateway.get(f"v1/kbs/{_segment(kb_id)}/documents", params={"limit": PAGE, "offset": offset}),
                         "document list") or {}
        page = _items(payload)
        for doc in page:
            name = str(doc.get("file_name") or doc.get("title") or "")
            present.add((_nfc(str(doc.get("folder_path") or "").strip("/")), _nfc(name)))
        offset += len(page)
        if not page or offset >= int(payload.get("total") or 0):
            return present


def upload(gateway: httpx.Client, kb_id: str, item: LocalFile) -> str:
    """'uploaded', or 'present' when the backend already has the same content."""
    media = MEDIA_TYPES.get(item.path.suffix.lower(), "application/octet-stream")
    response = gateway.post(f"v1/kbs/{_segment(kb_id)}/documents",
                            files={"file": (item.name, item.path.read_bytes(), media)},
                            data={"folder_path": item.folder})
    if response.status_code == 409 and _error_code(response) == "duplicate":
        return "present"
    _check(response, f"uploading {item.shown}")
    return "uploaded"


def seed(gateway: httpx.Client, root: Path, backend: str, write: Callable[[str], Any]) -> int:
    files = local_files(root)
    if not files:
        write(f"no files under {root} (python build.py writes them)\n")
        return FAILED
    kb = ensure_kb(gateway, backend, write)
    kb_id = str(kb.get("id") or "")
    present = existing_documents(gateway, kb_id)
    counts = {"uploaded": 0, "present": 0, "failed": 0}
    for item in files:
        if item.key in present:
            counts["present"] += 1
            continue
        try:
            outcome = upload(gateway, kb_id, item)
        except (SeedError, httpx.HTTPError) as exc:
            write(f"  {exc}\n")
            counts["failed"] += 1
            continue
        counts[outcome] += 1
        if outcome == "uploaded":
            write(f"  {item.shown} uploaded\n")
    write(f"kb-gateway: {KB_NAME} {len(files)} files: {counts['uploaded']} uploaded, {counts['present']} already "
          f"there, {counts['failed']} failed\n")
    return FAILED if counts["failed"] else OK


def describe(root: Path, write: Callable[[str], Any]) -> None:
    write(f"trust layer on: the plugin key needs a user. On the knowledge-base page create 「{KB_NAME}」 and upload "
          f"each folder of {root} with 上传文件夹 (the folders are kept):\n")
    for folder in sorted({item.folder for item in local_files(root)}):
        write(f"  {folder}\n")


def main(argv: list[str] | None = None, env: dict[str, str] | None = None,
         write: Callable[[str], Any] = sys.stdout.write, transport: httpx.BaseTransport | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    env = dict(os.environ) if env is None else env
    root = Path(argv[0]) if argv else HERE / "files"
    if env.get("KBGW_TRUST_MODE", "off") == "required":
        describe(root, write)
        return OK
    base = env.get("KBGW_URL", "http://kb-gateway:8080").rstrip("/")  # NOSONAR(S5332) deployment-internal address
    headers = {"Authorization": f"Bearer {env.get('KBS_PLUGIN_KEY', '')}"}
    try:
        # trust_env=False: deployment-internal addresses never go through a proxy
        with httpx.Client(base_url=f"{base}/", headers=headers, timeout=TIMEOUT, trust_env=False,
                          transport=transport) as gateway:
            return seed(gateway, root, env.get("KBS_DEMO_KB_BACKEND", ""), write)
    except (SeedError, httpx.HTTPError, ValueError) as exc:
        write(f"seed failed: {exc}\n")
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
