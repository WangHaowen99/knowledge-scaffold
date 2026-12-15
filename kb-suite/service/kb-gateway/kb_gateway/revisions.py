"""Versioned corrections to source passages. Originals and provider indexes stay intact."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import re
import sqlite3
from pathlib import Path

from .auth import AuthError


LOCAL = timezone(timedelta(hours=8))
DAY = re.compile(r"(?<!\d)(20\d{2}|19\d{2})[-年/.](\d{1,2})[-月/.](\d{1,2})日?(?!\d)")


def host_session(user):
    if user.engine_binding:
        return re.sub(r":member:[a-f0-9]{20}$", "", user.session)
    return user.session


def today() -> str:
    return datetime.now(LOCAL).date().isoformat()


def query_day(query: str) -> str:
    dates = DAY.findall(query)
    if len(dates) == 1:
        try:
            return date(*map(int, dates[0])).isoformat()
        except ValueError:
            pass
    years = re.findall(r"(?<!\d)((?:19|20)\d{2})年", query)
    return years[0] + "-12-31" if len(years) == 1 and not dates else today()


class Revisions:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS revision_dates(
                  tenant TEXT, author TEXT, session TEXT, day TEXT, PRIMARY KEY(tenant,author,session));
                CREATE TABLE IF NOT EXISTS revisions(
                  id INTEGER PRIMARY KEY, tenant TEXT NOT NULL, kb TEXT NOT NULL,
                  session TEXT NOT NULL, author TEXT NOT NULL, created TEXT NOT NULL,
                  doc TEXT NOT NULL, title TEXT NOT NULL, seq INTEGER NOT NULL, digest TEXT NOT NULL,
                  original TEXT NOT NULL, replacement TEXT NOT NULL, kind TEXT NOT NULL,
                  basis TEXT NOT NULL, effective TEXT NOT NULL, status TEXT NOT NULL, base INTEGER NOT NULL,
                  reviewer TEXT, reviewed TEXT, reverted_by TEXT, reverted_at TEXT);
                CREATE INDEX IF NOT EXISTS by_source ON revisions(tenant,kb,doc,session,status,effective);
                CREATE VIRTUAL TABLE IF NOT EXISTS revision_terms USING fts5(
                  original, replacement, title, tokenize='trigram');
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _head(db, rec) -> int:
        row = db.execute("""SELECT max(id) FROM revisions WHERE tenant=:tenant AND kb=:kb AND doc=:doc
            AND seq=:seq AND session=:session AND status='published'""", rec).fetchone()
        return row[0] or 0

    @staticmethod
    def _index(db, key):
        db.execute("""INSERT INTO revision_terms(rowid,original,replacement,title)
                   SELECT id,original,replacement,title FROM revisions WHERE id=?""", (key,))
        if not db.execute("SELECT 1 FROM revision_terms WHERE rowid=?", (key,)).fetchone():
            raise AuthError(503, "索引未就绪，修订未发布")

    def submit(self, rec, publish):
        now = datetime.now(LOCAL).isoformat(timespec="seconds")
        status = "published" if publish else "pending"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._head(db, rec) != rec['base']:
                raise AuthError(409, "该片段已被更新，请重新读取后再提交")
            if rec['kind'] == 'append':
                previous = db.execute('SELECT replacement FROM revisions WHERE id=?', (rec['base'],)).fetchone()
                origin = previous[0] if previous and previous[0] else rec['original']
                rec = dict(rec, replacement=origin + '\n' + rec['replacement'])
            cursor = db.execute("""INSERT INTO revisions(tenant,kb,session,author,created,doc,title,seq,digest,
                original,replacement,kind,basis,effective,status,base,reviewer,reviewed)
                VALUES(:tenant,:kb,:session,:author,:created,:doc,:title,:seq,:digest,:original,:replacement,
                       :kind,:basis,:effective,:status,:base,:reviewer,:reviewed)""",
                dict(rec, created=now, status=status, reviewer=rec['author'] if publish else None,
                     reviewed=now if publish else None))
            if publish:
                self._index(db, cursor.lastrowid)
            return {"id": cursor.lastrowid, "status": status}

    def review(self, rec, actor, action):
        now = datetime.now(LOCAL).isoformat(timespec="seconds")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if action == 'revert':
                if self._head(db, rec) != rec['id']:
                    raise AuthError(409, "请先撤销最新版本")
                cursor = db.execute("""UPDATE revisions SET status='reverted',reverted_by=?,reverted_at=?
                    WHERE id=? AND status='published'""", (actor, now, rec['id']))
                db.execute("DELETE FROM revision_terms WHERE rowid=?", (rec['id'],))
                status = 'reverted'
            else:
                if action == 'approve' and self._head(db, rec) != rec['base']:
                    raise AuthError(409, "已发布版本发生变化，请驳回后重新提交")
                status = 'published' if action == 'approve' else 'rejected'
                cursor = db.execute("""UPDATE revisions SET status=?,reviewer=?,reviewed=?
                    WHERE id=? AND status='pending'""", (status, actor, now, rec['id']))
                if status == 'published' and cursor.rowcount:
                    self._index(db, rec['id'])
            if cursor.rowcount != 1:
                raise AuthError(409, "状态已变更，请刷新记录")
        return {"id": rec['id'], "status": status}

    def history(self, tenant, kb, actor, sid, owner, key=0):
        with self.connect() as db:
            rows = db.execute("""SELECT * FROM revisions WHERE tenant=? AND kb=? AND (id=? OR ?=0)
                AND ((session=? AND author=?) OR (session='' AND (? OR author=? OR reviewed IS NOT NULL
                  AND status IN ('published','reverted')))) ORDER BY id DESC LIMIT 200""",
                (tenant, kb, key, key, sid, actor, owner, actor))
            return [dict(row) for row in rows]

    def versions(self, tenant, kb, doc, sid, seq, digest, *, author, day):
        # Optimistic concurrency still tracks both heads, including scheduled changes.
        # The editable text, like retrieval, reflects only the version in force.
        with self.connect() as db:
            rows = db.execute("""SELECT * FROM revisions WHERE tenant=? AND kb=? AND doc=? AND seq=?
                AND status='published' AND (session='' OR (session=? AND author=?))
                ORDER BY effective DESC, reviewed DESC, id DESC""", (tenant, kb, doc, seq, sid, author))
            heads = {'': 0, sid: 0}
            versions = {}
            for row in rows:
                scope = row['session']
                heads[scope] = max(heads[scope], row['id'])
                if row['effective'] > day or row['digest'] != digest:
                    continue
                if scope and 'current' not in versions:
                    versions.setdefault('local', row['replacement'])
                if not scope:
                    versions.setdefault('current', row['replacement'])
        return dict(versions, heads=[heads[''], heads[sid]])

    def set_day(self, user, day):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO revision_dates VALUES (?,?,?,?)',
                       (user.tenant, user.user, user.session, day))

    def day(self, user, query=''):
        with self.connect() as db:
            row = db.execute('SELECT day FROM revision_dates WHERE tenant=? AND author=? AND session=?',
                             (user.tenant, user.user, host_session(user))).fetchone()
        return row[0] if row and row[0] else query_day(query)

    def active(self, principal, kb, day, doc=None):
        user = principal.user if principal else None
        if not user:
            return []
        sid = host_session(user)
        with self.connect() as db:
            rows = db.execute("""SELECT * FROM revisions WHERE tenant=? AND kb=? AND status='published'
                AND (session='' OR (session=? AND author=?)) AND effective<=? AND (? IS NULL OR doc=?)
                ORDER BY effective DESC, reviewed DESC, id DESC""",
                (user.tenant, kb, sid, user.user, day, doc, doc))
            newest = {}
            for row in rows:
                newest.setdefault((row['doc'], row['seq']), dict(row))
            return list(newest.values())

    def matching(self, query, records):
        if not records:
            return []
        phrases = re.findall(r"[\w]{3,}", query[:180])
        grams = list(dict.fromkeys(p[i:i+3] for p in phrases for i in range(len(p)-2)))[:48]
        if not grams:
            return [r for r in records if query and query in r['replacement']][:4]
        expr = ' OR '.join('"' + g + '"' for g in grams)
        with self.connect() as db:
            keys = {r['id']: r for r in records}
            rows = db.execute("SELECT rowid FROM revision_terms WHERE revision_terms MATCH ? ORDER BY rank", (expr,))
            matches = []
            for row in rows:
                if row[0] in keys:
                    matches.append(keys[row[0]])
                    if len(matches) == 4:
                        break
            return matches


def note(rec):
    scope = '本次对话' if rec['session'] else '知识库'
    label = {'correct':'纠错', 'update':'更新', 'append':'补充', 'retire':'废止'}[rec['kind']]
    text = rec['replacement'] if rec['kind'] != 'retire' else '该片段已废止，不再作为现行依据。'
    return (f"【{scope}{label} #{rec['id']} · {rec['effective']} 起】{text}"
            f"\n依据：{rec['basis']} · 原文：《{rec['title']}》片段 {rec['seq'] + 1}")


def describe(records):
    return '\n'.join(note(r) for r in records[:6])


async def apply_to_hits(store, principal, kb_ids, hits, query, limit, lookup):
    """Match the original evidence even when the replacement wasn't in the provider's vector index."""
    if not principal or not principal.user:
        return hits
    day = store.day(principal.user, query)
    records = [r for kb in set(kb_ids) for r in store.active(principal, kb, day)]
    if not records:
        return hits
    used = set()
    output = []
    for hit in hits:
        refs = [r for r in records if r['kb'] == hit.get('kb_id') and related(r, hit)]
        if not refs:
            output.append(hit)
            continue
        used.update(r['id'] for r in refs)
        body = str(hit.get('content') or '')
        for rec in refs:
            body = body.replace(rec['original'], '')
        content = describe(refs)
        if any(body.strip() in r['original'] for r in refs):
            body = ''
        if body.strip():
            content += "\n原始资料（冲突处以以上修订为准）：" + body
        output.append({**hit, 'content': content, 'revision_ids': [r['id'] for r in refs]})
    extras = []
    for rec in store.matching(query, [r for r in records if r['id'] not in used]):
        doc = await lookup(rec)
        if not doc:
            continue
        text = note(rec)
        extras.append(dict(kb_id=rec['kb'], doc_id=rec['doc'], seq=rec['seq'], title=rec['title'],
                           backend=doc['backend'], folder_path=doc.get('folder_path'), score=1.0,
                           chunk_type='text', chunk_id=f"revision:{rec['id']}", content=text,
                           revision_ids=[rec['id']]))
    return (extras + output)[:limit]


def related(rec, hit):
    if rec['doc'] in (hit.get('wiki_sources') or []):
        return True
    if rec['doc'] != hit.get('doc_id'):
        return False
    body = str(hit.get('content') or '').strip()
    if rec['original'] in body or (len(body) >= 8 and body in rec['original']):
        return True
    if hit.get('level') or hit.get('chunk_type') == 'summary':
        # DA returns page summaries rather than a reliable source-chunk number.
        return True
    return False
