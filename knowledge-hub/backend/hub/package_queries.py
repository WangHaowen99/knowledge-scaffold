"""Lock-free listing reads; each JSON is published by atomic replacement.

Concurrent deletion may remove a record before it is opened. Only that absence
is tolerated; unreadable or malformed records must not become empty results.
"""
import hashlib
import json
import os
import threading

from .package_changes import (build_change, previous_release, read_change, read_text_member,
                              release_dir, text_diff, validate_member_path)
from .package_contract import EVIDENCE_DECISIONS, PackageError
from .package_store import PackageStore, public
from .storage import identifier

# In-memory cache of committed publish-request records per store root.
# Keyed by resolved root path -> {'signature': tuple[tuple[str, int, int], ...], 'rows': tuple[dict, ...]}
# Re-statting the directory is O(N) stat calls (microseconds in page cache) and skips JSON reads when unchanged.
_COMMITTED_CACHE_LOCK = threading.Lock()
_COMMITTED_CACHE: dict[str, dict] = {}


def _directory_signature(directory):
    """Cheap snapshot of publish-requests/*.json names, mtime_ns and sizes."""
    entries = []
    try:
        for path in directory.glob('*.json'):
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            entries.append((path.name, stat.st_mtime_ns, stat.st_size))
    except FileNotFoundError:
        return ()
    entries.sort()
    return tuple(entries)


def read_record(path):
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if not isinstance(value, dict):
        raise ValueError('Invalid stored record')
    return value


def metadata(path):
    value = read_record(path)
    if value is None:
        return None
    if (not isinstance(value.get('ontology_id'), str)
            or value.get('state') not in ('active', 'deleted')
            or not isinstance(value.get('authorized_users'), dict)):
        raise ValueError('Invalid package metadata')
    return value



RECOMMENDED_DECISIONS = ('pass', 'approved', 'override')


def latest_gate(root, package_id, release_id):
    folder = root / 'packages' / package_id / 'evidence' / release_id
    try:
        revs = sorted(
            int(p.stem) for p in folder.iterdir()
            if p.is_file() and p.suffix == '.json' and p.stem.isdigit() and int(p.stem) >= 1
        )
    except OSError:
        return None
    if not revs:
        return None
    rev = revs[-1]
    try:
        data = json.loads((folder / f'{rev}.json').read_text())
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    gate = data.get('gate')
    decision = gate.get('decision') if isinstance(gate, dict) else None
    if decision not in EVIDENCE_DECISIONS:
        return None
    return {'decision': decision, 'evidence_revision': rev}


class PackageQueries:
    def __init__(self, store):
        self.store = PackageStore(store)
        self.root = store.root

    def owned(self, package_id, subject):
        value = metadata(self.store.root_of(package_id) / 'metadata.json')
        if value is None or subject not in value['authorized_users']:
            raise PackageError('not_found', 'Package not found', 404, 'authorization')
        if value['ontology_id'] != package_id:
            raise ValueError('Package metadata mismatch')
        if value['state'] == 'deleted':
            raise PackageError('package_deleted', 'Package has been deleted', 410)
        return value

    def _committed_records(self):
        requests_dir = self.root / 'publish-requests'
        cache_key = str(self.root.resolve())
        signature = _directory_signature(requests_dir)
        with _COMMITTED_CACHE_LOCK:
            cached = _COMMITTED_CACHE.get(cache_key)
            if cached is not None and cached['signature'] == signature:
                return cached['rows']
        rows = []
        for name, _, _ in signature:
            row = read_record(requests_dir / name)
            if row is None:
                continue
            if (not isinstance(row.get('ontology_id'), str)
                    or row.get('status') not in ('pending', 'uploaded', 'committing', 'committed', 'expired')):
                raise ValueError('Invalid publication record')
            if row['status'] != 'committed' or row.get('existing'):
                continue
            if row.get('kind') not in ('release', 'evaluation_snapshot'):
                raise ValueError('Invalid committed record')
            for key in ('release_id', 'committed_at', 'version'):
                if not isinstance(row.get(key), str):
                    raise ValueError('Invalid committed record')
            rows.append(row)
        frozen = tuple(rows)
        # Only cache if the directory did not change while we were reading it.
        if _directory_signature(requests_dir) == signature:
            with _COMMITTED_CACHE_LOCK:
                _COMMITTED_CACHE[cache_key] = {'signature': signature, 'rows': frozen}
        return frozen

    def committed(self, internal=False):
        for row in self._committed_records():
            yield dict(row) if internal else public(row)

    def packages(self, subject, offset=0, limit=20):
        visible = set()
        for path in (self.root / 'packages').glob('*/metadata.json'):
            meta = metadata(path)
            if meta is None:
                continue
            if meta['ontology_id'] != path.parent.name:
                raise ValueError('Package metadata mismatch')
            if meta['state'] == 'active' and subject in meta['authorized_users']:
                visible.add(meta['ontology_id'])
        latest = {}
        for row in self.committed():
            package_id = row['ontology_id']
            if package_id not in visible:
                continue
            rank = (row['kind'] == 'release', row['committed_at'], row['release_id'])
            if package_id not in latest or rank > latest[package_id][0]:
                latest[package_id] = (rank, row)
        rows = [dict(row, latest_release_version=row['version']) for _, row in latest.values()]
        rows.sort(key=lambda r: (r['committed_at'], r['ontology_id']), reverse=True)
        return self.store.page(rows, offset, limit)

    def listing(self, package_id, subject, kind='release', offset=0, limit=20):
        self.owned(package_id, subject)
        rows = [row for row in self.committed()
                if row['ontology_id'] == package_id and row['kind'] == kind]
        # Deletion writes its tombstone before removing the publication records.
        self.owned(package_id, subject)
        rows.sort(key=lambda r: (r['committed_at'], r['release_id']), reverse=True)
        page = self.store.page(rows, offset, limit)
        items = []
        for row in page['items']:
            gate = latest_gate(self.root, package_id, row['release_id'])
            items.append(dict(row, gate=gate) if gate is not None else row)
        page['items'] = items
        return page

    def recommended_release(self, package_id):
        rows = [row for row in self.committed()
                if row['ontology_id'] == package_id and row['kind'] == 'release']
        rows.sort(key=lambda r: (r['committed_at'], r['release_id']), reverse=True)
        for row in rows:
            gate = latest_gate(self.root, package_id, row['release_id'])
            if gate and gate['decision'] in RECOMMENDED_DECISIONS:
                return row['release_id'], gate['decision'] == 'override'
        return None, False

    def summary(self, package_id, subject):
        rows = self.listing(package_id, subject)['items']
        if not rows:
            rows = self.listing(package_id, subject, 'evaluation_snapshot')['items']
        if not rows:
            raise PackageError('not_found', 'Package not found', 404)
        return rows[0]

    def release(self, package_id, release_id, subject):
        self.owned(package_id, subject)
        identifier(release_id)
        result = None
        for row in self.committed():
            if row['ontology_id'] == package_id and row['release_id'] == release_id:
                result = row
                break
        self.owned(package_id, subject)
        if result is None:
            raise PackageError('not_found', 'Version not found', 404)
        return result

    def download(self, package_id, release_id, subject):
        receipt = self.release(package_id, release_id, subject)
        path = self.store.archived(receipt) / 'package.zip'
        try:
            handle = path.open('rb')
        except FileNotFoundError as exc:
            self.owned(package_id, subject)
            raise PackageError('archive_integrity', 'Archive integrity failure', 503, 'download') from exc
        try:
            actual = hashlib.file_digest(handle, 'sha256').hexdigest()
            if actual != receipt['package_digest'] or os.fstat(handle.fileno()).st_size != receipt['size']:
                raise PackageError('archive_integrity', 'Archive integrity failure', 503, 'download')
            self.owned(package_id, subject)
            handle.seek(0)
            return receipt, handle
        except BaseException:
            handle.close()
            raise

    def _release_rows(self, package_id):
        return [row for row in self.committed(internal=True)
                if row['ontology_id'] == package_id and row['kind'] == 'release']

    def _change_data(self, row, rows):
        previous = previous_release(row, rows)
        stored = read_change(self.store.io, row)
        if stored is not None:
            change, _ = stored
            expected_id = previous['release_id'] if previous else None
            expected_digest = previous['package_digest'] if previous else None
            if (change.get('previous_release_id') != expected_id
                    or change.get('previous_package_digest') != expected_digest):
                raise ValueError('Stored change predecessor mismatch')
            return previous, stored
        # Legacy backfill never writes from a lock-free HTTP query.
        return previous, build_change(self.store.io, row, previous)

    @staticmethod
    def _release_reference(row, fallback_id=None, fallback_digest=None):
        if row is None:
            if not fallback_id:
                return None
            return dict(version=None, release_id=fallback_id, package_digest=fallback_digest,
                        published_at=None, publisher=None)
        return dict(version=row['version'], release_id=row['release_id'],
                    package_digest=row['package_digest'], published_at=row['committed_at'],
                    publisher=row.get('creator'))

    @staticmethod
    def _change_item(row, change, previous=None, base=None):
        keys = ('ontology_id', 'release_id', 'name', 'filename', 'version', 'kind',
                'source_service', 'change_type', 'base_release_id', 'base_digest',
                'package_digest', 'size', 'committed_at')
        item = {key: row[key] for key in keys if key in row and row[key] is not None}
        item.update(
            published_at=row['committed_at'],
            publisher=row.get('creator'),
            previous_release_id=change['previous_release_id'],
            previous_version=change['previous_version'],
            previous=PackageQueries._release_reference(previous),
            base=PackageQueries._release_reference(base, row.get('base_release_id'), row.get('base_digest')),
            summary_text=change['summary_text'],
            summary_source=change.get('summary_source', 'rule'),
            summary_status=change.get('summary_status', 'ready'),
            summary=change['summary'],
            summary_points=change['summary_points'],
            iteration_commits=change.get('iteration_commits') or [],
        )
        return item

    def change_listing(self, package_id, subject, offset=0, limit=20):
        self.owned(package_id, subject)
        rows = self._release_rows(package_id)
        rows.sort(key=lambda row: (row['committed_at'], row['release_id']), reverse=True)
        selected = []
        for row in rows[offset:offset + limit]:
            previous, (change, _) = self._change_data(row, rows)
            base = next((candidate for candidate in rows
                         if row.get('base_release_id') and candidate['release_id'] == row['base_release_id']), None)
            item = self._change_item(row, change, previous, base)
            if len(json.dumps(selected + [item]).encode()) > 60000:
                break
            selected.append(item)
        self.owned(package_id, subject)
        return dict(items=selected, total=len(rows), offset=offset, limit=limit,
                    next_offset=offset + len(selected) if offset + len(selected) < len(rows) else None)

    def _release_change(self, package_id, release_id, subject):
        self.owned(package_id, subject)
        rows = self._release_rows(package_id)
        row = next((candidate for candidate in rows if candidate['release_id'] == release_id), None)
        if row is None:
            raise PackageError('not_found', 'Version not found', 404)
        previous, (change, files) = self._change_data(row, rows)
        self.owned(package_id, subject)
        return row, previous, change, files, rows

    def change_release(self, package_id, release_id, subject):
        row, previous, change, _, rows = self._release_change(package_id, release_id, subject)
        base = next((candidate for candidate in rows
                     if row.get('base_release_id') and candidate['release_id'] == row['base_release_id']), None)
        return self._change_item(row, change, previous, base)

    def change_files(self, package_id, release_id, subject, status=None, category=None,
                     query='', offset=0, limit=20):
        _, _, change, files, _ = self._release_change(package_id, release_id, subject)
        rows = [item for item in files['items'] if item['status'] != 'unchanged']
        if status:
            rows = [item for item in rows if item['status'] == status]
        if category:
            rows = [item for item in rows if item['category'] == category]
        needle = query.strip().casefold()
        if needle:
            rows = [item for item in rows if needle in item['path'].casefold()]
        return dict(ontology_id=package_id, release_id=release_id,
                    previous_release_id=change['previous_release_id'],
                    summary_text=change['summary_text'], **self.store.page(rows, offset, limit))

    def release_files(self, package_id, release_id, subject, category=None, query='', offset=0, limit=20):
        _, _, _, files, _ = self._release_change(package_id, release_id, subject)
        rows = [item for item in files['items'] if item['after'] is not None]
        if category:
            rows = [item for item in rows if item['category'] == category]
        needle = query.strip().casefold()
        if needle:
            rows = [item for item in rows if needle in item['path'].casefold()]
        return dict(ontology_id=package_id, release_id=release_id, **self.store.page(rows, offset, limit))

    def change_file(self, package_id, release_id, subject, path):
        validate_member_path(path)
        row, previous, _, files, _ = self._release_change(package_id, release_id, subject)
        item = next((candidate for candidate in files['items'] if candidate['path'] == path), None)
        if item is None:
            raise PackageError('not_found', 'Package file not found', 404)
        before = after = None
        if item['before'] is not None:
            value = read_text_member(release_dir(self.store.io, previous) / 'package.zip', package_id, path)
            before = {**item['before'], **value}
        if item['after'] is not None:
            value = read_text_member(release_dir(self.store.io, row) / 'package.zip', package_id, path)
            after = {**item['after'], **value}
        diff = ({'content': None, 'truncated': False} if before is None or after is None else
                text_diff(before, after, f"previous/{path}", f"current/{path}"))
        return dict(ontology_id=package_id, release_id=release_id,
                    previous_release_id=previous['release_id'] if previous else None,
                    path=path, category=item['category'], status=item['status'],
                    before=before, after=after, diff=diff)
