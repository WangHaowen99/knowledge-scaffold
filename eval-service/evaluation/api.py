"""Independent API; no modeling project identifiers or runtime imports."""
from contextlib import asynccontextmanager
import fcntl
import json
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
from .store import Store
from . import mapping_drafts, workspace_sources, mcp_cases
from .packages import Packages, validate_relations, RELATION_RULE_VERSION
from .data_sources import DataSources, read_tables, graph_keys
from .dataset_settings import dataset
from .execution import Consumer, Credential, Judge, Engine, report, DEFAULT_CONCURRENCY, MAX_CONCURRENCY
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
from .delegations import Delegations, MAX_SECONDS


class Body(BaseModel):
    model_config=ConfigDict(extra='forbid')


class DelegationBody(Body):
    ontology_id:str=Field(min_length=1,max_length=128,pattern=r'^[A-Za-z0-9_-]+$')
    expires_in:int=Field(ge=60,le=MAX_SECONDS)
    # 建模生成并先行记下的句柄：登记的答复丢了，它仍能凭句柄撤销
    delegation:str=Field(min_length=43,max_length=128,pattern=r'^[A-Za-z0-9_-]+$')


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
    return {k:receipt[k] for k in ('ontology_id','release_id','name','version','package_digest') if k in receipt}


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

    @app.put(f'{prefix}/judge-settings')
    def judge_settings_save(body:JudgeConfig,request:Request):
        judge_settings.save(body.base_url,body.model,body.api_key,administrator(request))
        return judge_settings.view(True)

    @app.delete(f'{prefix}/judge-settings')
    def judge_settings_reset(request:Request):
        administrator(request)
        judge_settings.reset()
        return judge_settings.view(True)

    @app.put(f'{prefix}/judge-settings/enabled')
    def judge_settings_switch(body:JudgeSwitch,request:Request):
        judge_settings.set_default_enabled(body.enabled,administrator(request))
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
            normalized=[]
            for i,case in enumerate(cases):
                if not isinstance(case,dict) or not isinstance(case.get('question'),str) or not 0<len(case['question'])<=10000:
                    raise Failure('case_invalid','用例问题格式无效',422)
                reference=case.get('reference','')
                if not isinstance(reference,str) or len(reference)>20000:
                    raise Failure('case_invalid','参考答案格式无效',422)
                requested=case.get('execution_mode','auto')
                execution_evidence.requirement(case['question'],requested)
                normalized.append(dict(id=str(i),question=case['question'],reference=reference,**({'execution_mode':requested} if requested!='auto' else {})))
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
        def get(rid:str,request:Request):
            owner,_=actor(request)
            item=store.get(owner,rid,kind)
            return source_config.view(owner,item) if kind=='data-sources' else item
        def create(body:dict,request:Request):
            owner,token=actor(request)
            limit = config.number('max_data_sources', 50) if kind == 'data-sources' else 50
            if store.list(owner, kind)['total'] >= limit:
                label = '数据源配置' if kind == 'data-sources' else '评测集'
                raise Failure('definition_limit', f'{label}已达 {limit} 个上限，请复用已有配置或联系管理员。', 409)
            return public(store.create(owner,kind,definition(kind,body,owner,token=token)))
        def update(rid:str,body:dict,request:Request):
            owner,token=actor(request)
            old=store.get(owner,rid,kind)
            if not isinstance(body.get('revision'),int): raise Failure('revision_required','需要记录修订号',422)
            return public(store.save(owner,rid,definition(kind,body,owner,old,token),body['revision']))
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

        return start_run(owner,token,refresh,rerun_start(body, prep, source),graph_consent,source)

    def rerun_start(body, prep, source):
        return Start(request_id=body.request_id, preparation_id=prep['id'], eval_set_id=source['eval_set_id'],
                     concurrency=source['concurrency'], model_profile_id=source.get('model_profile_id',''))

    def start_intent(body):
        solver = body.run_type == 'solver'
        extra = set() if solver else {'run_type','solver_set_id','solver_set_revision'}
        intent = body.model_dump(exclude={'graph_check_id','replace_existing_graph'} | extra)
        intent['concurrency'] = body.concurrency or (solver_validation.DEFAULT_CONCURRENCY if solver else DEFAULT_CONCURRENCY)
        if body.graph_check_id or body.replace_existing_graph:
            intent.update(graph_check_id=body.graph_check_id, replace_existing_graph=body.replace_existing_graph)
        return intent

    def start_run(owner,token,refresh,body,graph_consent=None,rerun_source=None):
        """graph_consent: a rerun checks the graph scope itself, once no run exists yet for its request."""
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
        binding=prep.get('workspace_binding')
        if binding:
            engine.validate_run_workspace(token,binding,prep['source'],prep['package_ref']['ontology_id'])
        elif prep['source']['mode'] in ('connection','none') and not prep['source'].get('independent_mapping'):
            raise Failure('workspace_required','请重新准备评测并明确选择工作空间',422,'workspace_prepare')
        if solver:
            definition_set,cases=solver_cases(owner,body,prep,token)
        else:
            if not body.eval_set_id: raise Failure('eval_set_required','请选择评测集',422)
            definition_set=store.get(owner,body.eval_set_id,'eval-sets')
            if definition_set.get('execution_kind') == 'mcp':
                raise Failure('execution_mismatch', '评测集和运行方式不一致', 422)
            expected_revision = rerun_source.get('case_revision') if rerun_source else body.eval_set_revision
            if expected_revision is not None and definition_set['revision'] != expected_revision:
                raise Failure('revision_conflict','评测集已变更，请返回上一步重新加载并确认',409)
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
            engine.check_admission(run_resources(store,owner,prep))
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
            run=store.create(owner,'runs',dict(status='queued',phase='preparing',preparation_id=prep['id'],run_type=body.run_type,
                package_ref=prep['package_ref'],source=source,mapping=prep['mapping'],relations=prep['preview'].get('relations',{}),
                pin_package=True,
                execution_kind='qa', judge=None if solver else (
                    rerun_source['judge'] if rerun_source else judge.profile(owner=owner)),
                # The release the user chose; package_ref is what runs, an evaluation snapshot when the mapping changed.
                base_ref=release_ref(prep['base']),**names,**workspace,data_source_name=prep['source'].get('name','不使用数据源'),
                concurrency=concurrency,model_profile_id=body.model_profile_id,
                created_at=time.time(),case_revision=definition_set['revision'],cases=cases),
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

    @app.get(f'{prefix}/runs/{{rid}}/results')
    def results(rid:str,request:Request,offset:int=Query(0,ge=0)):
        omitted=('answer','reference','overrides','judgement','override','trace','arguments',
                 'answer_judgement','expect','objective_specs')
        cases=load_run(request,rid)[3]['cases']
        items=[]
        for c in cases[offset:offset+20]:
            item={k:v for k,v in c.items() if k not in omitted}
            item['question']=c['question'][:256]
            for key in ('judgement','override'):
                if c.get(key): item[key]={**c[key],'reason':c[key]['reason'][:256]}
            if isinstance(c.get('error'),dict): item['error']={**c['error'],'message':str(c['error'].get('message',''))[:256]}
            items.append(item)
        return dict(items=items,total=len(cases),next_offset=offset+20 if offset+20<len(cases) else None)

    @app.get(f'{prefix}/runs/{{rid}}/results/{{cid}}/answer')
    def answer(rid:str,cid:int,request:Request):
        cases=load_run(request,rid)[3]['cases']
        if not 0<=cid<len(cases): raise Failure('not_found','用例不存在',404)
        return cases[cid]

    @app.get(f'{prefix}/runs/{{rid}}/results/{{cid}}/evidence')
    def evidence(rid:str,cid:int,request:Request):
        owner,_,token,run=load_run(request,rid)
        if not 0<=cid<len(run['cases']): raise Failure('not_found','用例不存在',404)
        case=run['cases'][cid]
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
        if record.get('origin')=='consumer_feedback':
            # Its clusters return and join the next feedback run of the package version.
            if record['status']=='collecting': raise Failure('run_active','反馈轮次仍在收集中，生成报告后才能删除',409)
            pipeline.release(rid)
            store.delete(owner,rid)
            return {'deleted':True}
        with engine.guard:
            run=store.get(owner,rid,'runs')
            if (owner,rid) in engine.resources:
                raise Failure('run_active','评测仍在执行，请先停止评测',409)
            # Interrupted runs are deletable once no question may still be running on consumer's side.
            pending=any(c.get('status') in ('executing','unknown') for c in run['cases'])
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
        state=dict({k:v for k,v in state.items() if k!='handover'},status='notified',
                   confirmed_by=(state.get('handover') or {}).get('requested_by'),notified_at=now,updated_at=now)
        store.put_optimization(owner,run['id'],state)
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

    @app.post(f'{prefix}/delegations',status_code=201)
    def delegate(body:DelegationBody,request:Request):
        """The user, present with a login, lets onto-modeling read one package's evaluations later."""
        delegations.require_service(request)
        owner,_=actor(request)
        return delegations.register(owner,body.ontology_id,body.expires_in,body.delegation,refresh_of(request))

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

    assets=Path(__file__).parents[1]/'frontend'/'dist'
    if assets.exists(): app.mount('/evaluation',StaticFiles(directory=assets,html=True),name='evaluation')
    return app
