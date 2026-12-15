"""Who may see and handle runs built from consumer feedback: whoever Hub lets read the package.

Feedback belongs to a package, not to one evaluation user, so there is no separate owner list: each check asks
Hub with the caller's own login. Answers are cached per caller and package for a minute.

Feedback names a package by ID only, so the package name shown on pages is the one Hub returned to such a check.
"""
from concurrent.futures import Future
import threading
import time
from urllib.parse import quote

from ..core import Failure

CACHE_SECONDS = 60


class PackageAccess:
    def __init__(self, packages, clock=time.monotonic):
        self.packages, self.clock = packages, clock
        self.cache, self.lock = {}, threading.Lock()
        self.pending = {}
        # Package names Hub reported to callers who may read the package; shown only after the same check passes.
        self.names = {}

    def visible(self, subject, token, ontology_id):
        key, now = (subject, ontology_id), self.clock()
        with self.lock:
            found = self.cache.get(key)
            if found and now - found[0] < CACHE_SECONDS:
                return found[1]
            pending = self.pending.get(key)
            leader = pending is None
            if leader:
                pending = self.pending[key] = Future()
        if not leader:
            return pending.result()
        try:
            result = self._query(token, ontology_id)
        except BaseException as exc:
            with self.lock:
                del self.pending[key]
                pending.set_exception(exc)
            raise
        with self.lock:
            self.cache[key] = (now, result)
            del self.pending[key]
            pending.set_result(result)
        return result

    def _query(self, token, ontology_id):
        try:
            summary = self.packages.call('GET', f"/api/packages/{quote(ontology_id, safe='')}", token)
            name = summary.get('name') if isinstance(summary, dict) else None
            if isinstance(name, str) and name.strip():
                with self.lock:
                    self.names[ontology_id] = name.strip()[:200]
        except Failure as exc:
            if exc.status not in (403, 404, 410):
                raise
            return False
        return True

    def require(self, subject, token, ontology_id):
        """Not visible reads as not found, so callers cannot tell whether a package has feedback."""
        if not ontology_id or not self.visible(subject, token, ontology_id):
            raise Failure('not_found', '记录不存在或无权访问', 404)
