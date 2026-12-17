"""发布后异步生成知识包变更摘要（AI 生成、落盘任务、中断恢复、重试与回填 Hub）。

发布时若用户选择「AI 生成」：
1. 发布请求先带着 summary_mode='ai' 提交到 Hub，立即返回正式版本回执（此时 Hub 版本详情为 pending / 待生成中）；
2. 本地把摘要任务持久化到 DATA_DIR/hub-tasks/summary-tasks/<ontology_id>__<release_id>.json，
   绑定本次 release_id 和上一正式版 previous_release_id；
3. 后台线程扫描待处理或执行超时的任务，下载固定版本的包，计算文件差异并调用已配置的大模型生成中文变更摘要；
4. 生成完成后回填到 Hub（only_if_pending=True，保留人工编辑、重试去重）；
5. 重试耗尽时回填 failed 状态，版本详情显示「生成失败，可重试」，支持用户在详情页手动触发重试。
"""

from __future__ import annotations

import concurrent.futures
import difflib
import hashlib
import json
import logging
import os
import posixpath
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from . import knowledge_hub as transport
from . import model_settings
from .workspace import WorkspaceError

logger = logging.getLogger(__name__)

SUMMARY_TEXT_MAX_CHARS = 1000
MAX_ATTEMPTS = 3
EXECUTION_TIMEOUT_SECONDS = 300
RETRY_BACKOFF_SECONDS = (5, 30, 120)
RATE_LIMIT_BACKOFF_SECONDS = (15, 45, 120)
MAX_DIFF_FILES = 20
MAX_FILE_BYTES = 128 * 1024
MAX_PROMPT_CHARS = 24_000
LLM_TIMEOUT_SECONDS = 90
# 按账号（实际生效的模型配置归属：个人账号名，或共享的管理员配置）隔离队列与并发上限；全局默认不限制
DEFAULT_PER_ACCOUNT_CONCURRENCY = 10
RATE_LIMIT_COOLDOWN_SECONDS = 30.0
RATE_LIMIT_MIN_CONCURRENCY = 1
RATE_LIMIT_RECOVER_SUCCESSES = 3
DONE_TASK_RETENTION_SECONDS = 3600

TEXT_SUFFIXES = {'.md', '.json', '.yaml', '.yml', '.py', '.txt', '.csv'}
CATEGORY_ORDER = (
    'objects', 'operations', 'solver', 'rules', 'metrics', 'scripts', 'mappings', 'manifest', 'index', 'other',
)

SYSTEM_PROMPT = (
    '你是知识包版本差异摘要撰写助手。请根据输入的本次正式版与上一正式版之间的文件增删改统计及差异内容，'
    '生成一段正式、规范、清晰易懂的中文版本差异摘要。\n'
    '输出要求：\n'
    '1. 必须合并为单一连续自然段，严禁分段、空行、项目符号列表、标题或 Markdown 语法。\n'
    '2. 篇幅精炼，常规变更控制在 80-260 字以内，重大变更不超过 400 字。\n'
    '3. 按「变更总览 → 核心版本差异 → 具体变化点」的顺序说明：先用一句话概括本次变更性质与文件增删改范围，'
    '再明确指出业务对象、属性、操作、规则、指标、脚本、数据映射及清单元数据的实质变化点；'
    '若仅更新版本号等清单元数据，直接说明版本号变化及知识内容无变更即可。\n'
    '4. 首次发布时，直接概述知识包的整体范围及包含的主要对象、操作、规则、指标、脚本与映射内容。\n'
    '5. 仅客观陈述已发生的版本差异事实，禁止输出使用建议、适配建议、迁移建议、追溯建议、评价性套话，'
    '也不要提及建模工具或来源项目名称；严禁编造输入中未出现的内容。'
)

_WAKE_EVENT = threading.Event()
_WORKER_LOCK = threading.Lock()
_WORKER_THREAD: threading.Thread | None = None
_EXECUTOR: concurrent.futures.ThreadPoolExecutor | None = None
_STOPPING = False

# 运行期按账号维度跟踪在途并发、429 冷却窗口和自适应降速状态
_QUEUE_LOCK = threading.Lock()
_ACTIVE_BY_QUEUE: dict[str, int] = {}
_ACTIVE_TOTAL = 0
_ACTIVE_TASKS: set[str] = set()
# queue_key -> {'limit': int, 'cooldown_until': float, 'success_streak': int}
_QUEUE_THROTTLE: dict[str, dict] = {}


class RateLimitedError(WorkspaceError):
    """上游模型网关返回 429 限流，携带建议退避秒数。"""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message, 429, 'llm_rate_limited')
        self.retry_after = retry_after


def _int_env(name: str, default: int, low: int = 1, high: int = 64) -> int:
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(low, min(high, value))


def per_account_concurrency() -> int:
    return _int_env('ONTO_HUB_SUMMARY_PER_ACCOUNT_CONCURRENCY', DEFAULT_PER_ACCOUNT_CONCURRENCY, 1, 32)


def global_concurrency() -> int | None:
    """全局并发上限：默认不限制（返回 None）；仅当显式配置正整数环境变量时启用。"""
    raw = os.environ.get('ONTO_HUB_SUMMARY_MAX_CONCURRENCY', '').strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def resolve_queue_key(owner: str = '') -> str:
    """按实际命中的模型配置归属划分账号队列：配了个人 Key 的按个人账号隔离，未配个人 Key 的归入共享管理员队列。"""
    if not owner:
        return '__shared_admin__'
    from . import personal_model_settings

    for engine in ('jiuwen', 'claude'):
        try:
            effective = personal_model_settings.model_owner(owner, engine)
        except Exception:
            effective = ''
        if effective:
            return f'user:{effective}'
    return '__shared_admin__'


def _effective_queue_limit(queue_key: str) -> int:
    configured = per_account_concurrency()
    state = _QUEUE_THROTTLE.get(queue_key)
    if not state:
        return configured
    return max(RATE_LIMIT_MIN_CONCURRENCY, min(configured, int(state.get('limit', configured))))


def _record_rate_limit(queue_key: str, retry_after: float | None, now: float) -> float:
    """收到 429 后对该账号队列减半并发并设置冷却窗口，返回下一次可调度时间。"""
    configured = per_account_concurrency()
    cooldown = retry_after if (retry_after is not None and retry_after > 0) else RATE_LIMIT_COOLDOWN_SECONDS
    cooldown = min(cooldown, 300.0)
    with _QUEUE_LOCK:
        state = _QUEUE_THROTTLE.setdefault(
            queue_key, {'limit': configured, 'cooldown_until': 0.0, 'success_streak': 0},
        )
        current_limit = max(RATE_LIMIT_MIN_CONCURRENCY, min(configured, int(state.get('limit', configured))))
        state['limit'] = max(RATE_LIMIT_MIN_CONCURRENCY, current_limit // 2)
        state['cooldown_until'] = max(float(state.get('cooldown_until') or 0.0), now + cooldown)
        state['success_streak'] = 0
        return state['cooldown_until']


def _record_queue_success(queue_key: str) -> None:
    """连续成功后逐步恢复该账号队列的并发上限。"""
    configured = per_account_concurrency()
    with _QUEUE_LOCK:
        state = _QUEUE_THROTTLE.get(queue_key)
        if not state:
            return
        if state['limit'] >= configured:
            return
        state['success_streak'] = int(state.get('success_streak') or 0) + 1
        if state['success_streak'] >= RATE_LIMIT_RECOVER_SUCCESSES:
            state['limit'] = min(configured, state['limit'] + 1)
            state['success_streak'] = 0


def reset_runtime_state() -> None:
    """测试辅助：清空内存中的并发与限流计数。"""
    global _ACTIVE_TOTAL
    with _QUEUE_LOCK:
        _ACTIVE_BY_QUEUE.clear()
        _ACTIVE_TOTAL = 0
        _ACTIVE_TASKS.clear()
        _QUEUE_THROTTLE.clear()


def tasks_dir() -> Path:
    path = transport.state_dir() / 'summary-tasks'
    path.mkdir(parents=True, exist_ok=True)
    return path


def task_key(ontology_id: str, release_id: str) -> str:
    return f'{transport.identifier(ontology_id)}__{transport.identifier(release_id)}'


def task_path(ontology_id: str, release_id: str) -> Path:
    return tasks_dir() / f'{task_key(ontology_id, release_id)}.json'


def load_task(ontology_id: str, release_id: str) -> dict | None:
    return transport.load(task_path(ontology_id, release_id))


def save_task(task: dict) -> dict:
    transport.save(task_path(task['ontology_id'], task['release_id']), task)
    return task


def _lock_key(ontology_id: str, release_id: str) -> str:
    digest = hashlib.sha256(f'{ontology_id}:{release_id}'.encode()).hexdigest()[:32]
    return f'summary-{digest}'


def enqueue(
    ontology_id: str,
    release_id: str,
    *,
    previous_release_id: str | None = None,
    version: str = '',
    mode: str = 'ai',
    owner: str = '',
    project_id: str = '',
    force_retry: bool = False,
) -> dict:
    """持久化登记一条异步变更摘要任务，并唤醒后台线程。"""
    transport.identifier(ontology_id)
    transport.identifier(release_id)
    if previous_release_id:
        transport.identifier(previous_release_id)
    now = time.time()
    with transport.lock(_lock_key(ontology_id, release_id)):
        existing = load_task(ontology_id, release_id)
        if existing and not force_retry and existing.get('status') in ('pending', 'running', 'done'):
            return existing
        task = {
            'ontology_id': ontology_id,
            'release_id': release_id,
            'previous_release_id': previous_release_id or None,
            'version': version or (existing or {}).get('version', ''),
            'mode': mode,
            'owner': owner or (existing or {}).get('owner', ''),
            'project_id': project_id or (existing or {}).get('project_id', ''),
            'status': 'pending',
            'attempts': 0,
            'max_attempts': MAX_ATTEMPTS,
            'created_at': (existing or {}).get('created_at', now),
            'updated_at': now,
            'started_at': None,
            'next_retry_at': now,
            'last_error': '',
        }
        save_task(task)
    notify()
    return task


def retry_task(
    ontology_id: str,
    release_id: str,
    *,
    previous_release_id: str | None = None,
    version: str = '',
    owner: str = '',
    token: str = '',
) -> dict:
    """将已失败或需要重算的摘要重置为 pending 并重新入队。"""
    transport.identifier(ontology_id)
    transport.identifier(release_id)
    # 先通知 Hub 将状态重置为 pending（only_if_pending=False），保留原绑定版本
    _push_hub_summary(
        ontology_id,
        release_id,
        summary_status='pending',
        summary_source='ai',
        summary_text='',
        only_if_pending=False,
        token=token,
    )
    existing = load_task(ontology_id, release_id) or {}
    bound_previous = (
        existing.get('previous_release_id')
        if 'previous_release_id' in existing
        else previous_release_id
    )
    return enqueue(
        ontology_id,
        release_id,
        previous_release_id=bound_previous,
        version=version or existing.get('version', ''),
        mode='ai',
        owner=owner or existing.get('owner', ''),
        project_id=existing.get('project_id', ''),
        force_retry=True,
    )


def notify() -> None:
    _WAKE_EVENT.set()


def start() -> None:
    """启动后台摘要调度线程（幂等）。"""
    global _WORKER_THREAD, _EXECUTOR, _STOPPING
    with _WORKER_LOCK:
        _STOPPING = False
        limit = global_concurrency()
        if limit is not None and _EXECUTOR is None:
            _EXECUTOR = concurrent.futures.ThreadPoolExecutor(
                max_workers=limit,
                thread_name_prefix='hub-summary-exec',
            )
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return
        _WORKER_THREAD = threading.Thread(target=_worker_loop, name='hub-summary-worker', daemon=True)
        _WORKER_THREAD.start()


def stop() -> None:
    global _STOPPING, _EXECUTOR
    _STOPPING = True
    _WAKE_EVENT.set()
    with _WORKER_LOCK:
        thread = _WORKER_THREAD
        executor = _EXECUTOR
        _EXECUTOR = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=3)
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)


def _worker_loop() -> None:
    while not _STOPPING:
        try:
            dispatch_pending_once()
        except Exception:
            logger.warning('Hub change summary worker round failed', exc_info=True)
        _WAKE_EVENT.wait(timeout=5.0)
        _WAKE_EVENT.clear()


def _iter_runnable_candidates(now: float) -> list[dict]:
    """扫描待处理/超时的任务并按公平 FIFO 排序，顺手清理过期已完成任务。"""
    candidates = []
    for path in tasks_dir().glob('*.json'):
        raw = transport.load(path)
        if not isinstance(raw, dict):
            continue
        status = raw.get('status')
        if status == 'done':
            updated_at = float(raw.get('updated_at') or 0)
            if updated_at and now - updated_at > DONE_TASK_RETENTION_SECONDS:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logger.debug('Skip removing expired summary task %s', path.name)
            continue
        if status == 'failed':
            continue
        if status == 'running':
            started_at = float(raw.get('started_at') or 0)
            if now - started_at < EXECUTION_TIMEOUT_SECONDS:
                continue
        if float(raw.get('next_retry_at') or 0) > now:
            continue
        ontology_id = raw.get('ontology_id')
        release_id = raw.get('release_id')
        if not ontology_id or not release_id:
            continue
        candidates.append(raw)
    # 首次生成优先于重试，同级按入队时间 FIFO
    candidates.sort(key=lambda item: (
        int(item.get('attempts') or 0) > 0,
        float(item.get('next_retry_at') or 0),
        float(item.get('created_at') or 0),
        str(item.get('release_id') or ''),
    ))
    return candidates


def _reserve_slot(queue_key: str, tkey: str, now: float) -> bool:
    """按账号级并发上限（含 429 冷却窗口）与可选全局上限为任务预留执行槽位。"""
    global _ACTIVE_TOTAL
    max_global = global_concurrency()
    with _QUEUE_LOCK:
        if tkey in _ACTIVE_TASKS:
            return False
        if max_global is not None and _ACTIVE_TOTAL >= max_global:
            return False
        throttle = _QUEUE_THROTTLE.get(queue_key)
        if throttle and float(throttle.get('cooldown_until') or 0.0) > now:
            return False
        limit = _effective_queue_limit(queue_key)
        if _ACTIVE_BY_QUEUE.get(queue_key, 0) >= limit:
            return False
        _ACTIVE_TASKS.add(tkey)
        _ACTIVE_BY_QUEUE[queue_key] = _ACTIVE_BY_QUEUE.get(queue_key, 0) + 1
        _ACTIVE_TOTAL += 1
        return True


def _release_slot(queue_key: str, tkey: str) -> None:
    global _ACTIVE_TOTAL
    with _QUEUE_LOCK:
        if tkey not in _ACTIVE_TASKS:
            return
        _ACTIVE_TASKS.discard(tkey)
        current = _ACTIVE_BY_QUEUE.get(queue_key, 0)
        if current <= 1:
            _ACTIVE_BY_QUEUE.pop(queue_key, None)
        else:
            _ACTIVE_BY_QUEUE[queue_key] = current - 1
        _ACTIVE_TOTAL = max(0, _ACTIVE_TOTAL - 1)


def _claim_task(ontology_id: str, release_id: str, now: float) -> dict | None:
    with transport.lock(_lock_key(ontology_id, release_id)):
        task = load_task(ontology_id, release_id)
        if not task:
            return None
        status = task.get('status')
        if status in ('done', 'failed'):
            return None
        if status == 'running':
            started_at = float(task.get('started_at') or 0)
            if now - started_at < EXECUTION_TIMEOUT_SECONDS:
                return None
            # 执行超时：恢复为待重试
            task['status'] = 'pending'
        if float(task.get('next_retry_at') or 0) > now:
            return None
        task['status'] = 'running'
        task['started_at'] = now
        task['updated_at'] = now
        task['attempts'] = int(task.get('attempts') or 0) + 1
        save_task(task)
        return task


def _run_claimed_task(task: dict, queue_key: str, tkey: str) -> None:
    try:
        _execute_task(task, queue_key)
    finally:
        _release_slot(queue_key, tkey)
        notify()


def dispatch_pending_once(now: float | None = None, *, synchronous: bool = False) -> int:
    """按账号队列并发上限与全局上限调度待处理任务。

    后台循环调用时提交给有界线程池并发执行；``synchronous=True`` 供单测同步执行并等待返回。
    """
    current_time = time.time() if now is None else now
    dispatched = 0
    for raw in _iter_runnable_candidates(current_time):
        if _STOPPING:
            break
        ontology_id = raw['ontology_id']
        release_id = raw['release_id']
        tkey = task_key(ontology_id, release_id)
        queue_key = resolve_queue_key(raw.get('owner') or '')
        if not _reserve_slot(queue_key, tkey, current_time):
            continue
        task = _claim_task(ontology_id, release_id, current_time)
        if task is None:
            _release_slot(queue_key, tkey)
            continue
        dispatched += 1
        if synchronous:
            _run_claimed_task(task, queue_key, tkey)
        else:
            with _WORKER_LOCK:
                executor = _EXECUTOR
            if executor is not None:
                try:
                    executor.submit(_run_claimed_task, task, queue_key, tkey)
                except RuntimeError:
                    _release_slot(queue_key, tkey)
                    break
            else:
                worker = threading.Thread(
                    target=_run_claimed_task,
                    args=(task, queue_key, tkey),
                    name=f'hub-summary-{release_id[:8]}',
                    daemon=True,
                )
                worker.start()
    return dispatched


def process_pending_once(now: float | None = None) -> int:
    """同步扫描并执行一批可运行任务（主要用于测试与手动触发）。"""
    return dispatch_pending_once(now=now, synchronous=True)


def _execute_task(task: dict, queue_key: str = '') -> None:
    ontology_id = task['ontology_id']
    release_id = task['release_id']
    previous_release_id = task.get('previous_release_id')
    effective_queue = queue_key or resolve_queue_key(task.get('owner') or '')
    try:
        summary_text = generate_ai_summary(
            ontology_id,
            release_id,
            previous_release_id=previous_release_id,
            owner=task.get('owner') or '',
        )
        _push_hub_summary(
            ontology_id,
            release_id,
            summary_status='ready',
            summary_source='ai',
            summary_text=summary_text,
            only_if_pending=True,
        )
        _record_queue_success(effective_queue)
        with transport.lock(_lock_key(ontology_id, release_id)):
            current = load_task(ontology_id, release_id) or task
            current.update(status='done', updated_at=time.time(), last_error='')
            save_task(current)
    except Exception as exc:
        logger.warning('Failed to generate AI change summary for %s/%s: %s', ontology_id, release_id, exc)
        now = time.time()
        exhausted = False
        rate_limited = isinstance(exc, RateLimitedError)
        cooldown_until = _record_rate_limit(effective_queue, exc.retry_after, now) if rate_limited else 0.0
        with transport.lock(_lock_key(ontology_id, release_id)):
            current = load_task(ontology_id, release_id) or task
            attempts = int(current.get('attempts') or 1)
            max_attempts = int(current.get('max_attempts') or MAX_ATTEMPTS)
            current['last_error'] = str(exc)[:300]
            current['updated_at'] = now
            if attempts >= max_attempts:
                current['status'] = 'failed'
                exhausted = True
            else:
                table = RATE_LIMIT_BACKOFF_SECONDS if rate_limited else RETRY_BACKOFF_SECONDS
                backoff = table[min(attempts - 1, len(table) - 1)]
                current['status'] = 'pending'
                current['next_retry_at'] = max(now + backoff, cooldown_until)
            save_task(current)
        if exhausted:
            try:
                _push_hub_summary(
                    ontology_id,
                    release_id,
                    summary_status='failed',
                    summary_source='ai',
                    summary_text='',
                    only_if_pending=True,
                )
            except Exception:
                logger.warning('Failed to report failed summary state to Hub for %s/%s', ontology_id, release_id)


def _push_hub_summary(
    ontology_id: str,
    release_id: str,
    *,
    summary_status: str,
    summary_source: str | None = None,
    summary_text: str | None = None,
    only_if_pending: bool = True,
    token: str = '',
) -> dict:
    path = posixpath.join(
        '/api/package-metadata',
        transport.identifier(ontology_id),
        'changes',
        transport.identifier(release_id),
        'summary',
    )
    body = {
        'summary_status': summary_status,
        'only_if_pending': only_if_pending,
    }
    if summary_source is not None:
        body['summary_source'] = summary_source
    if summary_text is not None:
        body['summary_text'] = summary_text
    return transport.call('PUT', path, token=token, body=body)


def _download_service_package(ontology_id: str, release_id: str, dest: Path) -> Path:
    path = posixpath.join(
        '/api/package-metadata',
        transport.identifier(ontology_id),
        'releases',
        transport.identifier(release_id),
        'service-package',
    )
    return transport.call('GET', path, download=dest)


def _category_of(rel_path: str) -> str:
    if rel_path == 'manifest.yaml':
        return 'manifest'
    if rel_path == 'index.md':
        return 'index'
    head = rel_path.split('/', 1)[0]
    return head if head in CATEGORY_ORDER else 'other'


def _read_archive_files(zip_path: Path, ontology_id: str) -> dict[str, dict]:
    prefix = f'{ontology_id}/'
    files: dict[str, dict] = {}
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            rel = info.filename[len(prefix):]
            raw = archive.read(info)
            digest = hashlib.sha256(raw).hexdigest()
            is_text = PurePosixPath(rel).suffix.lower() in TEXT_SUFFIXES
            text = None
            if is_text and len(raw) <= MAX_FILE_BYTES:
                try:
                    text = raw.decode('utf-8')
                except UnicodeDecodeError:
                    text = None
            files[rel] = {
                'digest': digest,
                'size': len(raw),
                'category': _category_of(rel),
                'text': text,
            }
    return files


def build_diff_prompt(current_files: dict[str, dict], previous_files: dict[str, dict] | None) -> str:
    """根据本次与上一正式版的文件集合构建发送给大模型的差异摘要提示词。"""
    prev = previous_files or {}
    first_release = previous_files is None
    added, modified, deleted = [], [], []
    for path in sorted(set(current_files) | set(prev)):
        before = prev.get(path)
        after = current_files.get(path)
        if before is None:
            added.append(path)
        elif after is None:
            deleted.append(path)
        elif before['digest'] != after['digest']:
            modified.append(path)
    lines = [
        '发布类型：首次发布' if first_release else '发布类型：版本更新',
        f'文件变更统计：新增 {len(added)} 个、修改 {len(modified)} 个、删除 {len(deleted)} 个。',
    ]
    if added:
        lines.append('新增文件：' + '、'.join(added[:30]) + (f'（共 {len(added)} 个）' if len(added) > 30 else ''))
    if modified:
        lines.append('修改文件：' + '、'.join(modified[:30]) + (f'（共 {len(modified)} 个）' if len(modified) > 30 else ''))
    if deleted:
        lines.append('删除文件：' + '、'.join(deleted[:30]) + (f'（共 {len(deleted)} 个）' if len(deleted) > 30 else ''))

    lines.append('\n关键文件内容与差异节选：')
    budget = MAX_PROMPT_CHARS - sum(len(line) + 1 for line in lines)
    rank = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    changed = (
        [('modified', p) for p in modified]
        + [('added', p) for p in added]
        + [('deleted', p) for p in deleted]
    )
    def _sort_key(item):
        entry = current_files.get(item[1]) or prev.get(item[1]) or {}
        return rank.get(entry.get('category', 'other'), 99), item[1]

    changed.sort(key=_sort_key)

    for status, path in changed[:MAX_DIFF_FILES]:
        if budget <= 200:
            break
        before_text = (prev.get(path) or {}).get('text')
        after_text = (current_files.get(path) or {}).get('text')
        if status == 'modified' and before_text is not None and after_text is not None:
            snippet = ''.join(difflib.unified_diff(
                before_text.splitlines(keepends=True),
                after_text.splitlines(keepends=True),
                fromfile=f'previous/{path}',
                tofile=f'current/{path}',
                n=2,
            ))
        elif status == 'added' and after_text is not None:
            snippet = after_text[:1500]
        elif status == 'deleted' and before_text is not None:
            snippet = before_text[:800]
        else:
            snippet = '(非文本或超大文件)'
        snippet = snippet[:min(len(snippet), 2000, max(0, budget - 80))]
        block = f'### [{status}] {path}\n{snippet}\n'
        lines.append(block)
        budget -= len(block)

    return '\n'.join(lines)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _resolve_llm_config(owner: str = '') -> tuple[str, str, str, str]:
    """返回 (protocol, base_url, api_key, model)。优先 OpenAI 兼容（Jiuwen），其次 Anthropic（Claude）。"""
    from .engines import jiuwen as jiuwen_engine

    # 1. 尝试 Jiuwen（OpenAI 兼容）
    try:
        jcfg = jiuwen_engine.model_config(owner)
    except Exception:
        jcfg = {}
    if not jcfg.get('api_key') and owner:
        try:
            jcfg = jiuwen_engine.model_config('')
        except Exception:
            jcfg = {}
    if jcfg.get('base_url') and jcfg.get('api_key') and jcfg.get('model'):
        return 'openai', jcfg['base_url'].rstrip('/'), jcfg['api_key'], jcfg['model']

    # 2. 回退到 Claude（Anthropic 兼容）
    try:
        env = model_settings.session_env(owner)
    except Exception:
        env = model_settings.session_env('')
    base_url = (env.get('ANTHROPIC_BASE_URL') or os.environ.get('ANTHROPIC_BASE_URL') or '').strip().rstrip('/')
    api_key = (
        env.get('ANTHROPIC_API_KEY')
        or env.get('ANTHROPIC_AUTH_TOKEN')
        or os.environ.get('ANTHROPIC_API_KEY')
        or os.environ.get('ANTHROPIC_AUTH_TOKEN')
        or ''
    ).strip()
    model = (env.get('ANTHROPIC_MODEL') or os.environ.get('ANTHROPIC_MODEL') or '').strip()
    if base_url and api_key and model:
        return 'anthropic', base_url, api_key, model
    raise WorkspaceError('未配置可用于生成变更摘要的大模型接入参数', 503, 'llm_unconfigured')


def _call_llm(prompt: str, *, owner: str = '') -> str:
    protocol, base_url, api_key, model = _resolve_llm_config(owner)
    if protocol == 'openai':
        url = base_url if base_url.endswith('/chat/completions') else f'{base_url}/chat/completions'
        payload = {
            'model': model,
            'messages': [
                {'role': 'system', 'content': SYSTEM_PROMPT},
                {'role': 'user', 'content': prompt},
            ],
            'max_tokens': 800,
            'temperature': 0.2,
        }
        headers = {
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {api_key}',
        }
    else:
        url = base_url if base_url.endswith('/v1/messages') else f'{base_url}/v1/messages'
        payload = {
            'model': model,
            'system': SYSTEM_PROMPT,
            'messages': [{'role': 'user', 'content': prompt}],
            'max_tokens': 800,
            'temperature': 0.2,
        }
        headers = {
            'Content-Type': 'application/json',
            'x-api-key': api_key,
            'Authorization': f'Bearer {api_key}',
            'anthropic-version': '2023-06-01',
        }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers=headers,
        method='POST',
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=LLM_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read(1024 * 1024).decode('utf-8'))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            retry_after = None
            raw_header = exc.headers.get('Retry-After') if exc.headers else None
            if raw_header:
                try:
                    retry_after = float(raw_header)
                except ValueError:
                    retry_after = None
            raise RateLimitedError('摘要模型触发限流（HTTP 429）', retry_after=retry_after) from exc
        raise WorkspaceError(f'摘要模型调用失败（HTTP {exc.code}）', 502, 'llm_failed') from exc
    except (OSError, ValueError) as exc:
        raise WorkspaceError('摘要模型不可用', 503, 'llm_unavailable') from exc

    text = ''
    if protocol == 'openai':
        choices = data.get('choices') or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get('message') or {}
            text = str(msg.get('content') or '')
    else:
        blocks = data.get('content') or []
        text = '\n'.join(str(b.get('text') or '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text')
    text = ' '.join(line.strip() for line in text.splitlines() if line.strip()).strip()
    if not text:
        raise WorkspaceError('摘要模型返回为空', 502, 'llm_empty')
    return text[:SUMMARY_TEXT_MAX_CHARS]


def generate_ai_summary(
    ontology_id: str,
    release_id: str,
    *,
    previous_release_id: str | None = None,
    owner: str = '',
) -> str:
    """下载固定版本的知识包并调用大模型生成变更摘要文本。"""
    folder = Path(tempfile.mkdtemp(prefix='onto-hub-summary-'))
    try:
        current_zip = folder / 'current.zip'
        _download_service_package(ontology_id, release_id, current_zip)
        current_files = _read_archive_files(current_zip, ontology_id)
        previous_files = None
        if previous_release_id:
            previous_zip = folder / 'previous.zip'
            _download_service_package(ontology_id, previous_release_id, previous_zip)
            previous_files = _read_archive_files(previous_zip, ontology_id)
        prompt = build_diff_prompt(current_files, previous_files)
        return _call_llm(prompt, owner=owner)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
