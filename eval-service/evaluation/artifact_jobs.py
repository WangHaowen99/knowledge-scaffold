"""Generate a run's artifacts when it stops, and announce each new state to onto-modeling.

Reports, answers and context are rendered within seconds and never wait behind optimization suggestions,
which may wait on a model for half an hour: each has its own small worker pool. Requests for the same run
coalesce: while one is being generated, further requests only leave the newest state to redo. A suggestion
result is written only while its report revision is still the newest, so a later report is never mixed with
older suggestions. Runs handed to modeling also carry what earlier runs of the same source still wait for
(carryover.py): the report and answers when they are written, the suggestions once drafted.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

from . import artifacts as output, carryover, gate_sets, modeling_export, modeling_result
from . import solver_validation
from .core import Failure, canonical
from .execution import expiry
from .feedback.report import render as render_feedback
from .suggestions import failed_cases, passed, skipped_comparison_arm

META = 'meta'
PUBLIC = ('revision', 'status', 'stem', 'generated_at', 'report', 'suggestions', 'suggestions_error', 'suggestions_model',
          'progress', 'suggestions_stale', 'carryover')
LOGIN_EXPIRED = '登录已过期，请重新登录后点击“重新生成”'


def access(token):
    """The current access token of a login handed over as a string or as a renewing source."""
    return token() if callable(token) else token


# Shutdown waits at most this long for report generation, within the container's stop grace period.
SHUTDOWN_SECONDS = 5


class Stopping(Exception):
    """Raised inside a generation when the service shuts down."""


class ArtifactJobs:
    def __init__(self, store, suggestions, notifier):
        self.store, self.suggestions, self.notifier = store, suggestions, notifier
        self.reports = ThreadPoolExecutor(max_workers=2, thread_name_prefix='evaluation-reports')
        self.drafts = ThreadPoolExecutor(max_workers=2, thread_name_prefix='evaluation-suggestions')
        self.guard = threading.Lock()
        self.pending, self.running = {}, set()
        self.waiting, self.drafting, self.queue = {}, set(), deque()
        # Runs built from consumer feedback reach modeling only after a package owner confirmed them, and only when
        # the deployment says modeling files notifications by source.
        self.notify_feedback = False
        self.stopping = threading.Event()
        # Called with (owner, run) once a feedback run's suggestions are written, to hand over runs waiting for them.
        self.drafted_hook = None
        # The service's comparisons: a candidate run's notification waits for its comparison.
        self.comparisons = None

    def _put(self, owner, run_id, revision, values, *, solver=False):
        """Store artifacts of one revision together with modeling's copies of them."""
        derived = {} if solver else modeling_export.derived(values)
        self.store.put_artifacts(owner, run_id, revision, {**values, **derived})

    @staticmethod
    def drafted(meta):
        """Whether a run's suggestions are written and current: what handing a feedback run over waits for."""
        meta = meta or {}
        return meta.get('suggestions') == 'ready' and not meta.get('suggestions_stale') and meta.get('status') != 'generating'

    def meta(self, owner, run_id):
        _, body = self.store.artifact(owner, run_id, META)
        return json.loads(body) if body else None

    def view(self, owner, run_id):
        value = self.meta(owner, run_id)
        if not value:
            return None
        shown = {key: value.get(key) for key in PUBLIC}
        with self.guard:
            if run_id in self.waiting and run_id not in self.drafting:
                # Suggestions not started yet: the run page shows how many generations are ahead of this one.
                shown['queue'] = next((i for i, rid in enumerate(self.queue) if rid == run_id), 0)
        return shown

    def schedule(self, owner, run_id, token, force=False, suggestions=True, actor=None):
        """Queue generation. The login is only kept in memory, until the suggestions have read the package.

        ``token`` is an access token or a function returning a renewed one. ``suggestions=False`` rebuilds the
        report only, after a verdict changed: suggestions stay and are marked stale until the user regenerates them.
        ``actor`` is whose judge configuration drafts the suggestions when that is not the run's owner, as for a
        package owner generating them for a feedback run."""
        with self.guard:
            previous = self.pending.get(run_id, {})
            self.pending[run_id] = dict(owner=owner, token=token, force=force or previous.get('force', False),
                                        suggestions=suggestions or previous.get('suggestions', False),
                                        actor=actor or previous.get('actor'))
            if run_id in self.running or self.stopping.is_set():
                return
            self.running.add(run_id)
        self.reports.submit(self._drain, run_id)

    def _drain(self, run_id):
        while True:
            with self.guard:
                job = None if self.stopping.is_set() else self.pending.pop(run_id, None)
                if not job:
                    self.running.discard(run_id)
                    return
            try:
                self.generate(run_id, **job)
            except Exception:
                # Stored state tells the user to regenerate; no run data or dependency detail in logs.
                self._abandon(job['owner'], run_id, '生成失败，请点击“重新生成”')

    def regenerate(self, owner, run_id, token, actor=None):
        """Show generating at once, so pollers keep waiting for the new revision."""
        meta = self.meta(owner, run_id)
        if meta:
            meta.update(status='generating', suggestions='generating', suggestions_error=None, progress=None,
                        suggestions_stale=False)
            self._put(owner, run_id, meta['revision'], {META: canonical(meta)})
        self.schedule(owner, run_id, token, force=True, actor=actor)
        return self.view(owner, run_id)

    def carries(self, owner, run):
        """Whether the run is handed to modeling, so its files carry earlier runs still waiting."""
        if not modeling_result.applies(run):
            return False
        state = modeling_result.state(self.store, self, owner, run) or {'status': modeling_result.initial(run)}
        return state.get('status') == 'notified'

    def own(self, owner, run_id):
        """The run's own suggestions and rows as drafted, before anything was carried; older runs kept only the file."""
        _, text = self.store.artifact(owner, run_id, carryover.OWN)
        if text is None:
            _, text = self.store.artifact(owner, run_id, 'suggestions.md')
        return text, carryover.items(self.store, owner, run_id)

    def splice(self, owner, run, meta, own, ids=None):
        """The files to write: the run's own, or spliced with what earlier runs wait for. Records the plan in ``meta``."""
        files, plan = carryover.files(self.store, self, owner, run, meta['stem'], meta['generated_at'], own, ids)
        meta['carryover'] = carryover.public(plan)
        values = {'report.md': output.fit('report.md', files['report.md']), 'answers.json': files['answers.json']}
        if 'suggestions.md' in files:
            values['suggestions.md'] = output.fit('suggestions.md', files['suggestions.md'])
        return values, plan

    def handover(self, owner, run):
        """A feedback run a package owner just confirmed: write its files again as a new revision, carrying the earlier
        confirmed runs still waiting. Returns the current artifact state."""
        meta = self.meta(owner, run['id'])
        if not meta or meta.get('report') != 'ready' or meta.get('status') == 'generating':
            return meta  # Drafting suggestions hands over once they are written.
        render = render_feedback if run.get('origin') == 'consumer_feedback' else output.render_report
        own = {'report.md': render(run, meta['stem'], meta['generated_at']), 'answers.json': output.render_answers(run)}
        text = None
        if meta.get('suggestions') == 'ready':
            text, _ = self.own(owner, run['id'])
            if text is not None:
                own['suggestions.md'] = text
        meta = dict(meta, revision=meta['revision'] + 1)
        values, plan = self.splice(owner, run, meta, own)
        if not meta['carryover']:
            return self.meta(owner, run['id'])  # Nothing waits: the files stay exactly as they are.
        values['context.json'] = output.render_context(self.store, run, meta['stem'], meta['revision'], meta['summary'])
        if text is not None:
            values[carryover.OWN] = text
        values[META] = canonical(meta)
        self._put(owner, run['id'], meta['revision'], values)
        carryover.mark(self.store, self, owner, run, plan)
        return meta

    def _abandon(self, owner, run_id, reason):
        meta = self.meta(owner, run_id)
        if not meta or meta['status'] != 'generating':
            return
        meta.update(status='failed', suggestions='failed', suggestions_error=reason, progress=None)
        try:
            run = self.store.get(owner, run_id, 'runs')
            self._put(owner, run_id, meta['revision'], {META: canonical(meta)})
        except Failure:
            return  # Deleted meanwhile.
        self.announce(owner, run, meta)

    def generate(self, run_id, owner, token, force=False, suggestions=True, actor=None):
        try:
            run = self.store.get(owner, run_id, 'runs')
        except Failure:
            return  # Deleted while queued.
        if run['status'] in output.ACTIVE or not output.has_results(run):
            return
        fingerprint = output.fingerprint(run)
        previous = self.meta(owner, run_id) or {}
        if not force and previous.get('fingerprint') == fingerprint:
            return
        now = time.time()
        revision = previous.get('revision', 0) + 1
        summary = output.summarize(run)
        # Solver validation has deterministic guidance instead of model-written suggestions.
        # Internal comparison arms (pattern/gate/aa/explore sub-runs) never generate suggestions or seed suggestion_items:
        # otherwise verification/gate/AA failures would waste LLM calls and pollute failure_patterns clustering.
        solver = run.get('run_type') == 'solver'
        comparison_arm = bool((run.get('comparison') or {}).get('id')) or run.get('purpose') in ('pattern', 'gate', 'aa')
        cases = [] if (solver or comparison_arm) else failed_cases(run) or output.user_suggestions(run)
        # A report-only rebuild keeps the file name, so the kept suggestions still name the report they came from.
        keep = not suggestions and previous.get('suggestions') in ('ready', 'failed', 'pending') and bool(previous.get('stem'))
        stem = previous['stem'] if keep else output.new_stem(run_id, now)
        meta = dict(revision=revision, status='generating' if cases else 'ready', stem=stem, generated_at=now, report='ready',
                    suggestions='generating' if cases else 'ready', suggestions_error=None, suggestions_model=None,
                    fingerprint=fingerprint, summary=summary, suggestions_stale=False)
        export_run = run if solver else gate_sets.redact_holdout_for_export(self.store, run)
        if solver:
            meta['solver_summary'] = solver_validation.summary(run)
            report = solver_validation.render_report(run, stem, now)
        else:
            render = render_feedback if export_run.get('origin') == 'consumer_feedback' else output.render_report
            report = render(export_run, stem, now)
        own = {'report.md': report, 'answers.json': output.render_answers(export_run)}
        kept = {}
        draft = bool(cases)
        if draft and token is None:
            # A sealed feedback run has no user's login to read the package: a package owner asks for its suggestions.
            draft = False
            meta.update(status='ready', suggestions='pending')
        if solver:
            own['suggestions.md'] = output.fit('suggestions.md', solver_validation.render_guidance(run, stem, now))
        elif comparison_arm:
            own['suggestions.md'] = skipped_comparison_arm(run, stem, now, summary)
            kept = {carryover.OWN: own['suggestions.md'], carryover.ITEMS: '[]'}
        elif not cases:
            own['suggestions.md'] = passed(run, stem, now, summary)
            kept = {carryover.OWN: own['suggestions.md'], carryover.ITEMS: '[]'}
        elif keep:
            draft = False
            body, _ = self.own(owner, run_id)
            had_failures = any((previous.get('summary') or {}).get(key) for key in ('fail', 'partial', 'error'))
            meta.update(status='ready', suggestions='pending', suggestions_model=previous.get('suggestions_model'),
                        suggestions_stale=True)
            if body and previous.get('suggestions') == 'ready' and had_failures:
                own['suggestions.md'] = body
                kept = {carryover.OWN: body}
                meta['suggestions'] = 'ready'
        plan = None
        if self.carries(owner, run):
            values, plan = self.splice(owner, run, meta, own)
        else:
            values = dict(own, **{'report.md': output.fit('report.md', own['report.md'])})
        values.update(kept)
        values['context.json'] = output.render_context(self.store, run, stem, revision, summary)
        values[META] = canonical(meta)
        self._put(owner, run_id, revision, values, solver=solver)
        modeling_result.started(self.store, owner, run, now)
        carryover.mark(self.store, self, owner, run, plan, now)
        self.announce(owner, run, meta)
        if draft:
            self._queue(owner, run_id, token, revision, actor)

    def _queue(self, owner, run_id, token, revision, actor=None):
        with self.guard:
            self.waiting[run_id] = dict(owner=owner, token=token, revision=revision, actor=actor)
            if run_id in self.queue or run_id in self.drafting or self.stopping.is_set():
                return
            self.queue.append(run_id)
        self.drafts.submit(self._draft_next)

    def _draft_next(self):
        with self.guard:
            if not self.queue:
                return
            run_id = self.queue.popleft()
            self.drafting.add(run_id)
        try:
            while True:
                with self.guard:
                    job = None if self.stopping.is_set() else self.waiting.pop(run_id, None)
                    if not job:
                        return
                try:
                    self.draft(run_id, **job)
                except Exception:
                    self._abandon(job['owner'], run_id, '优化建议生成失败，请点击“重新生成”')
        finally:
            with self.guard:
                self.drafting.discard(run_id)

    def draft(self, run_id, owner, token, revision, actor=None):
        """Suggestions for one report revision; discarded when a newer report was written meanwhile."""
        try:
            run = gate_sets.redact_holdout_for_export(self.store, self.store.get(owner, run_id, 'runs'))
        except Failure:
            return
        meta = self.meta(owner, run_id)
        if not meta or meta['revision'] != revision:
            return
        started = time.time()

        def current():
            return (self.meta(owner, run_id) or {}).get('revision') == revision

        def progress(value):
            # Shutdown stops a generation at its next step; recover() then marks it interrupted.
            if self.stopping.is_set():
                raise Stopping()
            # Shown on the run page while the judge model works, with how long this generation has waited.
            if current():
                meta['progress'] = {**value, 'started_at': started}
                self._put(owner, run_id, revision, {META: canonical(meta)})
        plan = None
        try:
            login = access(token)
            if not login or 0 < expiry(login) <= time.time() + 5:
                raise Failure('login_required', LOGIN_EXPIRED, 401, 'suggestions')
            data_tables = output.tables(self.store, run)
            raw_evidence = self.store.evidence(owner, run_id)
            safe_evidence = {
                idx: ev for idx, ev in raw_evidence.items()
                if not (0 <= idx < len(run['cases']) and (run['cases'][idx].get('holdout') or run['cases'][idx].get('split') == 'holdout'))
            }
            text, profile, rows = self.suggestions.generate(actor or owner, run, login, meta['stem'], meta['generated_at'],
                                                            data_tables, safe_evidence, progress)
            meta.update(status='ready', suggestions='ready', suggestions_model=profile['model'], progress=None)
            onto_id = (run.get('base_ref') or run.get('package_ref') or {}).get('ontology_id') or ''
            comparison_arm = bool((run.get('comparison') or {}).get('id')) or run.get('purpose') in ('pattern', 'gate', 'aa')
            if onto_id and rows and not comparison_arm:
                self.store.replace_suggestion_items(run_id, owner, onto_id, rows)
            values = {'suggestions.md': output.fit('suggestions.md', text), carryover.OWN: text,
                      carryover.ITEMS: json.dumps(rows, ensure_ascii=False)}
            if 'carryover' in meta:
                # The report carries the runs chosen when it was written; the suggestions carry the same runs.
                render = render_feedback if run.get('origin') == 'consumer_feedback' else output.render_report
                own = {'report.md': render(run, meta['stem'], meta['generated_at']), 'answers.json': output.render_answers(run),
                       'suggestions.md': text}
                before = meta['carryover']
                spliced, plan = self.splice(owner, run, meta, own, [r['run_id'] for r in (before or {}).get('rounds') or []])
                values['suggestions.md'] = spliced['suggestions.md']
                if meta['carryover'] != before:
                    # Fewer runs had to fit the size limits, or a carried run was handled meanwhile.
                    values.update({key: spliced[key] for key in ('report.md', 'answers.json')})
                else:
                    plan = None
            values[META] = canonical(meta)
        except Stopping:
            return
        except Failure as exc:
            meta.update(status='failed', suggestions='failed', suggestions_error=exc.message, progress=None)
            values = {META: canonical(meta)}
        if not current():
            return
        self._put(owner, run_id, revision, values)
        carryover.mark(self.store, self, owner, run, plan)
        if 'carryover' not in meta and run.get('origin') == 'consumer_feedback' and self.carries(owner, run):
            # Confirmed while its suggestions were drafted: hand it over now that they are written.
            meta = self.handover(owner, run)
        self.announce(owner, run, meta)
        if run.get('origin') == 'consumer_feedback' and self.drafted_hook and self.drafted(meta):
            self.drafted_hook(owner, run)

    def announce(self, owner, run, meta):
        extra = {}
        if (run.get('comparison') or {}).get('id'):
            # A comparison's helper runs are not evaluations of a release; its candidate run is announced
            # once the comparison has an outcome, with that outcome.
            if run['comparison'].get('arm') != 'candidate' or self.comparisons is None:
                return
            view = self.comparisons.notification(owner, run)
            if view is None:
                return
            extra['comparison'] = view
        state = self.store.optimization(run['id']) if modeling_result.applies(run) else None
        recipient = None
        if run.get('origin') == 'consumer_feedback':
            if not self.notify_feedback or not state or state.get('status') in ('awaiting_review', 'dismissed'):
                return
            # Modeling files notifications by user; the owner who confirmed the run sees it there.
            recipient = state.get('confirmed_by')
        base = run.get('base_ref') or {}
        ran = run.get('package_ref') or {}
        self.notifier.enqueue(owner, run['id'], dict(
            run_type=run.get('run_type') or 'data', solver_summary=meta.get('solver_summary'),
            ontology_id=base.get('ontology_id') or ran.get('ontology_id'),
            release_id=base.get('release_id') or ran.get('release_id'), version=base.get('version') or ran.get('version'),
            status=run['status'], created_at=run.get('created_at'), finished_at=run.get('finished_at') or run.get('updated_at'),
            artifacts={key: meta.get(key) for key in PUBLIC}, summary=meta['summary'], origin=run.get('origin') or 'evaluation',
            optimization=modeling_result.public(state), **extra), recipient)

    def recover(self):
        """A restart abandons suggestions in progress; say so instead of showing them as generating forever."""
        with self.store.lock:
            rows = self.store.db.execute("SELECT run_id,owner FROM artifacts WHERE name=? AND json_extract(body,'$.status')='generating'",
                                         (META,)).fetchall()
        for row in rows:
            self._abandon(row['owner'], row['run_id'], '服务重启中断了优化建议生成，请点击“重新生成”')

    def close(self, timeout=SHUTDOWN_SECONDS):
        """Stop taking jobs and wait a bounded time; False while a worker may still use the database.

        A judge request already in flight cannot be interrupted, so the caller must leave the database
        open when this returns False; the generation is marked interrupted on the next start.
        """
        self.stopping.set()
        self.reports.shutdown(wait=False, cancel_futures=True)
        self.drafts.shutdown(wait=False, cancel_futures=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.guard:
                if not self.running and not self.drafting:
                    return True
            time.sleep(.05)
        with self.guard:
            return not self.running and not self.drafting
