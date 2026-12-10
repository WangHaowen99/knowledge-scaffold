#!/usr/bin/env python3
"""List and read per-turn authorized upstream sources without bulk context output.

upstream_materials.py --entry ontology/rule/rule_a.md
upstream_materials.py --id <listed-id> --anchor L2
Results contain at most 50 segments of 1000 characters and explicit pagination.
"""

import logging
import argparse
import json
from pathlib import Path

import source_extract
import sys


def _output(message, *, stream=None):
    """Keep the CLI protocol independent of the application's root logger."""
    output = logging.Logger(__name__ + '.cli', logging.INFO)
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    output.addHandler(handler)
    try:
        output.info('%s', message)
    finally:
        output.removeHandler(handler)
        handler.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", default="")
    parser.add_argument("--path", default="")
    parser.add_argument("--id", default="")
    parser.add_argument("--dependency", default="public")
    parser.add_argument("--anchor", default="")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--text-offset", type=int, default=0)
    args = parser.parse_args()
    cache = Path(".onto/run/upstream-materials")
    try:
        index = json.loads((cache / "index.json").read_text(encoding="utf-8"))
        items = [item for item in index["items"] if not args.entry or item["entry"] == args.entry]
        offset, limit = max(0, args.offset), max(1, min(args.limit, 50))
        if not args.path and not args.id:
            result = {"items": [{key: value for key, value in item.items() if key != "snapshot"}
                                for item in items[offset:offset + limit]], "total": len(items),
                      "truncated": index.get("truncated", False),
                      "next_offset": offset + limit if offset + limit < len(items) else None}
        else:
            item = None
            for candidate in items:
                if args.id:
                    matches = candidate.get("id") == args.id
                else:
                    matches = candidate["path"] == args.path and candidate["dependency"] == args.dependency
                if matches:
                    item = candidate
                    break
            if item is None or not item["available"]:
                raise ValueError(item.get("reason", "上游资料不可读") if item else "继承条目没有引用该资料")
            target = (cache / item["snapshot"] / item["path"]).resolve()
            if not target.is_relative_to(cache.resolve()) or not target.is_file():
                raise ValueError("本轮资料快照不可用")
            result = source_extract.segment_page(source_extract.extract(target), anchor=args.anchor,
                report=item["path"].startswith(("research/", "reports/")), offset=offset, limit=limit,
                text_offset=args.text_offset)
            result.update(source=item["source"], entry=item["entry"], path=item["path"],
                          dependency=item["dependency"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result = {"status": "unavailable", "reason": str(exc), "segments": []}
    _output(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("status", "ok") == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
