"""Tests for maintenance throughput reporting (E-07)."""
import json
import subprocess
import sys
import time

from evaluation.maintenance import throughput
from cryptography.fernet import Fernet
from evaluation.store import Store


def test_throughput_reports_duration_effective_time_p50_and_p90(tmp_path):
    store = Store(tmp_path, Fernet.generate_key().decode())
    try:
        now = time.time()
        store.create('alice', 'runs', {
            'status': 'completed',
            'origin': 'evaluation',
            'concurrency': 2,
            'started_at': now - 120,
            'created_at': now - 130,
            'finished_at': now - 60,
            'cases': [
                {'question': 'q1', 'status': 'completed'},
                {'question': 'q2', 'status': 'error', 'error': {'code': 'timeout'}},
            ],
        }, 'req-1')
        store.create('alice', 'runs', {
            'status': 'completed',
            'origin': 'evaluation',
            'concurrency': 2,
            'started_at': now - 300,
            'created_at': now - 310,
            'finished_at': now - 180,
            'cases': [
                {'question': 'q3', 'status': 'completed'},
                {'question': 'q4', 'status': 'completed'},
            ],
        }, 'req-2')
        store.create('feedback-x', 'runs', {
            'status': 'completed',
            'origin': 'consumer_feedback',
            'started_at': now - 30,
            'finished_at': now - 10,
            'cases': [{'question': 'fb'}],
        }, 'req-fb')
    finally:
        store.db.close()

    stats = throughput(tmp_path, days=7, now=now)
    assert stats['runs'] == 2
    assert stats['cases'] == 4
    assert stats['error_cases'] == 1
    assert stats['duration_seconds_p50'] == 60.0
    assert stats['duration_seconds_p90'] == 120.0
    assert stats['effective_case_seconds_p50'] == 60.0
    assert stats['effective_case_seconds_p90'] == 120.0

    out = subprocess.check_output(  # NOSONAR(S4721) fixed interpreter and evaluation CLI module, no shell
        [sys.executable, '-m', 'evaluation.maintenance', 'throughput', '--data-dir', str(tmp_path), '--days', '7'],
        cwd='/data/zrb/knowledge-scaffold/eval-service',
        text=True,
    )
    assert json.loads(out)['runs'] == 2
