"""三类对外知识包查询接口（包列表、版本列表、版本详情）的并发隔离与按凭证限流。

保护建模主服务不被外部高频 curl 查询打满默认线程池：
- 并发隔离：用独立信号量限制同时在途的对外查询转发数，超出等待预算返回 503；
- 按凭证/调用方限流：滑动窗口计数，单查询凭证默认每分钟 120 次（可通过环境变量调整），超限返回 429。
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import deque
from contextlib import contextmanager

from .workspace import WorkspaceError

DEFAULT_RATE_LIMIT_PER_MINUTE = 120
DEFAULT_RATE_WINDOW_SECONDS = 60.0
DEFAULT_MAX_CONCURRENT_QUERIES = 16
DEFAULT_ACQUIRE_TIMEOUT_SECONDS = 2.0
_MAX_BUCKETS = 4096

_LOCK = threading.Lock()
_BUCKETS: dict[str, deque[float]] = {}
_SEMAPHORE_LOCK = threading.Lock()
_SEMAPHORE: threading.BoundedSemaphore | None = None
_SEMAPHORE_LIMIT: int = 0


def _int_env(name: str, default: int, low: int = 1, high: int = 10000) -> int:
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(low, min(high, value))


def rate_limit_per_minute() -> int:
    return _int_env('ONTO_HUB_QUERY_RATE_LIMIT_PER_MINUTE', DEFAULT_RATE_LIMIT_PER_MINUTE, 1, 60000)


def max_concurrent_queries() -> int:
    return _int_env('ONTO_HUB_QUERY_MAX_CONCURRENCY', DEFAULT_MAX_CONCURRENT_QUERIES, 1, 256)


def _semaphore() -> threading.BoundedSemaphore:
    global _SEMAPHORE, _SEMAPHORE_LIMIT
    limit = max_concurrent_queries()
    with _SEMAPHORE_LOCK:
        if _SEMAPHORE is None or _SEMAPHORE_LIMIT != limit:
            _SEMAPHORE = threading.BoundedSemaphore(limit)
            _SEMAPHORE_LIMIT = limit
        return _SEMAPHORE


def _bucket_key(credential: str, client_host: str) -> str:
    if credential:
        # 仅按凭证 ID / 哈希分桶，不在内存保存明文凭证
        prefix = credential.split('.', 1)[0]
        digest = hashlib.sha256(credential.encode()).hexdigest()[:16]
        return f'cred:{prefix}:{digest}'
    return f'ip:{client_host or "unknown"}'


def check_rate_limit(credential: str, client_host: str = '', *, now: float | None = None) -> None:
    """检查单查询凭证的滑动窗口请求速率，超限抛出 429 WorkspaceError。"""
    limit = rate_limit_per_minute()
    current = time.monotonic() if now is None else now
    cutoff = current - DEFAULT_RATE_WINDOW_SECONDS
    key = _bucket_key(credential, client_host)
    with _LOCK:
        if len(_BUCKETS) >= _MAX_BUCKETS and key not in _BUCKETS:
            # 清理已过期空桶，避免长期运行内存增长
            expired = [k for k, q in _BUCKETS.items() if not q or q[-1] <= cutoff]
            for k in expired:
                _BUCKETS.pop(k, None)
        bucket = _BUCKETS.setdefault(key, deque())
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            raise WorkspaceError('查询请求过于频繁，请稍后重试', 429, 'query_rate_limited')
        bucket.append(current)


@contextmanager
def guard(credential: str, client_host: str = ''):
    """三类查询接口的限流 + 独立并发上限守卫。"""
    if credential:
        check_rate_limit(credential, client_host)
    sem = _semaphore()
    acquired = sem.acquire(timeout=DEFAULT_ACQUIRE_TIMEOUT_SECONDS)
    if not acquired:
        raise WorkspaceError('当前知识包查询并发较高，请稍后重试', 503, 'hub_query_busy')
    try:
        yield
    finally:
        sem.release()


def reset_state() -> None:
    """测试辅助：清空限流桶并重置信号量。"""
    global _SEMAPHORE, _SEMAPHORE_LIMIT
    with _LOCK:
        _BUCKETS.clear()
    with _SEMAPHORE_LOCK:
        _SEMAPHORE = None
        _SEMAPHORE_LIMIT = 0
