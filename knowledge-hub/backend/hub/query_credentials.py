"""Revocable credentials for the three published-package queries."""
import hashlib
import hmac
import json
import re
import secrets
import time
from uuid import uuid4

from .package_contract import PackageError
from .storage import sync_dir, write_json


QUERY_CREDENTIALS_DIR = '.query-credentials'
QUERY_CREDENTIAL_PREFIX = 'hubq_'
SECONDS_PER_DAY = 86_400
MAX_ACTIVE_CREDENTIALS_PER_ACCOUNT = 3
# Earlier records relied on upstream account state for revocation.
_RECORD_VERSION = 2
_CREDENTIAL_ID = re.compile(r'[0-9a-f]{32}')
_TOKEN = re.compile(QUERY_CREDENTIAL_PREFIX + r'([0-9a-f]{32})\.[A-Za-z0-9_-]{43}')


def invalid_credential():
    return PackageError('invalid_query_credential', 'Query credential is invalid or expired', 401, 'authorization')


def _read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None


def _summary(record):
    return {key: record[key] for key in ('id', 'created_at', 'expires_at')}


def _is_active(record, now):
    if not record or record.get('version') != _RECORD_VERSION:
        return False
    expires_at = record['expires_at']
    return expires_at is None or expires_at > now


class QueryCredentials:
    def __init__(self, store):
        self.store = store
        self.root = store.root / QUERY_CREDENTIALS_DIR

    def active(self, subject):
        now = time.time()
        items = []
        for path in self.root.glob('*.json'):
            record = _read(path)
            if _is_active(record, now) and record['subject'] == subject:
                items.append(_summary(record))
        return sorted(items, key=lambda item: (item['created_at'], item['id']), reverse=True)

    def issue(self, actor, ttl_days):
        with self.store.lock():
            if len(self.active(actor.subject)) >= MAX_ACTIVE_CREDENTIALS_PER_ACCOUNT:
                raise PackageError(
                    'query_credential_exists',
                    f'Account already has {MAX_ACTIVE_CREDENTIALS_PER_ACCOUNT} active query credentials',
                    409,
                    'authorization',
                )
            credential_id = uuid4().hex
            token = f'{QUERY_CREDENTIAL_PREFIX}{credential_id}.{secrets.token_urlsafe(32)}'
            now = int(time.time())
            expires_at = now + ttl_days * SECONDS_PER_DAY if ttl_days is not None else None
            record = dict(version=_RECORD_VERSION, id=credential_id, subject=actor.subject, sub=actor.sub,
                          digest=hashlib.sha256(token.encode()).hexdigest(),
                          created_at=now, expires_at=expires_at)
            write_json(self.root / f'{credential_id}.json', record)
        return {**_summary(record), 'token': token}

    def verify(self, token):
        match = _TOKEN.fullmatch(token)
        if not match:
            raise invalid_credential()
        path = self.root / f'{match[1]}.json'
        record = _read(path)
        if (not _is_active(record, time.time())
                or not hmac.compare_digest(record['digest'], hashlib.sha256(token.encode()).hexdigest())):
            raise invalid_credential()
        return record

    def revoke(self, credential_id, actor):
        if not _CREDENTIAL_ID.fullmatch(credential_id):
            raise PackageError('not_found', 'Query credential not found', 404, 'authorization')
        path = self.root / f'{credential_id}.json'
        with self.store.lock():
            record = _read(path)
            if record:
                if record['subject'] != actor.subject:
                    raise PackageError('not_found', 'Query credential not found', 404, 'authorization')
                path.unlink()
            if self.root.exists():
                sync_dir(self.root)
        return {'id': credential_id, 'revoked': True}

    def prune(self):
        """Remove inactive records and keep at most MAX_ACTIVE_CREDENTIALS_PER_ACCOUNT newest per account.

        Caller holds the store lock.
        """
        now = time.time()
        active_by_subject = {}
        remove = []
        for path in self.root.glob('*.json'):
            record = _read(path)
            if not _is_active(record, now):
                remove.append(path)
                continue
            subject = record['subject']
            order = (record['created_at'], path.stat().st_mtime_ns, record['id'])
            active_by_subject.setdefault(subject, []).append((order, path))
        for entries in active_by_subject.values():
            entries.sort(key=lambda item: item[0], reverse=True)
            for _, extra_path in entries[MAX_ACTIVE_CREDENTIALS_PER_ACCOUNT:]:
                remove.append(extra_path)
        for path in remove:
            path.unlink(missing_ok=True)
        if remove:
            sync_dir(self.root)
