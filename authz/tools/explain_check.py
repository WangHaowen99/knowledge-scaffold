#!/usr/bin/env python3
"""Compare /admin/v1/explain and /admin/v1/access against /access/v1/evaluation.

Usage:
    AUTHZ_URL=http://127.0.0.1:18091 \
    AUTHZ_ADMIN_KEY=... \
    AUTHZ_ACCESS_KEY=... \
    AUTHZ_DATABASE_URL=postgres://... \
    python tools/explain_check.py [--action kb.retrieve] [--subjects user:alice,user:bob]

If --subjects is omitted, loads enabled users from PostgreSQL (requires AUTHZ_DATABASE_URL).
All kb resources are loaded from PostgreSQL (requires AUTHZ_DATABASE_URL), unless --kbs is provided.
Exit code is 0 if all comparisons match, 1 if any mismatch is found.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

import asyncpg
import httpx

_OUT = logging.getLogger("explain_check.stdout")


def _emit(message: str) -> None:
    if not _OUT.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        _OUT.addHandler(handler)
        _OUT.setLevel(logging.INFO)
        _OUT.propagate = False
    _OUT.info("%s", message)


async def load_from_db(db_url: str, need_subjects: bool, need_kbs: bool) -> tuple[list[str], list[str]]:
    conn = await asyncpg.connect(db_url)
    try:
        subjects: list[str] = []
        kbs: list[str] = []
        if need_subjects:
            rows = await conn.fetch(
                "SELECT type, id FROM principals WHERE type = 'user' AND enabled ORDER BY source, id"
            )
            subjects = [f"{row['type']}:{row['id']}" for row in rows]
        if need_kbs:
            rows = await conn.fetch("SELECT id FROM resources WHERE type = 'kb' ORDER BY id")
            kbs = [row["id"] for row in rows]
        return subjects, kbs
    finally:
        await conn.close()


def parse_subject(raw: str) -> dict[str, str]:
    kind, identifier = raw.split(":", 1)
    return {"type": kind, "id": identifier}


async def run_check(
    base_url: str,
    admin_key: str,
    access_key: str,
    subjects: list[str],
    kbs: list[str],
    actions: list[str],
) -> int:
    admin_headers = {"Authorization": f"Bearer {admin_key}"}
    access_headers = {"Authorization": f"Bearer {access_key}"}
    mismatches: list[str] = []

    async with httpx.AsyncClient(base_url=base_url, timeout=30, trust_env=False) as client:
        for action in actions:
            _emit(f"Checking action={action} across {len(subjects)} subjects and {len(kbs)} kbs...")

            for kb_id in kbs:
                resource_param = f"kb:{kb_id}"
                # 1. Batch-evaluate all subjects against this kb
                eval_decisions: dict[str, bool] = {}
                if subjects:
                    for offset in range(0, len(subjects), 500):
                        chunk = subjects[offset : offset + 500]
                        resp = await client.post(
                            "/access/v1/evaluations",
                            headers=access_headers,
                            json={
                                "action": {"name": action},
                                "resource": {"type": "kb", "id": kb_id},
                                "evaluations": [{"subject": parse_subject(s)} for s in chunk],
                                "context": {"operation": "sync:compare", "client": "explain_check"},
                            },
                        )
                        resp.raise_for_status()
                        for subj, item in zip(chunk, resp.json()["evaluations"]):
                            eval_decisions[subj] = bool(item["decision"])

                # 2. Check /admin/v1/explain for each subject
                for subj in subjects:
                    resp = await client.get(
                        "/admin/v1/explain",
                        headers=admin_headers,
                        params={"subject": subj, "resource": resource_param, "action": action},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    has_paths = len(data["paths"]) > 0
                    explain_allowed = bool(data["allowed"])
                    eval_allowed = eval_decisions[subj]

                    if has_paths != eval_allowed or explain_allowed != eval_allowed:
                        mismatches.append(
                            f"[explain] action={action} subject={subj} resource={resource_param}: "
                            f"eval={eval_allowed} explain.allowed={explain_allowed} "
                            f"has_paths={has_paths} (paths={len(data['paths'])}) notes={data.get('notes')}"
                        )

                # 3. Check /admin/v1/access against evaluation results
                resp = await client.get(
                    "/admin/v1/access",
                    headers=admin_headers,
                    params={"resource": resource_param, "action": action},
                )
                resp.raise_for_status()
                access_data = resp.json()
                access_users = {
                    f"{p['type']}:{p['id']}"
                    for p in access_data["principals"]
                    if p["type"] == "user"
                }
                checked_subjects = set(subjects)
                access_in_scope = access_users & checked_subjects
                eval_allowed_set = {s for s, ok in eval_decisions.items() if ok}

                if access_in_scope != eval_allowed_set:
                    only_access = sorted(access_in_scope - eval_allowed_set)
                    only_eval = sorted(eval_allowed_set - access_in_scope)
                    mismatches.append(
                        f"[access] action={action} resource={resource_param}: "
                        f"only_in_access={only_access} only_in_eval={only_eval} "
                        f"notes={access_data.get('notes')}"
                    )

    if mismatches:
        _emit(f"\nFound {len(mismatches)} mismatch(es):")
        for line in mismatches:
            _emit(f"  - {line}")
        return 1

    _emit(f"\nOK: all {len(actions)} action(s) x {len(subjects)} subject(s) x {len(kbs)} kb(s) matched.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify /admin/v1/explain and /admin/v1/access consistency with /access/v1/evaluation."
    )
    parser.add_argument("--url", default=os.getenv("AUTHZ_URL"), help="Authz base URL (env: AUTHZ_URL)")
    parser.add_argument("--admin-key", default=os.getenv("AUTHZ_ADMIN_KEY"), help="Unbound admin key (env: AUTHZ_ADMIN_KEY)")
    parser.add_argument("--access-key", default=os.getenv("AUTHZ_ACCESS_KEY"), help="Access key (env: AUTHZ_ACCESS_KEY)")
    parser.add_argument("--db-url", default=os.getenv("AUTHZ_DATABASE_URL"), help="PostgreSQL URL (env: AUTHZ_DATABASE_URL)")
    parser.add_argument(
        "--subjects",
        default=None,
        help="Comma-separated subjects (<type>:<id>). If omitted, loaded from PostgreSQL.",
    )
    parser.add_argument(
        "--kbs",
        default=None,
        help="Comma-separated kb IDs (without 'kb:' prefix). If omitted, loaded from PostgreSQL.",
    )
    parser.add_argument(
        "--actions",
        default="kb.retrieve,kb.view,kb.export,kb.write,kb.meta",
        help="Comma-separated actions to verify (default: kb.retrieve,kb.view,kb.export,kb.write,kb.meta)",
    )
    args = parser.parse_args()

    if not args.url or not args.admin_key or not args.access_key:
        parser.error("--url (AUTHZ_URL), --admin-key (AUTHZ_ADMIN_KEY), and --access-key (AUTHZ_ACCESS_KEY) are required")

    subjects = [s.strip() for s in args.subjects.split(",") if s.strip()] if args.subjects else []
    kbs = [k.strip() for k in args.kbs.split(",") if k.strip()] if args.kbs else []
    actions = [a.strip() for a in args.actions.split(",") if a.strip()]

    need_subjects = not subjects
    need_kbs = not kbs
    if (need_subjects or need_kbs) and not args.db_url:
        parser.error("--db-url (AUTHZ_DATABASE_URL) is required when --subjects or --kbs is omitted")

    async def _entry() -> int:
        nonlocal subjects, kbs
        if need_subjects or need_kbs:
            db_subjects, db_kbs = await load_from_db(args.db_url, need_subjects, need_kbs)
            if need_subjects:
                subjects = db_subjects
            if need_kbs:
                kbs = db_kbs
        return await run_check(args.url, args.admin_key, args.access_key, subjects, kbs, actions)

    return asyncio.run(_entry())


if __name__ == "__main__":
    sys.exit(main())
