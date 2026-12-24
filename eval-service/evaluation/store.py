"""Serialized SQLite mutations and encrypted secrets; no user tokens on disk."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from cryptography.fernet import Fernet
from .core import Failure, canonical, digest

# Owner keys of runs built from consumer feedback; their questions, answers and user suggestions are consumer
# users' content and are kept encrypted, unlike the definitions users enter into the evaluation service itself.
FEEDBACK_OWNER = 'feedback-'
GATE_OWNER = 'gate-'
SEALED = ('cases', 'feedback')


def gate_owner(ontology_id):
    return GATE_OWNER + hashlib.sha256(str(ontology_id).encode()).hexdigest()[:32]


class Store:
    def __init__(self, root, encryption_key=''):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.cipher = Fernet(encryption_key.encode()) if encryption_key else None  # NOSONAR(S4787)
        self.db = sqlite3.connect(self.root / 'evaluation.sqlite', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS records(
          id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL,
          revision INTEGER NOT NULL, body TEXT NOT NULL, updated REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS records_owner ON records(owner,kind,updated);
        CREATE TABLE IF NOT EXISTS requests(
          owner TEXT, operation TEXT, request_id TEXT, digest TEXT, record_id TEXT,
          PRIMARY KEY(owner,operation,request_id));
        CREATE TABLE IF NOT EXISTS tombstones(id TEXT PRIMARY KEY, deleted REAL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, body TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS artifacts(
          run_id TEXT NOT NULL, owner TEXT NOT NULL, name TEXT NOT NULL,
          revision INTEGER NOT NULL, body TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(run_id,name));
        CREATE TABLE IF NOT EXISTS notifications(
          id TEXT PRIMARY KEY, run_id TEXT NOT NULL, owner TEXT NOT NULL, sequence INTEGER NOT NULL,
          body TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL, next_attempt REAL NOT NULL,
          last_error TEXT, created REAL NOT NULL, delivered REAL);
        CREATE INDEX IF NOT EXISTS notifications_due ON notifications(status,next_attempt);
        CREATE INDEX IF NOT EXISTS notifications_run ON notifications(run_id,sequence);
        CREATE TABLE IF NOT EXISTS delegations(
          key TEXT PRIMARY KEY, owner TEXT NOT NULL, ontology_id TEXT NOT NULL,
          created REAL NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS delegation_logins(
          key TEXT PRIMARY KEY, login TEXT NOT NULL, renewed REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS evidence(
          run_id TEXT NOT NULL, owner TEXT NOT NULL, case_index INTEGER NOT NULL,
          body TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(run_id,case_index));
        CREATE TABLE IF NOT EXISTS optimizations(
          run_id TEXT PRIMARY KEY, owner TEXT NOT NULL, body TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS feedback_signals(
          signal_id TEXT PRIMARY KEY, actor_key TEXT NOT NULL, signal_type TEXT NOT NULL,
          signal_seq INTEGER NOT NULL DEFAULT 0, detected_by TEXT, vote TEXT, run_key TEXT,
          ontology_id TEXT, package_version TEXT, question_fingerprint TEXT, level TEXT,
          processing_status TEXT NOT NULL, status_reason TEXT, cluster_id TEXT, payload_hash TEXT NOT NULL,
          body TEXT, derived TEXT, received REAL NOT NULL, updated REAL NOT NULL, purge_after REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS feedback_signals_status ON feedback_signals(processing_status,received);
        CREATE INDEX IF NOT EXISTS feedback_signals_package ON feedback_signals(ontology_id,package_version,cluster_id);
        CREATE INDEX IF NOT EXISTS feedback_signals_run ON feedback_signals(run_key);
        CREATE INDEX IF NOT EXISTS feedback_signals_purge ON feedback_signals(purge_after);
        CREATE TABLE IF NOT EXISTS feedback_votes(
          run_key TEXT PRIMARY KEY, actor_key TEXT NOT NULL, latest_seq INTEGER NOT NULL, vote TEXT NOT NULL,
          reason_category TEXT, signal_id TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS feedback_clusters(
          cluster_id TEXT PRIMARY KEY, ontology_id TEXT NOT NULL, package_version TEXT NOT NULL,
          cluster_kind TEXT NOT NULL, fingerprint TEXT NOT NULL, level TEXT NOT NULL, status TEXT NOT NULL,
          status_reason TEXT, run_id TEXT, distinct_users INTEGER NOT NULL DEFAULT 0,
          downvotes INTEGER NOT NULL DEFAULT 0, upvotes INTEGER NOT NULL DEFAULT 0, error_count INTEGER NOT NULL DEFAULT 0,
          suggestion_count INTEGER NOT NULL DEFAULT 0, has_expected_answer INTEGER NOT NULL DEFAULT 0,
          priority_score INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL,
          first_signal REAL NOT NULL, latest_signal REAL NOT NULL, updated REAL NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS feedback_clusters_fp ON feedback_clusters(ontology_id,package_version,cluster_kind,fingerprint);
        CREATE INDEX IF NOT EXISTS feedback_clusters_status ON feedback_clusters(ontology_id,package_version,status);
        CREATE TABLE IF NOT EXISTS eval_set_revisions(
          eval_set_id TEXT NOT NULL, revision INTEGER NOT NULL, owner TEXT NOT NULL,
          digest TEXT NOT NULL, body TEXT NOT NULL, created_by TEXT NOT NULL, created REAL NOT NULL,
          PRIMARY KEY(eval_set_id,revision));
        CREATE TABLE IF NOT EXISTS trials(
          run_id TEXT NOT NULL, case_index INTEGER NOT NULL, trial INTEGER NOT NULL,
          case_id TEXT, status TEXT NOT NULL, remote_id TEXT, remote_settled INTEGER NOT NULL DEFAULT 0,
          category TEXT, verdict TEXT, judgement TEXT, failure_class TEXT,
          duration_ms INTEGER, tool_names TEXT, answer_digest TEXT, answer TEXT,
          created REAL NOT NULL, updated REAL NOT NULL,
          PRIMARY KEY(run_id,case_index,trial));
        CREATE INDEX IF NOT EXISTS trials_run ON trials(run_id,case_index);
        CREATE TABLE IF NOT EXISTS case_stats(
          ontology_id TEXT NOT NULL, eval_set_id TEXT NOT NULL, case_id TEXT NOT NULL,
          env_key TEXT NOT NULL, passes INTEGER NOT NULL DEFAULT 0, trials INTEGER NOT NULL DEFAULT 0,
          updated REAL NOT NULL,
          PRIMARY KEY(ontology_id,eval_set_id,case_id,env_key));
        CREATE TABLE IF NOT EXISTS suggestion_items(
          item_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, owner TEXT NOT NULL, ontology_id TEXT NOT NULL,
          pattern_id TEXT, category TEXT NOT NULL, case_ids TEXT NOT NULL, targets TEXT NOT NULL,
          evidence TEXT NOT NULL, suggestion TEXT NOT NULL, overfit_flags TEXT NOT NULL,
          status TEXT NOT NULL, disposition TEXT, candidate_id TEXT,
          created REAL NOT NULL, updated REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS suggestion_items_run ON suggestion_items(run_id);
        CREATE INDEX IF NOT EXISTS suggestion_items_pkg ON suggestion_items(ontology_id,status);
        CREATE TABLE IF NOT EXISTS failure_patterns(
          pattern_id TEXT PRIMARY KEY, owner TEXT NOT NULL, ontology_id TEXT NOT NULL,
          name TEXT NOT NULL, scope TEXT NOT NULL, category TEXT NOT NULL, status TEXT NOT NULL,
          rejected_streak INTEGER NOT NULL DEFAULT 0, content TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
          created_by TEXT NOT NULL, confirmed_by TEXT, created REAL NOT NULL, updated REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS failure_patterns_pkg ON failure_patterns(ontology_id,status);
        CREATE TABLE IF NOT EXISTS pattern_cases(
          pattern_id TEXT NOT NULL, case_id TEXT NOT NULL, batch INTEGER NOT NULL DEFAULT 1,
          split TEXT NOT NULL, frozen INTEGER NOT NULL DEFAULT 0, reproduction TEXT,
          PRIMARY KEY(pattern_id,case_id));
        CREATE TABLE IF NOT EXISTS verification_plans(
          plan_id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, subject_id TEXT NOT NULL,
          digest TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS verification_plans_subject ON verification_plans(kind,subject_id);
        CREATE TABLE IF NOT EXISTS lessons(
          lesson_id TEXT PRIMARY KEY, owner TEXT NOT NULL, ontology_id TEXT NOT NULL,
          pattern_id TEXT NOT NULL, candidate_id TEXT NOT NULL, outcome TEXT NOT NULL,
          summary TEXT NOT NULL, rule_lesson TEXT NOT NULL, boundary TEXT NOT NULL,
          blocked_digest TEXT, status TEXT NOT NULL, reviewed_by TEXT,
          created REAL NOT NULL, updated REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS lessons_pattern ON lessons(pattern_id,status);
        ''')
        cols = {row['name'] for row in self.db.execute('PRAGMA table_info(delegations)').fetchall()}
        if 'auto_adopt' not in cols:
            self.db.execute('ALTER TABLE delegations ADD COLUMN auto_adopt INTEGER NOT NULL DEFAULT 0')
        self.db.commit()

    def close(self):
        """Close under the lock: a background job still running then gets an error, never a half-closed connection."""
        with self.lock:
            self.db.close()

    def setting(self, key):
        """Service-wide settings, not owned by any user."""
        with self.lock:
            row = self.db.execute('SELECT body FROM settings WHERE key=?', (key,)).fetchone()
            return json.loads(row['body']) if row else None

    def put_setting(self, key, body):
        with self.transaction():
            if body is None:
                self.db.execute('DELETE FROM settings WHERE key=?', (key,))
            else:
                self.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?,?)', (key, canonical(body), time.time()))

    def delete_setting(self, key):
        self.put_setting(key, None)

    @contextmanager
    def transaction(self):
        with self.lock:
            try:
                self.db.execute('BEGIN IMMEDIATE')
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def encrypt(self, value):
        if not self.cipher:
            raise Failure('encryption_unconfigured', '请配置评测凭据加密密钥', 503, 'configuration')
        return self.cipher.encrypt(canonical(value).encode()).decode()

    def decrypt(self, value):
        if not self.cipher:
            raise Failure('encryption_unconfigured', '评测凭据加密密钥不可用', 503, 'configuration')
        return json.loads(self.cipher.decrypt(value.encode()))

    def pack(self, owner, body):
        if owner.startswith(FEEDBACK_OWNER) and any(key in body for key in SEALED):
            sealed = {key: body[key] for key in SEALED if key in body}
            body = {key: value for key, value in body.items() if key not in SEALED}
            body['sealed'] = self.encrypt(sealed)
        return canonical(body)

    def unpack(self, owner, text):
        body = json.loads(text)
        if owner.startswith(FEEDBACK_OWNER) and 'sealed' in body:
            body.update(self.decrypt(body.pop('sealed')))
        return body

    def put_delegation(self, key, owner, ontology_id, expires, login=None, auto_adopt=False):
        now = time.time()
        with self.transaction():
            self._purge_delegations(now)
            self.db.execute(
                'INSERT OR REPLACE INTO delegations(key,owner,ontology_id,created,expires,auto_adopt) VALUES(?,?,?,?,?,?)',
                (key, owner, ontology_id, now, expires, 1 if auto_adopt else 0),
            )
            if login:
                self.db.execute('INSERT OR REPLACE INTO delegation_logins VALUES(?,?,?)', (key, self.encrypt(login), now))

    def delegation(self, key):
        with self.lock:
            row = self.db.execute('SELECT * FROM delegations WHERE key=?', (key,)).fetchone()
        return dict(row) if row else None

    def extend_delegation(self, key, expires):
        with self.transaction():
            self.db.execute('UPDATE delegations SET expires=? WHERE key=?', (expires, key))

    def drop_delegation(self, key):
        with self.transaction():
            self.db.execute('DELETE FROM delegations WHERE key=?', (key,))
            self.db.execute('DELETE FROM delegation_logins WHERE key=?', (key,))

    def _purge_delegations(self, now):
        self.db.execute('DELETE FROM delegation_logins WHERE key IN (SELECT key FROM delegations WHERE expires<=?)', (now,))
        self.db.execute('DELETE FROM delegations WHERE expires<=?', (now,))
        # 没有委托的登录不再有用处
        self.db.execute('DELETE FROM delegation_logins WHERE key NOT IN (SELECT key FROM delegations)')

    def purge_delegations(self, now):
        with self.transaction():
            self._purge_delegations(now)

    def delegation_login(self, key):
        """The delegation's refresh token, decrypted; None when it has none."""
        with self.lock:
            row = self.db.execute('SELECT login FROM delegation_logins WHERE key=?', (key,)).fetchone()
        return self.decrypt(row['login']) if row else None

    def put_login(self, key, login):
        with self.transaction():
            if self.db.execute('SELECT 1 FROM delegations WHERE key=?', (key,)).fetchone():
                self.db.execute('INSERT OR REPLACE INTO delegation_logins VALUES(?,?,?)', (key, self.encrypt(login), time.time()))

    def drop_login(self, key):
        with self.transaction():
            self.db.execute('DELETE FROM delegation_logins WHERE key=?', (key,))

    def logins(self):
        """(key, decrypted refresh token, last renewal) of every stored login."""
        with self.lock:
            rows = self.db.execute('SELECT key, login, renewed FROM delegation_logins').fetchall()
        return [(row['key'], self.decrypt(row['login']), row['renewed']) for row in rows]

    def lookup_request(self, owner, kind, request_id, identity):
        with self.lock:
            row = self.db.execute('SELECT * FROM requests WHERE owner=? AND operation=? AND request_id=?',
                                  (owner, kind, request_id)).fetchone()
            if row:
                if row['digest'] != digest(identity):
                    raise Failure('request_conflict', '同一请求标识对应不同输入', 409)
                return self.get(owner, row['record_id'], kind)
        return None

    def create(self, owner, kind, body, request_id=None, identity=None):
        with self.transaction():
            if kind == 'mapping-drafts' and body.get('data_source_id'):
                source = self.get(owner, body['data_source_id'], 'data-sources')
                if source['revision'] != body.get('data_source_revision', source['revision']):
                    raise Failure('target_changed', '数据源已变化，请刷新后重新生成。', 409)
            if kind == 'mapping-drafts' and body.get('draft_key'):
                existing = self.db.execute("SELECT id FROM records WHERE owner=? AND kind=? AND json_extract(body,'$.draft_key')=?",
                                           (owner, kind, body['draft_key'])).fetchone()
                if existing:
                    draft = self.get(owner, existing['id'], kind)
                    if draft.get('creation_digest') != body['creation_digest']:
                        raise Failure('draft_conflict', '此目标已有草稿，请继续编辑或先放弃原草稿', 409)
                    return draft
            if request_id:
                row = self.db.execute('SELECT * FROM requests WHERE owner=? AND operation=? AND request_id=?',
                                      (owner, kind, request_id)).fetchone()
                if row:
                    if row['digest'] != digest(identity if identity is not None else body):
                        raise Failure('request_conflict', '同一请求标识对应不同输入', 409)
                    return self.get(owner, row['record_id'], kind)
            if kind == 'mapping-drafts' and body.get('family_name'):
                normalized = body['family_name'].strip().casefold()
                family_id = body.get('family_id')
                if family_id:
                    family = self.get(owner, family_id, 'mapping-families')
                    if self.db.execute("SELECT 1 FROM records WHERE owner=? AND kind='mapping-drafts' "
                                       "AND json_extract(body,'$.family_id')=?", (owner, family_id)).fetchone():
                        raise Failure('draft_conflict', '已有未发布修改，请刷新后继续编辑。', 409)
                    if (family['ontology_id'] != body['package_ref']['ontology_id'] or family['mode'] != body['mode']
                            or normalized != family['normalized_name']):
                        raise Failure('family_conflict', '请选择同一知识包和查询协议', 409)
                else:
                    if self.db.execute("SELECT 1 FROM records WHERE owner=? AND kind='mapping-families' "
                                       "AND json_extract(body,'$.normalized_name')=?", (owner, normalized)).fetchone():
                        raise Failure('name_conflict', 'Mapping 名称已存在，请更换名称', 409)
                    family_id = uuid.uuid4().hex
                    family = dict(name=body['family_name'], normalized_name=normalized, description=body['description'],
                                  mode=body['mode'], ontology_id=body['package_ref']['ontology_id'])
                    self.db.execute('INSERT INTO records VALUES(?,?,?,?,?,?)',
                                    (family_id, owner, 'mapping-families', 1, self.pack(owner, family), time.time()))
                family = {key: value for key, value in family.items() if key not in ('id', 'revision')}
                body = dict(body, family_id=family_id)
                self.db.execute('UPDATE records SET body=?,updated=? WHERE id=? AND owner=?',
                                (self.pack(owner, dict(family, data_source_id=body['data_source_id'],
                                  package_ref=body['package_ref'])), time.time(), family_id, owner))
            rid = uuid.uuid4().hex
            self.db.execute('INSERT INTO records VALUES(?,?,?,?,?,?)',
                            (rid, owner, kind, 1, self.pack(owner, body), time.time()))
            if request_id:
                self.db.execute('INSERT INTO requests VALUES(?,?,?,?,?)',
                                (owner, kind, request_id, digest(identity if identity is not None else body), rid))
            return dict(id=rid, revision=1, **body)

    def reject_publication(self, owner, task):
        with self.transaction():
            current = self.get(owner, task['id'], 'mapping-publications')
            if 'receipt' not in current:
                self.db.execute('DELETE FROM requests WHERE owner=? AND record_id=?', (owner, task['id']))
                self.db.execute('DELETE FROM records WHERE owner=? AND id=?', (owner, task['id']))

    def finish_publication(self, owner, task, receipt):
        with self.transaction():
            current = self.get(owner, task['id'], 'mapping-publications')
            if 'receipt' in current:
                return current['receipt']
            if current.get('draft_id'):
                self.db.execute("UPDATE records SET kind='published-drafts',revision=revision+1 "
                                "WHERE owner=? AND id=? AND kind='mapping-drafts' AND revision=?",
                                (owner, current['draft_id'], current['draft_revision']))
            body = dict(package_ref=current['package_ref'], receipt=receipt)
            self.db.execute('UPDATE records SET body=?,revision=revision+1,updated=? WHERE id=? AND owner=?',
                            (self.pack(owner, body), time.time(), task['id'], owner))
            return receipt

    def find(self, rid, kind):
        """A record and its owner by ID alone, for records whose access is not decided by ownership."""
        with self.lock:
            row = self.db.execute('SELECT * FROM records WHERE id=? AND kind=?', (rid, kind)).fetchone()
            if not row:
                raise Failure('not_found', '记录不存在或无权访问', 404)
            return row['owner'], dict(id=row['id'], revision=row['revision'], **self.unpack(row['owner'], row['body']))

    def get(self, owner, rid, kind=None):
        with self.lock:
            row = self.db.execute('SELECT * FROM records WHERE id=? AND owner=?', (rid, owner)).fetchone()
            if not row or (kind and row['kind'] != kind):
                raise Failure('not_found', '记录不存在或无权访问', 404)
            return dict(id=row['id'], revision=row['revision'], **self.unpack(owner, row['body']))

    def save(self, owner, rid, body, expected=None):
        with self.transaction():
            old = self.get(owner, rid)
            if expected is not None and old['revision'] != expected:
                raise Failure('revision_conflict', '记录已变更，请刷新', 409)
            clean = {k: v for k, v in body.items() if k not in ('id', 'revision')}
            self.db.execute('UPDATE records SET body=?,revision=revision+1,updated=? WHERE id=? AND owner=?',
                            (self.pack(owner, clean), time.time(), rid, owner))
            return dict(id=rid, revision=old['revision']+1, **clean)

    def list(self, owner, kind, offset=0, limit=20):
        with self.lock:
            total = self.db.execute('SELECT count(*) FROM records WHERE owner=? AND kind=?', (owner,kind)).fetchone()[0]
            rows = self.db.execute('SELECT id FROM records WHERE owner=? AND kind=? ORDER BY updated DESC LIMIT ? OFFSET ?',
                                   (owner,kind,limit,offset)).fetchall()
            return dict(items=[self.get(owner,r['id']) for r in rows], total=total, offset=offset,
                        next_offset=offset+len(rows) if offset+len(rows)<total else None)

    def delete(self, owner, rid, expected=None):
        with self.transaction():
            current = self.get(owner,rid)
            drafts = self.db.execute("SELECT id FROM records WHERE owner=? AND kind='mapping-drafts' "
                                     "AND json_extract(body,'$.data_source_id')=?", (owner, rid)).fetchall()
            if drafts:
                names = []
                for row in drafts[:5]:
                    draft = self.get(owner, row['id'])
                    family = self.get(owner, draft['family_id']) if draft.get('family_id') else draft
                    names.append(family.get('name') or draft.get('family_name') or '未命名草稿')
                raise Failure('source_in_use', '请先发布或放弃引用此数据源的草稿：' + '、'.join(names), 409)
            if expected is not None and current['revision'] != expected:
                raise Failure('revision_conflict', '记录已变更，请刷新', 409)
            # Keep idempotency tombstones: a deleted request must never start again.
            self.db.execute('INSERT OR IGNORE INTO tombstones VALUES(?,?)',(rid,time.time()))
            self.db.execute('DELETE FROM records WHERE id=? AND owner=?',(rid,owner))
            self.db.execute('DELETE FROM artifacts WHERE run_id=?',(rid,))
            self.db.execute('DELETE FROM notifications WHERE run_id=?',(rid,))
            self.db.execute('DELETE FROM evidence WHERE run_id=?',(rid,))
            self.db.execute('DELETE FROM optimizations WHERE run_id=?',(rid,))
            self.db.execute('DELETE FROM trials WHERE run_id=?',(rid,))
            self.db.execute('DELETE FROM suggestion_items WHERE run_id=?',(rid,))
            self.db.execute('DELETE FROM settings WHERE key=?',('dataset-run:' + rid,))

    def optimization(self, run_id):
        """How a run's suggestions are being handled by modeling, kept apart from the run so verdict changes never race it."""
        with self.lock:
            row=self.db.execute('SELECT body FROM optimizations WHERE run_id=?',(run_id,)).fetchone()
            return json.loads(row['body']) if row else None

    def put_optimization(self, owner, run_id, body, only_new=False):
        """Write a run's optimization state; ``only_new`` leaves an existing state as it is. Returns the stored state."""
        with self.transaction():
            if not self.db.execute("SELECT 1 FROM records WHERE id=? AND owner=? AND kind='runs'",(run_id,owner)).fetchone():
                raise Failure('not_found','记录不存在或无权访问',404)
            row=self.db.execute('SELECT body FROM optimizations WHERE run_id=?',(run_id,)).fetchone()
            if row and only_new:
                return json.loads(row['body'])
            self.db.execute('INSERT OR REPLACE INTO optimizations VALUES(?,?,?,?)',(run_id,owner,canonical(body),time.time()))
            return body

    def prune_orphans(self):
        """Drop artifacts, notifications and evidence of runs that no longer exist, e.g. after a restore replayed deletions."""
        with self.transaction():
            for table in ('artifacts','notifications','evidence','optimizations','trials','suggestion_items'):
                self.db.execute(f"DELETE FROM {table} WHERE run_id NOT IN (SELECT id FROM records WHERE kind='runs')")

    # Runs are grouped by the Hub package they evaluate; evaluation snapshots keep the package ID.
    PACKAGE="json_extract(body,'$.package_ref.ontology_id')"
    CREATED="json_extract(body,'$.created_at')"

    def package_groups(self, owner, offset=0, limit=20):
        """One entry per evaluated package, newest run first: (package, run count, latest run)."""
        with self.lock:
            where=f"FROM records WHERE owner=? AND kind='runs'"
            total=self.db.execute(f'SELECT count(DISTINCT {self.PACKAGE}) {where}',(owner,)).fetchone()[0]
            rows=self.db.execute(f'SELECT {self.PACKAGE} AS package,count(*) AS runs,max({self.CREATED}) AS latest {where} '
                                 'GROUP BY package ORDER BY latest DESC LIMIT ? OFFSET ?',(owner,limit,offset)).fetchall()
            items=[]
            for row in rows:
                latest=self.db.execute(f"SELECT id {where} AND {self.PACKAGE}=? ORDER BY {self.CREATED} DESC LIMIT 1",
                                       (owner,row['package'])).fetchone()
                items.append(dict(ontology_id=row['package'],run_count=row['runs'],latest=self.get(owner,latest['id'])))
            return dict(items=items,total=total,offset=offset,
                        next_offset=offset+len(rows) if offset+len(rows)<total else None)

    def package_runs(self, owner, package, offset=0, limit=20, run_type='all'):
        with self.lock:
            where=f"FROM records WHERE owner=? AND kind='runs' AND {self.PACKAGE}=?"
            args = [owner, package]
            if run_type != 'all':
                where += " AND COALESCE(json_extract(body,'$.run_type'),'data')=?"
                args.append(run_type)
            total=self.db.execute('SELECT count(*) '+where,args).fetchone()[0]
            rows=self.db.execute(f'SELECT id {where} ORDER BY {self.CREATED} DESC LIMIT ? OFFSET ?',
                                 (*args,limit,offset)).fetchall()
            return dict(items=[self.get(owner,r['id']) for r in rows],total=total,offset=offset,
                        next_offset=offset+len(rows) if offset+len(rows)<total else None)

    def package_run_in_status(self, owner, package, statuses, exclude=''):
        """ID of another run of this package in one of the given statuses, if any."""
        with self.lock:
            marks=','.join('?'*len(statuses))
            row=self.db.execute(f"SELECT id FROM records WHERE owner=? AND kind='runs' AND {self.PACKAGE}=? AND id!=? "
                                f"AND json_extract(body,'$.status') IN ({marks}) LIMIT 1",(owner,package,exclude,*statuses)).fetchone()
            return row['id'] if row else None

    def package_run_rows(self, owner, package, limit=1000):
        """Small fields of a package's runs, newest first, without loading their cases."""
        with self.lock:
            rows=self.db.execute(f"SELECT id,json_extract(body,'$.status') AS status,json_extract(body,'$.run_type') AS run_type,"
                                 f"json_extract(body,'$.comparison.arm') AS comparison_arm,"
                                 f"json_extract(body,'$.purpose') AS purpose,"
                                 f"json_extract(body,'$.base_ref') AS base_ref,"
                                 f"json_extract(body,'$.package_ref') AS package_ref,json_extract(body,'$.preparation_id') AS preparation_id,"
                                 f"{self.CREATED} AS created_at,json_extract(body,'$.finished_at') AS finished_at "
                                 f"FROM records WHERE owner=? AND kind='runs' AND {self.PACKAGE}=? ORDER BY {self.CREATED} DESC LIMIT ?",
                                 (owner,package,limit)).fetchall()
            return [dict(id=r['id'],status=r['status'],run_type=r['run_type'] or 'data',base_ref=json.loads(r['base_ref']) if r['base_ref'] else None,
                         package_ref=json.loads(r['package_ref']) if r['package_ref'] else None,preparation_id=r['preparation_id'],
                         comparison_arm=r['comparison_arm'],purpose=r['purpose'] or 'explore',created_at=r['created_at'],finished_at=r['finished_at']) for r in rows]

    def artifact(self, owner, run_id, name):
        with self.lock:
            row=self.db.execute('SELECT revision,body FROM artifacts WHERE run_id=? AND owner=? AND name=?',(run_id,owner,name)).fetchone()
            return (row['revision'],row['body']) if row else (None,None)

    def put_artifacts(self, owner, run_id, revision, values):
        """Write several artifacts of one revision atomically, so readers never see a mixed set."""
        with self.transaction():
            if not self.db.execute("SELECT 1 FROM records WHERE id=? AND owner=? AND kind='runs'",(run_id,owner)).fetchone():
                raise Failure('not_found','记录不存在或无权访问',404)
            for name,body in values.items():
                self.db.execute('INSERT OR REPLACE INTO artifacts VALUES(?,?,?,?,?,?)',(run_id,owner,name,revision,body,time.time()))

    def put_evidence(self, owner, run_id, case_index, value):
        """Bounded tool-call evidence of one settled case; a reconciled case replaces its earlier evidence."""
        with self.transaction():
            if not self.db.execute("SELECT 1 FROM records WHERE id=? AND owner=? AND kind='runs'",(run_id,owner)).fetchone():
                raise Failure('not_found','记录不存在或无权访问',404)
            self.db.execute('INSERT OR REPLACE INTO evidence VALUES(?,?,?,?,?)',
                            (run_id,owner,case_index,canonical(value),time.time()))

    def evidence(self, owner, run_id):
        """Evidence of a run by zero-based case index; cases settled before evidence was kept are absent."""
        with self.lock:
            rows=self.db.execute('SELECT case_index,body FROM evidence WHERE run_id=? AND owner=?',(run_id,owner)).fetchall()
            return {row['case_index']:json.loads(row['body']) for row in rows}

    def recover(self):
        with self.transaction():
            for row in self.db.execute("SELECT * FROM records WHERE kind='runs'").fetchall():
                body=json.loads(row['body'])
                if body.get('status') not in ('queued','preparing','running','cancelling'):
                    continue
                queued=body['status']=='queued'
                body['status']='waiting_auth' if queued else 'interrupted'
                message=('服务已重启，排队任务需要重新授权后再次入队' if queued
                         else '服务已重启，请重新授权并对账恢复')
                body['error']={'code':'service_restarted','message':message}
                self.db.execute('UPDATE records SET body=?,revision=revision+1 WHERE id=?',(canonical(body),row['id']))

    def unsettled_runs(self):
        """Only local evaluation runs can have Consumer submissions left to reconcile."""
        with self.lock:
            rows=self.db.execute("""
                SELECT owner,id FROM records
                WHERE kind='runs' AND COALESCE(json_extract(body,'$.origin'),'evaluation')!='consumer_feedback'
                    AND json_extract(body,'$.status') IN ('interrupted','waiting_auth')
                    AND (EXISTS (SELECT 1 FROM json_each(body,'$.cases') AS entry
                                 WHERE json_extract(entry.value,'$.status') IN ('executing','unknown')
                                   AND NOT COALESCE(json_extract(entry.value,'$.remote_settled'),0))
                         OR EXISTS (SELECT 1 FROM trials t
                                    WHERE t.run_id=records.id AND t.status IN ('executing','unknown')
                                      AND NOT t.remote_settled))
            """).fetchall()
            return [(row['owner'], self.get(row['owner'],row['id'],'runs')) for row in rows]

    def backup(self, target):
        target=Path(target)
        if target.exists():
            raise Failure('backup_exists','备份目标必须不存在',409)
        with self.lock:
            destination=sqlite3.connect(target)
            try:
                self.db.backup(destination)
            finally:
                destination.close()

    def prune_inputs(self, now=None):
        """Keep frozen/definition references; remove only unreferenced uploads older than 24h."""
        now=now or time.time()
        with self.transaction():
            referenced=set()
            for row in self.db.execute('SELECT body FROM records WHERE kind IN (?,?,?)',
                                       ('data-sources','preparations','runs')).fetchall():
                body=json.loads(row['body'])
                referenced.update(body.get('input_ids',[]))
                referenced.update(body.get('source',{}).get('input_ids',[]))
            removed=0
            for row in self.db.execute("SELECT id,body FROM records WHERE kind='inputs'").fetchall():
                if row['id'] not in referenced and json.loads(row['body']).get('created',now)<now-86400:
                    self.db.execute('DELETE FROM records WHERE id=?',(row['id'],))
                    removed+=1
            return removed

    # ----- E-27 delegations lookup -----

    def delegation_for_package(self, owner, ontology_id, now=None):
        now = time.time() if now is None else now
        with self.lock:
            row = self.db.execute(
                '''SELECT d.* FROM delegations d
                   JOIN delegation_logins l ON l.key = d.key
                   WHERE d.owner=? AND d.ontology_id=? AND d.expires>?
                   ORDER BY d.created DESC LIMIT 1''',
                (owner, ontology_id, now),
            ).fetchone()
        return dict(row) if row else None

    def update_delegation_auto_adopt(self, key, auto_adopt):
        with self.transaction():
            self.db.execute('UPDATE delegations SET auto_adopt=? WHERE key=?', (1 if auto_adopt else 0, key))

    # ----- E-08 eval_set_revisions -----

    def put_eval_set_revision(self, eval_set_id, revision, owner, digest_val, body, created_by):
        with self.transaction():
            self.db.execute(
                'INSERT OR IGNORE INTO eval_set_revisions VALUES(?,?,?,?,?,?,?)',
                (eval_set_id, int(revision), owner, digest_val, canonical(body), created_by or owner, time.time()),
            )

    def get_eval_set_revision(self, eval_set_id, revision, owner=None):
        with self.lock:
            if owner is not None:
                row = self.db.execute(
                    'SELECT * FROM eval_set_revisions WHERE eval_set_id=? AND revision=? AND owner=?',
                    (eval_set_id, int(revision), owner),
                ).fetchone()
            else:
                row = self.db.execute(
                    'SELECT * FROM eval_set_revisions WHERE eval_set_id=? AND revision=?',
                    (eval_set_id, int(revision)),
                ).fetchone()
        if not row:
            return None
        return {
            'eval_set_id': row['eval_set_id'],
            'revision': row['revision'],
            'owner': row['owner'],
            'digest': row['digest'],
            'body': json.loads(row['body']),
            'created_by': row['created_by'],
            'created': row['created'],
        }

    def list_eval_set_revisions(self, eval_set_id, owner=None):
        with self.lock:
            if owner is not None:
                rows = self.db.execute(
                    'SELECT eval_set_id,revision,owner,digest,created_by,created FROM eval_set_revisions WHERE eval_set_id=? AND owner=? ORDER BY revision DESC',
                    (eval_set_id, owner),
                ).fetchall()
            else:
                rows = self.db.execute(
                    'SELECT eval_set_id,revision,owner,digest,created_by,created FROM eval_set_revisions WHERE eval_set_id=? ORDER BY revision DESC',
                    (eval_set_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    # ----- E-09 trials -----

    def put_trial(self, run_id, case_index, trial, data):
        now = time.time()
        with self.transaction():
            existing = self.db.execute(
                'SELECT created FROM trials WHERE run_id=? AND case_index=? AND trial=?',
                (run_id, int(case_index), int(trial)),
            ).fetchone()
            created = existing['created'] if existing else float(data.get('created') or now)
            judgement = data.get('judgement')
            tool_names = data.get('tool_names')
            self.db.execute(
                '''INSERT OR REPLACE INTO trials
                   (run_id,case_index,trial,case_id,status,remote_id,remote_settled,category,verdict,
                    judgement,failure_class,duration_ms,tool_names,answer_digest,answer,created,updated)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    run_id, int(case_index), int(trial),
                    data.get('case_id'),
                    data.get('status') or 'pending',
                    data.get('remote_id'),
                    1 if data.get('remote_settled') else 0,
                    data.get('category'),
                    data.get('verdict'),
                    canonical(judgement) if judgement is not None else None,
                    data.get('failure_class'),
                    int(data['duration_ms']) if data.get('duration_ms') is not None else None,
                    canonical(tool_names) if tool_names is not None else None,
                    data.get('answer_digest'),
                    data.get('answer'),
                    created, now,
                ),
            )

    @staticmethod
    def _decode_trial(row):
        return {
            'run_id': row['run_id'],
            'case_index': row['case_index'],
            'trial': row['trial'],
            'case_id': row['case_id'],
            'status': row['status'],
            'remote_id': row['remote_id'],
            'remote_settled': bool(row['remote_settled']),
            'category': row['category'],
            'verdict': row['verdict'],
            'judgement': json.loads(row['judgement']) if row['judgement'] else None,
            'failure_class': row['failure_class'],
            'duration_ms': row['duration_ms'],
            'tool_names': json.loads(row['tool_names']) if row['tool_names'] else [],
            'answer_digest': row['answer_digest'],
            'answer': row['answer'],
            'created': row['created'],
            'updated': row['updated'],
        }

    def get_trial(self, run_id, case_index, trial):
        with self.lock:
            row = self.db.execute(
                'SELECT * FROM trials WHERE run_id=? AND case_index=? AND trial=?',
                (run_id, int(case_index), int(trial)),
            ).fetchone()
        return self._decode_trial(row) if row else None

    def run_trials(self, run_id):
        with self.lock:
            rows = self.db.execute(
                'SELECT * FROM trials WHERE run_id=? ORDER BY case_index, trial',
                (run_id,),
            ).fetchall()
        return [self._decode_trial(r) for r in rows]

    def case_trials(self, run_id, case_index):
        with self.lock:
            rows = self.db.execute(
                'SELECT * FROM trials WHERE run_id=? AND case_index=? ORDER BY trial',
                (run_id, int(case_index)),
            ).fetchall()
        return [self._decode_trial(r) for r in rows]

    # ----- E-15 case_stats -----

    def bump_case_stat(self, ontology_id, eval_set_id, case_id, env_key, passes_delta, trials_delta):
        now = time.time()
        with self.transaction():
            self.db.execute(
                '''INSERT INTO case_stats(ontology_id,eval_set_id,case_id,env_key,passes,trials,updated)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(ontology_id,eval_set_id,case_id,env_key)
                   DO UPDATE SET passes=passes+excluded.passes, trials=trials+excluded.trials, updated=excluded.updated''',
                (ontology_id, eval_set_id, case_id, env_key, int(passes_delta), int(trials_delta), now),
            )

    def case_stat(self, ontology_id, eval_set_id, case_id, env_key):
        with self.lock:
            row = self.db.execute(
                'SELECT * FROM case_stats WHERE ontology_id=? AND eval_set_id=? AND case_id=? AND env_key=?',
                (ontology_id, eval_set_id, case_id, env_key),
            ).fetchone()
        return dict(row) if row else None

    def list_case_stats(self, ontology_id, eval_set_id=None, env_key=None):
        clauses = ['ontology_id=?']
        args = [ontology_id]
        if eval_set_id is not None:
            clauses.append('eval_set_id=?')
            args.append(eval_set_id)
        if env_key is not None:
            clauses.append('env_key=?')
            args.append(env_key)
        with self.lock:
            rows = self.db.execute(
                f"SELECT * FROM case_stats WHERE {' AND '.join(clauses)} ORDER BY case_id",
                args,
            ).fetchall()
        return [dict(r) for r in rows]

    # ----- E-20 suggestion_items -----

    def replace_suggestion_items(self, run_id, owner, ontology_id, items):
        now = time.time()
        with self.transaction():
            self.db.execute('DELETE FROM suggestion_items WHERE run_id=?', (run_id,))
            for item in items:
                self.db.execute(
                    '''INSERT OR REPLACE INTO suggestion_items
                       (item_id,run_id,owner,ontology_id,pattern_id,category,case_ids,targets,evidence,
                        suggestion,overfit_flags,status,disposition,candidate_id,created,updated)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        item['item_id'], run_id, owner, ontology_id,
                        item.get('pattern_id'), item.get('category', 'other'),
                        canonical(item.get('case_ids') or []),
                        canonical(item.get('targets') or []),
                        item.get('evidence') or '',
                        item.get('suggestion') or '',
                        canonical(item.get('overfit_flags') or []),
                        item.get('status') or 'proposed',
                        item.get('disposition'),
                        item.get('candidate_id'),
                        float(item.get('created') or now), now,
                    ),
                )

    @staticmethod
    def _decode_suggestion_item(row):
        return {
            'item_id': row['item_id'],
            'run_id': row['run_id'],
            'owner': row['owner'],
            'ontology_id': row['ontology_id'],
            'pattern_id': row['pattern_id'],
            'category': row['category'],
            'case_ids': json.loads(row['case_ids']),
            'targets': json.loads(row['targets']),
            'evidence': row['evidence'],
            'suggestion': row['suggestion'],
            'overfit_flags': json.loads(row['overfit_flags']),
            'status': row['status'],
            'disposition': row['disposition'],
            'candidate_id': row['candidate_id'],
            'created': row['created'],
            'updated': row['updated'],
        }

    def run_suggestion_items(self, run_id):
        with self.lock:
            rows = self.db.execute(
                'SELECT * FROM suggestion_items WHERE run_id=? ORDER BY rowid',
                (run_id,),
            ).fetchall()
        return [self._decode_suggestion_item(r) for r in rows]

    def package_suggestion_items(self, ontology_id, status=None):
        with self.lock:
            if status:
                rows = self.db.execute(
                    'SELECT * FROM suggestion_items WHERE ontology_id=? AND status=? ORDER BY updated DESC',
                    (ontology_id, status),
                ).fetchall()
            else:
                rows = self.db.execute(
                    'SELECT * FROM suggestion_items WHERE ontology_id=? ORDER BY updated DESC',
                    (ontology_id,),
                ).fetchall()
        return [self._decode_suggestion_item(r) for r in rows]

    def get_suggestion_item(self, item_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM suggestion_items WHERE item_id=?', (item_id,)).fetchone()
        return self._decode_suggestion_item(row) if row else None

    def pattern_suggestion_items(self, pattern_id):
        with self.lock:
            rows = self.db.execute(
                'SELECT * FROM suggestion_items WHERE pattern_id=? ORDER BY updated DESC',
                (pattern_id,),
            ).fetchall()
        return [self._decode_suggestion_item(r) for r in rows]

    def update_suggestion_item(self, item_id, **fields):
        allowed = {'status', 'disposition', 'candidate_id', 'pattern_id'}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return None
        updates['updated'] = time.time()
        sets = ','.join(f'{k}=?' for k in updates)
        with self.transaction():
            self.db.execute(f'UPDATE suggestion_items SET {sets} WHERE item_id=?', (*updates.values(), item_id))
            row = self.db.execute('SELECT * FROM suggestion_items WHERE item_id=?', (item_id,)).fetchone()
        return self._decode_suggestion_item(row) if row else None

    # ----- E-21 / E-22 failure_patterns & pattern_cases -----

    def put_pattern(self, pattern):
        now = time.time()
        with self.transaction():
            self.db.execute(
                '''INSERT OR REPLACE INTO failure_patterns
                   (pattern_id,owner,ontology_id,name,scope,category,status,rejected_streak,
                    content,version,created_by,confirmed_by,created,updated)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    pattern['pattern_id'], pattern['owner'], pattern['ontology_id'],
                    pattern['name'], pattern.get('scope') or '', pattern.get('category') or 'other',
                    pattern.get('status') or 'proposed', int(pattern.get('rejected_streak') or 0),
                    canonical(pattern.get('content') or {}), int(pattern.get('version') or 1),
                    pattern.get('created_by') or '', pattern.get('confirmed_by'),
                    float(pattern.get('created') or now), now,
                ),
            )

    @staticmethod
    def _decode_pattern(row):
        return {
            'pattern_id': row['pattern_id'],
            'owner': row['owner'],
            'ontology_id': row['ontology_id'],
            'name': row['name'],
            'scope': row['scope'],
            'category': row['category'],
            'status': row['status'],
            'rejected_streak': row['rejected_streak'],
            'content': json.loads(row['content']),
            'version': row['version'],
            'created_by': row['created_by'],
            'confirmed_by': row['confirmed_by'],
            'created': row['created'],
            'updated': row['updated'],
        }

    def get_pattern(self, pattern_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM failure_patterns WHERE pattern_id=?', (pattern_id,)).fetchone()
        return self._decode_pattern(row) if row else None

    def list_patterns(self, ontology_id, status=None):
        with self.lock:
            if status:
                rows = self.db.execute(
                    'SELECT * FROM failure_patterns WHERE ontology_id=? AND status=? ORDER BY updated DESC',
                    (ontology_id, status),
                ).fetchall()
            else:
                rows = self.db.execute(
                    'SELECT * FROM failure_patterns WHERE ontology_id=? ORDER BY updated DESC',
                    (ontology_id,),
                ).fetchall()
        return [self._decode_pattern(r) for r in rows]

    def put_pattern_case(self, pattern_id, case_id, batch, split, frozen=False, reproduction=None):
        with self.transaction():
            self.db.execute(
                '''INSERT OR REPLACE INTO pattern_cases(pattern_id,case_id,batch,split,frozen,reproduction)
                   VALUES(?,?,?,?,?,?)''',
                (pattern_id, case_id, int(batch), split, 1 if frozen else 0,
                 canonical(reproduction) if reproduction is not None else None),
            )

    def pattern_cases_of(self, pattern_id):
        with self.lock:
            rows = self.db.execute(
                'SELECT * FROM pattern_cases WHERE pattern_id=? ORDER BY batch, case_id',
                (pattern_id,),
            ).fetchall()
        return [{
            'pattern_id': r['pattern_id'],
            'case_id': r['case_id'],
            'batch': r['batch'],
            'split': r['split'],
            'frozen': bool(r['frozen']),
            'reproduction': json.loads(r['reproduction']) if r['reproduction'] else None,
        } for r in rows]

    # ----- E-24 verification_plans (append-only) -----

    def put_plan(self, plan_id, owner, kind, subject_id, digest_val, body):
        with self.transaction():
            self.db.execute(
                'INSERT INTO verification_plans VALUES(?,?,?,?,?,?,?)',
                (plan_id, owner, kind, subject_id, digest_val, canonical(body), time.time()),
            )
        return self.get_plan(plan_id)

    def get_plan(self, plan_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM verification_plans WHERE plan_id=?', (plan_id,)).fetchone()
        if not row:
            return None
        return {
            'plan_id': row['plan_id'], 'owner': row['owner'], 'kind': row['kind'],
            'subject_id': row['subject_id'], 'digest': row['digest'],
            'body': json.loads(row['body']), 'created': row['created'],
        }

    def plans_for(self, kind, subject_id):
        with self.lock:
            rows = self.db.execute(
                'SELECT * FROM verification_plans WHERE kind=? AND subject_id=? ORDER BY created DESC',
                (kind, subject_id),
            ).fetchall()
        return [{
            'plan_id': r['plan_id'], 'owner': r['owner'], 'kind': r['kind'],
            'subject_id': r['subject_id'], 'digest': r['digest'],
            'body': json.loads(r['body']), 'created': r['created'],
        } for r in rows]

    # ----- E-25 lessons -----

    def put_lesson(self, lesson):
        now = time.time()
        with self.transaction():
            self.db.execute(
                '''INSERT OR REPLACE INTO lessons
                   (lesson_id,owner,ontology_id,pattern_id,candidate_id,outcome,summary,rule_lesson,
                    boundary,blocked_digest,status,reviewed_by,created,updated)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    lesson['lesson_id'], lesson['owner'], lesson['ontology_id'],
                    lesson['pattern_id'], lesson['candidate_id'], lesson['outcome'],
                    lesson.get('summary') or '', lesson.get('rule_lesson') or '',
                    lesson.get('boundary') or '', lesson.get('blocked_digest'),
                    lesson.get('status') or 'draft', lesson.get('reviewed_by'),
                    float(lesson.get('created') or now), now,
                ),
            )

    def get_lesson(self, lesson_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM lessons WHERE lesson_id=?', (lesson_id,)).fetchone()
        return dict(row) if row else None

    def list_lessons(self, pattern_id=None, ontology_id=None, status=None):
        clauses, args = [], []
        if pattern_id is not None:
            clauses.append('pattern_id=?')
            args.append(pattern_id)
        if ontology_id is not None:
            clauses.append('ontology_id=?')
            args.append(ontology_id)
        if status is not None:
            clauses.append('status=?')
            args.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        with self.lock:
            rows = self.db.execute(f'SELECT * FROM lessons {where} ORDER BY created DESC', args).fetchall()
        return [dict(r) for r in rows]

    def is_blocked_digest(self, ontology_id, pattern_id, diff_digest):
        if not diff_digest:
            return None
        with self.lock:
            row = self.db.execute(
                'SELECT * FROM lessons WHERE ontology_id=? AND pattern_id=? AND blocked_digest=? LIMIT 1',
                (ontology_id, pattern_id, diff_digest),
            ).fetchone()
        return dict(row) if row else None
