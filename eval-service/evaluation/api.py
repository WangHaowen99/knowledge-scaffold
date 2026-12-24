"""Independent API; no modeling project identifiers or runtime imports."""
from contextlib import asynccontextmanager
import fcntl
import json
import logging
from pathlib import Path
import threading
import re
import time
import uuid

from typing import Literal

from fastapi import Body as Payload, FastAPI, Request, Response, UploadFile, File, Query
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .core import Config, Failure, Identity, Transport, digest, trusted_origins
from .store import Store, gate_owner
from . import mapping_drafts, workspace_sources, mcp_cases
from .packages import Packages, validate_relations, RELATION_RULE_VERSION
from .data_sources import DataSources, read_tables, graph_keys
from .dataset_settings import dataset
from .execution import Consumer, Credential, Judge, Engine, report, DEFAULT_CONCURRENCY, MAX_CONCURRENCY, PURPOSE_REPEATS, judge_rubric_digest
from .judge_settings import JudgeSettings, connection_test_failure
from .modeling_projects import linked_projects
from .nl2sql import QueryService
from .source_config import GRAPH_SCOPE_KEYS, SourceConfig, check_graph_access, check_import_workspace, validate_graph_scope
from .graph_import import GraphImports, graph_scope
from .run_resources import run_resources
from .artifact_jobs import ArtifactJobs, PUBLIC as ARTIFACT_FIELDS
from .notifications import Notifier
from .suggestions import Suggestions
from .feedback.access import PackageAccess
from .feedback.intake import Intake
from .feedback.pipeline import Assistant, Pipeline
from .feedback.store import FeedbackStore, run_owner
from . import carryover, delivery, execution_evidence, modeling_result, package_routes, solver_validation
from . import calibration, candidates, comparisons as comparison_routes, gate_sets, lessons, metamorphic, patterns, plans, quality_evidence, release_gates

logger = logging.getLogger(__name__)
from .feedback import gate_candidates
from .delegations import Delegations, MAX_SECONDS


class Body(BaseModel):
    model_config=ConfigDict(extra='forbid')


class DelegationBody(Body):
    ontology_id:str=Field(min_length=1,max_length=128,pattern=r'^[A-Za-z0-9_-]+$')
    expires_in:int=Field(ge=60,le=MAX_SECONDS)
    # 建模生成并先行记下的句柄：登记的答复丢了，它仍能凭句柄撤销
    delegation:str=Field(min_length=43,max_length=128,pattern=r'^[A-Za-z0-9_-]+$')
    auto_adopt:StrictBool=False


class DelegationRenewal(Body):
    expires_in:int=Field(ge=60,le=MAX_SECONDS)


class Ref(Body):
    ontology_id: str = Field(min_length=1,max_length=128,pattern=r'^[A-Za-z0-9_-]+$')
    release_id: str = Field(min_length=1,max_length=128,pattern=r'^[A-Za-z0-9_-]+$')
    package_digest: str = Field(default='',max_length=64,pattern=r'^(|[a-f0-9]{64})$')


class Prepare(Body):
    run_type: Literal['data', 'solver'] = 'data'
    mapping_id: str = ''
    execution_kind: Literal['qa'] = 'qa'
    draft_id: str = ''
    draft_revision: int | None = None
    request_id: str = Field(min_length=1,max_length=100,pattern=r'^[a-zA-Z0-9_-]+$')
    package_ref: Ref
    data_source_id: str = ''
    workspace_id: str = Field(default='',pattern=r'^(?:[a-z][a-z0-9_-]{0,63})?$')


class WorkspaceCreate(Body):
    name: str = Field(min_length=1,max_length=120)
    id: str = Field(default='',pattern=r'^(?:[a-z][a-z0-9_-]{0,63})?$')
    request_id: str = Field(min_length=1,max_length=100,pattern=r'^[a-zA-Z0-9_-]+$')


class Start(Body):
    request_id: str = Field(min_length=1,max_length=100,pattern=r'^[a-zA-Z0-9_-]+$')
    preparation_id: str
    # data: questions judged by the Judge; solver: solver contract validation with deterministic assertions.
    run_type: Literal['data','solver'] = 'data'
    eval_set_id: str = ''
    eval_set_revision: int | None = Field(default=None,ge=1)
    solver_set_id: str = ''
    solver_set_revision: int | None = Field(default=None,ge=1)
    graph_check_id: str = Field(default='',max_length=128)
    replace_existing_graph: StrictBool = False
    # Empty uses the run type's default: 4 questions at a time for data, 1 for solver validation (at most 4).
    concurrency: int | None = Field(default=None,ge=1,le=MAX_CONCURRENCY)
    # Empty uses the consumer default; otherwise an enabled model of the consumer global pool or the user's personal pool.
    model_profile_id: str = Field(default='',max_length=200,pattern=r'^(|(global|user):\S{1,192})$')
    purpose: Literal['explore','gate','pattern','aa'] = 'explore'
    repeat_count: int | None = Field(default=None,ge=1,le=20)


class RejudgeBody(Body):
    request_id: str = Field(min_length=1,max_length=100,pattern=r'^[a-zA-Z0-9_-]+$')


class SourceScope(Body):
    """Update a saved external connection's isolation scope."""
    revision:int
    workspace_property:str|None=Field(default=None,max_length=64)
    workspace_value:str|None=Field(default=None,max_length=256)
    ontology_property:str|None=Field(default=None,max_length=64)
    ontology_value:str|None=Field(default=None,max_length=256)
    evaluation_workspace_id:str|None=Field(default=None,max_length=64)


class Rerun(Body):
    """Evaluate another release of the same package exactly as an earlier run did."""
    request_id: str = Field(min_length=1,max_length=96,pattern=r'^[a-zA-Z0-9_-]+$')
    package_ref: Ref
    # 用户本人确认删除图范围内的旧数据；委托（用户不在）不能代为确认
    replace_existing_graph: StrictBool = False
    # 所确认的那次提示（graph_confirmation_required）给出的确认码：只删除那次提示显示的数据
    graph_confirmation_code: str = Field(default='',max_length=64,pattern=r'^[0-9a-f]*$')


class Publication(Body):
    request_id: str = Field(min_length=1,max_length=100,pattern=r'^[a-zA-Z0-9_-]+$')
    preparation_id: str


class JudgeConfig(Body):
    base_url: str = Field(max_length=2048)
    model: str = Field(max_length=200)
    api_key: str = Field(default='',max_length=4096)  # Empty keeps the current key for the same gateway.


class JudgeSwitch(Body):
    enabled: bool


class DatasetConfig(Body):
    host: str = Field(title='MySQL 主机', min_length=1, max_length=253)
    port: int = Field(title='端口', default=3306, ge=1, le=65535)
    user: str = Field(title='MySQL 用户名', min_length=1, max_length=128)
    password: str = Field(title='密码', default='', max_length=4096)
    query_url: str = Field(title='自定义查询入口', default='', max_length=2048)


class SourceConnectionTest(Body):
    provider: str = Field(pattern=r'^(nl2sql_http|nl2sql_template|postgres|mindsdb|api_gateway|dataagent|hugegraph|neo4j)$')
    purpose: str = Field(default='business', pattern=r'^(business|search)$')
    connection: dict | None = None
    data_source_id: str = Field(default='',max_length=128)


class SourcePreview(Body):
    data_source_id: str = Field(min_length=1,max_length=128)
    package_ref: Ref


class GraphInspection(SourcePreview):
    preparation_id: str = Field(default='',max_length=128)


def release_ref(receipt):
    """Non-sensitive reference to the Hub release the user chose."""
    return {k:receipt[k] for k in ('ontology_id','release_id','name','version','package_digest','kind','change_type','source_service','base_release_id') if k in receipt}


def public(record):
    value={k:v for k,v in record.items() if k not in ('connection','tables_snapshot','content','source','cases','intent','mapping','preview','model','relations','graph_confirmation','pin_package')}
    if 'cases' in record: value['case_count']=len(record['cases'])
    source = record.get('source') or {}
    if source.get('mode') == 'workspace' or source.get('independent_mapping'):
        snapshot_keys = ('mapping_id', 'draft_id', 'draft_revision', 'effective_digest', 'object_digest', 'check_id',
                         'family_id', 'family_name', 'version_label', 'id', 'name', 'revision')
        value['mapping_snapshot'] = {key: source[key] for key in snapshot_keys if key in source}
    if 'mapping' in record:
        value['mapping']=bool(record['mapping'])
    if 'preview' in record:
        objects=record['preview'].get('objects',{})
        value['preview']={'total':len(objects),'objects':{
            k:{'table':v['table'],'matched_columns':v['matched_columns'],'missing_columns':v['missing_columns'][:20]}
            for k,v in list(objects.items())[:20]},'truncated':len(objects)>20,
            'warnings':record['preview'].get('warnings',[])[:10]}
    if record.get('model'):
        value['model']={k:v for k,v in record['model'].items() if k!='profiles'}
    return value


def create_app(config=None,transport=None):
    config=config or Config.environment()
    http=transport or Transport()
    store=Store(config.data_dir,config.encryption_key)
    identity=Identity(config,http)
    packages=Packages(config,http,store)
    sources=DataSources(config,store)
    source_config=SourceConfig(store,http)
    consumer=Consumer(config,http)
    judge_settings=JudgeSettings(config,store)
    judge=Judge(judge_settings,http)
    engine=Engine(store,identity,packages,sources,consumer,judge,
                  task_limit=config.number('max_concurrent_tasks',16), queue_limit=config.number('max_queued_tasks',64),
                  case_limit=config.number('max_concurrent_cases',128),
                  prepare_limit=config.number('max_preparing_tasks',2))
    notifier=Notifier(config,store,http)
    jobs=ArtifactJobs(store,Suggestions(judge,packages,http),notifier)
    delegations=Delegations(config,store,identity)
    engine.on_stop=jobs.schedule
    package_access=PackageAccess(packages)
    jobs.notify_feedback=config.flag('notify_feedback_runs')
    pipeline=Pipeline(config,store,Assistant(judge_settings,http),jobs.schedule)
    intake=Intake(config,store,identity,pipeline.wake)
    feedback_store=FeedbackStore(store)

    @asynccontextmanager
    async def lifespan(app):
        lock=open(config.data_dir/'worker.lock','a')
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            store.recover()
            mapping_drafts.recover_trials(store, sources, startup=True)
            engine.restore()
            store.prune_inputs()
            store.prune_orphans()
            jobs.recover()
            notifier.start()
            pipeline.start()
            import asyncio
            async def maintenance():
                while True:
                    await asyncio.sleep(60)
                    store.prune_inputs()
                    feedback_store.prune()
                    await asyncio.to_thread(mapping_drafts.recover_trials, store, sources)
                    try:
                        await asyncio.to_thread(delegations.maintain)
                    except Failure:
                        pass  # 账号服务暂不可用时下一轮再续期
                    await asyncio.to_thread(app.state.comparisons.sweep)
                    try:
                        await asyncio.to_thread(app.state.sweep_candidates)
                    except Exception:
                        logger.debug('Background candidate sweep failed', exc_info=True)
                    try:
                        await asyncio.to_thread(quality_evidence.retry_outbox, store, http, config, delegations)
                    except Exception:
                        logger.debug('Background quality-evidence outbox retry failed', exc_info=True)
                    try:
                        if judge_settings.default_enabled():
                            health = calibration.judge_health(store, judge_settings)
                            anchor_exists = bool(store.list('admin', 'judge-anchor', 0, 1)['items'])
                            if anchor_exists and (health.get('anchor_stale') or not health.get('anchor_checked')):
                                await asyncio.to_thread(calibration.run_anchor_check, store, judge, judge_settings, reason='weekly_schedule')
                    except Exception:
                        logger.debug('Background anchor calibration check failed', exc_info=True)
            sweeper=asyncio.create_task(maintenance())
            try:
                yield
            finally:
                sweeper.cancel()
                await asyncio.gather(sweeper,return_exceptions=True)
        finally:
            pipeline.stop()
            app.state.mapping_workers.shutdown(wait=True, cancel_futures=True)
            engine.close()
            settled=jobs.close()
            notifier.stop()
            # A report worker still waiting on the judge would crash on a closed database; process exit closes it.
            if settled: store.close()
            lock.close()

    app=FastAPI(title='Evaluation service',lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
    app.state.store,app.state.engine,app.state.jobs,app.state.feedback,app.state.delegations=store,engine,jobs,pipeline,delegations
    prefix='/evaluation/api'

    @app.exception_handler(Failure)
    async def failure_handler(request,exc):
        return JSONResponse(exc.payload(),status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request, exc):
        if request.url.path in (f'{prefix}/dataset-settings', f'{prefix}/dataset-settings/test'):
            issues = []
            for error in exc.errors():
                location = error.get('loc') or ()
                field = location[-1] if location else ''
                definition = DatasetConfig.model_fields.get(field)
                if definition is None:
                    continue
                label = definition.title or str(field)
                kind = error.get('type', '')
                message = ('端口必须是 1–65535 的整数' if field == 'port' else
                           '请填写' + label if kind in ('missing', 'string_too_short') else
                           label + '过长，请缩短后重试' if kind == 'string_too_long' else
                           label + '格式不正确，请检查')
                issues.append({'field': field, 'message': message})
            # Never echo Pydantic input/context: it may contain the database password.
            return JSONResponse({'code': 'invalid_input', 'message': '；'.join(v.get('message', '') for v in issues) or '配置格式不正确，请检查表单',
                                 'details': {'fields': issues}}, status_code=422)
        return JSONResponse({'code':'invalid_input','message':'输入格式无效，请检查字段'},status_code=422)

    @app.middleware('http')
    async def limits(request,call_next):
        # Bound the actual body, including chunked requests, before multipart parsing.
        maximum=50*1024*1024+65536 if request.url.path==f'{prefix}/inputs' else 1024*1024
        try:
            length=int(request.headers.get('content-length','0'))
        except ValueError:
            return JSONResponse({'message':'请求长度无效'},status_code=400)
        if length>maximum:
            return JSONResponse({'message':'请求体超过限制'},status_code=413)
        original=request._receive
        size=0
        async def receive():
            nonlocal size
            message=await original()
            size+=len(message.get('body',b''))
            if size>maximum:
                raise Failure('request_limit','请求体超过限制',413)
            return message
        request._receive=receive
        response=await call_next(request)
        response.headers['Cache-Control']='no-store'
        response.headers['Referrer-Policy']='no-referrer'
        response.headers['X-Content-Type-Options']='nosniff'
        return response

    def actor(request):
        header=request.headers.get('authorization','')
        token=header[7:] if header.startswith('Bearer ') else ''
        return identity.verify(token),token

    mapping_drafts.register(app, prefix, actor, store, packages, sources, consumer, http, Ref)

    def reader(request):
        """Owner, login and package scope of a read: a user's login, or onto-modeling's delegation for one package."""
        grant=delegations.verify(request)
        return (grant['owner'],'',grant['ontology_id']) if grant else (*actor(request),None)

    def refresh_of(request):
        """Refresh token handed over so a long run can renew its login; kept in engine memory only."""
        value=request.headers.get('x-refresh-token','')
        return value if len(value)<=8192 else ''

    def load_run(request,rid):
        """A run the caller may use: their own evaluation run, or a run built from feedback on a package they can see in Hub.

        Returns the run's owner, which keys its records and artifacts, the caller, the caller's token and the run."""
        caller,token=actor(request)
        owner,run=store.find(rid,'runs')
        if run.get('origin')=='consumer_feedback':
            package_access.require(caller,token,(run.get('package_ref') or {}).get('ontology_id'))
        elif owner!=caller:
            raise Failure('not_found','记录不存在或无权访问',404)
        return owner,caller,token,run

    def read_run(request,rid):
        """load_run for a user's login. onto-modeling's delegation reads only the user's own runs of its one package,
        and that package's feedback runs this user confirmed for modeling (the data flywheel optimizes those too)."""
        grant=delegations.verify(request)
        if not grant:
            owner,_,_,run=load_run(request,rid)
            return owner,run
        try:
            return grant['owner'],package_routes.scoped_run(store,grant['owner'],rid,grant['ontology_id'])
        except Failure as exc:
            if exc.code!='not_found': raise
        owner,run=store.find(rid,'runs')
        handed=modeling_result.state(store,jobs,owner,run) or {}
        package=(run.get('base_ref') or run.get('package_ref') or {}).get('ontology_id')
        feedback_of_package=run.get('origin')=='consumer_feedback' and package==grant['ontology_id']
        confirmed_by_owner=(handed.get('confirmed_by')==grant['owner']
                            and handed.get('status') in modeling_result.REPORTABLE)
        if not feedback_of_package or not confirmed_by_owner:
            raise Failure('not_found','记录不存在',404)
        return owner,run

    def evaluation_run(request,rid):
        """Only evaluation runs execute on consumer; runs built from feedback cannot be stopped or resumed."""
        owner,caller,token,run=load_run(request,rid)
        if run.get('origin')=='consumer_feedback':
            raise Failure('not_applicable','用户反馈轮次不执行评测用例，不能停止或恢复',409)
        return owner,token,run

    def resolve_release(owner,run,token):
        """The Hub release of a feedback run's package version, found with the caller's login and kept on the run.

        Feedback names a version only; reading the package for suggestions and filing the run in modeling need the release."""
        ref=run.get('package_ref') or {}
        if ref.get('release_id'): return run
        from urllib.parse import quote
        offset=0
        while offset is not None:
            page=packages.call('GET',f"/api/packages/{quote(ref['ontology_id'],safe='')}/releases?offset={offset}&limit=100",token)
            found=next((item for item in page.get('items') or [] if item.get('version')==ref.get('version')),None)
            if found:
                receipt=release_ref(found)
                return store.save(owner,run['id'],dict(run,package_ref=receipt,base_ref=dict(receipt)))
            offset=page.get('next_offset')
        raise Failure('release_unpublished',f"知识包版本 {ref.get('version') or '（未注明）'} 还没有发布到 Hub，请先在建模中发布该版本",409)

    def login(request,token):
        """The caller's login for work that outlives the request, renewed with its refresh token when one was sent."""
        return engine.token_source(Credential(token,refresh_of(request)))

    def account(request):
        header=request.headers.get('authorization','')
        return identity.account(header[7:] if header.startswith('Bearer ') else '')

    def administrator(request):
        owner,role=account(request)
        if role!='admin': raise Failure('forbidden','需要管理员权限',403,'authorization')
        return owner

    @app.get('/')
    def root():
        # Pages and API keep the /evaluation prefix so a same-origin gateway can route by path.
        return RedirectResponse('/evaluation/',status_code=302)

    @app.get(f'{prefix}/health')
    def health(response:Response):
        # Liveness only, so any origin may check it before opening the evaluation page.
        response.headers['Access-Control-Allow-Origin']='*'
        return {'status':'ok','service':'evaluation'}

    @app.get(f'{prefix}/client-config')
    def client_config():
        # An empty list means only pages on this host name (loopback names count as one) may hand over a login.
        return {'trusted_origins':trusted_origins(config.trusted_origins)}

    @app.post(f'{prefix}/nl2sql/api/v1/{{operation}}')
    def sql_query(operation:str,body:dict,request:Request):
        if operation not in ('query','sql','schema'): raise Failure('not_found','操作不存在',404)
        header=request.headers.get('authorization','')
        return QueryService(config,http,judge_settings,sources.settings).query(body,header[7:] if header.startswith('Bearer ') else '',
                                                                            operation=='sql', metadata=operation=='schema')

    @app.get(f'{prefix}/dataset-settings')
    def dataset_settings_view(request:Request):
        _,role=account(request)
        return sources.settings.view(role=='admin')

    @app.put(f'{prefix}/dataset-settings')
    def dataset_settings_save(body:DatasetConfig,request:Request):
        administrator(request)
        return sources.settings.save(body.model_dump())

    @app.post(f'{prefix}/dataset-settings/test')
    def dataset_settings_test(body:DatasetConfig,request:Request):
        administrator(request)
        return sources.settings.test(body.model_dump())

    @app.get(f'{prefix}/session')
    def session(request:Request):
        header=request.headers.get('authorization','')
        profile=identity.profile(header[7:] if header.startswith('Bearer ') else '')
        current=judge_settings.active(profile['subject'])
        return {'subject':profile['subject'],'user':{'username':profile['username'],'role':profile['role']},
                'judge':{'model':current['model'],'revision':current['revision'],'source':current['source']},
                'judge_configured':current['configured'],'model_configuration':'MODEL-CONFIG-01',
                'feedback_enabled':config.flag('feedback_enabled')}

    @app.get(f'{prefix}/judge-settings')
    def judge_settings_view(request:Request):
        _,role=account(request)
        return judge_settings.view(role=='admin')

    def _trigger_anchor_async(reason):
        if not judge_settings.default_enabled():
            return
        if not store.list('admin', 'judge-anchor', 0, 1)['items']:
            return
        def _bg():
            try:
                calibration.run_anchor_check(store, judge, judge_settings, reason=reason)
            except Exception:
                logger.warning('Async anchor check failed (reason=%s)', reason, exc_info=True)
        threading.Thread(target=_bg, daemon=True, name=f'anchor-{reason}').start()

    def _on_judge_drift(_owner, _rid):
        _trigger_anchor_async('drift_suspected')

    engine.on_judge_drift = _on_judge_drift

    @app.put(f'{prefix}/judge-settings')
    def judge_settings_save(body:JudgeConfig,request:Request):
        judge_settings.save(body.base_url,body.model,body.api_key,administrator(request))
        _trigger_anchor_async('judge_config_changed')
        return judge_settings.view(True)

    @app.delete(f'{prefix}/judge-settings')
    def judge_settings_reset(request:Request):
        administrator(request)
        judge_settings.reset()
        _trigger_anchor_async('judge_config_changed')
        return judge_settings.view(True)

    @app.put(f'{prefix}/judge-settings/enabled')
    def judge_settings_switch(body:JudgeSwitch,request:Request):
        judge_settings.set_default_enabled(body.enabled,administrator(request))
        if body.enabled:
            _trigger_anchor_async('judge_config_changed')
        return judge_settings.view(True)

    @app.post(f'{prefix}/judge-settings/test')
    def judge_settings_test(body:JudgeConfig,request:Request):
        # Runs the same structured-verdict check as run preflight, without saving.
        administrator(request)
        candidate=dict(judge_settings.candidate(body.base_url,body.model,body.api_key),revision='test')
        try:
            judge.preflight(candidate)
        except Failure as exc:
            raise connection_test_failure(exc) from exc
        return {'ok':True}

    # Personal configuration: overrides the shared default for the caller's own new runs only.
    @app.get(f'{prefix}/judge-settings/me')
    def judge_settings_mine(request:Request):
        owner,_=actor(request)
        return judge_settings.personal_view(owner)

    @app.put(f'{prefix}/judge-settings/me')
    def judge_settings_save_mine(body:JudgeConfig,request:Request):
        owner,_=actor(request)
        judge_settings.save_personal(owner,body.base_url,body.model,body.api_key)
        return judge_settings.personal_view(owner)

    @app.delete(f'{prefix}/judge-settings/me')
    def judge_settings_reset_mine(request:Request):
        owner,_=actor(request)
        judge_settings.reset_personal(owner)
        return judge_settings.personal_view(owner)

    @app.post(f'{prefix}/judge-settings/me/test')
    def judge_settings_test_mine(body:JudgeConfig,request:Request):
        owner,_=actor(request)
        candidate=dict(judge_settings.candidate(body.base_url,body.model,body.api_key,owner),revision='test')
        try:
            judge.preflight(candidate)
        except Failure as exc:
            raise connection_test_failure(exc) from exc
        return {'ok':True}

    @app.post(f'{prefix}/auth/{{operation}}')
    def auth(operation:str,body:dict):
        if operation=='refresh':
            payload={'grant_type':'refresh_token','refresh_token':body.get('refresh_token','')}
        elif operation=='login':
            payload={'grant_type':'password','username':body.get('username',''),'password':body.get('password','')}
        else: raise Failure('not_found','操作不存在',404)
        try:
            result=http.json('POST',config.auth_url,'/token',json=payload,limit=16384)
        except Failure as exc:
            if operation=='refresh' and exc.upstream_status in (400, 401):
                raise Failure('refresh_invalid','登录已过期，请重新认证后继续查看',400,'authorization') from exc
            raise
        return {k:result[k] for k in ('access_token','refresh_token','expires_in','token_type') if k in result}

    @app.get(f'{prefix}/packages')
    def list_packages(request:Request,offset:int=Query(0,ge=0),limit:int=Query(20,ge=1,le=100)):
        _,token=actor(request)
        return packages.call('GET',f'/api/packages?offset={offset}&limit={limit}',token)

    @app.get(f'{prefix}/packages/{{pid}}/releases')
    def list_releases(pid:str,request:Request,offset:int=Query(0,ge=0)):
        from urllib.parse import quote
        _,token=actor(request)
        return packages.call('GET',f"/api/packages/{quote(pid,safe='')}/releases?offset={offset}&limit=20",token)

    @app.get(f'{prefix}/packages/{{pid}}/releases/{{rid}}/solver-operations')
    def solver_operations(pid:str,rid:str,request:Request):
        """Enabled solver operations of one release, for editing solver validation sets; at most 64."""
        _,token=actor(request)
        raw,receipt=packages.fetch({'ontology_id':pid,'release_id':rid},token)
        return {'release_id':receipt['release_id'],'version':receipt['version'],'operations':solver_validation.operations(raw)}

    @app.get(f'{prefix}/packages/{{pid}}/releases/{{rid}}/solver-golden-cases')
    def solver_golden_cases(pid:str,rid:str,request:Request):
        """The release's decision.v2 golden cases as solver validation cases (request and expect), at most 20."""
        _,token=actor(request)
        raw,receipt=packages.fetch({'ontology_id':pid,'release_id':rid},token)
        return {'release_id':receipt.get('release_id'),'version':receipt.get('version'),
                **solver_validation.golden_cases(raw)}

    @app.get(f'{prefix}/packages/{{pid}}/releases/{{rid}}')
    def release_receipt(pid:str,rid:str,request:Request):
        from urllib.parse import quote
        _,token=actor(request)
        return packages.call('GET',f"/api/packages/{quote(pid,safe='')}/releases/{quote(rid,safe='')}",token)

    def definition(kind,body,owner,existing=None,token=None):
        if not isinstance(body,dict) or not isinstance(body.get('name'),str) or not 0<len(body['name'])<=128:
            raise Failure('definition_invalid','需要有效名称',422)
        if kind=='solver-sets':
            return solver_validation.definition(body)
        if kind=='eval-sets':
            if existing and existing.get('execution_kind') == 'mcp':
                raise Failure('execution_mismatch', '不能修改此评测集', 422)
            if body.get('execution_kind') == 'qa':
                body = {key: value for key, value in body.items() if key != 'execution_kind'}
            if set(body)-{'name','cases','revision'}: raise Failure('definition_invalid','未知评测集字段',422)
            cases=body.get('cases',[])
            if not isinstance(cases,list) or not 0<len(cases)<=500: raise Failure('case_limit','用例数须为 1–500',422)
            prev_by_id = {c['case_id']: c for c in (existing.get('cases') or []) if isinstance(c, dict) and c.get('case_id')} if existing else {}
            seen_case_ids = set()
            normalized=[]
            import re as _re, secrets as _secrets
            _cid_re = _re.compile(r'^c_[a-f0-9]{12}$')
            _allowed_case_keys = {'id','case_id','case_rev','content_digest','question','reference','execution_mode',
                                  'tags','expect','critical','allow_clarification','data_revision','source',
                                  'parent_case_id','assertions'}
            for i,case in enumerate(cases):
                if not isinstance(case,dict) or not isinstance(case.get('question'),str) or not 0<len(case['question'])<=10000:
                    raise Failure('case_invalid','用例问题格式无效',422)
                if 'split' in case:
                    raise Failure('split_forbidden','分区 split 由系统管理，导入或保存评测集时不允许指定',422)
                if set(case) - _allowed_case_keys:
                    raise Failure('case_invalid','用例包含未知字段',422)
                reference=case.get('reference','')
                if not isinstance(reference,str) or len(reference)>20000:
                    raise Failure('case_invalid','参考答案格式无效',422)
                requested=case.get('execution_mode','auto')
                execution_evidence.requirement(case['question'],requested)
                cid = case.get('case_id')
                if cid is not None:
                    if not isinstance(cid,str) or not _cid_re.fullmatch(cid):
                        raise Failure('case_invalid','case_id 格式无效（须为 c_ 加 12 位十六进制）',422)
                else:
                    cid = 'c_' + _secrets.token_hex(6)
                if cid in seen_case_ids:
                    raise Failure('case_duplicate','同一评测集中存在重复的 case_id',422)
                seen_case_ids.add(cid)
                cdigest = digest([case['question'], reference])
                prev = prev_by_id.get(cid)
                if prev:
                    prev_digest = prev.get('content_digest') or digest([prev.get('question',''), prev.get('reference','')])
                    prev_rev = int(prev.get('case_rev') or 1)
                    crev = prev_rev + 1 if prev_digest != cdigest else prev_rev
                else:
                    crev = 1
                item = dict(id=str(i), case_id=cid, case_rev=crev, content_digest=cdigest,
                            question=case['question'], reference=reference)
                if requested != 'auto':
                    item['execution_mode'] = requested
                if 'tags' in case and case['tags'] is not None:
                    if not isinstance(case['tags'], (dict, list)) or len(str(case['tags'])) > 4000:
                        raise Failure('case_invalid','tags 格式无效',422)
                    item['tags'] = case['tags']
                if 'expect' in case and case['expect'] is not None:
                    exp = case['expect']
                    if not isinstance(exp, dict) or len(str(exp)) > 8000:
                        raise Failure('case_invalid','expect 格式无效',422)
                    _allowed_expect_keys = {'values', 'refusal', 'operations', 'forbidden_operations', 'entities', 'strict_path'}
                    if set(exp) - _allowed_expect_keys:
                        raise Failure('case_invalid','expect 包含未知字段',422)
                    if 'refusal' in exp and exp['refusal'] is not None and not isinstance(exp['refusal'], bool):
                        raise Failure('case_invalid','expect.refusal 必须是布尔值',422)
                    if 'strict_path' in exp and exp['strict_path'] is not None and not isinstance(exp['strict_path'], bool):
                        raise Failure('case_invalid','expect.strict_path 必须是布尔值',422)
                    for list_key in ('operations', 'forbidden_operations', 'entities'):
                        if list_key in exp and exp[list_key] is not None:
                            if not isinstance(exp[list_key], list) or any(not isinstance(x, str) or not x.strip() for x in exp[list_key]):
                                raise Failure('case_invalid',f'expect.{list_key} 必须是非空字符串列表',422)
                    if 'values' in exp and exp['values'] is not None:
                        if not isinstance(exp['values'], list) or any(not isinstance(v, dict) or 'value' not in v for v in exp['values']):
                            raise Failure('case_invalid','expect.values 必须是含 value 的对象列表',422)
                    item['expect'] = exp
                if 'critical' in case and case['critical'] is not None:
                    if not isinstance(case['critical'], bool):
                        raise Failure('case_invalid','critical 必须是布尔值',422)
                    item['critical'] = case['critical']
                if 'allow_clarification' in case and case['allow_clarification'] is not None:
                    if not isinstance(case['allow_clarification'], bool):
                        raise Failure('case_invalid','allow_clarification 必须是布尔值',422)
                    item['allow_clarification'] = case['allow_clarification']
                if 'data_revision' in case and case['data_revision'] is not None:
                    if not isinstance(case['data_revision'], str) or len(case['data_revision']) > 128:
                        raise Failure('case_invalid','data_revision 格式无效',422)
                    item['data_revision'] = case['data_revision']
                if 'source' in case and case['source'] is not None:
                    _valid_sources = {'manual', 'feedback', 'user_feedback', 'consumer_feedback', 'error_qa', 'metamorphic', 'imported'}
                    src = case['source']
                    if isinstance(src, str):
                        if src not in _valid_sources:
                            raise Failure('case_invalid','source 枚举无效',422)
                    elif isinstance(src, dict):
                        if len(str(src)) > 2000 or (src.get('type') and src.get('type') not in _valid_sources):
                            raise Failure('case_invalid','source 格式或枚举无效',422)
                    else:
                        raise Failure('case_invalid','source 格式无效',422)
                    item['source'] = src
                if 'parent_case_id' in case and case['parent_case_id'] is not None:
                    if not isinstance(case['parent_case_id'], str) or not _cid_re.fullmatch(case['parent_case_id']):
                        raise Failure('case_invalid','parent_case_id 格式无效',422)
                    item['parent_case_id'] = case['parent_case_id']
                if 'assertions' in case and case['assertions'] is not None:
                    if not isinstance(case['assertions'], list) or len(case['assertions']) > 50:
                        raise Failure('case_invalid','assertions 格式无效',422)
                    item['assertions'] = case['assertions']
                normalized.append(item)
            return dict(name=body['name'],cases=normalized)
        if len(body['name']) > 64 and (not existing or existing.get('name') != body['name']):
            raise Failure('name_invalid', '数据源名称最多 64 个字符', 422)
        if body.get('mode') == 'workspace':
            return workspace_sources.definition(consumer,token,body)
        if body.get('provider') in workspace_sources.DIRECT or body.get('purpose') == 'search':
            if (body.get('mode') != 'connection' or set(body) - {'name','mode','provider','purpose','connection','revision'}
                    or body.get('provider') not in workspace_sources.DIRECT | {'neo4j'}):
                raise Failure('definition_invalid', '独立连接不接受文件或导入参数', 422)
            provider, purpose = body['provider'], body.get('purpose', 'business')
            config = workspace_sources.direct_config(store, provider, purpose, body.get('connection'), existing)
            if provider in ('neo4j', 'hugegraph'):
                for key in GRAPH_SCOPE_KEYS:
                    if isinstance(config.get(key), str):
                        config[key] = config[key].strip()
                if config.get('workspace_property', '') == '':
                    config['workspace_property'] = 'd2o_workspace_id'
                check_graph_access(consumer, token, config)
            target = workspace_sources.direct_request(consumer, token, provider, purpose, config, 'validate')
            if target.get('provider_id') != provider or target.get('purpose') != purpose:
                raise Failure('target_changed', '数据源能力不匹配', 409)
            public_keys = workspace_sources.TARGET_KEYS - {'target_ref', 'source_revision', 'scope_label'}
            return dict(name=body['name'], mode='connection', provider=provider, purpose=purpose,
                        direct_runtime=True, target={key: target[key] for key in public_keys if key in target},
                        connection=store.encrypt(config), import_data=False, input_ids=[])
        if set(body)-{'name','mode','provider','input_ids','connection','tables','import_data','revision'}:
            raise Failure('definition_invalid','未知数据源字段',422)
        if 'import_data' in body and not isinstance(body['import_data'],bool):
            raise Failure('import_flag_invalid','导入选项必须是布尔值',422)
        mode=body.get('mode','none')
        if mode not in ('none','dataset','connection'): raise Failure('mode_invalid','数据源模式无效',422)
        provider=body.get('provider','nl2sql_http')
        if 'connection' in body and not isinstance(body['connection'],dict): raise Failure('connection_invalid','连接配置需要对象',422)
        if mode=='dataset' and provider=='neo4j':
            raise Failure('graph_connection_required','图模式请选择 connection 并显式允许数据导入',422)
        if provider not in ('neo4j','nl2sql_http','nl2sql_template'): raise Failure('provider_invalid','不支持的数据源',422)
        ids=body.get('input_ids',[])
        if not isinstance(ids,list) or len(ids)>20 or any(not isinstance(fid,str) or not 0<len(fid)<=128 for fid in ids):
            raise Failure('input_limit','最多 20 个有效文件句柄',422)
        for fid in ids: store.get(owner,fid,'inputs')
        tables=body.get('tables',{})
        if not isinstance(tables,dict) or len(tables)>100:
            raise Failure('table_limit','表定义超过限制',422)
        if any(not isinstance(cols,list) or len(cols)>256 or any(not isinstance(col,str) or len(col)>64 for col in cols) for cols in tables.values()):
            raise Failure('table_invalid','表字段定义无效',422)
        value=dict(name=body['name'],mode=mode,provider=provider,input_ids=ids,tables=body.get('tables',{}),import_data=bool(body.get('import_data')))
        # Form payloads use a narrow connection schema; older API connections remain readable.
        form=body.get('connection',{})
        graph_form=provider=='neo4j' and any(key in form for key in GRAPH_SCOPE_KEYS)
        form_payload='evaluation_workspace_id' in form or graph_form
        if mode=='connection' and form_payload:
            connection=source_config.connection(owner,provider,body.get('connection'),existing)
            value['connection']=store.encrypt(connection)
        elif 'connection' in body:
            if not isinstance(body['connection'],dict): raise Failure('connection_invalid','连接配置需要对象',422)
            value['connection']=store.encrypt(body['connection'])
        elif existing and existing.get('connection'): value['connection']=existing['connection']
        if mode=='connection' and not value.get('connection'): raise Failure('connection_missing','需要连接配置',422)
        if mode=='connection' and provider=='neo4j':
            config=store.decrypt(value['connection'])
            if config.get('workspace_value'):
                check_graph_access(consumer,token,config,value['import_data'])
            elif form_payload:
                validate_graph_scope(config,value['import_data'])
        return value

    @app.get(f'{prefix}/connection-schemas')
    def connection_schemas(request:Request):
        _, token = actor(request)
        return consumer.call('GET', '/evaluation-connections', token, headers=consumer.traffic())

    @app.post(f'{prefix}/data-source-tests')
    def test_source_connection(body:SourceConnectionTest,request:Request):
        owner,token=actor(request)
        existing=store.get(owner,body.data_source_id,'data-sources') if body.data_source_id else None
        if body.provider in workspace_sources.DIRECT | {'neo4j'}:
            if body.provider == 'neo4j' and body.purpose == 'business':
                config = source_config.connection(owner, body.provider, body.connection, existing)
            else:
                config = workspace_sources.direct_config(store, body.provider, body.purpose, body.connection, existing)
            result = workspace_sources.direct_request(consumer, token, body.provider, body.purpose, config, 'test')
            if result.get('success') is not True:
                raise Failure('connection_unavailable', '连接测试失败', 422)
            return dict(success=True, message='连接测试通过，尚未检查图数据隔离范围。' if body.provider in ('neo4j', 'hugegraph') else '连接测试通过')
        connection=source_config.connection(owner,body.provider,body.connection,existing)
        return source_config.test_connection(body.provider,connection)

    @app.post(f'{prefix}/graph-import-checks')
    def inspect_graph(body:GraphInspection,request:Request):
        owner,token=actor(request)
        prep=store.get(owner,body.preparation_id,'preparations') if body.preparation_id else None
        source=prep['source'] if prep else store.get(owner,body.data_source_id,'data-sources')
        if prep:
            ref=body.package_ref.model_dump()
            package_changed=any(ref[key]!=prep['base'][key] for key in ('ontology_id','release_id'))
            if prep['status']!='ready' or source.get('id')!=body.data_source_id or package_changed:
                raise Failure('graph_check_stale','准备结果与当前数据源或知识包不一致，请重新准备',409,'data_import')
        if source.get('provider') == 'neo4j' and source.get('import_data'):
            check_import_workspace(consumer,token,store.decrypt(source['connection']))
        _,receipt=packages.fetch(body.package_ref.model_dump(),token)
        return sources.graph.inspect(owner,source,receipt['ontology_id'],body.preparation_id,prep)

    @app.get(f'{prefix}/inputs/{{rid}}')
    def input_metadata(rid:str,request:Request):
        owner,_=actor(request)
        return public(store.get(owner,rid,'inputs'))

    def graph_import_rows(source, ontology_id, tables, mapping, preview):
        connection=GraphImports.connection(store,source,ontology_id)
        return GraphImports.converted_rows(tables,mapping,preview.get('relations',{}),scope=graph_scope(connection))

    @app.post(f'{prefix}/data-source-previews')
    def source_preview(body:SourcePreview,request:Request):
        owner,token=actor(request)
        source=store.get(owner,body.data_source_id,'data-sources')
        _,tables=sources.freeze(owner,source)
        raw,receipt=packages.fetch(body.package_ref.model_dump(),token)
        graph=source.get('provider')=='neo4j'
        mapping, preview = mapping_drafts.prepare_input(raw, {name: table['columns'] for name, table in tables.items()}, graph) if tables else (None, {'objects':{},'warnings':[]})
        converted=graph_import_rows(source,receipt['ontology_id'],tables,mapping,preview) if graph and source.get('import_data') else None
        objects=[]
        for name,item in preview['objects'].items():
            table=tables.get(item.get('table'),{})
            count=len(table.get('rows',[]))
            if converted is not None and name in converted:
                keys=mapping['objects'][name]['primary_key']
                count=len({tuple(row[key] for key in keys) for row in converted[name]})
            elif graph and mapping and name in mapping['objects']:
                indices=graph_keys(name,mapping['objects'][name],table)
                if indices:
                    count=len({tuple(row[i] for i in indices) for row in table.get('rows',[])})
            objects.append({'name':name,'table':item.get('table'),'matched_columns':item.get('matched_columns',[]),'missing_columns':item.get('missing_columns',[]),'instances':count})
        relations=[]
        for left,edges in preview.get('relations',{}).items():
            for edge in edges:
                right=edge['target']
                try:
                    l,r=mapping['objects'][left],mapping['objects'][right]
                    lk=edge.get('sourceJoinProperty') or l['primary_key'][0]
                    rk=edge.get('targetJoinProperty') or r['primary_key'][0]
                    # Count distinct primary-key pairs without materializing a potentially
                    # quadratic join; matching MERGE semantics, nulls never join.
                    def keyed(name,obj):
                        if converted is not None:
                            return [(row,tuple(row[key] for key in obj['primary_key'])) for row in converted[name]]
                        table=tables[obj['sources'][0]['resource']]
                        indices=[table['columns'].index(obj['sources'][0]['fields'][k]['source_column']) for k in obj['primary_key']]
                        fields=obj['sources'][0]['fields']
                        return [({field:row[table['columns'].index(rule['source_column'])] for field,rule in fields.items()},
                                 tuple(row[i] for i in indices)) for row in table['rows']]
                    targets={}
                    for row,key in keyed(right,r):
                        if row[rk] is not None: targets.setdefault(row[rk],set()).add(key)
                    origins={}
                    for row,key in keyed(left,l):
                        if row[lk] is not None: origins.setdefault(row[lk],set()).add(key)
                    count=sum(len(keys)*len(targets.get(value,set())) for value,keys in origins.items())
                except (KeyError,IndexError,ValueError):
                    count=None
                relations.append({'source':left,'target':right,'relation':edge['relation'],'instances':count})
        return {'objects':objects[:100],'relations':relations[:100],'warnings':preview.get('warnings',[])[:20],
                'skipped':preview.get('skipped',[])[:20],'truncated':len(objects)>100 or len(relations)>100,
                'entity_count':len(objects),'instances':sum(o['instances'] for o in objects),
                'relationship_count':sum(r['instances'] or 0 for r in relations),'graph':graph}

    # Register fixed paths: never let callers read internal record kinds.
    def register_definitions(kind):
        def listing(request:Request,offset:int=Query(0,ge=0)):
            owner,_=actor(request)
            page=store.list(owner,kind,offset)
            page['items']=[dict(public(item),**source_config.scope_summary(item))
                           if kind=='data-sources' else public(item) for item in page['items']]
            return page
        def ensure_eval_set_migrated(owner, item):
            cases = item.get('cases') or []
            changed = False
            migrated = []
            for idx, c in enumerate(cases):
                c = dict(c)
                if not c.get('case_id'):
                    c['case_id'] = 'c_' + digest([item['id'], idx, c.get('question','')])[:12]
                    changed = True
                if not c.get('content_digest'):
                    c['content_digest'] = digest([c.get('question',''), c.get('reference','')])
                    changed = True
                if not c.get('case_rev'):
                    c['case_rev'] = 1
                    changed = True
                migrated.append(c)
            if changed:
                item = dict(item, cases=migrated)
                item = store.save(owner, item['id'], item)
            if store.get_eval_set_revision(item['id'], item['revision'], owner) is None:
                store.put_eval_set_revision(item['id'], item['revision'], owner, digest(item['cases']),
                                            {'name': item['name'], 'cases': item['cases']}, owner)
            return item
        def get(rid:str,request:Request):
            owner,_=actor(request)
            item=store.get(owner,rid,kind)
            if kind=='eval-sets':
                item=ensure_eval_set_migrated(owner,item)
            return source_config.view(owner,item) if kind=='data-sources' else item
        def create(body:dict,request:Request):
            owner,token=actor(request)
            limit = config.number('max_data_sources', 50) if kind == 'data-sources' else 50
            if store.list(owner, kind)['total'] >= limit:
                label = '数据源配置' if kind == 'data-sources' else '评测集'
                raise Failure('definition_limit', f'{label}已达 {limit} 个上限，请复用已有配置或联系管理员。', 409)
            created=store.create(owner,kind,definition(kind,body,owner,token=token))
            if kind=='eval-sets':
                store.put_eval_set_revision(created['id'],created['revision'],owner,digest(created['cases']),
                                            {'name':created['name'],'cases':created['cases']},owner)
            return public(created)
        def update(rid:str,body:dict,request:Request):
            owner,token=actor(request)
            old=store.get(owner,rid,kind)
            if kind=='eval-sets':
                old=ensure_eval_set_migrated(owner,old)
            if not isinstance(body.get('revision'),int): raise Failure('revision_required','需要记录修订号',422)
            saved=store.save(owner,rid,definition(kind,body,owner,old,token),body['revision'])
            if kind=='eval-sets':
                store.put_eval_set_revision(saved['id'],saved['revision'],owner,digest(saved['cases']),
                                            {'name':saved['name'],'cases':saved['cases']},owner)
            return public(saved)
        def delete(rid:str,request:Request):
            owner,_=actor(request)
            store.get(owner,rid,kind)
            store.delete(owner,rid)
            return {'deleted':True}
        app.add_api_route(prefix+'/'+kind,listing,methods=['GET'])
        app.add_api_route(prefix+'/'+kind,create,methods=['POST'])
        app.add_api_route(prefix+'/'+kind+'/{rid}',get,methods=['GET'])
        app.add_api_route(prefix+'/'+kind+'/{rid}',update,methods=['PUT'])
        app.add_api_route(prefix+'/'+kind+'/{rid}',delete,methods=['DELETE'])
    for kind in ('eval-sets','data-sources','solver-sets'): register_definitions(kind)

    @app.get(f'{prefix}/workspace-connections')
    def workspace_connections(request:Request):
        _,token=actor(request)
        return workspace_sources.connections(consumer,token)

    @app.get(f'{prefix}/workspace-source-options')
    def workspace_source_options(request:Request,workspace_id:str='',ontology_id:str=''):
        _,token=actor(request)
        return {'items':workspace_sources.options(consumer,token,workspace_id,ontology_id)}

    @app.post(f'{prefix}/workspace-graph-scope')
    def workspace_graph_scope(request:Request,body:dict):
        _,token=actor(request)
        return workspace_sources.graph_scope(consumer,token,body)

    @app.get(f'{prefix}/workspaces')
    def workspace_options(request:Request):
        _,token=actor(request)
        return {'items':consumer.workspace_options(token)}

    @app.post(f'{prefix}/workspaces',status_code=201)
    def create_workspace(body:WorkspaceCreate,request:Request):
        _,token=actor(request)
        return consumer.create_user_workspace(token,body.model_dump())

    @app.get(f'{prefix}/workspaces/{{workspace_id}}')
    def validate_workspace(workspace_id:str,request:Request,ontology_id:str=Query('',pattern=r'^[A-Za-z0-9_-]{0,128}$')):
        _,token=actor(request)
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}',workspace_id):
            raise Failure('workspace_invalid','工作空间绑定无效，请重新选择',422)
        return consumer.validate_workspace(token,workspace_id,ontology_id)

    @app.put(f'{prefix}/data-sources/{{rid}}/scope')
    def source_scope(rid:str,body:SourceScope,request:Request):
        """Only the isolation scope changes; the connection and its secrets stay as saved."""
        owner,token=actor(request)
        record=store.get(owner,rid,'data-sources')
        if record.get('mode')!='connection' or not record.get('connection') or record.get('direct_runtime'):
            raise Failure('scope_unsupported','只有外部连接数据源需要隔离范围',422)
        connection=source_config.scope(owner,record,body.model_dump(exclude={'revision'}))
        if record['provider']!='neo4j':
            consumer.validate_workspace(token,connection['evaluation_workspace_id'])
        else:
            check_graph_access(consumer,token,connection,record.get('import_data'))
        return source_config.view(owner,store.save(owner,rid,{**record,'connection':store.encrypt(connection)},body.revision))

    @app.post(f'{prefix}/inputs')
    async def upload(request:Request,file:UploadFile=File(...)):
        owner,_=actor(request)
        raw=await file.read(50*1024*1024+1)
        tables=read_tables(raw,file.filename or '')
        record=store.create(owner,'inputs',dict(name=file.filename,size=len(raw),digest=digest(raw),
            tables={k:v['columns'] for k,v in tables.items()},content=store.encrypt(tables),created=time.time()))
        return public(record)

    @app.post(f'{prefix}/package-preparations')
    def prepare(body:Prepare,request:Request):
        owner,token=actor(request)
        return prepare_package(owner,token,body)

    def prepare_package(owner,token,body):
        intent=body.model_dump(exclude={'workspace_id'} if not body.workspace_id else set())
        solver = body.run_type == 'solver'
        if not solver:
            intent.pop('run_type')
        elif body.mapping_id or body.draft_id or body.draft_revision is not None:
            raise Failure('execution_mismatch', '求解验证不能指定问答映射', 422)
        if not body.mapping_id:
            intent.pop('mapping_id')
        if not body.draft_id and body.draft_revision is None:
            for key in ('execution_kind', 'draft_id', 'draft_revision'):
                intent.pop(key)
        # Idempotency is checked before resolving mutable definitions again.
        prep=store.create(owner,'preparations',dict(status='pending',intent=intent),body.request_id,identity=intent)
        if prep['status']=='ready': return public(checked_preparation(owner,prep,token))
        if not prep.get('source'):
            source=store.get(owner,body.data_source_id,'data-sources') if body.data_source_id else {'mode':'none'}
            if (source.get('workspace_ref') or source).get('purpose') == 'search':
                raise Failure('capability_missing', '请选择业务数据源进行评测', 422)
            if source['mode']=='connection' and source.get('provider') in ('neo4j','hugegraph'):
                check_graph_access(consumer,token,store.decrypt(source['connection']),source.get('import_data'))
            if solver and source['mode'] == 'workspace':
                raise Failure('execution_mismatch', '求解验证不支持引用工作空间', 422)
            if source['mode']=='workspace':
                ref=source['workspace_ref']
                if ref['ontology_id']!=body.package_ref.ontology_id:
                    raise Failure('base_mismatch','引用的知识包与本轮不一致',422)
                workspace_sources.resolve(consumer,token,ref)
                raw,base=packages.fetch(body.package_ref.model_dump(),token)
                source,mapping=mcp_cases.freeze(store,owner,body,source,base,packages,token,raw)
                return public(store.save(owner,prep['id'],dict(status='ready', intent=intent, base=base,
                    package_ref=base, source=source, mapping=mapping, preview={}, changed=False,
                    execution_kind=body.execution_kind, relation_validation=validate_relations(raw)), prep['revision']))
            uses_mapping = body.mapping_id or body.draft_id or source.get('direct_runtime')
            if uses_mapping and source['mode'] in ('connection', 'dataset'):
                if solver and source.get('direct_runtime'):
                    raise Failure('execution_mismatch', '请选择问答评测', 422)
                raw,base = packages.fetch(body.package_ref.model_dump(),token)
                mode = 'graph' if source.get('provider') == 'neo4j' else 'sql'
                target = dict(mapping_modes=[mode], execution_kinds=['qa'], mapping_requirement='required')
                local = dict(source, target=source.get('target', target), workspace_ref={'purpose':source.get('purpose','business')})
                frozen,mapping = mcp_cases.freeze(store,owner,body.model_copy(update={'workspace_id':''}),local,base,packages,token,raw)
                frozen.pop('workspace_ref')
                frozen['independent_mapping'] = True
                if source.get('provider') == 'neo4j' and not source.get('direct_runtime'):
                    source_config.require_scope(frozen)
                frozen,tables = sources.freeze(owner,frozen)
                preview = {}
                if source.get('provider') == 'neo4j' and source.get('import_data'):
                    preview = mapping_drafts.import_relations(raw, mapping, tables)
                    graph_import_rows(frozen, base['ontology_id'], tables, mapping, preview)
                return public(store.save(owner,prep['id'],dict(status='ready', intent=intent, base=base,
                    package_ref=base, source=frozen, mapping=mapping, preview=preview, changed=False,
                    execution_kind=body.execution_kind, relation_validation=validate_relations(raw)), prep['revision']))
            if body.mapping_id or body.draft_id or body.draft_revision is not None:
                raise Failure('capability_missing','当前来源不支持此执行上下文',422)
            graph_import=source.get('provider')=='neo4j' and source.get('import_data')
            if not solver and source['mode'] == 'connection':
                raise Failure('mapping_required', '该数据源必须选择 Mapping 和版本，请选择已发布版本或试查通过的草稿', 422)
            source_config.require_scope(source)
            workspace_binding=None
            if source['mode'] == 'none' or (solver and source['mode'] == 'connection'):
                if not body.workspace_id:
                    raise Failure('workspace_required','请先选择或新建工作空间',422,'workspace_prepare')
                workspace_binding=engine.validate_run_workspace(
                    token,{'id':body.workspace_id},source,body.package_ref.ontology_id)
            source,tables=sources.freeze(owner,source)
            raw,base=packages.fetch(body.package_ref.model_dump(),token)
            mapping, preview = mapping_drafts.prepare_input(raw, {name: table['columns'] for name, table in tables.items()},
                                         source.get('provider') == 'neo4j') if tables else (None, {})
            if graph_import:
                preview.update(mapping_drafts.import_relations(raw, mapping, tables))
                graph_import_rows(source,base['ontology_id'],tables,mapping,preview)
            prep=store.save(owner,prep['id'],dict(status='pending',intent=intent,base=base,source=source,
                mapping=mapping,preview=preview,changed=False,workspace_binding=workspace_binding,relation_validation=validate_relations(raw)))
        base_validation={'rule_version':RELATION_RULE_VERSION,'package_digest':prep['base'].get('package_digest')}
        if prep.get('relation_validation') != base_validation:
            raw, _ = packages.fetch(prep['base'],token)
            prep['relation_validation']=validate_relations(raw)
        if not solver and prep['source']['mode'] in ('connection', 'dataset'):
            if not prep['mapping'] or any(not obj.get('primary_key') for obj in prep['mapping']['objects'].values()):
                raise Failure('mapping_required', '请先完成独立映射', 422)
            raw,_ = packages.fetch(prep['base'],token)
            definitions = mapping_drafts.definitions(raw)
            if any(not definitions.get(name, {}).get('primary_key') or definitions[name]['primary_key'] != obj['primary_key']
                   for name, obj in prep['mapping']['objects'].items()):
                raise Failure('mapping_required', '请先确认完整主键并试查映射', 422)
            prep['source'].update(independent_mapping=True, check_id=uuid.uuid4().hex,
                **mapping_drafts.definition_hashes(definitions), effective_digest='sha256:' + digest(prep['mapping']))
            prep.update(changed=False, workspace_binding=None, execution_kind='qa')
        ref=prep['base']
        prep.update(status='ready',changed=False,package_ref=ref,relation_validation={
            'rule_version':RELATION_RULE_VERSION,'package_digest':ref['package_digest']})
        return public(store.save(owner,prep['id'],prep))

    def checked_preparation(owner, prep, token):
        expected = {'rule_version': RELATION_RULE_VERSION, 'package_digest': prep['package_ref'].get('package_digest')}
        if prep.get('relation_validation') == expected:
            return prep
        raw, _ = packages.fetch(prep['package_ref'], token)
        prep['relation_validation'] = validate_relations(raw)
        return store.save(owner, prep['id'], prep, prep['revision'])

    @app.get(f'{prefix}/package-preparations/{{rid}}')
    def preparation(rid:str,request:Request):
        owner,_=actor(request)
        return public(store.get(owner,rid,'preparations'))

    @app.post(f'{prefix}/package-publications')
    def publication(body:Publication,request:Request):
        owner,token=actor(request)
        return packages.replay_publication(owner, body.preparation_id, token, body.request_id)

    @app.get(f'{prefix}/package-publications')
    def publications(request:Request,offset:int=Query(0,ge=0)):
        owner,_=actor(request)
        page=store.list(owner,'publications',offset)
        page['items']=[public(item) for item in page['items']]
        return page

    @app.get(f'{prefix}/package-publications/{{rid}}')
    def publication_status(rid:str,request:Request):
        owner,_=actor(request)
        return public(store.get(owner,rid,'publications'))

    @app.post(f'{prefix}/runs',status_code=202)
    def start(body:Start,request:Request):
        owner,token=actor(request)
        return start_run(owner,token,refresh_of(request),body)

    @app.post(f'{prefix}/runs/{{rid}}/reruns',status_code=202)
    def rerun(rid:str,body:Rerun,request:Request):
        """The same evaluation set, data source, model and concurrency as data evaluation ``rid``, on another release.

        With a user's login, or with onto-modeling's delegation for the package while the user is away: the
        new run then runs on the login stored with the delegation. A Neo4j import checks the graph scope first:
        old data that is not exactly what an earlier evaluation imported waits for the user's own confirmation."""
        grant=delegations.verify(request)
        if grant:
            owner=grant['owner']
            if body.package_ref.ontology_id!=grant['ontology_id']: raise Failure('not_found','记录不存在',404)
            if body.replace_existing_graph:
                raise Failure('forbidden','删除旧图数据需要用户本人确认',403,'authorization')
        else:
            owner,token=actor(request)
        source=package_routes.scoped_run(store,owner,rid,body.package_ref.ontology_id)
        if source.get('run_type','data')!='data' or source.get('execution_kind') == 'mcp':
            raise Failure('not_applicable','只能沿用数据评测的配置重新评测',409)
        frozen = source['source']
        independent = frozen['mode'] == 'workspace' or frozen.get('independent_mapping')
        if independent:
            intent = dict(parent_run_id=rid, package_ref=body.package_ref.model_dump(), data_source_id=frozen['id'])
            accepted = store.lookup_request(owner, 'preparations', body.request_id+'-prep', intent)
            if accepted:
                replay = rerun_start(body, accepted, source)
                existing = store.lookup_request(owner, 'runs', body.request_id, start_intent(replay))
                if existing:
                    return public(scheduled_run(owner, existing))
        previous=store.get(owner,source['preparation_id'],'preparations')
        token,refresh=delegations.login(grant) if grant else (token,refresh_of(request))
        if independent:
            raw, base = packages.fetch(body.package_ref.model_dump(), token)
            expected = frozen.get('object_digest')
            hashes = mapping_drafts.definition_hashes(mapping_drafts.definitions(raw)) if expected else {}
            if base['kind'] != 'release' or any(frozen.get(key) != value for key, value in hashes.items()):
                raise Failure('mapping_confirmation_required', '对象定义已变化，等待确认 mapping', 422, 'mapping')
            if store.get(owner, frozen['id'], 'data-sources')['revision'] != frozen['revision']:
                raise Failure('mapping_confirmation_required', '数据源已变化，请重新选择数据源并新建评测。', 409, 'mapping')
            if frozen.get('workspace_ref'):
                workspace_sources.resolve(consumer, token, frozen['workspace_ref'])
            if frozen.get('mapping_id'):
                version = packages.call('GET', f"/api/packages/{base['ontology_id']}/mappings/{frozen['mapping_id']}", token)
                if version.get('family_id') and version['base_release_id'] != base['release_id']:
                    raise Failure('mapping_confirmation_required', '原 Mapping 属于其他知识包版本，请为新版本选择 Mapping。', 409, 'mapping')
                if version['status'] == 'withdrawn' or version.get('effective_digest', version['content_digest']) != frozen['effective_digest']:
                    raise Failure('mapping_confirmation_required', '原映射不可用，等待确认 mapping', 409, 'mapping')
            prep = store.create(owner, 'preparations', dict(status='ready', intent=intent, base=base, package_ref=base,
                source=frozen, mapping=source['mapping'], preview={'relations': source.get('relations', {})}, changed=False, execution_kind=source['execution_kind'],
                relation_validation=validate_relations(raw)), body.request_id+'-prep', identity=intent)
        elif source['source']['mode'] in ('connection', 'dataset'):
            raise Failure('mapping_confirmation_required', '旧评测未固定独立映射，请确认映射后新建评测', 409, 'mapping')
        else:
            prep=prepare_package(owner,token,Prepare(request_id=body.request_id+'-prep',package_ref=body.package_ref,
                                                     data_source_id=previous['intent'].get('data_source_id',''),
                                                     workspace_id=(source.get('workspace_binding') or {}).get('id') or
                                                     (source.get('workspace','') if not source.get('managed_workspace') else '')))

        def graph_consent(prep):
            """Check the graph scope as the page would. Unchanged data is reused; other old data is replaced unasked
            only when it is exactly what an earlier evaluation imported. Otherwise the user confirms deleting the
            data with the code of the refusal that showed it: data changed since gives another code, asked again."""
            check=sources.graph.inspect(owner,prep['source'],prep['package_ref']['ontology_id'],prep['id'],prep)
            replacing=bool(check['node_count']) and check['import_state']!='unchanged'
            if not replacing or sources.graph.imported_by(owner,check['id']):
                return check['id'],replacing
            # 确认码由提示时范围内的数据算出：确认只删除带着同一确认码的那次提示所显示的数据
            code=digest([prep['id'],store.get(owner,check['id'],'graph_checks')['snapshot']])
            if body.replace_existing_graph and body.graph_confirmation_code==code:
                return check['id'],True
            counts=f"{check['node_count']} 个节点、{check['relationship_count']} 条关系"
            message=(f'评测图范围内的数据在提示后有变化：现有 {counts}，请重新确认是否删除'
                     if body.replace_existing_graph and body.graph_confirmation_code
                     else f'评测图范围内已有 {counts}，不是上一轮评测导入后的原样数据，确认删除后才会重新导入')
            raise Failure('graph_confirmation_required',message,409,'data_import',details={'confirmation_code':code})

        return start_run(owner,token,refresh,rerun_start(body, prep, source),graph_consent,rerun_source=source)

    def rerun_start(body, prep, source):
        return Start(request_id=body.request_id, preparation_id=prep['id'], eval_set_id=source['eval_set_id'],
                     concurrency=source['concurrency'], model_profile_id=source.get('model_profile_id',''))

    def start_intent(body):
        solver = body.run_type == 'solver'
        extra = set() if solver else {'run_type','solver_set_id','solver_set_revision'}
        if body.purpose == 'explore':
            extra = extra | {'purpose'}
        if body.repeat_count is None:
            extra = extra | {'repeat_count'}
        intent = body.model_dump(exclude={'graph_check_id','replace_existing_graph'} | extra)
        intent['concurrency'] = body.concurrency or (solver_validation.DEFAULT_CONCURRENCY if solver else DEFAULT_CONCURRENCY)
        if body.graph_check_id or body.replace_existing_graph:
            intent.update(graph_check_id=body.graph_check_id, replace_existing_graph=body.replace_existing_graph)
        return intent

    def launch(owner,token,refresh,source,package_ref,request_id,*,cases=None,case_revision=None,comparison=None,
               graph_consent=None,purpose='explore',workspace_override='',repeat_count=None):
        """Evaluate ``package_ref`` exactly as data evaluation ``source`` did: same data source, workspace, evaluation set,
        model and concurrency. ``cases`` replaces the evaluation set's current cases, as a comparison's later runs ask
        the baseline's own cases; ``comparison`` links the run to its comparison."""
        previous=store.get(owner,source['preparation_id'],'preparations')
        ref=package_ref if isinstance(package_ref,Ref) else Ref(**package_ref)
        ws_id = workspace_override or (source.get('workspace_binding') or {}).get('id') or (
            source.get('workspace','') if not source.get('managed_workspace') else '')
        prep=prepare_package(owner,token,Prepare(request_id=request_id+'-prep',package_ref=ref,
                                                 data_source_id=previous['intent'].get('data_source_id',''),
                                                 workspace_id=ws_id))
        snapshot=None
        if cases is not None:
            snapshot=dict(cases=cases,case_revision=case_revision,eval_set_id=source.get('eval_set_id'),
                          eval_set_name=source.get('eval_set_name'))
        return start_run(owner,token,refresh,Start(request_id=request_id,preparation_id=prep['id'],
                                                   eval_set_id=source['eval_set_id'],
                                                   eval_set_revision=None if cases is not None else source.get('case_revision'),
                                                   concurrency=source['concurrency'],
                                                   model_profile_id=source.get('model_profile_id',''),
                                                   purpose=purpose,repeat_count=repeat_count),graph_consent,
                         snapshot=snapshot,fields=dict(comparison=comparison) if comparison else None)

    def launch_config(owner,token,refresh,cfg,package_ref,request_id,*,cases=None,case_revision=None,comparison=None,
                      graph_consent=None,purpose='explore',workspace_override='',eval_set_owner=None,repeat_count=None):
        """Launch a run from explicit ComparisonConfig without requiring a prior source_run_id (E-06/E-23)."""
        ref=package_ref if isinstance(package_ref,Ref) else Ref(**package_ref)
        ws_id = workspace_override or cfg.get('workspace_id','')
        prep=prepare_package(owner,token,Prepare(request_id=request_id+'-prep',package_ref=ref,
                                                 data_source_id=cfg.get('data_source_id',''),
                                                 workspace_id=ws_id))
        snapshot=None
        if cases is not None:
            snapshot=dict(cases=cases,case_revision=case_revision or cfg.get('eval_set_revision') or 1,
                          eval_set_id=cfg.get('eval_set_id',''),eval_set_name=cfg.get('eval_set_name','门禁评测集'))
        return start_run(owner,token,refresh,Start(request_id=request_id,preparation_id=prep['id'],
                                                   eval_set_id=cfg.get('eval_set_id',''),
                                                   eval_set_revision=None if cases is not None else cfg.get('eval_set_revision'),
                                                   concurrency=cfg.get('concurrency') or DEFAULT_CONCURRENCY,
                                                   model_profile_id=cfg.get('model_profile_id',''),
                                                   purpose=purpose,repeat_count=repeat_count),graph_consent,
                         snapshot=snapshot,fields=dict(comparison=comparison) if comparison else None,
                         eval_set_owner=eval_set_owner)

    def start_run(owner,token,refresh,body,graph_consent=None,rerun_source=None,*,snapshot=None,fields=None,eval_set_owner=None):
        """graph_consent: a rerun checks the graph scope itself, once no run exists yet for its request.

        snapshot: the cases to ask instead of the evaluation set's current ones, with their revision and set name;
        fields: further fields of the new run."""
        solver=body.run_type=='solver'
        limit,default=(solver_validation.MAX_CONCURRENCY,solver_validation.DEFAULT_CONCURRENCY) if solver else (MAX_CONCURRENCY,DEFAULT_CONCURRENCY)
        concurrency=body.concurrency or default
        if concurrency>limit: raise Failure('concurrency_invalid',f'并发数须为 1–{limit}',422)
        # Data evaluation keeps its earlier request identity, so a retry across an upgrade still matches.
        intent=start_intent(body)
        previous=store.lookup_request(owner,'runs',body.request_id,intent)
        if previous:
            return public(scheduled_run(owner,previous))
        prep=store.get(owner,body.preparation_id,'preparations')
        if prep.get('execution_kind') == 'mcp':
            raise Failure('execution_mismatch', '请重新准备问答评测', 422)
        if prep['status']!='ready': raise Failure('not_ready','包准备尚未完成',409)
        if not solver:
            source = prep['source']
            graph_import = source.get('provider') == 'neo4j' and source.get('import_data')
            has_mapping = source.get('mapping_id') or source.get('draft_id')
            if graph_import and not has_mapping:
                raise Failure('mapping_required', '请返回选择 Mapping 和版本后重新准备', 422)
            legacy_source = source['mode'] in ('connection', 'dataset') and not source.get('independent_mapping')
            if legacy_source and prep['intent'].get('run_type') != 'solver':
                raise Failure('mapping_required', '旧准备记录仅供追溯，请按独立映射流程重新准备', 422)
        prep=checked_preparation(owner,prep,token)
        if solver:
            mismatch = prep['source']['mode'] == 'workspace' or prep['source'].get('independent_mapping')
        else:
            mismatch = prep['intent'].get('run_type') == 'solver'
        if mismatch:
            raise Failure('execution_mismatch', '求解验证与数据评测的准备记录不可混用', 422)
        # N11/E-23: candidate verification & release gates only allow dataset or none data sources.
        if body.purpose in ('pattern', 'gate') and (prep.get('source') or {}).get('mode') not in ('dataset', 'none'):
            raise Failure('gate_data_source_unsupported','候选验证与发布门禁仅支持临时库（dataset）或无数据源（none）模式',422,'data_import')
        binding=prep.get('workspace_binding')
        if binding:
            engine.validate_run_workspace(token,binding,prep['source'],prep['package_ref']['ontology_id'])
        elif prep['source']['mode'] in ('connection','none') and not prep['source'].get('independent_mapping'):
            raise Failure('workspace_required','请重新准备评测并明确选择工作空间',422,'workspace_prepare')
        gate_set_meta = None
        ontology_id = (prep.get('package_ref') or {}).get('ontology_id') or ''
        if solver:
            definition_set,cases=solver_cases(owner,body,prep,token)
        elif snapshot is not None:
            definition_set=dict(id=snapshot['eval_set_id'],name=snapshot['eval_set_name'],revision=snapshot['case_revision'])
            cases=[dict(**c,status='pending',execution_requirement=execution_evidence.requirement(c['question'],c.get('execution_mode','auto')))
                   for c in snapshot['cases']]
            gs = gate_sets.get_gate_set(store, ontology_id) if ontology_id else None
            if gs and (snapshot.get('eval_set_id') in (gs['id'], 'gate-set') or body.purpose in ('gate', 'aa')):
                gate_set_meta = {'id': gs['id'], 'ontology_id': ontology_id, 'revision': gs['revision']}
        else:
            if not body.eval_set_id: raise Failure('eval_set_required','请选择评测集',422)
            # Support loading package-level gate-sets under gate_owner(ontology_id) (E-19).
            gs = gate_sets.get_gate_set(store, ontology_id) if ontology_id else None
            use_gate_set = bool(
                gs and (
                    eval_set_owner == gate_owner(ontology_id)
                    or body.eval_set_id in (gs['id'], 'gate-set')
                )
            )
            expected_revision = rerun_source.get('case_revision') if rerun_source else body.eval_set_revision
            if use_gate_set:
                g_own = gate_owner(ontology_id)
                rev_row = store.get_eval_set_revision(gs['id'], expected_revision, g_own) if expected_revision is not None else None
                definition_set = gs
                if expected_revision is not None and definition_set['revision'] != expected_revision:
                    if rev_row is None or not (fields and (fields.get('comparison') or body.purpose != 'explore')):
                        raise Failure('revision_conflict','门禁评测集已变更，请返回上一步重新加载并确认',409)
                    rev_body = rev_row['body']
                    definition_set = dict(id=gs['id'], name=rev_body['name'], revision=expected_revision, cases=rev_body['cases'])
                gate_set_meta = {'id': gs['id'], 'ontology_id': ontology_id, 'revision': definition_set['revision']}
            else:
                rev_row = store.get_eval_set_revision(body.eval_set_id, expected_revision, owner) if expected_revision is not None else None
                definition_set = store.get(owner, body.eval_set_id, 'eval-sets')
                if definition_set.get('execution_kind') == 'mcp':
                    raise Failure('execution_mismatch', '评测集和运行方式不一致', 422)
                if expected_revision is not None and definition_set['revision'] != expected_revision:
                    if rev_row is None or not (fields and (fields.get('comparison') or body.purpose != 'explore')):
                        raise Failure('revision_conflict','评测集已变更，请返回上一步重新加载并确认',409)
                    rev_body = rev_row['body']
                    definition_set = dict(id=body.eval_set_id, name=rev_body['name'], revision=expected_revision, cases=rev_body['cases'])
            cases=[dict(**c,status='pending',execution_requirement=execution_evidence.requirement(c['question'],c.get('execution_mode','auto')))
                   for c in definition_set['cases']]
        importing=prep['source'].get('provider')=='neo4j' and prep['source'].get('import_data')
        check_id,replace=body.graph_check_id,body.replace_existing_graph
        if importing and graph_consent:
            check_id,replace=graph_consent(prep)
        with engine.guard:
            # Check again under the scheduler lock so concurrent retries return the same run at capacity.
            previous=store.lookup_request(owner,'runs',body.request_id,intent)
            if previous:
                return public(scheduled_run(owner,previous))
            engine.check_admission(run_resources(store,owner,dict(prep,**(fields or {}))))
            source=dict(prep['source'])
            if dataset(source):
                # Fail before creating a task or touching consumer; preserve the selected connection for this run.
                storage=sources.settings.ready(sources.settings.effective())
                source['dataset_storage']=store.encrypt(storage)
            if importing:
                source['graph_confirmation']=sources.graph.authorize(owner,prep,check_id,replace)
            elif body.graph_check_id or body.replace_existing_graph:
                raise Failure('graph_import_required','当前评测未启用 Neo4j 图导入',422,'data_import')
            workspace=dict(workspace_binding=binding,workspace=binding['id'],managed_workspace=False) if binding else {}
            names=dict(solver_set_id=definition_set['id'],solver_set_name=definition_set['name']) if solver else \
                dict(eval_set_id=definition_set['id'],eval_set_name=definition_set['name'])
            force_default_judge = body.purpose in ('gate', 'pattern', 'aa')
            if not solver:
                if force_default_judge and not judge_settings.default_enabled():
                    raise Failure('judge_default_disabled','门禁类评测需要启用管理员默认判分模型',409,'judging')
                j_cfg = judge_settings.effective(None if force_default_judge else owner)
                j_profile = judge.profile(current=j_cfg)
                j_meta = {'rubric_digest': judge_rubric_digest(), 'temperature_supported': True,
                          'source': j_cfg.get('source') or ('default' if force_default_judge else 'personal')}
            else:
                j_profile, j_meta = None, None
            nl2sql_fp = None
            if source.get('mode') == 'dataset':
                def_j = judge_settings.effective(None)
                nl2sql_fp = {'default_judge_revision': def_j.get('revision', ''),
                             'dataset_storage_digest': digest(source.get('dataset_storage') or '')[:16]}
            run_fp = {'nl2sql': nl2sql_fp, 'purpose': body.purpose,
                      'repeat_count': body.repeat_count or PURPOSE_REPEATS.get(body.purpose, 1),
                      'eval_set_id': definition_set['id'], 'eval_set_revision': definition_set['revision']}
            extra_run = dict(purpose=body.purpose, judge_meta=j_meta, fingerprint=run_fp)
            if gate_set_meta is not None:
                extra_run['gate_set'] = gate_set_meta
            if body.repeat_count is not None:
                extra_run['repeat_count'] = body.repeat_count
            run=store.create(owner,'runs',dict(status='queued',phase='preparing',preparation_id=prep['id'],run_type=body.run_type,
                package_ref=prep['package_ref'],source=source,mapping=prep['mapping'],relations=prep['preview'].get('relations',{}),
                pin_package=True,
                execution_kind='qa',
                judge=None if solver else (rerun_source['judge'] if rerun_source else j_profile),
                # The release the user chose; package_ref is what runs, an evaluation snapshot when the mapping changed.
                base_ref=release_ref(prep['base']),**names,**workspace,data_source_name=prep['source'].get('name','不使用数据源'),
                concurrency=concurrency,model_profile_id=body.model_profile_id,
                created_at=time.time(),case_revision=definition_set['revision'],cases=cases,**extra_run,**(fields or {})),
                body.request_id,identity=intent)
            engine.start(owner,run['id'],token,refresh)
            return public(scheduled_run(owner,run))

    def solver_cases(owner,body,prep,token):
        """Cases of a solver validation run, checked against the operations the package actually declares."""
        if not body.solver_set_id: raise Failure('solver_set_required','请选择求解验证集',422)
        definition_set=store.get(owner,body.solver_set_id,'solver-sets')
        if body.solver_set_revision is not None and definition_set['revision']!=body.solver_set_revision:
            raise Failure('revision_conflict','求解验证集已变更，请返回上一步重新加载并确认',409)
        source=prep['source']
        raw,_=packages.fetch(prep['package_ref'],token)
        declared=solver_validation.operations(raw)
        # consumer's v1 solver evaluator reads facts only from a Neo4j business data source; decision.v2 operations
        # read through the provider protocol, so a package with only those takes any data source.
        if source.get('provider')!='neo4j' and solver_validation.needs_graph_source(declared):
            raise Failure('solver_data_source_unsupported','求解验证需要 Neo4j 业务数据源',422,'data_import')
        cases = solver_validation.plan_cases(definition_set.get('cases') or [], declared)
        needs_existing_graph = source.get('provider') == 'neo4j' and not source.get('import_data')
        ontology_id = (prep.get('package_ref') or {}).get('ontology_id')
        if needs_existing_graph and sources.graph.existing_nodes(source, ontology_id) == 0:
            raise Failure('solver_graph_data_empty','所选数据源在图中的范围内还没有数据：请开启图数据导入，或换用已有数据的范围',422,'data_import')
        return definition_set,cases

    def scheduled_run(owner,run):
        with engine.guard:
            queue=engine.queue_info(owner,run['id'])
            if run['status'] in ('queued','preparing','running','cancelling') or queue:
                run=store.get(owner,run['id'],'runs')
            case_wait=engine.case_scheduler.status((owner,run['id'])) if run['status']=='running' else None
            if queue:
                return dict(run,queue=queue)
            return dict(run,case_wait=case_wait) if case_wait else run

    @app.get(f'{prefix}/task-capacity')
    def task_capacity(request:Request):
        owner,_=actor(request)
        return engine.capacity(owner)

    def with_base(owner,run):
        """Runs created before base_ref was recorded take it from their preparation, which kept the chosen release.

        Display only: the stored run is not changed. One local lookup per run, at most 20 per page.
        """
        if run.get('base_ref') or not run.get('preparation_id'): return run
        try:
            base=store.get(owner,run['preparation_id'],'preparations').get('base')
        except Failure:
            return run
        return dict(run,base_ref=release_ref(base)) if isinstance(base,dict) else run

    def run_view(owner,run):
        run=scheduled_run(owner,run)
        ref=run.get('package_ref') or {}
        if run.get('origin')=='consumer_feedback' and not ref.get('name') and package_access.names.get(ref.get('ontology_id')):
            # Feedback names its package by ID only; show the name Hub gave the caller who passed the access check.
            name=package_access.names[ref['ontology_id']]
            run=dict(run,package_ref=dict(ref,name=name),base_ref=dict(run.get('base_ref') or ref,name=name))
        artifact_view = jobs.view(owner,run['id'])
        # Read related metadata under one lock; do not acquire the jobs lock inside the store lock.
        with store.lock:
            meta = jobs.meta(owner,run['id'])
            if meta is not None:
                artifact_view = {**(artifact_view or {}), **{key: meta.get(key) for key in ARTIFACT_FIELDS}}
            return dict(public(with_base(owner,run)),origin=run.get('origin') or 'evaluation',summary=report(run),
                        artifacts=artifact_view,notification=notifier.status(run['id']),
                        delivery=delivery.summary(store,jobs,owner,run),
                        optimization=modeling_result.public(modeling_result.state(store,jobs,owner,run)))

    @app.get(f'{prefix}/runs')
    def runs(request:Request,offset:int=Query(0,ge=0),limit:int=Query(20,ge=1,le=20),ontology_id:str=Query('',max_length=128),
             origin:str=Query('evaluation',pattern=r'^(evaluation|consumer_feedback)$'),
             run_type:str=Query('all',pattern=r'^(all|data|solver)$')):
        owner,token=actor(request)
        if origin=='consumer_feedback':
            # Feedback runs of one package, for whoever may read that package in Hub.
            if not ontology_id: raise Failure('ontology_required','查看用户反馈轮次需要指定知识包',422)
            package_access.require(owner,token,ontology_id)
            page=store.package_runs(run_owner(ontology_id),ontology_id,offset,limit)
            page['items']=[run_view(run_owner(ontology_id),r) for r in page['items']]
            return page
        page=store.package_runs(owner,ontology_id,offset,limit,run_type) if ontology_id else store.list(owner,'runs',offset,limit)
        page['items']=[run_view(owner,r) for r in page['items']]
        return page

    @app.get(f'{prefix}/modeling-projects')
    def modeling_projects(request:Request,ontology_id:list[str]=Query(...)):
        # Display only: names come from onto-modeling with the user's own login and are never stored.
        _,token=actor(request)
        return linked_projects(config,http,token,ontology_id)

    @app.get(f'{prefix}/consumer-models')
    def consumer_models(request:Request):
        # Choices for a new run's answering model; when unavailable the run uses the consumer default.
        _,token=actor(request)
        try:
            return {'available':True,'items':consumer.selectable_models(token)}
        except Failure as exc:
            if exc.status != 503:
                raise
            return {'available':False,'items':[]}

    @app.get(f'{prefix}/runs/{{rid}}')
    def run(rid:str,request:Request):
        owner,record=read_run(request,rid)
        return run_view(owner,record)

    def _holdout_context(request, owner, run):
        onto_id = (run.get('base_ref') or run.get('package_ref') or {}).get('ontology_id') or ''
        gs = gate_sets.get_gate_set(store, onto_id) if onto_id else None
        h_ids = gate_sets.holdout_case_ids(store, onto_id) if gs else set()
        h_qs = gate_sets.holdout_question_keys(store, onto_id) if gs else set()
        if delegations.verify(request):
            return h_ids, h_qs, False
        if not gs:
            return h_ids, h_qs, True
        steward = gate_sets.is_steward(gs, owner)
        if not steward:
            try:
                _, role = account(request)
                steward = (role == 'admin')
            except Failure:
                steward = False
        return h_ids, h_qs, steward

    def _is_sealed_holdout(case_obj, h_ids, h_qs, steward):
        if steward or not (h_ids or h_qs):
            return False
        return gate_sets.is_holdout_case(case_obj, h_ids, h_qs)

    @app.get(f'{prefix}/runs/{{rid}}/results')
    def results(rid:str,request:Request,offset:int=Query(0,ge=0)):
        omitted=('answer','reference','overrides','judgement','override','trace','arguments',
                 'answer_judgement','expect','objective_specs')
        owner,_,_,run=load_run(request,rid)
        cases=run['cases']
        h_ids, h_qs, steward = _holdout_context(request, owner, run)
        items=[]
        for i, c in enumerate(cases[offset:offset+20], offset):
            if _is_sealed_holdout(c, h_ids, h_qs, steward):
                items.append(gate_sets.seal_case_for_result(c, i, steward=False, holdout_ids=h_ids))
                continue
            item={k:v for k,v in c.items() if k not in omitted}
            item['question']=c['question'][:256]
            for key in ('judgement','override'):
                if c.get(key): item[key]={**c[key],'reason':c[key]['reason'][:256]}
            if isinstance(c.get('error'),dict): item['error']={**c['error'],'message':str(c['error'].get('message',''))[:256]}
            items.append(item)
        return dict(items=items,total=len(cases),next_offset=offset+20 if offset+20<len(cases) else None)

    @app.get(f'{prefix}/runs/{{rid}}/results/{{cid}}/answer')
    def answer(rid:str,cid:int,request:Request):
        owner,_,_,run=load_run(request,rid)
        cases=run['cases']
        if not 0<=cid<len(cases): raise Failure('not_found','用例不存在',404)
        h_ids, h_qs, steward = _holdout_context(request, owner, run)
        if _is_sealed_holdout(cases[cid], h_ids, h_qs, steward):
            raise Failure('not_found','用例不存在',404)
        return cases[cid]

    @app.get(f'{prefix}/runs/{{rid}}/results/{{cid}}/evidence')
    def evidence(rid:str,cid:int,request:Request):
        owner,_,token,run=load_run(request,rid)
        if not 0<=cid<len(run['cases']): raise Failure('not_found','用例不存在',404)
        case=run['cases'][cid]
        h_ids, h_qs, steward = _holdout_context(request, owner, run)
        if _is_sealed_holdout(case, h_ids, h_qs, steward):
            raise Failure('not_found','用例不存在',404)
        if run.get('execution_kind') == 'mcp':
            return {'trace_status':'collected' if case.get('evidence') else 'unavailable', 'events':[],
                    'consumer':case.get('evidence',{}), 'tool':case['tool']}
        stored = store.evidence(owner, rid).get(cid) or {}
        if stored.get('execution') is not None or 'calls' in stored:
            return {'trace_status':'collected','execution':stored.get('execution'),'events':[],
                    'calls':stored.get('calls',[]),'omitted_calls':stored.get('omitted',0),
                    'consumer':case.get('evidence',{})}
        if not case.get('remote_id') or not run.get('workspace') or case['status'] in ('executing','unknown','pending'):
            return {'trace_status':'unavailable','events':[],'message':'问答仍在执行或等待结果同步'}
        try:
            raw=http.request('GET',config.consumer_url,f"/agentic/runs/{case['remote_id']}/events?after_seq=0",
                             token=token,workspace=run['workspace'],limit=1024*1024,timeout=15)
            events=[]
            for block in raw.decode('utf-8').split('\n\n'):
                data='\n'.join(line[5:].strip() for line in block.splitlines() if line.startswith('data:'))
                if not data: continue
                value=json.loads(data)
                # Consumer owns the full trace. Return bounded public lifecycle evidence only.
                if isinstance(value,dict):
                    events.append({k:value[k] for k in ('type','event','event_type','seq','status','timestamp','run_id') if k in value})
                if len(events)>=100: break
            return {'package_ref':run['package_ref'],'consumer':case.get('evidence',{}),
                    'trace_status':'available' if events else 'unavailable','events':events,
                    'truncated':len(events)>=100,'message':'此处展示问答运行的事件索引'}
        except (Failure,ValueError):  # also UnicodeDecodeError
            return {'trace_status':'unavailable','events':[],'message':'问答运行证据暂不可用'}

    @app.get(f'{prefix}/runs/{{rid}}/report')
    def get_report(rid:str,request:Request):
        return report(load_run(request,rid)[3])

    @app.post(f'{prefix}/runs/{{rid}}/cancel')
    def cancel(rid:str,request:Request):
        owner,token,_=evaluation_run(request,rid)
        return public(engine.start(owner,rid,token,refresh_of(request),cancel=True))

    @app.post(f'{prefix}/runs/{{rid}}/resume')
    @app.post(f'{prefix}/runs/{{rid}}/credentials')
    def resume(rid:str,request:Request):
        owner,token,run=evaluation_run(request,rid)
        if run.get('execution_kind') == 'mcp' and not run.get('cancel_requested'):
            raise Failure('run_state', '此任务不支持恢复', 409)
        if run.get('workspace_binding') and not run.get('cancel_requested'):
            engine.validate_run_workspace(token,run['workspace_binding'],run['source'],run['package_ref']['ontology_id'])
        with engine.guard:
            run=store.get(owner,rid,'runs')
            if run['status'] in ('completed','cancelled','failed'):
                raise Failure('run_state','此任务当前无需恢复',409)
            if not run.get('cancel_requested'):
                code=(run.get('error') or {}).get('code')
                if code=='configuration_changed':
                    raise Failure('configuration_changed','配置已变化，请创建新评测',409)
                if code in ('graph_scope_changed','graph_check_required','graph_confirmation_required'):
                    raise Failure('graph_confirmation_required','请重新创建评测并确认当前图数据范围',409,'data_import')
            return public(scheduled_run(owner,engine.start(owner,rid,token,refresh_of(request))))

    @app.post(f'{prefix}/runs/{{rid}}/results/{{cid}}/override')
    def override(rid:str,cid:int,body:dict,request:Request):
        owner,caller,token,_=load_run(request,rid)
        with engine.guard:
            run=store.get(owner,rid,'runs')
            if run.get('run_type')=='solver':
                raise Failure('override_unsupported','求解验证的结论来自确定性断言，不能人工改判',409)
            feedback=run.get('origin')=='consumer_feedback'
            if feedback and (store.optimization(rid) or {}).get('status')!='awaiting_review':
                raise Failure('invalid_state','这一轮用户反馈已确认或驳回，不能再修改',409)
            reference=body.get('reference')
            reference_ok=feedback and isinstance(reference,str) and len(reference)<=4000
            if reference is not None and not reference_ok:
                raise Failure('override_invalid','只有用户反馈轮次可以补充标准答案，且不超过 4000 字',422)
            if (owner,rid) in engine.resources: raise Failure('run_active','运行中不能改判',409)
            reason=body.get('reason')
            valid_reason=isinstance(reason,str) and 0<len(reason)<=4000
            if not 0<=cid<len(run['cases']) or body.get('verdict') not in ('pass','partial','fail') or not valid_reason:
                raise Failure('override_invalid','请提供判定及原因',422)
            if body.get('revision')!=run['revision']: raise Failure('revision_conflict','请刷新后重试',409)
            case=run['cases'][cid]
            if not case.get('answer'): raise Failure('answer_missing','未获得答案不能改判',409)
            # Asked to deliver: the suggestions being drafted are what modeling gets. After a failed draft the owner
            # may correct again; the next draft is delivered.
            if feedback and (store.optimization(rid) or {}).get('handover') and (jobs.meta(owner,rid) or {}).get('status')=='generating':
                raise Failure('invalid_state','已提交交付建模，正在生成优化建议，不能再修改',409)
            if reference is not None: case['reference']=reference.strip()
            value=dict(verdict=body['verdict'],reason=body['reason'],source='human',actor=caller,time=time.time())
            case.setdefault('overrides',[]).append(value)
            case['override']=value
            saved=public(store.save(owner,rid,run,body['revision']))
        if feedback:
            # An owner's correction changes what modeling is told: the suggestions are drafted again at once.
            try:
                resolve_release(owner,store.get(owner,rid,'runs'),token)
                jobs.regenerate(owner,rid,login(request,token))
                return saved
            except Failure:
                pass  # The version is not in Hub yet: rebuild the report; suggestions follow once it is published.
        # The verdict changed: rebuild the report and tell onto-modeling; suggestions are regenerated on request only.
        jobs.schedule(owner,rid,login(request,token),suggestions=False)
        return saved

    @app.delete(f'{prefix}/runs/{{rid}}')
    def delete_run(rid:str,request:Request):
        owner,_,token,record=load_run(request,rid)
        if gate_sets.run_referenced_by_evidence(store, rid):
            raise Failure('run_referenced_by_evidence','该轮次已被发布门禁或质量证据引用，不允许删除',409)
        if record.get('origin')=='consumer_feedback':
            # Its clusters return and join the next feedback run of the package version.
            if record['status']=='collecting': raise Failure('run_active','反馈轮次仍在收集中，生成报告后才能删除',409)
            pipeline.release(rid)
            store.delete(owner,rid)
            return {'deleted':True}
        compared=comparisons.of_run(owner,record)
        if compared and compared['status'] not in comparison_routes.TERMINAL:
            raise Failure('comparison_active','这一轮属于进行中的对比评测，请等对比结束或先停止对比',409)
        with engine.guard:
            run=store.get(owner,rid,'runs')
            if (owner,rid) in engine.resources:
                raise Failure('run_active','评测仍在执行，请先停止评测',409)
            # Interrupted runs are deletable once no question or trial may still be running on consumer's side.
            pending=any(c.get('status') in ('executing','unknown') for c in run['cases']) or any(
                t.get('status') in ('executing','unknown') and not t.get('remote_settled') for t in store.run_trials(rid)
            )
            if run['status'] not in ('completed','cancelled','failed') and (run['status'] not in ('interrupted','waiting_auth') or pending):
                raise Failure('run_active','仍有问答等待结果同步，请先停止评测，待同步完成后再删除',409)
            task=store.create(owner,'cleanup_tasks',{'run_id':rid,'workspace_done':False,'data_done':False},rid,identity={'run_id':rid})
            if run.get('managed_workspace') and not task['workspace_done']:
                try:
                    consumer.call('DELETE',f"/workspaces/{run['workspace']}",token)
                except Failure as exc:
                    if exc.status!=404: raise
                task['workspace_done']=True
                task=store.save(owner,task['id'],task)
            if not task['data_done']:
                sources.cleanup(rid,run['source'])
                task['data_done']=True
                task=store.save(owner,task['id'],task)
            store.delete(owner,rid)
            return {'deleted':True}

    @app.get(f'{prefix}/internal/feedback-signals/health')
    def feedback_health(request:Request):
        """Consumer checks its address, its service token and a user's login before pushing feedback."""
        header=request.headers.get('authorization','')
        return intake.health(header[7:] if header.startswith('Bearer ') else '',request.headers.get('x-eval-service-token',''))

    @app.post(f'{prefix}/internal/feedback-signals',status_code=202)
    def feedback_signals(body:dict,request:Request):
        """Consumer pushes feedback with the submitting user's login and its own service token."""
        header=request.headers.get('authorization','')
        return intake.receive(body,header[7:] if header.startswith('Bearer ') else '',request.headers.get('x-eval-service-token',''))

    @app.post(f'{prefix}/runs/{{rid}}/modeling-result')
    def modeling_result_api(rid:str,body:modeling_result.ModelingResult,request:Request):
        """Modeling reports how it handled this run's suggestions: the new release it published, or why it failed."""
        owner,caller,token,run=load_run(request,rid)
        value=modeling_result.record(store,jobs,packages,owner,run,body,token,caller)
        # The earlier runs this run's push carried were handled with it.
        carryover.propagate(store,jobs,owner,run,value)
        return {'run_id':rid,'optimization':modeling_result.public(value)}

    handing=threading.Lock()

    def hand_over(owner,run,state):
        """Hand a confirmed feedback run to modeling: its files carry earlier confirmed runs still waiting."""
        now=time.time()
        confirmed_by=(state.get('handover') or {}).get('requested_by')
        state=dict({k:v for k,v in state.items() if k!='handover'},status='notified',
                   confirmed_by=confirmed_by,notified_at=now,updated_at=now)
        store.put_optimization(owner,run['id'],state)
        ontology_id=(run.get('package_ref') or {}).get('ontology_id')
        if ontology_id:
            try:
                gate_candidates.promote_from_feedback_run(store,ontology_id,run,creator=confirmed_by or '')
            except Exception:
                logger.warning('Failed to promote gate candidates from feedback run %s', run.get('id'), exc_info=True)
        meta=jobs.handover(owner,run)
        if meta: jobs.announce(owner,run,meta)
        return state

    def deliver(owner,package):
        """Hand over the package's feedback runs an owner asked to deliver, once every one of them has its suggestions.

        Oldest first, so the newest run carries the others to modeling."""
        with handing:
            waiting=[]
            for run in feedback_store.feedback_runs(package,('completed',)):
                state=store.optimization(run['id']) or {}
                if state.get('status')=='awaiting_review' and state.get('handover'): waiting.append((run,state))
            if not waiting or not all(jobs.drafted(jobs.meta(owner,run['id'])) for run,_ in waiting): return
            for run,state in sorted(waiting,key=lambda pair:pair[0].get('created_at') or 0):
                hand_over(owner,run,state)

    def on_suggestions_drafted(owner, run):
        deliver(owner, (run.get('package_ref') or {}).get('ontology_id'))

    jobs.drafted_hook = on_suggestions_drafted

    def decide(owner,caller,token,run,body,credential=None):
        """A package owner hands a feedback run to modeling, or dismisses it with a reason.

        Handing over waits for the run's suggestions: they are drafted, or drafted again after corrections, first, and
        the run is delivered with the package's other requested runs once all of them are written."""
        decision=(body or {}).get('decision')
        state=modeling_result.state(store,jobs,owner,run) or {}
        if state.get('status')!='awaiting_review':
            raise Failure('invalid_state','这一轮用户反馈已确认或驳回',409)
        now=time.time()
        if decision=='dismiss':
            reason=(body or {}).get('reason')
            if not isinstance(reason,str) or not 0<len(reason.strip())<=2000: raise Failure('reason_required','请填写驳回原因',422)
            state=dict(state,status='dismissed',reason=reason.strip(),dismissed_by=caller,updated_at=now)
            store.put_optimization(owner,run['id'],state)
            return state
        if decision!='confirm': raise Failure('decision_required','请确认交给建模，或填写原因后驳回',422)
        run=resolve_release(owner,run,token)
        state=dict(state,handover={'requested_by':caller,'requested_at':now},updated_at=now)
        store.put_optimization(owner,run['id'],state)
        meta=jobs.meta(owner,run['id']) or {}
        if not jobs.drafted(meta) and meta.get('status')!='generating':
            # Never drafted, failed, or out of date after a correction.
            jobs.regenerate(owner,run['id'],credential or token)
        deliver(owner,run['package_ref']['ontology_id'])
        return store.optimization(run['id'])


    @app.get(f'{prefix}/eval-sets/{{rid}}/revisions')
    def eval_set_revisions(rid:str,request:Request):
        owner,_=actor(request)
        store.get(owner,rid,'eval-sets')
        return {'eval_set_id': rid, 'items': store.list_eval_set_revisions(rid, owner)}

    @app.get(f'{prefix}/runs/{{rid}}/trials')
    def run_trials_view(rid:str,request:Request,case_index:int|None=Query(default=None,ge=0)):
        owner,run=read_run(request,rid)
        h_ids, h_qs, steward = _holdout_context(request, owner, run)
        cases = run.get('cases') or []
        if not steward and (h_ids or h_qs):
            if case_index is not None:
                if 0 <= case_index < len(cases) and gate_sets.is_holdout_case(cases[case_index], h_ids, h_qs):
                    raise Failure('not_found', '用例不存在', 404)
            rows = store.case_trials(run['id'], case_index) if case_index is not None else store.run_trials(run['id'])
            filtered = []
            for r in rows:
                idx = r.get('case_index')
                if isinstance(idx, int) and 0 <= idx < len(cases) and gate_sets.is_holdout_case(cases[idx], h_ids, h_qs):
                    continue
                if r.get('case_id') and r['case_id'] in h_ids:
                    continue
                filtered.append(r)
            return {'run_id': run['id'], 'items': filtered}
        rows = store.case_trials(run['id'], case_index) if case_index is not None else store.run_trials(run['id'])
        return {'run_id': run['id'], 'items': rows}

    @app.post(f'{prefix}/runs/{{rid}}/rejudge',status_code=202)
    def rejudge_run(rid:str,body:RejudgeBody,request:Request):
        owner,token=actor(request)
        source=store.get(owner,rid,'runs')
        if source.get('run_type','data')!='data' or source.get('origin')=='consumer_feedback':
            raise Failure('not_applicable','只能重判数据评测轮次',409)
        if (source.get('source') or {}).get('mode')=='dataset':
            raise Failure('rejudge_requires_reask','临时库数据源（dataset）的轮次不支持直接重判，请重新发起评测',409,'judging')
        if not judge_settings.default_enabled():
            raise Failure('judge_default_disabled','重判需要启用管理员默认判分模型',409,'judging')
        j_cfg=judge_settings.effective(None)
        j_profile=judge.profile(current=j_cfg)
        j_meta={'rubric_digest':judge_rubric_digest(),'temperature_supported':True,'source':'default'}
        intent={'operation':'rejudge','source_run_id':rid,'judge_revision':j_profile['revision'],'rubric_digest':j_meta['rubric_digest']}
        existing=store.lookup_request(owner,'runs',body.request_id,intent)
        if existing:
            return public(scheduled_run(owner,existing))
        copied_cases=[]
        for c in source['cases']:
            copied=dict(c)
            copied.pop('judgement',None)
            copied.pop('answer_judgement',None)
            copied.pop('answer_admission',None)
            copied.pop('override',None)
            copied.pop('checks',None)
            if copied.get('answer'):
                copied['status']='pending'
            copied_cases.append(copied)
        fp=dict(source.get('fingerprint') or {})
        fp.update({'judge_model':j_profile['model'],'judge_revision':j_profile['revision'],'rubric_digest':j_meta['rubric_digest']})
        new_run=store.create(owner,'runs',dict(
            status='queued',phase='judging',origin='rejudge',rejudge_source_run_id=rid,
            preparation_id=source.get('preparation_id',''),run_type='data',
            package_ref=source['package_ref'],base_ref=source.get('base_ref') or source['package_ref'],
            source=source.get('source') or {'mode':'none'},mapping=source.get('mapping') or {},
            relations=source.get('relations') or {},pin_package=True,
            eval_set_id=source.get('eval_set_id',''),eval_set_name=source.get('eval_set_name',''),
            data_source_name=source.get('data_source_name','不使用数据源'),
            model=source.get('model'),model_profile_id=source.get('model_profile_id',''),
            judge=j_profile,judge_meta=j_meta,fingerprint=fp,purpose=source.get('purpose') or 'explore',
            repeat_count=source.get('repeat_count'),
            concurrency=source.get('concurrency') or DEFAULT_CONCURRENCY,
            created_at=time.time(),case_revision=source.get('case_revision',1),cases=copied_cases,
        ),body.request_id,identity=intent)
        return public(engine.start(owner,new_run['id'],token,refresh_of(request)))

    @app.post(f'{prefix}/delegations',status_code=201)
    def delegate(body:DelegationBody,request:Request):
        """The user, present with a login, lets onto-modeling read one package's evaluations later."""
        delegations.require_service(request)
        owner,_=actor(request)
        return delegations.register(owner,body.ontology_id,body.expires_in,body.delegation,refresh_of(request),auto_adopt=body.auto_adopt)

    @app.post(f'{prefix}/delegations/current/renewal')
    def renew_delegation(body:DelegationRenewal,request:Request):
        """The user is back with a login: the delegation runs for the chosen period again."""
        owner,_=actor(request)
        return delegations.extend(request,owner,body.expires_in)

    @app.delete(f'{prefix}/delegations/current')
    def undelegate(request:Request):
        return delegations.revoke(request)

    package_routes.register(app,prefix,actor,load_run,store,engine,jobs,notifier,run_view,login,
                            dict(access=package_access,store=feedback_store,pipeline=pipeline,decide=decide,resolve=resolve_release),
                            reader,read_run)
    comparisons=comparison_routes.Comparisons(
        store,engine,jobs,delegations,launch,
        launch_config=launch_config,judge_settings=judge_settings,judge=judge,consumer=consumer,
    )
    comparison_body = comparison_routes.body_model(Body, Ref)

    def _is_temp_cmp_workspace(ws):
        return bool(ws and re.search(r'-cmp-[0-9a-f]{8}$', ws))

    def _default_run_config_for_package(owner, ontology_id):
        """Find a runnable gate-set + datasource/workspace config from the package gate-set & latest dataset/none run."""
        gs = gate_sets.get_gate_set(store, ontology_id)
        if not gs or not (gs.get('cases') or []):
            return None, None
        preferred = None
        fallback = None
        for row in store.package_run_rows(owner, ontology_id, 50):
            try:
                r = store.get(owner, row['id'], 'runs')
            except Failure:
                continue
            src = r.get('source') or {}
            if src.get('mode') not in ('dataset', 'none'):
                continue
            cmp_link = r.get('comparison') or {}
            # Never inherit a candidate arm's ephemeral comparison workspace (<ws>-cmp-<hex8>) created for interleaved runs.
            if cmp_link.get('arm') == 'candidate':
                continue
            ds = src.get('id') or ''
            ws = (r.get('workspace_binding') or {}).get('id') or (r.get('workspace') if not r.get('managed_workspace') else '') or ''
            if _is_temp_cmp_workspace(ws):
                if src.get('mode') == 'none' or not ds:
                    continue
                ws = ''
            if not ds and not ws:
                continue
            candidate_cfg = (ds, ws, r.get('model_profile_id') or '')
            if r.get('status') != 'failed' and not cmp_link:
                preferred = candidate_cfg
                break
            if fallback is None and r.get('status') != 'failed':
                fallback = candidate_cfg
        chosen = preferred or fallback
        if not chosen:
            return gs, None
        data_source_id, workspace_id, model_profile_id = chosen
        return gs, {
            'eval_set_id': gs['id'],
            'eval_set_revision': gs['revision'],
            'data_source_id': data_source_id,
            'workspace_id': workspace_id,
            'model_profile_id': model_profile_id,
            'concurrency': DEFAULT_CONCURRENCY,
        }

    candidate_credentials = {}
    candidate_cred_lock = threading.Lock()

    def _remember_candidate_cred(cid, token, refresh, grant):
        if grant or not token:
            return
        with candidate_cred_lock:
            candidate_credentials[cid] = Credential(token, refresh or '')

    def _forget_candidate_cred(cid):
        with candidate_cred_lock:
            candidate_credentials.pop(cid, None)

    def _candidate_auth(owner, cand):
        """Resolve (token, refresh, grant) for advancing a candidate tier: prefer delegation, else cached credential."""
        ontology_id = cand.get('ontology_id') or ''
        if owner and ontology_id:
            grant = delegations.for_package(owner, ontology_id)
            if grant:
                try:
                    tok, ref = delegations.login(grant)
                    if tok:
                        return tok, ref, grant
                except Failure:
                    pass
        with candidate_cred_lock:
            cred = candidate_credentials.get(cand['id'])
        if cred is not None:
            try:
                with cred.lock:
                    if cred.due(time.time()):
                        engine.renew(cred)
                    return cred.access, cred.refresh, None
            except Failure:
                _forget_candidate_cred(cand['id'])
        return '', '', None

    def _start_candidate_tier(owner, record, tier, token, grant, *, refresh=''):
        """Launch pattern-tier verification comparison (gate or test, K=10) when gate-set & datasource are ready."""
        ontology_id = record['ontology_id']
        gs, cfg = _default_run_config_for_package(owner, ontology_id)
        if not gs or not cfg or not judge_settings.default_enabled():
            return None
        by_id = {c['case_id']: c for c in (gs.get('cases') or []) if c.get('case_id')}
        target_ids = record.get('gate_case_ids' if tier == 'gate' else 'test_case_ids') or []
        guard_ids = (record.get('guard_case_ids') or []) if tier == 'gate' else []
        selected = [by_id[cid] for cid in dict.fromkeys(list(target_ids) + list(guard_ids)) if cid in by_id]
        if not selected:
            return None
        req_body = comparison_body(
            request_id=f"cand_{record['id'][:12]}_{tier}",
            baseline=Ref(ontology_id=ontology_id, release_id=record['base_release_id']),
            candidate=Ref(ontology_id=ontology_id, release_id=record['snapshot_release_id']),
            config=cfg,
            purpose='pattern',
        )
        g_owner = gate_owner(ontology_id)
        try:
            cmp_rec = comparisons.create(
                owner, req_body, token, refresh, grant=grant,
                meta={'candidate_id': record['id'], 'ontology_id': ontology_id, 'tier': tier},
                custom_cases=selected, repeat_count=10,
            )
            latest = store.get(g_owner, record['id'], 'candidates')
            tier_runs = dict(latest.get('tier_runs') or {})
            tier_runs[tier] = cmp_rec['id']
            new_status = 'gate_running' if tier == 'gate' else 'test_running'
            status_to_save = new_status if latest.get('status') in ('checking', 'gate_running', 'waiting_auth') else latest.get('status')
            return store.save(g_owner, record['id'], dict(
                latest, gate=record.get('gate') if latest.get('gate') is None else latest.get('gate'),
                status=status_to_save, tier_runs=tier_runs, error=None, updated_at=time.time(),
            ))
        except Failure:
            return None

    def _on_candidate_submitted(owner, record, token, grant, *, refresh=''):
        _remember_candidate_cred(record['id'], token, refresh, grant)
        return _start_candidate_tier(owner, record, 'gate', token, grant, refresh=refresh)

    def _on_candidate_resume(owner, record, token, refresh, grant):
        _remember_candidate_cred(record['id'], token, refresh, grant)
        tier = 'test' if ((record.get('gate') or {}).get('verdict') == 'accepted' and record.get('test_case_ids')) else 'gate'
        started = _start_candidate_tier(owner, record, tier, token, grant, refresh=refresh)
        if started is None:
            raise Failure('candidate_resume_unavailable',
                          '无法启动候选验证（请确认默认判分模型及可用数据源已配置）', 409)
        return started

    def _sweep_waiting_candidates():
        with store.lock:
            rows = store.db.execute(
                "SELECT owner, id FROM records WHERE kind='candidates' "
                "AND json_extract(body,'$.status')='waiting_auth'"
            ).fetchall()
        for row in rows:
            try:
                cand = store.get(row['owner'], row['id'], 'candidates')
            except Failure:
                continue
            creator = cand.get('creator') or ''
            tok, ref, grant = _candidate_auth(creator, cand)
            if not tok:
                continue
            tier = 'test' if ((cand.get('gate') or {}).get('verdict') == 'accepted' and cand.get('test_case_ids')) else 'gate'
            _start_candidate_tier(creator, cand, tier, tok, grant, refresh=ref)

    app.state.sweep_candidates = _sweep_waiting_candidates
    app.state.candidate_credentials = candidate_credentials

    def _on_release_gate_created(owner, record, token, grant):
        """Launch package-level gate comparison automatically when POST /release-gates has no pre-supplied result."""
        ontology_id = record['ontology_id']
        gs, cfg = _default_run_config_for_package(owner, ontology_id)
        if not gs or not cfg or not judge_settings.default_enabled():
            return None
        # Pin bisection subset comparisons to the same gate-set revision as the parent release gate when
        # that revision snapshot exists, so concurrent holdout_uses / graduation saves never trigger revision_conflict.
        parent_rev = (record.get('eval_set_summary') or {}).get('revision')
        if parent_rev and store.get_eval_set_revision(gs['id'], parent_rev, gate_owner(ontology_id)) is not None:
            cfg = dict(cfg, eval_set_revision=parent_rev)
        req_body = comparison_body(
            request_id=f"rg_{record['id'][:16]}_gate",
            baseline=Ref(ontology_id=ontology_id, release_id=record['base_release_id']),
            candidate=Ref(ontology_id=ontology_id, release_id=record['snapshot_release_id']),
            config=cfg,
            purpose='gate',
        )
        g_owner = gate_owner(ontology_id)
        try:
            cmp_rec = comparisons.create(
                owner, req_body, token, '', grant=grant,
                meta={'release_gate_id': record['id'], 'ontology_id': ontology_id},
            )
            latest = store.get(g_owner, record['id'], 'release-gates')
            if cmp_rec.get('status') in comparison_routes.TERMINAL or latest.get('status') != 'queued':
                if not latest.get('comparison_id'):
                    return store.save(g_owner, record['id'], dict(latest, comparison_id=cmp_rec['id'], updated_at=time.time()))
                return latest
            return store.save(g_owner, record['id'], dict(
                latest, status='running', comparison_id=cmp_rec['id'], updated_at=time.time(),
            ))
        except Failure:
            return None

    def _on_release_gate_subset(owner, record, subset_id, snapshot_release_id, token, grant):
        """Launch bisection subset comparison automatically when modeling uploads a subset snapshot."""
        ontology_id = record['ontology_id']
        gs, cfg = _default_run_config_for_package(owner, ontology_id)
        if not gs or not cfg or not judge_settings.default_enabled():
            return None
        # Pin bisection subset comparisons to the same gate-set revision as the parent release gate when
        # that revision snapshot exists, so concurrent holdout_uses / graduation saves never trigger revision_conflict.
        parent_rev = (record.get('eval_set_summary') or {}).get('revision')
        if parent_rev and store.get_eval_set_revision(gs['id'], parent_rev, gate_owner(ontology_id)) is not None:
            cfg = dict(cfg, eval_set_revision=parent_rev)
        req_body = comparison_body(
            request_id=f"rg_{record['id'][:12]}_sub_{subset_id}",
            baseline=Ref(ontology_id=ontology_id, release_id=record['base_release_id']),
            candidate=Ref(ontology_id=ontology_id, release_id=snapshot_release_id),
            config=cfg,
            purpose='gate',
        )
        g_owner = gate_owner(ontology_id)
        try:
            cmp_rec = comparisons.create(
                owner, req_body, token, '', grant=grant,
                meta={'release_gate_id': record['id'], 'subset_id': subset_id, 'ontology_id': ontology_id},
            )
            latest = store.get(g_owner, record['id'], 'release-gates')
            subsets = [dict(s) for s in (latest.get('subsets') or [])]
            changed = False
            for s in subsets:
                if s['subset_id'] == subset_id:
                    if not s.get('comparison_id'):
                        s['comparison_id'] = cmp_rec['id']
                        changed = True
                    if s.get('status') != 'completed' and cmp_rec.get('status') not in comparison_routes.TERMINAL:
                        s['status'] = 'running'
                        changed = True
            if not changed:
                return latest
            return store.save(g_owner, record['id'], dict(latest, subsets=subsets, updated_at=time.time()))
        except Failure:
            return None

    def _tally_comparison_cases(owner, cmp_record, case_ids):
        """Aggregate baseline/candidate pass & fail trial counts over specific case_ids."""
        base_rid = (cmp_record.get('runs') or {}).get('baseline')
        cand_rid = (cmp_record.get('runs') or {}).get('candidate')
        if not base_rid or not cand_rid:
            return {'base_pass': 0, 'base_fail': 0, 'cand_pass': 0, 'cand_fail': 0}, 0
        base_run = store.get(owner, base_rid, 'runs')
        cand_run = store.get(owner, cand_rid, 'runs')
        wanted = set(case_ids or ())
        bp = bf = cp = cf = lost = 0
        cand_by_id = {c.get('case_id'): (idx, c) for idx, c in enumerate(cand_run.get('cases') or []) if c.get('case_id')}
        for b_idx, b in enumerate(base_run.get('cases') or []):
            cid = b.get('case_id')
            if cid not in wanted or cid not in cand_by_id:
                continue
            c_idx, c = cand_by_id[cid]
            b_p, b_v, b_f, _ = comparison_routes._side_case_tally(store, base_run, b_idx, b)
            c_p, c_v, c_f, _ = comparison_routes._side_case_tally(store, cand_run, c_idx, c)
            bp += b_p
            bf += b_f
            cp += c_p
            cf += c_f
            base_all_passed = b_v > 0 and b_p == b_v
            cand_lost_any = c_v > 0 and c_p < c_v
            if base_all_passed and cand_lost_any:
                lost += 1
        return {'base_pass': bp, 'base_fail': bf, 'cand_pass': cp, 'cand_fail': cf}, lost

    def _on_comparison_finished(owner, cmp_record):
        """Drive candidate gate->test progression and release-gate / bisection state transitions when comparisons end."""
        meta = cmp_record.get('meta') or {}
        if meta.get('candidate_id'):
            cid = meta['candidate_id']
            tier = meta.get('tier')
            ontology_id = meta.get('ontology_id') or cmp_record.get('ontology_id')
            try:
                cand = store.get(gate_owner(ontology_id), cid, 'candidates')
            except Failure:
                return
            if cmp_record.get('status') != 'ready':
                _forget_candidate_cred(cid)
                store.save(gate_owner(ontology_id), cid, dict(cand, status='inconclusive', recommendation='inconclusive', updated_at=time.time()))
                return
            if tier == 'gate':
                gate_counts, _ = _tally_comparison_cases(owner, cmp_record, cand.get('gate_case_ids'))
                _, guard_lost = _tally_comparison_cases(owner, cmp_record, cand.get('guard_case_ids'))
                guard_total = len(cand.get('guard_case_ids') or [])
                g_p = candidates.fisher_one_sided(gate_counts['base_pass'], gate_counts['base_fail'],
                                                  gate_counts['cand_pass'], gate_counts['cand_fail'])
                max_lost = max(1, (guard_total + 19) // 20) if guard_total else 1
                if g_p < candidates.FISHER_ALPHA and guard_lost <= max_lost and cand.get('test_case_ids'):
                    gate_obj = {
                        'target': {'base': [gate_counts['base_pass'], gate_counts['base_pass'] + gate_counts['base_fail']],
                                   'candidate': [gate_counts['cand_pass'], gate_counts['cand_pass'] + gate_counts['cand_fail']], 'p': g_p},
                        'guard': {'lost': guard_lost, 'allowed': max_lost, 'total': guard_total},
                        'verdict': 'accepted',
                    }
                    cand_with_gate = store.save(gate_owner(ontology_id), cid, dict(cand, gate=gate_obj, updated_at=time.time()))
                    tok, ref, grant = _candidate_auth(owner, cand_with_gate)
                    started = _start_candidate_tier(owner, cand_with_gate, 'test', tok, grant, refresh=ref) if tok else None
                    if started is None:
                        store.save(gate_owner(ontology_id), cid, dict(
                            cand_with_gate,
                            status='waiting_auth',
                            error={
                                'code': 'login_expired',
                                'message': '门槛层已通过，但缺少有效登录凭据无法自动启动测试层；请重新登录恢复或开启后台委托',
                            },
                            updated_at=time.time(),
                        ))
                    return
                _forget_candidate_cred(cid)
                candidates.evaluate_candidate(
                    store, ontology_id, cid, gate_counts=gate_counts, test_counts=None,
                    guard_losses=guard_lost, guard_total=guard_total, judge=judge, judge_settings=judge_settings,
                )
            elif tier == 'test':
                _forget_candidate_cred(cid)
                test_counts, _ = _tally_comparison_cases(owner, cmp_record, cand.get('test_case_ids'))
                gate_obj = cand.get('gate') or {}
                gt = gate_obj.get('target') or {}
                g_base = gt.get('base') or [0, 0]
                g_cand = gt.get('candidate') or [0, 0]
                g_guard = gate_obj.get('guard') or {}
                gate_counts = {
                    'base_pass': g_base[0], 'base_fail': max(0, g_base[1] - g_base[0]),
                    'cand_pass': g_cand[0], 'cand_fail': max(0, g_cand[1] - g_cand[0]),
                }
                candidates.evaluate_candidate(
                    store, ontology_id, cid, gate_counts=gate_counts, test_counts=test_counts,
                    guard_losses=int(g_guard.get('lost') or 0), guard_total=int(g_guard.get('total') or 0),
                    judge=judge, judge_settings=judge_settings,
                )
        elif meta.get('release_gate_id'):
            gid = meta['release_gate_id']
            subset_id = meta.get('subset_id')
            res = cmp_record.get('result') or {}
            if subset_id:
                if cmp_record.get('status') != 'ready':
                    release_gates.complete_subset_result(
                        store, gid, subset_id, passed=None,
                        comparison_id=cmp_record['id'], verdict_label='invalid',
                    )
                    return
                verdict_label = release_gates.map_gate_decision(res)
                # During bisection, a subset is a regression culprit only when it actually regressed
                # (`verdict_label == 'reject'`). Non-regressed subsets (including `need_confirm` due to
                # <30 cases or F5 judge-calibration warning) must not be falsely blamed as culprits.
                release_gates.complete_subset_result(
                    store, gid, subset_id, passed=(verdict_label != 'reject'),
                    comparison_id=cmp_record['id'], verdict_label=verdict_label,
                )
            else:
                if cmp_record.get('status') != 'ready':
                    res = {'stage': 'p1', 'verdict': 'invalid', 'flags': []}
                release_gates.apply_comparison_result(store, gid, res, comparison_id=cmp_record['id'])

    comparisons.on_finish = _on_comparison_finished

    calibration.register(app,prefix,store,judge,judge_settings,actor,administrator,package_access)
    gate_sets.register(app,prefix,store,actor,package_access,delegations,packages=packages)
    plans.register(app,prefix,store,actor,delegations)
    lessons.register(app,prefix,store,actor,package_access,delegations)
    patterns.register(app,prefix,store,actor,package_access,delegations,judge=judge,judge_settings=judge_settings)
    candidates.register(app,prefix,store,packages,actor,package_access,delegations,Ref,
                        refresh_of=refresh_of,on_submitted=_on_candidate_submitted,
                        on_resume=_on_candidate_resume,on_cleanup=_forget_candidate_cred,
                        judge=judge,judge_settings=judge_settings)
    release_gates.register(app,prefix,store,packages,http,config,judge_settings,actor,package_access,delegations,Ref,
                           on_created=_on_release_gate_created,on_subset=_on_release_gate_subset)
    gate_candidates.register(app,prefix,store,actor,package_access)
    metamorphic.register(app,prefix,store,actor,read_run,package_access)

    @app.get(f'{prefix}/runs/{{rid}}/suggestion-items')
    def run_suggestion_items_view(rid:str,request:Request):
        _owner,run=read_run(request,rid)
        return {'run_id': run['id'], 'items': store.run_suggestion_items(run['id'])}
    app.state.comparisons=jobs.comparisons=comparisons

    def run_stopped(owner,rid,token_source):
        # The next run of a comparison starts before this run's report: it need not wait for the judge model.
        comparisons.run_stopped(owner,rid)
        jobs.schedule(owner,rid,token_source)
    engine.on_stop=run_stopped
    comparison_routes.register(app,prefix,comparisons,actor,refresh_of,delegations,comparison_body)

    assets=Path(__file__).parents[1]/'frontend'/'dist'
    if assets.exists(): app.mount('/evaluation',StaticFiles(directory=assets,html=True),name='evaluation')
    return app
