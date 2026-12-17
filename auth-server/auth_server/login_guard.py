# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Persistent, atomic password failure limits shared by local authentication workers."""
from __future__ import annotations

import hashlib
import math
import sqlite3
import time
from contextlib import contextmanager


class LoginRateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__('登录失败次数过多，请稍后再试')
        self.retry_after = max(1, retry_after)


class LoginGuard:
    def __init__(self, config):
        self.config = config
        self.path = config.data_dir / 'login-guard.sqlite'
        with self._connect() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS failures '
                         '(key TEXT PRIMARY KEY, times TEXT NOT NULL, locked REAL NOT NULL, touched REAL NOT NULL)')
        self.path.chmod(0o600)

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=15)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _key(kind, value):
        return kind + ':' + hashlib.sha256(value.encode()).hexdigest()

    def authenticate(self, store, username, password, address):
        # The write transaction includes authentication: concurrent failures cannot pass
        # the pre-check together, and success cannot clear a later failure.
        keys = [self._key('user', username), self._key('ip', address)]
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            now = time.time()
            records = []
            for key in keys:
                row = conn.execute('SELECT times, locked FROM failures WHERE key=?', (key,)).fetchone()
                times, locked = (row[0], row[1]) if row else ('', 0)
                failures = [float(value) for value in times.split(',') if value]
                failures = [value for value in failures if value > now - self.config.login_window_seconds]
                if locked and locked <= now:
                    failures = []
                if locked > now:
                    raise LoginRateLimited(math.ceil(locked - now))
                records.append((key, failures))
            user = store.authenticate(username, password)
            if user:
                conn.execute('DELETE FROM failures WHERE key=?', (keys[0],))
                return user
            # Expired rows are pruned by their newest failure, keeping arbitrary usernames bounded.
            cutoff = now - max(self.config.login_window_seconds, self.config.login_lockout_seconds)
            conn.execute('DELETE FROM failures WHERE locked<=? AND touched<?',
                         (now, cutoff))
            count = conn.execute('SELECT count(*) FROM failures').fetchone()[0]
            if count >= 16384:
                raise LoginRateLimited(self.config.login_lockout_seconds)
            retry = 0
            for key, failures in records:
                failures.append(now)
                locked = (now + self.config.login_lockout_seconds
                          if len(failures) >= self.config.login_max_failures else 0)
                times = ','.join(str(value) for value in sorted(failures, reverse=True)) + ','
                conn.execute('INSERT OR REPLACE INTO failures VALUES (?,?,?,?)', (key, times, locked, now))
                retry = max(retry, math.ceil(locked - now))
        if retry > 0:
            raise LoginRateLimited(retry)
        return None

    def reset(self, username):
        with self._connect() as conn:
            conn.execute('DELETE FROM failures WHERE key=?', (self._key('user', username),))
