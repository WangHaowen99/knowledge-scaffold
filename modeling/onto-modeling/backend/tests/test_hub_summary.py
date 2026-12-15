"""Tests for asynchronous AI change summary worker, retries, and Hub write-back."""
from __future__ import annotations

import concurrent.futures
import threading
import time
import zipfile

import pytest

from app import config
from app.services import hub_summary


@pytest.fixture(autouse=True)
def _clean_runtime(monkeypatch):
    # 前序应用生命周期测试关闭 worker 后会留下停止标志。
    monkeypatch.setattr(hub_summary, '_STOPPING', False)
    hub_summary.reset_runtime_state()
    yield
    hub_summary.reset_runtime_state()


def _make_zip(path, ontology_id, files):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for rel, text in files.items():
            archive.writestr(f'{ontology_id}/{rel}', text)


def test_ai_summary_enqueue_process_and_writeback(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path)
    pushes = []

    def fake_download(ontology_id, release_id, dest):
        if release_id == 'rel_v1':
            _make_zip(dest, ontology_id, {'objects/order.md': '# Order v1\n'})
        else:
            _make_zip(dest, ontology_id, {
                'objects/order.md': '# Order v2\n新增字段 status\n',
                'rules/check.md': '# 新规则\n',
            })
        return dest

    def fake_llm(prompt, *, owner=''):
        assert 'objects/order.md' in prompt
        assert 'rules/check.md' in prompt
        return '新增校验规则 check，并为订单对象补充 status 字段。'

    def fake_push(ontology_id, release_id, **kwargs):
        pushes.append((ontology_id, release_id, kwargs))
        return {'updated': True}

    monkeypatch.setattr(hub_summary, '_download_service_package', fake_download)
    monkeypatch.setattr(hub_summary, '_call_llm', fake_llm)
    monkeypatch.setattr(hub_summary, '_push_hub_summary', fake_push)

    hub_summary.enqueue('pkg_demo', 'rel_v2', previous_release_id='rel_v1', version='0.1.2', owner='alice')
    processed = hub_summary.process_pending_once()
    assert processed == 1
    task = hub_summary.load_task('pkg_demo', 'rel_v2')
    assert task['status'] == 'done'
    assert len(pushes) == 1
    _, _, kwargs = pushes[0]
    assert kwargs['summary_status'] == 'ready'
    assert kwargs['summary_source'] == 'ai'
    assert kwargs['only_if_pending'] is True
    assert 'status' in kwargs['summary_text']


def test_ai_summary_retries_then_marks_failed_and_can_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path)
    pushes = []

    def fake_download(oid, rid, dest):
        _make_zip(dest, oid, {'objects/a.md': '# A'})
        return dest

    def fail_llm(prompt, *, owner=''):
        raise RuntimeError('timeout')

    monkeypatch.setattr(hub_summary, '_download_service_package', fake_download)
    monkeypatch.setattr(hub_summary, '_call_llm', fail_llm)
    monkeypatch.setattr(hub_summary, '_push_hub_summary', lambda oid, rid, **kw: pushes.append(kw) or {'updated': True})

    hub_summary.enqueue('pkg_demo', 'rel_fail', previous_release_id=None, version='0.1.1')
    # 跑满 3 次重试
    import time
    now = time.time() + 10.0
    for step in range(hub_summary.MAX_ATTEMPTS):
        assert hub_summary.process_pending_once(now=now + step * 500) == 1
    task = hub_summary.load_task('pkg_demo', 'rel_fail')
    assert task['status'] == 'failed'
    assert pushes[-1]['summary_status'] == 'failed'
    assert pushes[-1]['only_if_pending'] is True

    # 手动重试：先通知 Hub 重置为 pending，再恢复为可运行
    hub_summary.retry_task('pkg_demo', 'rel_fail', previous_release_id=None, version='0.1.1', token='tok')
    assert pushes[-1]['summary_status'] == 'pending'
    assert pushes[-1]['only_if_pending'] is False
    retried = hub_summary.load_task('pkg_demo', 'rel_fail')
    assert retried['status'] == 'pending'
    assert retried['attempts'] == 0


def _queue_key_by_owner(owner=''):
    return f'user:{owner}' if owner else '__shared_admin__'


def test_per_account_queue_isolation_and_concurrency_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path)
    monkeypatch.setenv('ONTO_HUB_SUMMARY_PER_ACCOUNT_CONCURRENCY', '2')
    monkeypatch.delenv('ONTO_HUB_SUMMARY_MAX_CONCURRENCY', raising=False)
    monkeypatch.setattr(hub_summary, 'resolve_queue_key', _queue_key_by_owner)

    assert hub_summary.global_concurrency() is None
    gate = threading.Event()
    started = []
    started_lock = threading.Lock()

    def fake_generate(ontology_id, release_id, *, previous_release_id=None, owner=''):
        with started_lock:
            started.append((owner, release_id))
        gate.wait(timeout=3.0)
        return f'summary:{release_id}'

    monkeypatch.setattr(hub_summary, 'generate_ai_summary', fake_generate)
    monkeypatch.setattr(hub_summary, '_push_hub_summary', lambda oid, rid, **kw: {'updated': True})

    # alice 提交 3 个，bob 提交 2 个：默认不设全局上限，alice 最多同时跑 2 个，bob 2 个不受 alice 阻塞
    for i in range(3):
        hub_summary.enqueue('pkg_a', f'rel_a{i}', owner='alice')
    for i in range(2):
        hub_summary.enqueue('pkg_b', f'rel_b{i}', owner='bob')

    try:
        dispatched = hub_summary.dispatch_pending_once(now=time.time() + 1.0)
        assert dispatched == 4  # alice 2 + bob 2，alice 第 3 个排队

        deadline = time.time() + 2.0
        while time.time() < deadline:
            with started_lock:
                if len(started) == 4:
                    break
            time.sleep(0.02)
        with started_lock:
            alice_running = [rid for owner, rid in started if owner == 'alice']
            bob_running = [rid for owner, rid in started if owner == 'bob']
        assert len(alice_running) == 2
        assert len(bob_running) == 2
    finally:
        gate.set()

    # 等待后台线程释放槽位后再调度一次，alice 第 3 个任务完成
    deadline = time.time() + 2.0
    while time.time() < deadline and hub_summary._ACTIVE_TOTAL > 0:
        time.sleep(0.02)
    assert hub_summary.process_pending_once(now=time.time() + 2.0) == 1
    assert hub_summary.load_task('pkg_a', 'rel_a2')['status'] == 'done'


def test_rate_limit_429_throttles_only_affected_account_queue_and_recovers(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path)
    monkeypatch.setenv('ONTO_HUB_SUMMARY_PER_ACCOUNT_CONCURRENCY', '4')
    monkeypatch.setattr(hub_summary, 'resolve_queue_key', _queue_key_by_owner)

    calls = {'alice': 0}

    def fake_generate(ontology_id, release_id, *, previous_release_id=None, owner=''):
        if owner == 'alice' and calls['alice'] == 0:
            calls['alice'] += 1
            raise hub_summary.RateLimitedError('429', retry_after=30.0)
        return f'ok:{release_id}'

    monkeypatch.setattr(hub_summary, 'generate_ai_summary', fake_generate)
    monkeypatch.setattr(hub_summary, '_push_hub_summary', lambda oid, rid, **kw: {'updated': True})

    hub_summary.enqueue('pkg_a', 'rel_a1', owner='alice')
    hub_summary.enqueue('pkg_a', 'rel_a2', owner='alice')
    hub_summary.enqueue('pkg_b', 'rel_b1', owner='bob')

    base = time.time() + 1.0
    # 同步跑：alice 第 1 个触发 429 后，alice 队列降速为 2 且进入冷却，alice 第 2 个本轮不会发；bob 正常完成
    dispatched = hub_summary.process_pending_once(now=base)
    assert dispatched == 2  # rel_a1 (429) + rel_b1 (done)
    assert hub_summary.load_task('pkg_b', 'rel_b1')['status'] == 'done'
    assert hub_summary.load_task('pkg_a', 'rel_a1')['status'] == 'pending'
    assert hub_summary.load_task('pkg_a', 'rel_a2')['status'] == 'pending'
    assert hub_summary._effective_queue_limit('user:alice') == 2
    assert hub_summary._effective_queue_limit('user:bob') == 4

    # 冷却期过后，alice 的两个任务继续成功，连续成功满 3 次可逐步恢复并发上限
    assert hub_summary.process_pending_once(now=base + 60.0) == 2
    assert hub_summary.load_task('pkg_a', 'rel_a1')['status'] == 'done'
    assert hub_summary.load_task('pkg_a', 'rel_a2')['status'] == 'done'


def test_resolve_llm_config_falls_back_to_anthropic_env(monkeypatch):
    from app.services.engines import jiuwen as jiuwen_engine
    from app.services import model_settings

    monkeypatch.setattr(jiuwen_engine, 'model_config', lambda owner='': {})
    monkeypatch.setattr(model_settings, 'session_env', lambda owner='': {
        'ANTHROPIC_BASE_URL': 'https://gateway.example.net/',
        'ANTHROPIC_API_KEY': 'synthetic-key',
        'ANTHROPIC_MODEL': 'synthetic-model',
    })
    assert hub_summary._resolve_llm_config('alice') == (
        'anthropic', 'https://gateway.example.net', 'synthetic-key', 'synthetic-model',
    )

