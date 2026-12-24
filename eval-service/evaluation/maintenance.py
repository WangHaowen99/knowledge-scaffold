"""Offline consistent backup/restore and throughput measurement. Runtime credentials are never backed up here."""
import argparse
import fcntl
import json
import logging
import math
from pathlib import Path
import sqlite3
import sys
import time

from .core import Failure
from .store import Store


def _percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * p) - 1))
    return round(ordered[rank], 3)


def throughput(data_dir, days=7, now=None):
    """Read SQLite directly (read-only) and report per-run & aggregate throughput (P50 / P90)."""
    db_path = Path(data_dir) / 'evaluation.sqlite'
    if not db_path.exists():
        raise Failure('db_not_found', f'数据库不存在：{db_path}', 404)
    cutoff = (time.time() if now is None else float(now)) - days * 86400
    with sqlite3.connect('file:' + str(db_path.resolve()) + '?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, body FROM records WHERE kind='runs' AND COALESCE(json_extract(body,'$.started_at'), json_extract(body,'$.created_at')) >= ?",
            (cutoff,),
        ).fetchall()

    items = []
    durations = []
    effective_secs = []
    total_cases = 0
    error_cases = 0
    by_concurrency = {}

    for row in rows:
        try:
            run = json.loads(row['body'])
        except ValueError:
            continue
        if not isinstance(run, dict) or run.get('origin') == 'consumer_feedback':
            continue
        cases = run.get('cases') or []
        case_count = len(cases)
        started = run.get('started_at') or run.get('created_at')
        finished = run.get('finished_at')
        conc = int(run.get('concurrency') or 1)
        if not (isinstance(started, (int, float)) and isinstance(finished, (int, float)) and finished > started and case_count):
            continue
        total_cases += case_count
        error_cases += sum(
            1 for c in cases
            if isinstance(c, dict) and (c.get('status') in ('error', 'execution_error', 'judge_error') or c.get('error'))
        )
        duration = finished - started
        eff = duration * conc / case_count
        durations.append(duration)
        effective_secs.append(eff)
        items.append({
            'run_id': row['id'],
            'status': run.get('status'),
            'duration_seconds': round(duration, 3),
            'concurrency': conc,
            'cases': case_count,
            'effective_case_seconds': round(eff, 3),
        })
        bucket = by_concurrency.setdefault(str(conc), {'runs': 0, 'cases': 0, 'seconds': 0.0})
        bucket['runs'] += 1
        bucket['cases'] += case_count
        bucket['seconds'] += duration

    for bucket in by_concurrency.values():
        sec = bucket['seconds']
        bucket['cases_per_minute'] = round(bucket['cases'] * 60.0 / sec, 2) if sec > 0 else 0.0
        bucket['seconds'] = round(sec, 2)

    return {
        'days': days,
        'runs': len(items),
        'cases': total_cases,
        'error_cases': error_cases,
        'duration_seconds_p50': _percentile(durations, 0.5),
        'duration_seconds_p90': _percentile(durations, 0.9),
        'effective_case_seconds_p50': _percentile(effective_secs, 0.5),
        'effective_case_seconds_p90': _percentile(effective_secs, 0.9),
        'by_concurrency': by_concurrency,
        'items': items,
    }


def _emit_stdout(message):
    """Write CLI JSON output via an isolated logger to satisfy G.LOG.02 without touching root logging."""
    output = logging.Logger(__name__ + '.cli', logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    output.addHandler(handler)
    try:
        output.info('%s', message)
    finally:
        output.removeHandler(handler)
        handler.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['backup', 'restore', 'throughput'])
    parser.add_argument('--data-dir', required=True, type=Path)
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--deletion-records', type=Path)
    parser.add_argument('--days', type=int, default=7)
    args = parser.parse_args()
    if args.action == 'throughput':
        _emit_stdout(json.dumps(throughput(args.data_dir, days=args.days), ensure_ascii=False, indent=2))
        return
    if not args.snapshot:
        parser.error(f'{args.action} requires --snapshot')
    if args.action == 'backup':
        store = Store(args.data_dir)
        try:
            store.backup(args.snapshot)
        finally:
            store.db.close()
        return
    if not args.deletion_records:
        parser.error('restore requires the latest database as --deletion-records')
    if args.data_dir.exists() and any(args.data_dir.iterdir()):
        raise Failure('restore_not_empty', '恢复目录必须为空', 409)
    with sqlite3.connect('file:' + str(args.deletion_records.resolve()) + '?mode=ro', uri=True) as current:
        deleted = current.execute('SELECT id,deleted FROM tombstones').fetchall()
    args.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = args.data_dir / 'evaluation.sqlite'
    with sqlite3.connect('file:' + str(args.snapshot.resolve()) + '?mode=ro', uri=True) as backup:
        with sqlite3.connect(target) as restored:
            backup.backup(restored)
            restored.executemany('DELETE FROM records WHERE id=?', [(rid,) for rid, _ in deleted])
            restored.executemany('INSERT OR REPLACE INTO tombstones VALUES(?,?)', deleted)
            restored.commit()
            if restored.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise Failure('restore_corrupt', '恢复数据校验失败', 409)
    store = Store(args.data_dir)
    try:
        store.recover()
        store.prune_orphans()
    finally:
        store.db.close()


if __name__ == '__main__':
    main()
