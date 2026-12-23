"""Share case workers across rounds and give each ready round a turn."""
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass


@dataclass
class CaseGroup:
    waiting: deque[tuple[object, Future]]
    width: int
    work: Callable[[object], None]
    unsettled: Callable[[object], bool]
    running: int = 0
    interleave_group: str = ''


class CaseScheduler:
    def __init__(self, guard, limit):
        self.guard = guard
        self.limit = limit
        self.pool = ThreadPoolExecutor(max_workers=limit, thread_name_prefix='evaluation-case')
        self.groups = {}
        self.ready = deque()
        self.running = set()
        self.held = set()
        self.interleave_last = {}
        self.closed = False

    def restore(self, key, indexes):
        self.held.update((key, index) for index in indexes)

    def submit(self, key, indexes, width, work, unsettled, *, interleave_group=''):
        with self.guard:
            if self.closed:
                return []
            ordered = sorted(indexes, key=lambda index: (key, index) not in self.held)
            waiting = deque((index, Future()) for index in ordered)
            results = [result for _, result in waiting]
            if waiting:
                self.groups[key] = CaseGroup(waiting, width, work, unsettled, interleave_group=str(interleave_group or ''))
                self.ready.append(key)
                self.dispatch()
            return results

    def _eligible(self, key):
        group = self.groups[key]
        index = group.waiting[0][0]
        slot = (key, index)
        return group.running < group.width and (slot in self.held or len(self.running | self.held) < self.limit)

    def dispatch(self):
        if self.closed:
            return
        while self.ready and len(self.running) < self.limit:
            next_key = None
            deferred = None
            for _ in range(len(self.ready)):
                key = self.ready.popleft()
                group = self.groups[key]
                if not self._eligible(key):
                    self.ready.append(key)
                    continue
                ig = group.interleave_group
                if ig and self.interleave_last.get(ig) == key and any(
                    self.groups[other].interleave_group == ig and self._eligible(other)
                    for other in self.ready
                ):
                    # Let the paired arm take the next alternating turn (E-14).
                    self.ready.append(key)
                    deferred = key if deferred is None else deferred
                    continue
                next_key = key
                break
            if next_key is None and deferred is not None and deferred in self.ready:
                self.ready.remove(deferred)
                next_key = deferred
            if next_key is None:
                if not self.running and len(self.held) >= self.limit:
                    # Let the owners of unresolved submissions finish as interrupted, so they
                    # can reconcile them. Other rounds keep waiting for actual capacity.
                    for owner_key in {key for key, _ in self.held}:
                        self.cancel_pending(owner_key)
                return
            group = self.groups[next_key]
            index, result = group.waiting.popleft()
            group.running += 1
            if group.interleave_group:
                self.interleave_last[group.interleave_group] = next_key
            if group.waiting:
                self.ready.append(next_key)
            self.running.add((next_key, index))
            self.pool.submit(self.execute, next_key, index, group, result)

    def execute(self, key, index, group, result):
        error = None
        try:
            group.work(index)
        except BaseException as exc:
            error = exc
        with self.guard:
            slot = (key, index)
            try:
                if group.unsettled(index):
                    self.held.add(slot)
                else:
                    self.held.discard(slot)
            except BaseException as exc:
                # A failed read cannot confirm that the downstream work is gone.
                self.held.add(slot)
                error = error or exc
            self.running.remove(slot)
            group.running -= 1
            self.remove_finished(key, group)
            if error is None:
                result.set_result(None)
            else:
                result.set_exception(error)
            self.dispatch()

    def remove_finished(self, key, group):
        if not group.waiting and not group.running:
            del self.groups[key]

    def cancel_pending(self, key):
        with self.guard:
            group = self.groups.get(key)
            if group is None:
                return
            if group.waiting:
                self.ready.remove(key)
            while group.waiting:
                _, result = group.waiting.popleft()
                result.set_result(None)
            self.remove_finished(key, group)

    def settle(self, key, index):
        with self.guard:
            self.held.discard((key, index))
            self.dispatch()

    def status(self, key):
        group = self.groups.get(key)
        if not group or group.running or not group.waiting:
            return None
        if len(self.running | self.held) >= self.limit:
            return {'reason': 'case_capacity'}
        return None

    def capacity(self):
        return dict(in_flight=len(self.running | self.held), limit=self.limit,
                    waiting_tasks=sum(self.status(key) is not None for key in self.ready))

    def close(self):
        with self.guard:
            self.closed = True
            for key in list(self.groups):
                self.cancel_pending(key)
