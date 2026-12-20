"""WeKnora objects -> knowledge-provider/v1 shapes (pure functions)."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from typing import Any
from urllib.parse import urlsplit

from kb_provider_kit import Ids, ProviderError
from kb_provider_kit.folder_time import include_upload_time, upload_time
from kb_provider_kit.textfiles import fit_file_name

# WeKnora parse_status -> contract. "finalizing" is already indexed and searchable;
# only enrichment (summary, questions) is still running. "deleting" is on its way out.
PARSE_STATUS = {
    "pending": "pending", "draft": "pending", "processing": "processing", "deleting": "processing",
    "finalizing": "completed", "completed": "completed", "failed": "failed", "cancelled": "cancelled",
}
SOURCE_TYPE = {"file": "file", "url": "url", "manual": "text"}
# WeKnora page types -> contract page types (summary / entity / concept / index)
WIKI_TYPE = {"summary": "summary", "entity": "entity", "concept": "concept", "index": "index",
             "synthesis": "concept", "comparison": "concept"}
LOCATOR_KEYS = ("page", "bbox", "sheet", "row_start", "row_end", "slide")
RRF_K = 60

# knowledges.title and knowledges.file_name are varchar(255) in WeKnora's schema; a longer
# value ends in a database error (SQLSTATE 22001) that WeKnora passes on as a 500
MAX_NAME_CHARS = 255
# a text entry is stored with file_name "<title>.md"
MAX_TITLE_CHARS = MAX_NAME_CHARS - len(".md")
# WeKnora rejects malformed .json and rewrites valid JSON (arrays become objects keyed
# "0", "1", ...). JSON handed over as plain text gets this suffix after its own name;
# no user names a file like that, so only such names are shown as the .json again
JSON_TEXT_SUFFIX = ".as-text.txt"
_JSON_TEXT = re.compile(r"(\.json)\.as-text\.txt(?=[\";]|$)", re.IGNORECASE)
URL_REFUSED = "不允许导入内部或私有地址"
MINERU_ENGINE = "mineru"


def host_of(url: str) -> str:
    return (urlsplit(url if "://" in url else f"https://{url}").hostname or "").lower().rstrip(".")


def addresses_of(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """The IP literal itself, or the addresses a name resolves to (none when it does not resolve)."""

    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        return [ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, None)]
    except (OSError, ValueError):
        return []


def listed_host(host: str, entries: list[str]) -> bool:
    """Whether ``host`` is in an SSRF allow-list as WeKnora reads it: exact and ``*.`` names, CIDR entries."""

    if not host:
        return False
    names = [e.lower().rstrip(".") for e in entries if e and "/" not in e]
    if any(host == n or n.startswith("*.") and host.endswith(n[1:]) for n in names):
        return True
    nets = []
    for entry in entries:
        if "/" in entry:
            try:
                nets.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                continue
    return bool(nets) and any(_in_networks(address, nets) for address in addresses_of(host))


def _in_networks(address: ipaddress.IPv4Address | ipaddress.IPv6Address,
                 nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    """Whether ``address`` lies in one of ``nets`` of its own IP version."""

    return any(address.version == net.version and address in net for net in nets)


def parse_only_host(url: str, entries: list[str]) -> bool:
    """Whether a URL import points at a host WeKnora lets through only so that it can reach MinerU.

    WeKnora's SSRF allow-list holds for every outbound request, URL imports included, so the adapter
    refuses those hosts itself.
    """

    return listed_host(host_of(url), entries)


def internal_host(host: str) -> bool:
    """A host WeKnora's SSRF check refuses unless it is allowed: loopback, private, link-local or reserved."""

    if host in ("localhost", "host.docker.internal") or host.endswith(".localhost"):
        return True
    return any(a.is_private or a.is_loopback or a.is_link_local or a.is_reserved for a in addresses_of(host))


def mineru_rules(rules: list | None, file_types: list[str] | None) -> list[dict]:
    """A knowledge base's parser engine rules with the MinerU rule set to these file types, or dropped (None)."""

    kept = [r for r in rules or [] if not (isinstance(r, dict) and r.get("engine") == MINERU_ENGINE)]
    return kept + ([{"file_types": list(file_types), "engine": MINERU_ENGINE}] if file_types else [])


def mineru_update_body(current: dict, file_types: list[str] | None, *, chat_model_id: str) -> dict | None:
    """The PUT that sets a knowledge base's MinerU rule; None when it already is as wanted."""

    rules = (current.get("chunking_config") or {}).get("parser_engine_rules")
    wanted = mineru_rules(rules, file_types)
    if wanted == (rules or []):
        return None
    body = update_body(current, {}, chat_model_id=chat_model_id)
    body["config"]["chunking_config"]["parser_engine_rules"] = wanted
    return body
# WeKnora's SSRF refusals name the resolved address and its allow-list settings
_SSRF_MARKERS = ("ssrf", "安全校验", "restricted", "whitelist", "白名单")
# ASCII neighbours only: Chinese text runs straight up to an address
_IPV4 = re.compile(r"(?<![0-9A-Za-z_.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9A-Za-z_]|\.[0-9])")
_IPV6 = re.compile(r"(?<![0-9A-Za-z_:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Za-z_:])")
_SETTING = re.compile(r"(?<![0-9A-Za-z_])SSRF_[0-9A-Z_]+")

DEFAULT_CHUNK_SIZE = 1000
DEFAULT_CHUNK_OVERLAP = 200
DEFAULT_SEPARATORS = ["\n\n", "\n", "。"]

CONFIG_SCHEMA = {
    "type": "object",
    "properties": {
        "chunk_size": {"type": "integer", "title": "分块大小（字符）", "minimum": 100, "maximum": 10000,
                       "default": DEFAULT_CHUNK_SIZE},
        "chunk_overlap": {"type": "integer", "title": "分块重叠（字符）", "minimum": 0, "maximum": 2000,
                          "default": DEFAULT_CHUNK_OVERLAP},
        "wiki_enabled": {"type": "boolean", "title": "Wiki",
                         "description": "由 WeKnora 把文档整理成相互链接的 Wiki 页面，需要配置对话模型。", "default": False},
    },
}


def upstream_values(table: dict[str, str], value: str) -> list[str]:
    """The WeKnora values that ``table`` maps to the contract ``value`` (a filter in reverse)."""

    return [raw for raw, mapped in table.items() if mapped == value]


def _config_int(config: dict, key: str) -> int | None:
    """An integer field of CONFIG_SCHEMA; ``None`` when it is missing or null (cleared in the form)."""

    value = config.get(key)
    if value is None:
        return None
    spec = CONFIG_SCHEMA["properties"][key]
    try:
        number = int(value) if isinstance(value, str) else value
        valid = not isinstance(number, bool) and isinstance(number, (int, float)) and int(number) == number
    except (TypeError, ValueError, OverflowError):
        valid = False
    if not valid or not spec["minimum"] <= number <= spec["maximum"]:
        raise ProviderError(400, "bad_request", f"{spec['title']}需要是 {spec['minimum']}–{spec['maximum']} 之间的整数")
    return int(number)


def _check_overlap(size: int, overlap: int) -> None:
    if overlap >= size:
        raise ProviderError(400, "bad_request", "分块重叠需要小于分块大小")


def kb_config(kb: dict) -> dict:
    chunking = kb.get("chunking_config") or {}
    strategy = kb.get("indexing_strategy") or {}
    return {
        "chunk_size": int(chunking.get("chunk_size") or DEFAULT_CHUNK_SIZE),
        "chunk_overlap": int(chunking.get("chunk_overlap") or 0),
        "wiki_enabled": bool(strategy.get("wiki_enabled")),
    }


def kb_view(kb: dict, ids: Ids, failed: int = 0, cancelled: int = 0, chunks: int | None = None,
            documents: int | None = None, queued: int | None = None, processing: int | None = None) -> dict:
    """``chunks`` is the chunk total; None (not computed yet) leaves it out of the stats.

    ``documents`` is the document total counted from the document list; None falls back to
    WeKnora's ``knowledge_count``.
    """

    documents = int(kb.get("knowledge_count") or 0) if documents is None else documents
    # WeKnora counts pending + processing here, the same as the contract's "processing"
    processing = int(kb.get("processing_count") or 0) if processing is None else processing
    stats = {
        "documents": documents,
        "completed": max(0, documents - processing - failed - cancelled),
        "processing": processing,
        "failed": failed,
        "cancelled": cancelled,
    }
    if chunks is not None:
        stats["chunks"] = chunks
    if queued is not None:
        stats["queued"] = queued
    return {
        "id": ids.out(kb["id"]),
        "name": kb.get("name") or "",
        "description": kb.get("description") or "",
        "created_at": kb.get("created_at"),
        "updated_at": kb.get("updated_at"),
        "config": kb_config(kb),
        "stats": stats,
    }


def create_body(
    body: dict, *, embedding_model_id: str, chat_model_id: str, mineru_types: list[str] | None = None,
) -> dict:
    config = body.get("config") or {}
    wiki = bool(config.get("wiki_enabled"))
    size = _config_int(config, "chunk_size")
    size = DEFAULT_CHUNK_SIZE if size is None else size
    overlap = _config_int(config, "chunk_overlap")
    overlap = min(DEFAULT_CHUNK_OVERLAP, size // 2) if overlap is None else overlap
    _check_overlap(size, overlap)
    out: dict[str, Any] = {
        "name": body.get("name"),
        "description": body.get("description") or "",
        "embedding_model_id": embedding_model_id,
        "chunking_config": {"chunk_size": size, "chunk_overlap": overlap, "separators": DEFAULT_SEPARATORS},
        "indexing_strategy": {
            "vector_enabled": True,
            "keyword_enabled": True,
            "wiki_enabled": wiki,
            "graph_enabled": False,
        },
    }
    if mineru_types:
        out["chunking_config"]["parser_engine_rules"] = mineru_rules([], mineru_types)
    if chat_model_id:
        out["summary_model_id"] = chat_model_id
        out["wiki_config"] = {"synthesis_model_id": chat_model_id}
    return out


def update_body(current: dict, patch: dict, *, chat_model_id: str) -> dict:
    """WeKnora's PUT needs the name and takes config sections whole; merge the patch into them."""

    config = patch.get("config") or {}
    chunking = {**(current.get("chunking_config") or {})}
    changed = {key: _config_int(config, key) for key in ("chunk_size", "chunk_overlap")}
    changed = {key: value for key, value in changed.items() if value is not None}
    if changed:
        chunking.update(changed)
        _check_overlap(int(chunking.get("chunk_size") or DEFAULT_CHUNK_SIZE), int(chunking.get("chunk_overlap") or 0))
    strategy = {**(current.get("indexing_strategy") or {})}
    if config.get("wiki_enabled") is not None:
        strategy["wiki_enabled"] = bool(config["wiki_enabled"])
    out_config: dict[str, Any] = {"chunking_config": chunking, "indexing_strategy": strategy}
    if (
        strategy.get("wiki_enabled")
        and chat_model_id
        and not (current.get("wiki_config") or {}).get("synthesis_model_id")
    ):
        out_config["wiki_config"] = {**(current.get("wiki_config") or {}), "synthesis_model_id": chat_model_id}
    return {
        "name": patch.get("name") or current.get("name"),
        "description": patch["description"] if "description" in patch else current.get("description", ""),
        "config": out_config,
    }


def upload_name(name: str, *, as_text: bool) -> str:
    """The base file name WeKnora gets: within its column, with the suffix of JSON handed over as text.

    The ``fileName`` field is "folder/name"; WeKnora splits it at the last '/'
    (types.SplitKnowledgeRelativePath): the folder goes to folder_path, varchar(1024),
    which WeKnora fits itself (each level cut to 128 bytes, at most 16 levels), and
    only the base name goes to file_name and title, varchar(255).
    """

    suffix = JSON_TEXT_SUFFIX if as_text else ""
    return fit_file_name(name, max_chars=MAX_NAME_CHARS - len(suffix)) + suffix


def display_name(name: str) -> str:
    """A JSON file this adapter handed over as text shows under its own name again."""

    return _JSON_TEXT.sub(r"\1", name).removesuffix(".image-ocr.pdf")


def scrub_network(message: str) -> str:
    """``message`` without IP addresses or SSRF setting names."""

    def hide(match: re.Match) -> str:
        try:
            ipaddress.ip_address(match.group())
        except ValueError:
            return match.group()
        return "（地址已隐藏）"

    return _SETTING.sub("相关配置", _IPV6.sub(hide, _IPV4.sub(hide, message)))


MASK = "******"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_CREDENTIAL = re.compile(
    r"""(?i)(?:bearer|basic|\btoken)\s+["']?[^\s,;"':=：][^\s,;"']*"""
    r"""|(?<![a-z0-9])sk-[a-z0-9_.-]+|[a-f0-9]{32,}|eyJ[\w-]+\.[\w.-]+"""
    r"""|(?<![a-z0-9_])(?:[a-z0-9]+_)*(?<!invalid_)(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|"""
    r"""token|authorization|password|secret|密钥)"""
    r"""["']?\s*(?:provided\s*)?[:=：]\s*(?:(?:bearer|basic)\s+)?(?:"[^"]*"|'[^']*'|[^\s,;}]+)"""
)
_RESOURCE = re.compile(
    r"""(?i)https?://[^\s"'<>]+|/(?:knowledge|documents|chunks)/[^\s"'<>]+"""
    r"""|(?:existing)?(?:doc(?:ument)?|knowledge|chunk|文档)[_ -]?ids?"""
    r"""["']?\s*[:=：]?\s*(?:\[[^\]]*\]|["']?[\w.-]+)|wk_[\w-]+"""
    r"|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|(?:SSRF|WEKNORA)_[A-Z0-9_]+"
)
_ADDRESS = re.compile(
    r"(?i)(?:\[?::ffff:)?(?:\d{1,3}\.){3}\d{1,3}\]?(?::\d+)?"
    r"|\[?(?:(?:[a-f0-9]{1,4}:){0,6}[a-f0-9]{0,4}::[a-f0-9:]*|(?:[a-f0-9]{1,4}:){7}[a-f0-9]{1,4})\]?(?::\d+)?"
)


def sanitize_model_error(raw: object, api_key: str = "") -> str:
    """Remove credentials, network and document references before exposing diagnostics."""
    text = str(raw or "模型连通性验证失败")
    if api_key and api_key != MASK:
        text = text.replace(api_key, MASK)
    text = _CONTROL.sub(" ", text)
    text = _CREDENTIAL.sub(MASK, text)
    text = _RESOURCE.sub(MASK, text)
    return scrub_network(_ADDRESS.sub("（地址已隐藏）", text)).strip()


def _diagnostic(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return sanitize_model_error(value)
    return None


def url_import_error(exc: ProviderError) -> ProviderError:
    """What the caller is told when WeKnora refuses a URL import.

    WeKnora's SSRF answer carries the address the host name resolved to and the
    names of its allow-list settings; neither is for the user.
    """

    lower = exc.message.lower()
    if any(marker in lower for marker in _SSRF_MARKERS):
        if "dns resolution failed" in lower:
            return ProviderError(400, "bad_url", "无法解析网址中的域名，请检查网址")
        if "invalid scheme" in lower:
            return ProviderError(400, "bad_url", "只能导入 http 或 https 网址")
        return ProviderError(400, "url_not_allowed", URL_REFUSED)
    if lower.endswith("invalid url"):
        # WeKnora's service-level check answers a bare 500 "invalid URL", SSRF included
        return ProviderError(400, "bad_url", f"网址无效，或{URL_REFUSED}")
    return ProviderError(exc.status, exc.code, scrub_network(exc.message))


def doc_view(k: dict, ids: Ids, chunk_count: int | None = None) -> dict:
    """``chunk_count`` comes from the adapter's chunk statistics; None when not counted yet."""

    kind = k.get("type") or "file"
    file_type = (k.get("file_type") or ("md" if kind == "manual" else "")).lower().lstrip(".")
    title, file_name = k.get("title") or "", k.get("file_name") or ""
    if kind == "file" and file_name.endswith(".image-ocr.pdf"):
        title, file_name = display_name(title), display_name(file_name)
        file_type = file_name.rsplit(".", 1)[-1].lower()
    elif kind == "file" and display_name(file_name) != file_name:
        title, file_name, file_type = display_name(title), display_name(file_name), "json"
    return {
        "id": ids.out(k["id"]),
        "kb_id": ids.out(k.get("knowledge_base_id")),
        "title": title or file_name,
        "file_name": file_name or None,
        "file_type": file_type,
        "file_size": k.get("file_size") or None,
        "folder_path": k.get("folder_path") or "",
        "source_type": SOURCE_TYPE.get(kind, "file"),
        "source_url": k.get("source") if kind == "url" else None,
        "parse_status": PARSE_STATUS.get(k.get("parse_status") or "", "processing"),
        "stage": k.get("parse_status"),
        "error_code": _diagnostic(k.get("error_code")),
        "error_message": _diagnostic(k.get("error_message")),
        "summary": k.get("description") or None,
        "summary_status": k.get("summary_status"),
        "summary_error": _diagnostic(k.get("summary_error")) or _diagnostic(k.get("summary_error_message")),
        "chunk_count": chunk_count,
        "l1_chars": None,
        "created_at": k.get("created_at"),
        "processed_at": k.get("processed_at"),
        "updated_at": k.get("updated_at"),
    }


# ---- folders (contract 9.8) ---------------------------------------------------------------


def norm_folder(path: object) -> str:
    return "/".join(p for p in str(path or "").replace("\\", "/").split("/") if p)


def in_folder(doc: dict, folder: str, recursive: bool = True) -> bool:
    """``doc`` is a document view; ``folder`` '' with ``recursive`` False means the top level."""

    path = norm_folder(doc.get("folder_path"))
    return path == folder or (recursive and bool(folder) and path.startswith(folder + "/"))


# document status -> the status counters of a folder; processing also counts queued ones
_FOLDER_COUNTERS = {"completed": ("completed",), "processing": ("processing",), "pending": ("processing", "queued"),
                    "failed": ("failed",), "cancelled": ("cancelled",)}


def document_stats(docs: list[dict]) -> dict:
    """Overview counts from the same document views used for all folder counters, including root files."""
    stats = {"documents": len(docs), "completed": 0, "processing": 0, "queued": 0, "failed": 0, "cancelled": 0}
    for doc in docs:
        for field in _FOLDER_COUNTERS.get(doc.get("parse_status") or "", ()):
            stats[field] += 1
    if all(doc.get("chunk_count") is not None for doc in docs):
        stats["chunks"] = sum(int(doc["chunk_count"]) for doc in docs)
    return stats


def folders(docs: list[dict]) -> list[dict]:
    """Every folder holding documents (views), with the documents in it and below it, by status and file type.

    ``chunks`` is left out while a document's chunk count is not known yet.
    """

    items: dict[str, dict] = {}
    unknown: set[str] = set()
    for doc in docs:
        parts = norm_folder(doc.get("folder_path")).split("/")
        if parts == [""]:
            continue
        timestamp = upload_time(doc.get("created_at"))
        kind = (doc.get("file_type") or "").lower() or doc.get("source_type") or "other"
        for depth in range(1, len(parts) + 1):
            path = "/".join(parts[:depth])
            item = items.setdefault(path, {"path": path, "documents": 0, "completed": 0, "processing": 0, "queued": 0,
                                           "failed": 0, "cancelled": 0, "chunks": 0, "file_types": {}})
            include_upload_time(item, timestamp)
            item["documents"] += 1
            for field in _FOLDER_COUNTERS.get(doc.get("parse_status") or "", ()):
                item[field] += 1
            if doc.get("chunk_count") is None:
                unknown.add(path)
            else:
                item["chunks"] += int(doc["chunk_count"])
            item["file_types"][kind] = item["file_types"].get(kind, 0) + 1
    for path in unknown:
        items[path].pop("chunks")
    return [items[path] for path in sorted(items)]


def locators(raw: list | None) -> list[dict]:
    out = []
    for loc in raw or []:
        item = {key: loc[key] for key in LOCATOR_KEYS if loc.get(key) not in (None, "", 0)}
        if item:
            out.append(item)
    return out


def chunk_view(c: dict, ids: Ids) -> dict:
    return {
        "id": ids.out(c["id"]),
        "seq": int(c.get("chunk_index") or 0),
        "chunk_type": "text",
        "content": c.get("content") or "",
        "context_header": "",
        "line_start": None,
        "anchor_id": None,
        "source_locators": locators(c.get("source_locators")),
        "questions": [
            q.get("question") for q in ((c.get("metadata") or {}).get("generated_questions") or []) if q.get("question")
        ],
    }


def _repeated_table_head(content: str, span: int) -> int:
    """Length of the table header WeKnora puts in front of a continued table's chunk, else 0.

    Such a chunk is longer than its ``start_at``..``end_at`` span by exactly the header lines
    (every line a Markdown table row), which are not part of the parsed text at that offset.
    """

    extra = len(content) - span
    if extra <= 0 or content[extra - 1] != "\n":
        return 0
    lines = content[:extra].split("\n")[:-1]
    return extra if lines and all(line.lstrip().startswith("|") for line in lines) else 0


def stitch(chunks: list[dict]) -> str:
    """Rebuild the parsed text from text chunks, dropping the overlap between neighbours.

    ``start_at``/``end_at`` are offsets in WeKnora's parsed text. A chunk that continues a
    table starts with the table's header again; that header is dropped. When the offsets
    do not match the chunk otherwise (or are missing), chunks are joined with a blank line.
    """

    parts: list[str] = []
    cursor: int | None = None
    for chunk in sorted(chunks, key=lambda c: int(c.get("chunk_index") or 0)):
        content = chunk.get("content") or ""
        start, end = chunk.get("start_at"), chunk.get("end_at")
        offsets = isinstance(start, int) and isinstance(end, int)
        body = content[_repeated_table_head(content, end - start):] if offsets and cursor is not None else content
        exact = offsets and end - start == len(body)
        if exact and cursor is not None and start <= cursor:
            # contiguous (start == cursor) or overlapping: keep only the new text
            parts.append(body[cursor - start:])
        else:
            parts.append(("\n\n" if parts else "") + content)
        cursor = max(cursor or 0, end) if exact else None
    return "".join(parts)


# WeKnora's match types (types.MatchType) that name a retrieval leg. A hit found by both legs
# keeps the vector type after fusion; context chunks (nearby, parent, relation) and graph
# hits name no leg of their own.
MATCH_ROUTES = {0: "vector", 1: "keyword"}


def _generated_questions(metadata: object) -> list[str]:
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return []
    questions = (metadata or {}).get("generated_questions") if isinstance(metadata, dict) else None
    texts = (str(q.get("question") or "").strip() for q in questions or [] if isinstance(q, dict))
    return [t for t in texts if t]


def matched_by(r: dict) -> list[str] | None:
    """The contract's hit routes for a WeKnora result; None when its match type names no leg.

    ``matched_content`` is the indexed text that matched: "<document title>\\n<text>", where the
    text is the chunk or one of its generated questions (indexed under the chunk's id).
    """

    kind = r.get("match_type")
    route = MATCH_ROUTES.get(kind) if isinstance(kind, int) and not isinstance(kind, bool) else None
    if route is None:
        return None
    matched = str(r.get("matched_content") or "").strip()
    questions = _generated_questions(r.get("chunk_metadata"))
    asked = matched and any(matched == q or matched.endswith("\n" + q) for q in questions)
    return sorted({route, "question"} if asked else {route})


def hit_view(r: dict, ids: Ids) -> dict:
    routes = matched_by(r)
    return {
        "chunk_id": ids.out(r.get("id")),
        "doc_id": ids.out(r.get("knowledge_id")),
        "kb_id": ids.out(r.get("knowledge_base_id")),
        "seq": int(r.get("chunk_index") or 0),
        "chunk_type": "text",
        "title": display_name(r.get("knowledge_title") or r.get("knowledge_filename") or ""),
        "file_name": display_name(r.get("knowledge_filename") or "") or None,
        "context_header": "",
        "content": r.get("content") or "",
        "score": float(r.get("score") or 0.0),
        "relevance": None,
        "line_start": None,
        "anchor_id": None,
        "locators": locators(r.get("source_locators")),
        **({"matched_by": routes} if routes else {}),
    }


def line_of(text: str, content: str, start: object, end: object) -> int | None:
    """The L1 line a hit starts on, when its ``start_at``/``end_at`` point at its own text in ``text``.

    The offsets are in WeKnora's parsed text, which ``stitch`` rebuilds as L1 when the
    chunks' offsets fit together; otherwise (or for a body WeKnora rewrote) the slice
    does not match and the line stays unknown.
    """

    if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end <= len(text):
        return None
    span = text[start:end]
    if span != content[_repeated_table_head(content, end - start):]:
        return None
    return text.count("\n", 0, start) + 1


# ---- search options and trace (contract 9.5, 5.4) -----------------------------------------

# WeKnora's own values for a tenant retrieval setting left at 0 (types.RetrievalConfig)
DEFAULT_VECTOR_THRESHOLD = 0.15
DEFAULT_KEYWORD_THRESHOLD = 0.3
THRESHOLDS = {"vector_threshold": "向量相似度阈值", "keyword_threshold": "关键词匹配阈值"}
# a rerank stage that did not run reports the result count as its candidate count
_RERANK_COUNT_IS_RESULT = ("disabled", "model_unavailable")


def retrieval_defaults(config: object, models: object) -> dict:
    """What WeKnora applies to a search that overrides nothing.

    ``config`` is the tenant's retrieval-config; ``models`` its model list, None when not
    known (WeKnora reranks whenever it finds a rerank model, so rerank then counts as on).
    """

    rc = config if isinstance(config, dict) else {}

    def threshold(key: str, fallback: float) -> float:
        value = rc.get(key)
        valid = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        return min(float(value), 1.0) if valid else fallback

    if isinstance(models, list):
        rerank = bool(rc.get("rerank_model_id")) or any(
            isinstance(m, dict) and m.get("type") == "Rerank" and m.get("status") == "active" for m in models)
    else:
        rerank = True
    return {
        "rerank_enabled": rerank,
        "vector_threshold": threshold("vector_threshold", DEFAULT_VECTOR_THRESHOLD),
        "keyword_threshold": threshold("keyword_threshold", DEFAULT_KEYWORD_THRESHOLD),
    }


def search_options_schema(defaults: dict) -> dict:
    """``defaults`` from ``retrieval_defaults``: the page's "restore" goes back to WeKnora's settings."""

    note = "默认值取自 WeKnora 的检索设置（整个空间共用）。"
    return {
        "type": "object",
        "properties": {
            "rerank_enabled": {
                "type": "boolean",
                "title": "重排",
                "description": "用重排模型给召回结果重新排序，WeKnora 没有可用的重排模型时不起作用。" + note,
                "default": defaults["rerank_enabled"],
            },
            **{
                key: {
                    "type": "number",
                    "title": title,
                    "minimum": 0,
                    "maximum": 1,
                    "description": "分数低于它的召回结果不参与排序。" + note,
                    "default": defaults[key],
                }
                for key, title in THRESHOLDS.items()
            },
        },
    }


def search_overrides(options: object, rerank: object = None) -> dict:
    """The knowledge-search fields for a request's ``options``: only what the caller set.

    The request's own ``rerank`` (true / false) wins over ``options.rerank_enabled``.
    """

    options = options if isinstance(options, dict) else {}
    out: dict[str, Any] = {}
    for key, title in THRESHOLDS.items():
        value = options.get(key)
        if value is None:
            continue
        try:
            number = float(value) if isinstance(value, str) else value
            valid = isinstance(number, (int, float)) and not isinstance(number, bool) and 0 <= number <= 1
        except ValueError:
            valid = False
        if not valid:
            raise ProviderError(400, "bad_request", f"{title}需要是 0–1 之间的数")
        out[key] = float(number)
    enabled = rerank if isinstance(rerank, bool) else options.get("rerank_enabled")
    if enabled is not None:
        if not isinstance(enabled, bool):
            raise ProviderError(400, "bad_request", "重排需要是 true 或 false")
        out["rerank"] = {"enabled": enabled}
    return out


def search_trace(
    meta: object, *, selected: int, returned: int, elapsed_ms: float, wiki: int | None = None, exact: int | None = None
) -> dict:
    """A search's trace from what WeKnora reports.

    WeKnora gives no per-leg recall counts, and no count between the rerank stage and its
    own merge and cut. Its rerank diagnostics carry the fused candidate count the rerank
    stage was handed. ``selected`` is the number of results WeKnora returned, ``wiki`` the
    pages its wiki text search found, ``exact`` the passages holding an identifier of the query.
    """

    diag = (meta.get("rerank") if isinstance(meta, dict) else None) or {}
    counts: dict[str, int] = {}
    fused = diag.get("candidate_count")
    if isinstance(fused, int) and diag.get("outcome") not in _RERANK_COUNT_IS_RESULT:
        counts["fused"] = fused
    counts["selected"] = selected
    if wiki is not None:
        counts["wiki_keyword"] = wiki
    if exact is not None:
        counts["exact"] = exact
    counts["returned"] = returned
    return {"counts": counts, "reranked": bool(diag.get("applied")), "elapsed_ms": elapsed_ms}


EXACT_BEFORE = 300
EXACT_AFTER = 500


def exact_hit(doc: dict, text: str, pos: int) -> dict:
    """A search hit for an identifier found at ``pos`` of a document's parsed text: the lines around it."""

    start = text.rfind("\n", 0, max(0, pos - EXACT_BEFORE)) + 1
    end = text.find("\n", min(len(text), pos + EXACT_AFTER))
    end = len(text) if end < 0 else end
    line = text.count("\n", 0, start) + 1
    return {
        "chunk_id": f"{doc['id']}#line-{line}",
        "doc_id": doc["id"],
        "kb_id": doc["kb_id"],
        "seq": 0,
        "chunk_type": "text",
        "title": doc.get("title"),
        "file_name": doc.get("file_name"),
        "folder_path": norm_folder(doc.get("folder_path")),
        "context_header": "",
        "content": text[start:end],
        "score": 0.0,
        "relevance": None,
        "line_start": line,
        "anchor_id": None,
        "locators": [],
        "matched_by": ["exact"],
    }


def wiki_hit_view(p: dict, ids: Ids) -> dict:
    return {
        "chunk_id": ids.out(p.get("id")),
        "doc_id": "",
        "kb_id": ids.out(p.get("knowledge_base_id")),
        "seq": 0,
        "chunk_type": "wiki_page",
        "title": p.get("title") or p.get("slug"),
        "context_header": WIKI_TYPE.get(p.get("page_type") or "", "concept"),
        "content": "\n\n".join(x for x in (p.get("summary"), p.get("match_snippet")) if x),
        # placed among the chunk hits by ``fuse``
        "score": 0.0,
        "relevance": None,
        "wiki_slug": p.get("slug"),
        "wiki_type": WIKI_TYPE.get(p.get("page_type") or "", "concept"),
        "wiki_sources": [],
        "locators": [],
        # WeKnora's wiki search is a text search over the pages
        "matched_by": ["keyword", "wiki"],
    }


def fuse(chunks: list[dict], wiki: list[dict], top_k: int) -> list[dict]:
    """Interleave chunk hits and wiki hits by reciprocal rank; ``score`` becomes the fused score.

    WeKnora ranks the two separately and their scores are not comparable; the
    chunk hit's own score stays in ``weknora_score``.
    """

    fused = []
    for hits in (chunks, wiki):
        for rank, hit in enumerate(hits):
            fused.append((1.0 / (RRF_K + rank + 1), rank, hit))
    fused.sort(key=lambda x: (-x[0], x[1]))
    out = []
    for score, _, hit in fused[:top_k]:
        extra = {} if hit["chunk_type"] == "wiki_page" else {"weknora_score": hit["score"]}
        out.append({**hit, **extra, "score": round(score, 6)})
    return out


def source_refs(refs: list | None) -> list[tuple[str, str]]:
    """(knowledge id, title) of a page's sources, stored as "<knowledge id>" or "<knowledge id>|<title>"."""

    out = []
    for ref in refs or []:
        doc_id, _, title = str(ref).strip().partition("|")
        if doc_id.strip():
            out.append((doc_id.strip(), title.strip()))
    return out


def wiki_item(p: dict, ids: Ids) -> dict:
    return {
        "id": ids.out(p.get("id")),
        "slug": p.get("slug"),
        "title": p.get("title"),
        "page_type": WIKI_TYPE.get(p.get("page_type") or "", "concept"),
        "summary": p.get("summary") or "",
        "aliases": p.get("aliases") or [],
        "updated_at": p.get("updated_at"),
    }


def _wiki_link(slug: str, nodes: dict[str, dict], titles: dict) -> dict:
    node = nodes.get(slug) or {}
    page_type = node.get("page_type")
    return {
        "slug": slug,
        "title": node.get("title") or titles.get(slug) or slug,
        "page_type": WIKI_TYPE.get(page_type, "concept") if page_type else None,
    }


def _wiki_source(raw_id: str, title: str, ids: Ids, docs: dict[str, dict | None]) -> dict:
    source = {"id": ids.out(raw_id), "title": title or raw_id, "file_name": None}
    if raw_id in docs:
        doc = docs[raw_id] or {}
        source["title"] = title or display_name(doc.get("title") or "") or raw_id
        source["file_name"] = display_name(doc.get("file_name") or "") or None
        source["folder_path"] = norm_folder(doc.get("folder_path")) if docs[raw_id] is not None else None
    return source


def wiki_page(
    p: dict, ids: Ids, nodes: dict[str, dict] | None = None, docs: dict[str, dict | None] | None = None
) -> dict:
    """``nodes``: slug -> graph node ({title, page_type}) of the pages around this one; a link to a
    page missing from it keeps its slug as title and no type. ``docs``: knowledge id -> WeKnora
    document of the sources looked up, None for one not found."""

    nodes, docs = nodes or {}, docs or {}
    titles = p.get("in_link_titles") or {}
    sources = [_wiki_source(raw_id, title, ids, docs) for raw_id, title in source_refs(p.get("source_refs"))]
    return {
        **wiki_item(p, ids),
        "content": p.get("content") or "",
        "links_to": [_wiki_link(s, nodes, {}) for s in p.get("out_links") or []],
        "linked_from": [_wiki_link(s, nodes, titles) for s in p.get("in_links") or []],
        "sources": sources,
        "source_doc_ids": [s["id"] for s in sources],
        "out_links": p.get("out_links") or [],
        "in_links": p.get("in_links") or [],
        "last_edit_source": p.get("last_edit_source"),
        "revisions": [],
    }


def _graph_page_shown(node: dict, slug: str, center: str | None) -> bool:
    """Index pages only as the centre of the graph."""

    return node.get("page_type") != "index" or slug == center


def _graph_link(edge: object, nodes: dict[str, dict]) -> tuple[str, str] | None:
    """(source, target) of an edge between two different pages of the graph; None for any other."""

    if not isinstance(edge, dict):
        return None
    source, target = edge.get("source"), edge.get("target")
    if source not in nodes or target not in nodes or source == target:
        return None
    return source, target


def graph_view(overview: dict, ego: dict | None, center: str | None, limit: int) -> dict:
    """Contract wiki graph from WeKnora's overview graph and, with ``center``, its ego graph around the centre.

    Order: ``center``, then its neighbours, then the other pages, each part
    by link count and slug; the first ``limit`` of them, index pages only as the centre. The link count
    is WeKnora's: the distinct pages a page links with either way, over the whole wiki.
    """

    bodies = [b for b in (overview, ego) if isinstance(b, dict)]
    nodes: dict[str, dict] = {}
    for body in bodies:
        for n in body.get("nodes") or []:
            slug = n.get("slug") if isinstance(n, dict) else None
            if slug and slug not in nodes and _graph_page_shown(n, slug, center):
                nodes[slug] = n
    found: set[tuple[str, str]] = set()
    for body in bodies:
        for e in body.get("edges") or []:
            pair = _graph_link(e, nodes)
            if pair:
                found.add(pair)
    pairs = sorted(found)

    def links(slug: str) -> int:
        return int(nodes[slug].get("link_count") or 0)

    def rank(slug: str) -> tuple[int, str]:
        return -links(slug), slug

    if center and center in nodes:
        near = ({t for s, t in pairs if s == center} | {s for s, t in pairs if t == center}) - {center}
        rest = set(nodes) - near - {center}
        ranked = [center, *sorted(near, key=rank), *sorted(rest, key=rank)][:limit]
    else:
        ranked = sorted(nodes, key=rank)[:limit]
    chosen = set(ranked)
    return {
        "nodes": [
            {
                "slug": s,
                "title": nodes[s].get("title"),
                "page_type": WIKI_TYPE.get(nodes[s].get("page_type") or "", "concept"),
                "degree": links(s),
            }
            for s in ranked
        ],
        "edges": [{"source": s, "target": t} for s, t in pairs if s in chosen and t in chosen],
    }
