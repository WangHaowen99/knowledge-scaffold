#!/usr/bin/env python3
"""Versioned dependencies of generated scripts; never execute project source."""

from __future__ import annotations

import ast
import functools
import hashlib
import json
from pathlib import Path
import re
import subprocess
from script_contract import script_bound_operation

VERSION = 1
NODE = 'codegen.codegen'
KINDS = ('operation', 'logic', 'object', 'rule', 'metric')
LINK = re.compile(r'\[\[([^\]|#]+)')
MAX_FILES = 2000
MAX_DEPENDENCIES = 20000


def _git(root: Path, *args: str, input_: str | None = None) -> str | None:
    try:
        result = subprocess.run(['git', '-c', 'core.quotepath=false', *args], cwd=root,
                                input=input_, capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def supports(node: dict) -> bool:
    return node.get('id') == NODE and node.get('pack', 'codegen') == 'codegen'


def _binding(text: str) -> str:
    return script_bound_operation(text)


def _imports(text: str) -> set[str]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(item.name.split('.')[0] for item in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split('.')[0])
    return names


def snapshot(root: Path, rev: str = 'HEAD') -> dict | None:
    commit = (_git(Path(root), 'rev-parse', '--verify', f'{rev}^{{commit}}') or '').strip()
    if not commit:
        return None
    return json.loads(_snapshot(str(Path(root).resolve()), commit))


def signature(value: dict | None) -> str | None:
    if value is None:
        return None
    body = {path: item["fingerprint"] for path, item in value.items()}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


@functools.lru_cache(maxsize=16)
def _snapshot(root: str, commit: str) -> str:
    base = Path(root)
    tree = _git(base, 'ls-tree', '-r', '-z', commit, '--', 'ontology')
    if tree is None:
        return 'null'
    blobs = {}
    for line in tree.split('\0'):
        if '\t' not in line:
            continue
        meta, path = line.split('\t', 1)
        mode, kind, oid = meta.split()
        if mode == '100644' or mode == '100755':
            blobs[path] = oid
    if len(blobs) > MAX_FILES:
        return 'null'
    texts = {}

    def read(path):
        if path not in texts:
            texts[path] = _git(base, 'show', f'{commit}:{path}') if path in blobs else ''
        return texts[path] or ''

    docs = {}
    for path in blobs:
        parts = path.split('/')
        if len(parts) < 3 or parts[1] not in KINDS:
            continue
        if path.endswith('.md') and parts[-1].lower() != 'index.md':
            docs.setdefault(Path(path).stem, []).append(path)
    scripts = {Path(p).stem: p for p in blobs if p.startswith('ontology/scripts/') and p.endswith('.py')}
    out = {}
    total_dependencies = 0
    for path in sorted(scripts.values()):
        code = read(path)
        operation = _binding(code)
        if not operation and '__main__' not in code:
            continue
        deps = {}
        queue = [path, *docs.get(operation, [])]
        if not operation or operation not in docs:
            # Unbound or malformed entry scripts retain the conservative legacy scope.
            queue.extend(p for paths in docs.values() for p in paths)
        while queue:
            rel = queue.pop()
            if rel in deps:
                continue
            deps[rel] = blobs.get(rel, 'missing')
            body = read(rel)
            if rel.endswith('.py'):
                queue.extend(scripts[name] for name in _imports(body) if name in scripts)
            elif rel.endswith('.md'):
                for name in LINK.findall(body):
                    targets = docs.get(name.strip())
                    if targets:
                        queue.extend(targets)
                    else:
                        deps[f'missing:{name.strip()}'] = 'missing'
        if operation and operation not in docs:
            deps[f'missing:operation:{operation}'] = 'missing'
        descriptor = str(Path(path).with_suffix('.md')).replace('\\', '/')
        deps[descriptor] = blobs.get(descriptor, 'missing')
        total_dependencies += len(deps)
        if total_dependencies > MAX_DEPENDENCIES:
            return 'null'
        digest = hashlib.sha256(json.dumps(deps, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
        out[path] = {'operation': operation, 'fingerprint': digest, 'dependencies': deps}
    return json.dumps(out, sort_keys=True, ensure_ascii=False)


def baseline(root: Path, record: dict) -> dict | None:
    saved = record.get('script_inputs')
    if isinstance(saved, dict) and record.get('script_inputs_version') == VERSION:
        return saved
    rev = record.get('rev')
    return snapshot(root, rev) if isinstance(rev, str) and rev else None


def changed(before: dict, after: dict) -> list[str]:
    return sorted(path for path in before.keys() | after.keys()
                  if (before.get(path) or {}).get('fingerprint') != (after.get(path) or {}).get('fingerprint'))


def confirm(root: Path, previous: dict | None, paths: list[str] | None) -> dict | None:
    now = snapshot(root)
    if now is None:
        return None
    if previous is None or paths is None:
        return now
    saved = baseline(root, previous)
    if saved is None:
        return None
    saved = dict(saved)
    selected = set(paths)
    for path in saved.keys() | now.keys():
        descriptor = str(Path(path).with_suffix('.md')).replace('\\', '/')
        if path in selected or descriptor in selected:
            if path in now:
                saved[path] = now[path]
            else:
                saved.pop(path, None)
    return saved


def causes(before: dict, after: dict) -> list[str]:
    paths = set()
    for script in changed(before, after):
        old = (before.get(script) or {}).get('dependencies') or {}
        new = (after.get(script) or {}).get('dependencies') or {}
        paths.update(path for path in old.keys() | new.keys() if old.get(path) != new.get(path))
    categories = (('object', ('ontology/object/',)), ('operation', ('ontology/operation/', 'ontology/logic/')),
                  ('rule', ('ontology/rule/',)), ('metric', ('ontology/metric/',)), ('script', ('ontology/scripts/',)))
    return [kind for kind, directories in categories if any(path.startswith(directories) for path in paths)]


def refresh(root: Path, node: dict, record: dict) -> dict | None:
    before, now = baseline(root, record), snapshot(root)
    if before is None or now is None:
        return None
    paths = changed(before, now)
    names = sorted({(now.get(path) or {}).get('operation') for path in paths} - {None, ''})
    if not paths or not names or len(names) > 80:
        return None
    if any(any(c.isspace() for c in name) or name.startswith('-') or '=' in name for name in names):
        return None
    if any(not (now.get(path) or {}).get('operation') for path in paths):
        return None
    command = str((node.get('actions') or [{}])[0].get('command') or '')
    if command != '/ontology-codegen':
        return None
    return {'since': record.get('rev') or '', 'names': names, 'scripts': paths,
            'command': f"{command} {' '.join(names)}"}
