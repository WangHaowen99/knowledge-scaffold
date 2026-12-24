"""Solver contract validation: a run type that checks a released package's solver operations in consumer.

Each case asks the consumer agent to solve one operation with given arguments, then reads the run's public
events: which solver tool was called with what arguments, its public result, and the matching
``solver.*`` events. The verdict comes from deterministic assertions, never from a Judge. The rules are
ported from the earlier modeling-side validation; see docs/decisions/solver-validation-unified-entry.md.

A ``decision.v2`` operation (the package ships ``solver/<key>/03-contracts-and-templates/decision.yaml`` or
legacy ``operations/<key>.decision.yaml``) answers with ``solver.authoritative-result.v2``: no candidates,
but objective values, constraint results and a plan. Its cases may carry an ``expect`` shaped like the
package's golden cases (``solver/<key>/05-golden-tests/`` or legacy ``tests/solver/<key>/``) and compared
the same way: objectives rounded to the declared precision, the plan exactly, and whether every constraint holds.
"""
import json
import math
import re
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation

import yaml

from .artifacts import CHINA, clip, model_details, redact
from .core import Failure, canonical, digest
from .packages import unpack

DEFAULT_CONCURRENCY = 1
MAX_CONCURRENCY = 4
MAX_CASES = 20
MAX_CASE_NAME = 80
MAX_QUESTION = 4000
MAX_ARGUMENTS_BYTES = 64 * 1024
MAX_EXPECTED_CANDIDATES = 100_000
MAX_OPERATIONS = 64
MAX_SCHEMA_CHARS = 16 * 1024
CASE_ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
SOLVER_KEY = re.compile(r'^[a-z][a-z0-9_]{0,31}$')
CASE_FIELDS = {'id', 'name', 'solver_key', 'arguments', 'question', 'expected_candidate_count', 'expect'}
# Same keys and statuses as a golden case's expect section (consumer solver_coordination/v2/golden.py).
EXPECT_FIELDS = {'status', 'objectives', 'plan', 'constraints_ok'}
EXPECT_STATUSES = ('feasible', 'infeasible')
MAX_EXPECT_BYTES = 256 * 1024
SOLVER_MODE = 'solver_workflow'
ROUTE_PROFILE = 'ordered_binary_route.v1'
# Contract kinds of a solver operation: the v1 profile, decision.v2 only, or both declared (dual).
CONTRACT_V1, CONTRACT_V2, CONTRACT_DUAL = 'profile.v1', 'decision.v2', 'dual'
DECISION_SUFFIX = '.decision.yaml'
CENTRAL_CONTRACTS_DIR = '03-contracts-and-templates'
CENTRAL_GOLDEN_DIR = '05-golden-tests'
GOLDEN_DIR = 'tests/solver'
GOLDEN_SUFFIXES = ('.yaml', '.yml', '.json')
MAX_GOLDEN_BYTES = 4 * 1024 * 1024
MAX_GOLDEN_FILES = 50
ROUNDING = {'half_even': ROUND_HALF_EVEN, 'half_up': ROUND_HALF_UP, 'down': ROUND_DOWN, 'up': ROUND_UP}
V2_SCHEMA = 'solver.authoritative-result.v2'
V2_PUBLIC_FIELDS = ('run_id', 'job_id', 'knowledge_revision_id', 'proof_level', 'proof_label', 'problem_type', 'gap')
# Evidence a v2 authoritative result must carry, flattened from artifacts{plan, verification}, model and snapshot.
V2_EVIDENCE = ('job_id', 'knowledge_revision_id', 'proof_level', 'plan_artifact_ref', 'verification_artifact_ref',
               'model_digest', 'snapshot_digest')
# A v2 solve that found no solution reports one of these codes instead of an authoritative result.
INFEASIBLE_CODES = frozenset({'solver_reported_infeasible', 'verified_infeasible'})
MAX_ROUTE_ITEMS = 64
# Events are read once per case; 4 MiB as in the earlier pipeline, since solver outputs are verbose.
EVENT_LIMIT = 4 * 1024 * 1024
MAX_ARGUMENT_DIFFS = 20
MAX_TEXT = 300
REDACTED = '[REDACTED]'
NO_ANSWER = '（Agent 未返回文字回答）'
SOLVER_EVENTS = frozenset({'solver.input.awaiting_confirmation', 'solver.progress', 'solver.verification.completed',
                           'solver.verification.rejected', 'solver.result.authoritative'})
# Tool cards are solve_<operation key slug>_<first 8 hex of the contract digest>; the compatible card "solve"
# names the operation in its input.
CARD = re.compile(r'^solve_([a-z0-9_]+)_[0-9a-f]{8}$')
PUBLIC_RESULT_FIELDS = ('run_id', 'job_id', 'feasibility', 'optimality', 'proof_kind', 'result_artifact_ref',
                        'verification_evidence_ref', 'knowledge_revision_id', 'fact_snapshot_digest', 'problem_digest',
                        'candidate_results_artifact_ref', 'candidate_results_artifact_digest')
# When both the tool result and the authoritative event carry one of these, they must agree.
AUTHORITATIVE_EVENT_FIELDS = ('job_id', 'result_artifact_ref', 'verification_evidence_ref', 'knowledge_revision_id',
                              'fact_snapshot_digest', 'problem_digest', 'candidate_results_artifact_ref',
                              'candidate_results_artifact_digest')
REQUIRED_EVIDENCE = ('feasibility', 'job_id', 'result_artifact_ref', 'verification_evidence_ref',
                     'knowledge_revision_id', 'fact_snapshot_digest', 'problem_digest')
CANDIDATE_EVIDENCE = ('candidate_results_artifact_ref', 'candidate_results_artifact_digest')
EVIDENCE_FIELDS = ('status', 'authoritative', 'code', 'phase', 'retryable', 'detail', 'missing', 'solver_tool_called',
                   'solver_tool', 'arguments_match', 'argument_diff', 'arguments_unverifiable', 'feasibility',
                   'optimality', 'proof_kind', 'run_id', 'job_id', 'result_artifact_ref', 'verification_evidence_ref',
                   'knowledge_revision_id', 'fact_snapshot_digest', 'problem_digest', 'candidate_results_artifact_ref',
                   'candidate_results_artifact_digest', 'candidate_count', 'candidate_results_error',
                   'result_schema', 'proof_level', 'proof_label', 'problem_type', 'gap', 'plan_artifact_ref',
                   'verification_artifact_ref', 'model_digest', 'snapshot_digest', 'objectives', 'constraints_ok',
                   'constraint_count')
GUIDANCE = {
    'solver_tool_not_called': 'Agent 链路问题：检查求解 Operation 的描述与触发说明，确认问题能让 Agent 选中该求解能力。',
    'solver_arguments_mismatch': 'Agent 链路问题：检查求解 Operation 对入参的说明；自填提问时确认问题包含全部入参。',
    'solver_arguments_unverifiable': '入参在运行事件中被截断或脱敏，无法比对：缩短过长的字符串入参，或调整与凭据同名的字段名后重试。',
    'solver_result_not_authoritative': '求解结果未经权威事件确认：检查求解服务与 Verifier。',
    'solver_authoritative_event_missing': '没有收到该求解调用的权威结果事件：检查求解运行事件。',
    'solver_authoritative_event_mismatch': '求解工具结果与权威结果事件的证据不一致：检查求解运行事件。',
    'solver_evidence_incomplete': '权威结果缺少证据字段：检查求解服务版本。',
    'solver_candidate_count_mismatch': '候选数与期望不符：检查 Decision Model、评估器与数据。',
    'solver_timeout': '求解未在时限内结束：检查求解服务负载与数据规模后重试。',
    'solver_contract_invalid': '求解契约未通过准入校验：在建模侧修复契约后发布新版本。',
    'capability_not_registered': '求解插件尚未启用，请联系管理员启用后重试。',
    'capability_admission_rejected': '该求解操作未通过准入校验：在建模侧修复契约后发布新版本。',
    # decision.v2：失败码以求解协调器的错误码为准
    'solver_golden_failed': '包内金标未通过导入时的复核：在建模侧对照金标修正模型函数或期望值，金标预检通过后发布新版本。',
    'admission_failed': '导入时无法运行金标（沙箱或开源求解器连接不可用）：请联系管理员检查沙箱与求解器后重试。',
    'problem_type_unsupported': '契约声明的问题类型暂不支持：改用 LP、MILP 或 CP 后发布新版本。',
    'solver_reported_infeasible': '求解器判定无可行解：检查数据与约束；如果这条用例本来就应无解，把期望写成 status: infeasible。',
    'solver_reported_unbounded': '模型无界：检查目标方向与变量上下界。',
    'timed_out_no_solution': '时限内没有找到可行解：缩小数据规模，或在契约里放宽时限后发布新版本。',
    'quality_not_met': '未达到契约要求的最优性（require: optimal）：放宽时限、改为接受可行解，或检查模型规模。',
    'model_too_large': '模型规模超过可用求解器的上限：缩小取数范围，或请联系管理员配置能处理更大规模的求解器。',
    'model_type_mismatch': '包内函数建出的模型与契约声明的问题类型不一致：在建模侧修正 build_model 或问题类型。',
    'solution_verification_failed': '数学复核未通过：解代回标准模型后约束不满足，检查模型函数与求解器容差。',
    'business_rule_mismatch': '业务复核未通过：validate 判定硬约束不满足或目标值与模型不一致，检查 build_model 与 validate 是否用同一套公式。',
    'invalid_solver_input': '入参未通过契约的输入规则或 check_request 检查：按提示修正用例入参，或在建模侧修正输入规则。',
    'sandbox_unavailable': '求解沙箱不可用：请联系管理员启用沙箱后重试。',
    'solver_unavailable': '没有可用的求解器：请联系管理员检查求解器绑定与健康状态。',
    'solver_no_route': '没有能处理该问题类型的求解器：请联系管理员配置求解器。',
    'solver_execution_failed': '求解器执行出错：查看求解运行记录，确认求解器版本与模型规模后重试。',
    'solver_contract_drift': '运行中的契约与导入时不一致：重新导入该知识包版本后重试。',
    'solver_expected_infeasible': '用例期望无可行解，实际求出了方案：核对用例数据与期望，或检查约束是否漏写。',
    'solver_objective_mismatch': '目标值与期望不符：核对数据源是否与期望值所依据的数据一致，再检查模型函数与目标精度。',
    'solver_plan_mismatch': '方案与期望不符：核对数据源是否与期望方案所依据的数据一致，再检查模型函数。',
    'solver_plan_unverifiable': '方案超出运行事件的预览上限，无法比对：在用例期望里去掉 plan，改用目标值和约束结论比对。',
    'solver_constraints_mismatch': '约束结论与期望不符：检查 validate 对约束的判定与用例期望。',
}
# Families of consumer codes that share one fix.
GUIDANCE_PREFIXES = (
    ('snapshot_', '取数失败：检查数据源连接、对象映射与契约的取数声明后重试。'),
    ('function_', '包内函数在沙箱里运行失败、超时或输出不合规：在建模侧修复函数，金标预检通过后发布新版本。'),
)
DEFAULT_GUIDANCE = '未得到求解结果：按失败码与阶段定位数据、模型编译、事实快照或评估器问题。'


def guidance(code):
    """Fix guidance of one failure code; code families share a message."""
    direct = GUIDANCE.get(code)
    if direct is not None:
        return direct
    for prefix, text in GUIDANCE_PREFIXES:
        if str(code or '').startswith(prefix):
            return text
    return DEFAULT_GUIDANCE


def _text(value):
    return clip(' '.join(redact(str(value)).split()), MAX_TEXT) if isinstance(value, str) and value.strip() else ''


# ---- 求解验证集 ----


def definition(body):
    """A validated solver validation set: at most 20 cases, each naming one solver operation."""
    if set(body) - {'name', 'cases', 'revision'}:
        raise Failure('definition_invalid', '未知求解验证集字段', 422)
    cases = body.get('cases')
    if not isinstance(cases, list) or not 0 < len(cases) <= MAX_CASES:
        raise Failure('case_limit', f'用例数须为 1–{MAX_CASES}', 422)
    normalized, seen = [], set()
    for number, case in enumerate(cases, 1):
        if not isinstance(case, dict) or set(case) - CASE_FIELDS:
            raise Failure('case_invalid', f'第 {number} 条用例含未知字段', 422)
        case_id, name, key = case.get('id'), case.get('name'), case.get('solver_key')
        if not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id) or case_id in seen:
            raise Failure('case_invalid', f'第 {number} 条用例的 id 无效或重复', 422)
        seen.add(case_id)
        if not isinstance(name, str) or not 0 < len(name.strip()) <= MAX_CASE_NAME:
            raise Failure('case_invalid', f'用例 {case_id} 的名称须为 1–{MAX_CASE_NAME} 字', 422)
        if not isinstance(key, str) or not SOLVER_KEY.fullmatch(key):
            raise Failure('case_invalid', f'用例 {case_id} 的求解操作 key 无效', 422)
        arguments = case.get('arguments')
        if not isinstance(arguments, dict) or len(canonical(arguments).encode()) > MAX_ARGUMENTS_BYTES:
            raise Failure('case_invalid', f'用例 {case_id} 的入参须为不超过 64 KiB 的 JSON 对象', 422)
        item = dict(id=case_id, name=name.strip(), solver_key=key, arguments=arguments)
        question = case.get('question')
        if question not in (None, ''):
            if not isinstance(question, str) or len(question) > MAX_QUESTION:
                raise Failure('case_invalid', f'用例 {case_id} 的提问不超过 {MAX_QUESTION} 字', 422)
            item['question'] = question
        count = case.get('expected_candidate_count')
        if count is not None:
            if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_EXPECTED_CANDIDATES:
                raise Failure('case_invalid', f'用例 {case_id} 的期望候选数须为 0–{MAX_EXPECTED_CANDIDATES} 的整数', 422)
            item['expected_candidate_count'] = count
        expect_value = case.get('expect')
        if expect_value is not None:
            item['expect'] = _expect(expect_value, f'用例 {case_id} ')
        normalized.append(item)
    return dict(name=body['name'], cases=normalized)


def to_decimal(value):
    """Decimal of a number or numeric text; booleans and other values are rejected like the golden comparison."""
    if isinstance(value, bool):
        raise ValueError('boolean is not a number')
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError('number is not finite')
        return Decimal(repr(value))
    if isinstance(value, (int, str, Decimal)):
        try:
            return Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise ValueError('number is invalid') from exc
    raise ValueError('number is invalid')


def _expect(value, label):
    """A case's expected outcome, the same shape as a golden case's expect section."""
    if not isinstance(value, dict) or set(value) - EXPECT_FIELDS:
        raise Failure('case_invalid', f'{label}的期望只能包含 status、objectives、plan、constraints_ok', 422)
    status = value.get('status')
    if status not in EXPECT_STATUSES:
        raise Failure('case_invalid', f'{label}的期望 status 须为 feasible 或 infeasible', 422)
    if status == 'infeasible' and set(value) != {'status'}:
        raise Failure('case_invalid', f'{label}期望无可行解时不能再写目标值、方案或约束结论', 422)
    objectives = value.get('objectives')
    if objectives is not None:
        if not isinstance(objectives, dict) or not all(isinstance(key, str) and key for key in objectives):
            raise Failure('case_invalid', f'{label}的期望目标值须为「指标: 数值」映射', 422)
        for metric, number in objectives.items():
            try:
                to_decimal(number)
            except ValueError as exc:
                raise Failure('case_invalid', f'{label}的期望目标值 {metric} 不是数值', 422) from exc
    if 'constraints_ok' in value and not isinstance(value.get('constraints_ok'), bool):
        raise Failure('case_invalid', f'{label}的期望 constraints_ok 须为 true 或 false', 422)
    if len(canonical(value).encode()) > MAX_EXPECT_BYTES:
        raise Failure('case_invalid', f'{label}的期望超过 {MAX_EXPECT_BYTES // 1024} KiB', 422)
    return value


# ---- 包内求解声明 ----


def _frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return {}
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == '---')
        value = yaml.safe_load('\n'.join(lines[1:end])) or {}
    except (StopIteration, yaml.YAMLError):
        return {}
    return value if isinstance(value, dict) else {}


def _enabled(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    return str(value or '').strip().lower() in {'true', '1', 'yes', 'on', 'enabled'}


def _sidecar(files, path, parse):
    raw = files.get(str(path or ''))
    if raw is None:
        return None
    try:
        return parse(raw.decode('utf-8'))
    except (ValueError, yaml.YAMLError):  # UnicodeDecodeError is a ValueError
        return None


def _objective_specs(decision):
    """Ordered objective declarations of a decision.v2 contract; only what the comparison and the editor need."""
    problem = decision.get('problem') if isinstance(decision, dict) else None
    objectives = problem.get('objectives') if isinstance(problem, dict) else None
    specs = []
    for item in objectives if isinstance(objectives, list) else []:
        metric = item.get('metric') if isinstance(item, dict) else None
        if not isinstance(metric, str) or not metric.strip():
            continue
        spec = {'metric': metric.strip()}
        for key in ('sense', 'precision', 'rounding', 'unit', 'label'):
            field_value = item.get(key)
            if field_value not in (None, ''):
                spec[key] = str(field_value)[:64]
        specs.append(spec)
    return specs


def _decision_contract_path(files, key):
    central = f'solver/{key}/{CENTRAL_CONTRACTS_DIR}/decision.yaml'
    if central in files:
        return central
    legacy = f'operations/{key}{DECISION_SUFFIX}'
    return legacy if legacy in files else ''


def _decision_input_schema_path(files, key):
    central = f'solver/{key}/{CENTRAL_CONTRACTS_DIR}/input.schema.json'
    if central in files:
        return central
    return f'operations/{key}.input.schema.json'


def _solver_operations(files, manifest):
    capabilities = manifest.get('capabilities') if isinstance(manifest.get('capabilities'), dict) else {}
    if str(manifest.get('schema_version')) != '0.2' or not _enabled(capabilities.get('enabled', True)):
        return []
    models = {item.get('id'): item for item in capabilities.get('decision_models') or [] if isinstance(item, dict)}
    found = []
    for name in sorted(files):
        if not re.fullmatch(r'operations/[^/]+\.md', name) or name == 'operations/index.md':
            continue
        try:
            front = _frontmatter(files[name].decode('utf-8'))
        except UnicodeDecodeError:
            continue
        execution = front.get('execution') if isinstance(front.get('execution'), dict) else {}
        if execution.get('mode') != SOLVER_MODE or not _enabled(execution.get('enabled', True)):
            continue
        key = str(front.get('key') or name[len('operations/'):-3])
        model = models.get(execution.get('decision_model')) or {}
        entry = _sidecar(files, model.get('entry'), yaml.safe_load)
        decision_path = _decision_contract_path(files, key)
        contract = (CONTRACT_DUAL if model else CONTRACT_V2) if decision_path else CONTRACT_V1
        schema = _sidecar(files, model.get('input_schema'), json.loads)
        if schema is None:
            # decision.v2 operations are not listed in decision_models; check 03-contracts-and-templates first.
            schema = _sidecar(files, _decision_input_schema_path(files, key), json.loads)
        text = json.dumps(schema, ensure_ascii=False) if isinstance(schema, dict) else ''
        found.append(dict(solver_key=key, title=str(front.get('title') or key), decision_model=model.get('id'),
                          profile_id=entry.get('profile_id') if isinstance(entry, dict) else None,
                          contract=contract,
                          objectives=_objective_specs(_sidecar(files, decision_path, yaml.safe_load)),
                          golden_case_count=len(_golden_files(files, key)) if contract != CONTRACT_V1 else 0,
                          input_schema=schema if text and len(text) <= MAX_SCHEMA_CHARS else None,
                          input_schema_truncated=len(text) > MAX_SCHEMA_CHARS))
        if len(found) >= MAX_OPERATIONS:
            break
    return found


def operations(raw):
    """Enabled solver operations declared by a package: key, title, contract kind, model, input schema."""
    files, manifest = unpack(raw)
    return _solver_operations(files, manifest)


def needs_graph_source(declared):
    """v1 profile operations read facts only from Neo4j; decision.v2 reads through the provider protocol."""
    return any(item.get('contract', CONTRACT_V1) == CONTRACT_V1 for item in declared)


# ---- 包内金标导入为验证用例 ----


def _is_direct_golden_file(name, prefix):
    if not name.startswith(prefix):
        return False
    rest = name[len(prefix):]
    if not rest or '/' in rest:
        return False
    return rest.lower().endswith(GOLDEN_SUFFIXES)


def _golden_files(files, key):
    for prefix in (f'solver/{key}/{CENTRAL_GOLDEN_DIR}/', f'{GOLDEN_DIR}/{key}/'):
        found = [name for name in sorted(files) if _is_direct_golden_file(name, prefix)]
        if found:
            return found[:MAX_GOLDEN_FILES]
    return []


def _case_id(key, stem, seen):
    base = re.sub(r'[^A-Za-z0-9_-]+', '_', f'{key}_{stem}').strip('_')[:60] or 'golden'
    candidate, number = base, 1
    while candidate in seen:
        number += 1
        candidate = f'{base[:56]}_{number}'
    seen.add(candidate)
    return candidate


def _golden_case(key, name, raw, seen):
    """One golden file as a validation case, or the reason it cannot be one."""
    stem = name.rsplit('/', 1)[1].rsplit('.', 1)[0]
    if len(raw) > MAX_GOLDEN_BYTES:
        return None, '金标文件超过 4 MiB'
    try:
        document = yaml.safe_load(raw.decode('utf-8'))
    except (UnicodeDecodeError, yaml.YAMLError):
        return None, '金标文件无法解析'
    arguments = document.get('request') if isinstance(document, dict) else None
    if not isinstance(arguments, dict):
        return None, '金标缺少 request'
    raw_expect = document.get('expect')
    if not isinstance(raw_expect, dict):
        return None, '金标缺少 expect'
    expect = {}
    for field in ('status', 'objectives', 'plan', 'constraints_ok'):
        if field in raw_expect:
            expect[field] = raw_expect.get(field)
    if expect.get('status') == 'infeasible':
        expect = {'status': 'infeasible'}
    if len(canonical(arguments).encode()) > MAX_ARGUMENTS_BYTES:
        return None, '入参超过 64 KiB'
    try:
        expect = _expect(expect, '金标')
    except Failure as exc:
        return None, exc.message
    description = document.get('description')
    has_description = isinstance(description, str) and bool(description.strip())
    title = str(description).strip().splitlines()[0] if has_description else stem
    return dict(id=_case_id(key, stem, seen), name=title[:MAX_CASE_NAME], solver_key=key, arguments=arguments,
                expect=expect), ''


def golden_cases(raw):
    """Golden cases of the package's decision.v2 operations as validation cases.

    The synthetic snapshot and params of a golden case are not carried over: an end-to-end run reads the
    evaluation data source, so the expectations only hold when that source holds the same data.
    """
    files, manifest = unpack(raw)
    cases, skipped, seen = [], [], set()
    for operation in _solver_operations(files, manifest):
        if operation.get('contract') == CONTRACT_V1:
            continue
        key = operation.get('solver_key', '')
        for name in _golden_files(files, key):
            label = name.rsplit('/', 1)[1]
            if len(cases) >= MAX_CASES:
                skipped.append(dict(solver_key=key, name=label, reason=f'超过 {MAX_CASES} 条用例上限'))
                continue
            case, reason = _golden_case(key, name, files.get(name, b''), seen)
            if case is None:
                skipped.append(dict(solver_key=key, name=label, reason=reason))
            else:
                cases.append(case)
    return dict(cases=cases, skipped=skipped)


def default_question(operation, arguments):
    """Name the solver operation and give its full arguments; only the contract chain is checked, not data lookup."""
    text = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    return (f"请调用求解能力「{operation['title']}」（operation_key：{operation['solver_key']}）求解。"
            '入参如下，请原样使用，不要增删或改写字段，也不要再向我确认：\n'
            f'```json\n{text}\n```')


def expected_candidates(operation, case):
    """An explicit count wins; an ordered binary route of N items has 2N canonical candidates.

    A decision.v2 operation has no candidates: its cases are checked against ``expect`` instead.
    """
    if operation.get('contract') == CONTRACT_V2:
        return None
    if 'expected_candidate_count' in case:
        return case['expected_candidate_count']
    items = case['arguments'].get('items')
    if operation.get('profile_id') == ROUTE_PROFILE and isinstance(items, list) and 1 <= len(items) <= MAX_ROUTE_ITEMS:
        return 2 * len(items)
    return None


def plan_cases(cases, declared):
    """Run cases for a solver set against the package's operations; every enabled operation needs a case."""
    if not declared:
        raise Failure('solver_validation_not_required', '该知识包版本没有启用的求解操作，无需求解验证', 422)
    by_key = {operation['solver_key']: operation for operation in declared}
    unknown = sorted({case['solver_key'] for case in cases} - set(by_key))
    if unknown:
        raise Failure('solver_cases_invalid', '用例引用的求解操作不存在或未启用：' + '、'.join(unknown), 422)
    uncovered = sorted(set(by_key) - {case['solver_key'] for case in cases})
    if uncovered:
        raise Failure('solver_cases_incomplete', '以下求解操作还没有验证用例：' + '、'.join(uncovered), 422)
    planned = []
    for index, case in enumerate(cases):
        operation = by_key[case['solver_key']]
        arguments = case.get('arguments') or {}
        # Run cases are addressed by position like data evaluation cases; the set's own ID is kept as case_id.
        item = dict(case, id=str(index), case_id=case.get('id'),
                    question=case.get('question') or default_question(operation, arguments),
                    question_generated=not case.get('question'),
                    expected_candidate_count=expected_candidates(operation, case),
                    contract=operation.get('contract', CONTRACT_V1),
                    input_digest=digest(arguments), status='pending')
        if (case.get('expect') or {}).get('objectives'):
            # Objectives are compared at the precision and rounding the contract declares.
            item['objective_specs'] = operation.get('objectives') or []
        planned.append(item)
    return planned


def unavailable(imported):
    """Solver operations consumer reported unusable when it installed the package, by key."""
    found = {}
    if not isinstance(imported, dict):
        return found
    warnings = imported.get('warnings') if isinstance(imported.get('warnings'), dict) else {}
    for line in warnings.get('operations') or []:
        match = re.match(r'^(\S+) \(([a-z_]{1,80})\): (.*)$', str(line))
        if match:
            found[match.group(1)] = {'code': match.group(2), 'message': _text(match.group(3))}
    status = imported.get('plugin_status') if isinstance(imported.get('plugin_status'), dict) else {}
    for entry in status.get('extensions') or []:
        if isinstance(entry, dict) and entry.get('execution_mode') == SOLVER_MODE and entry.get('registered') is False:
            found['*'] = {'code': str(entry.get('reason_code') or 'capability_not_registered'),
                          'message': _text(entry.get('reason')) or '尚未启用求解插件'}
    return found


# ---- 运行事件取证 ----


def _plain(value):
    return value if isinstance(value, dict) else {}


def _json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def observe(raw):
    """Solver tool calls of one consumer run, keyed by tool call ID, from its replayed public events."""
    calls, order = {}, 0
    for block in raw.decode('utf-8', 'replace').split('\n\n'):
        data = '\n'.join(line[5:].strip() for line in block.splitlines() if line.startswith('data:'))
        try:
            event = json.loads(data) if data else None
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind, payload = event.get('event_type'), _plain(event.get('payload'))
        key = str(payload.get('tool_call_id') or '')
        if kind == 'tool.started':
            name = str(payload.get('name') or payload.get('tool_name') or '')
            value = _json(payload.get('input_preview', payload.get('input')))
            call = None
            if name == 'solve':
                value = _plain(value)
                call = dict(name=name, operation_key=str(value.get('operation_key') or ''), arguments=value.get('arguments'))
            elif CARD.fullmatch(name):
                call = dict(name=name, slug=CARD.fullmatch(name).group(1), arguments=value)
            if call is not None:
                order += 1
                call.update(order=order, progress={}, unverifiable=bool(payload.get('truncated') or payload.get('omitted')))
                calls.setdefault(key or f'seq-{order}', call)
        elif key in calls and kind == 'tool.finished':
            # The preview is capped (4 KiB in consumer); a cut-off v2 result loses its plan, not its events.
            calls[key].update(tool_status=str(payload.get('status') or ''), tool_error_code=str(payload.get('error_code') or ''),
                              output=_json(payload.get('output_preview')),
                              output_truncated=payload.get('output_truncated') is True)
        elif key in calls and kind in SOLVER_EVENTS:
            calls[key]['progress'].update(payload)
            if kind == 'solver.result.authoritative':
                calls[key]['authoritative_event'] = payload
    return calls


def _slug(key):
    """The operation part of an exact card name, as consumer builds it: card names are at most 64 characters."""
    slug = re.sub(r'^_+|_+$', '', re.sub(r'[^A-Za-z0-9]+', '_', key)).lower()
    return slug[:64 - len('solve_') - len('_xxxxxxxx')].rstrip('_')


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _same_scalar(expected, actual):
    if expected == actual or (expected is None and actual is None):
        return True
    # Agents may write a number as a numeric string, or the reverse.
    for number, other in ((expected, actual), (actual, expected)):
        if _is_number(number) and isinstance(other, str) and other.strip():
            try:
                return float(other) == number
            except ValueError:
                return False
    return False


def argument_diff(expected, actual, path='', out=None):
    """Paths where the agent's arguments differ from the case; key order is ignored and null equals missing."""
    out = [] if out is None else out
    label = path or '(全部入参)'
    if len(out) >= MAX_ARGUMENT_DIFFS or actual == REDACTED:
        return out
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            out.append(label)
        else:
            for index, value in enumerate(expected):
                argument_diff(value, actual[index], f'{path}[{index}]', out)
        return out
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            out.append(label)
            return out
        for key in sorted(set(expected) | set(actual)):
            argument_diff(expected.get(key), actual.get(key), f'{path}.{key}' if path else key, out)
        return out
    if not _same_scalar(expected, actual):
        out.append(label)
    return out


def _authoritative_problem(call):
    event = call.get('authoritative_event') or {}
    if event.get('authoritative') is not True or not str(event.get('job_id') or '').strip():
        return 'solver_authoritative_event_missing'
    output = _plain(call.get('output'))
    for key in AUTHORITATIVE_EVENT_FIELDS:
        left, right = str(event.get(key) or '').strip(), str(output.get(key) or '').strip()
        if left and right and left != right:
            return 'solver_authoritative_event_mismatch'
    return None


def _failure_detail(data):
    if _text(data.get('message')):
        return _text(data.get('message'))
    errors = data.get('errors') if isinstance(data.get('errors'), list) else []
    parts = [entry if isinstance(entry, str) else str(_plain(entry).get('message') or _plain(entry).get('code') or '')
             for entry in errors[:3]]
    return _text('；'.join(part for part in parts if part.strip())[:MAX_TEXT])


def _v2_evidence(data):
    """The flattened evidence of a v2 authoritative result (tool output or event payload)."""
    artifacts, model, snapshot = _plain(data.get('artifacts')), _plain(data.get('model')), _plain(data.get('snapshot'))
    values = {key: data.get(key) for key in V2_PUBLIC_FIELDS}
    values.update(plan_artifact_ref=artifacts.get('plan'), verification_artifact_ref=artifacts.get('verification'),
                  model_digest=model.get('digest'), snapshot_digest=snapshot.get('digest'))
    flattened = {}
    for key, value in values.items():
        text = str(value or '').strip()
        if text:
            flattened[key] = text[:512]
    return flattened


def _v2_authoritative_problem(call):
    event = call.get('authoritative_event') or {}
    if event.get('authoritative') is not True or not str(event.get('job_id') or '').strip():
        return 'solver_authoritative_event_missing'
    left, right = _v2_evidence(event), _v2_evidence(_plain(call.get('output')))
    for key in V2_EVIDENCE:
        left_val, right_val = left.get(key), right.get(key)
        both_present = bool(left_val) and bool(right_val)
        if both_present and left_val != right_val:
            return 'solver_authoritative_event_mismatch'
    return None


def _v2_result(call, tool):
    """A decision.v2 authoritative result: evidence, objective values, constraint results and, when seen, the plan.

    Solver events carry everything but the plan (consumer keeps it out of events); the plan only comes from the
    tool output, whose preview is capped, so it may be unavailable.
    """
    output = call.get('output') if isinstance(call.get('output'), dict) else {}
    progress = call.get('progress') or {}
    data = {**progress, **(call.get('authoritative_event') or {}), **output}
    problem = _v2_authoritative_problem(call) if data.get('authoritative') is True else None
    objectives = {}
    for item in data.get('objectives') or []:
        metric = item.get('metric') if isinstance(item, dict) else None
        if isinstance(metric, str):
            val = item.get('value')
            objectives[metric[:64]] = None if val is None else str(val)[:64]
    constraints = [item for item in data.get('constraints') or [] if isinstance(item, dict)]
    authoritative = data.get('authoritative') is True and not problem
    constraints_ok = all(item.get('ok') is True for item in constraints)
    result = dict(
        status='completed',
        result_schema='v2',
        authoritative=authoritative,
        objectives=objectives,
        constraints_ok=constraints_ok,
        constraint_count=len(constraints),
        **_v2_evidence(data),
        **tool,
    )
    if 'plan' in output and not call.get('output_truncated'):
        result['plan'] = output.get('plan')
    if problem:
        result.update(code=problem)
    return result


def _is_v2(call):
    progress = call.get('progress') or {}
    data = {**progress, **(call.get('authoritative_event') or {}), **_plain(call.get('output'))}
    feasible = data.get('status') == 'feasible' and data.get('authoritative') is True
    return data.get('schema_version') == V2_SCHEMA or feasible


def call_result(case, call):
    """One case's result from the solver tool call it made; event fields fill in a truncated tool output."""
    diff = [] if call['unverifiable'] else argument_diff(case['arguments'], call.get('arguments'))
    tool = dict(solver_tool_called=True, solver_tool=call['name'], arguments_match=not diff and not call['unverifiable'])
    if call['unverifiable']:
        tool['arguments_unverifiable'] = True
    if diff:
        tool['argument_diff'] = diff
    if _is_v2(call):
        return _v2_result(call, tool)
    data = {**call['progress'], **_plain(call.get('output'))}
    status = str(data.get('status') or '')
    if status == 'completed':
        problem = _authoritative_problem(call) if data.get('authoritative') is True else None
        fields = {key: str(data.get(key)).strip()[:512] for key in PUBLIC_RESULT_FIELDS if str(data.get(key) or '').strip()}
        result = dict(status='completed', authoritative=data.get('authoritative') is True and not problem,
                      candidate_count=None, **fields, **tool)
        if problem:
            result.update(code=problem)
        return result
    if status == 'awaiting_input':
        missing = [str(item)[:120] for item in data.get('missing') or [] if str(item).strip()][:20]
        return dict(status='awaiting_input', code='awaiting_input', phase=str(data.get('phase') or 'bind')[:64],
                    authoritative=False, missing=missing, **tool)
    if status == 'running' or (not status and not call.get('tool_status')):
        return dict(status='error', code='solver_timeout', phase=str(data.get('phase') or 'solve')[:64],
                    authoritative=False, retryable=True, **tool)
    fallback = call.get('tool_error_code') or ('solver_tool_failed' if call.get('tool_status') in ('failed', 'error')
                                               else 'solver_result_rejected')
    result = dict(status='error', code=str(data.get('code') or fallback)[:120], phase=str(data.get('phase') or 'unknown')[:64],
                  authoritative=False, retryable=data.get('retryable') is True, **tool)
    if _failure_detail(data):
        result['detail'] = _failure_detail(data)
    return result


def case_result(case, calls, remote):
    """The result of one case from its observed calls; the last call of its operation counts."""
    key = case['solver_key']
    matched = [call for call in calls.values()
               if (call.get('operation_key') == key if 'operation_key' in call else call.get('slug') == _slug(key))]
    if matched:
        return call_result(case, max(matched, key=lambda call: call['order']))
    error = _plain(remote.get('error'))
    if remote.get('status') in ('failed', 'cancelled') and not calls:
        return dict(status='error', code=str(error.get('error_code') or 'agent_run_failed').lower()[:120], phase='agent',
                    authoritative=False, detail=_text(error.get('message')) or 'Agent 运行未完成')
    others = sorted({call['name'] for call in calls.values()})[:5]
    answer = _text(str(_plain(remote.get('result')).get('content') or remote.get('result') or ''))
    detail = ('Agent 调用了其他求解工具：' + '、'.join(others)) if others else 'Agent 未调用求解工具' + (
        f'，回复：{answer[:200]}' if answer else '')
    return dict(status='error', code='solver_tool_not_called', phase='agent', authoritative=False,
                solver_tool_called=False, detail=detail)


# ---- 断言 ----


def assess(result, expected, expect=None, objective_specs=None):
    """Assertions of one case and its first failure: agent chain first, then the solver result.

    ``expected`` is the v1 candidate count; ``expect`` the golden-shaped expectation of a v2 case, whose objectives
    are compared at the precision of ``objective_specs`` (the contract's objective declarations).
    """
    detail = result.get('detail') or ''
    suffix = f'：{detail}' if detail else ''
    called = result.get('solver_tool_called')
    if called is False:
        return ([{'name': 'solver_tool_called', 'passed': False}], 'solver_tool_not_called',
                'Agent 未调用该求解操作的求解工具（Agent 链路问题，非知识包求解失败）' + suffix)
    assertions = [{'name': 'solver_tool_called', 'passed': True}] if called is True else []
    if result.get('arguments_unverifiable'):
        assertions.append({'name': 'arguments_match', 'passed': False})
        return assertions, 'solver_arguments_unverifiable', '求解工具入参在运行事件中被截断或脱敏，无法核对是否与用例一致'
    if result.get('arguments_match') is False:
        diff = result.get('argument_diff') or []
        assertions.append({'name': 'arguments_match', 'diff': diff, 'passed': False})
        return (assertions, 'solver_arguments_mismatch', 'Agent 传给求解工具的入参与用例不一致（Agent 链路问题，非知识包求解失败）'
                + (f"：{'、'.join(diff[:5])}" if diff else ''))
    if result.get('arguments_match') is True:
        assertions.append({'name': 'arguments_match', 'passed': True})
    # A result without the call or comparison cannot be attributed to this case's solver call.
    if result.get('status') == 'completed' and called is not True:
        assertions.append({'name': 'solver_tool_called', 'passed': False})
        return assertions, 'solver_tool_not_called', '验证结果缺少求解工具调用记录，无法确认结果来自该求解操作'
    if result.get('status') == 'completed' and result.get('arguments_match') is not True:
        assertions.append({'name': 'arguments_match', 'passed': False})
        return assertions, 'solver_arguments_mismatch', '验证结果缺少入参比对结论，无法确认按用例入参求解'
    assessed, code, reason = _assess_result(result, expected, suffix, expect, objective_specs)
    return assertions + assessed, code, reason


def _assess_infeasible(result, suffix):
    """A case expecting no feasible solution passes when the solver reports infeasibility."""
    code = str(result.get('code') or '')
    if result.get('status') != 'completed' and code in INFEASIBLE_CODES:
        return [{'name': 'infeasible', 'passed': True}], '', ''
    v1_infeasible = result.get('authoritative') is True and result.get('feasibility') == 'infeasible'
    if result.get('status') == 'completed' and v1_infeasible:
        return [{'name': 'infeasible', 'passed': True}], '', ''
    if result.get('status') == 'completed':
        return [{'name': 'infeasible', 'passed': False}], 'solver_expected_infeasible', '用例期望无可行解，实际求出了方案'
    code = code or 'solver_result_rejected'
    phase = str(result.get('phase') or '')
    return ([{'name': 'infeasible', 'passed': False}], code,
            f"未得到「无可行解」的结论（{code}{'，阶段 ' + phase if phase else ''}）{suffix}")


def round_to_precision(raw, spec):
    """Round to a multiple of the declared precision, as consumer's golden comparison does (v2/levels.py)."""
    number = to_decimal(raw)
    raw_precision = spec.get('precision') if isinstance(spec, dict) else None
    precision = to_decimal(raw_precision) if raw_precision not in (None, '') else None
    if precision is None or precision <= 0:
        return number
    mode = ROUNDING.get(spec.get('rounding') if isinstance(spec, dict) else None, ROUND_HALF_EVEN)
    rounded = (number / precision).to_integral_value(rounding=mode)
    return (rounded * precision).quantize(Decimal(1).scaleb(precision.as_tuple().exponent))


def json_safe(raw):
    """Canonical JSON form of a plan, the same as consumer's results.json_safe: floats as decimal text."""
    if raw is None or isinstance(raw, (bool, int, str)):
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return None
        return format(Decimal(repr(raw)), 'f') if 'e' in repr(raw).lower() else repr(raw)
    if isinstance(raw, Decimal):
        return format(raw, 'f')
    if isinstance(raw, dict):
        return {str(key): json_safe(item) for key, item in raw.items()}
    if isinstance(raw, (list, tuple)):
        return [json_safe(item) for item in raw]
    return str(raw)


def _objective_mismatches(result, expected, specs):
    """Objectives that differ from the expectation once both sides are rounded like the golden comparison."""
    by_metric = {}
    for spec in specs or []:
        if isinstance(spec, dict) and spec.get('metric'):
            by_metric[spec.get('metric')] = spec
    # Golden cases only compare declared objectives; without the declarations every expected metric counts.
    metrics = [metric for metric in by_metric if metric in expected] if by_metric else list(expected)
    found = []
    objectives = result.get('objectives') or {}
    for metric in metrics:
        actual = objectives.get(metric)
        expected_val = expected.get(metric)
        try:
            wanted = round_to_precision(expected_val, by_metric.get(metric))
            same = actual is not None and to_decimal(actual) == wanted
        except ValueError:
            wanted, same = expected_val, False
        if not same:
            found.append(f"{metric}：实际 {actual if actual is not None else '无'}，预期 {wanted}")
    return found


def _assess_expect(result, expect, specs):
    """Golden-shaped expectations of a feasible v2 result: objectives, then the plan, then the constraints."""
    assertions = []
    expected_objectives = expect.get('objectives')
    if expected_objectives:
        diff = _objective_mismatches(result, expected_objectives, specs)
        assertions.append({'name': 'objectives', 'diff': diff, 'passed': not diff})
        if diff:
            return assertions, 'solver_objective_mismatch', '目标值与期望不符：' + '；'.join(diff[:5])
    if 'plan' in expect:
        if 'plan' not in result:
            assertions.append({'name': 'plan', 'passed': False})
            return assertions, 'solver_plan_unverifiable', '求解工具结果超出运行事件的预览上限，拿不到方案，无法与期望比对'
        same = json_safe(expect.get('plan')) == json_safe(result.get('plan'))
        assertions.append({'name': 'plan', 'passed': same})
        if not same:
            return assertions, 'solver_plan_mismatch', '方案与期望不符'
    if 'constraints_ok' in expect:
        wanted_ok = bool(expect.get('constraints_ok'))
        same = result.get('constraints_ok') is wanted_ok
        assertions.append({'name': 'constraints_ok', 'passed': same})
        if not same:
            wanted = '全部满足' if wanted_ok else '有约束不满足'
            return assertions, 'solver_constraints_mismatch', f'约束结论与期望（{wanted}）不符'
    return assertions, '', ''


def _assess_result(result, expected, suffix, expect=None, specs=None):
    if (expect or {}).get('status') == 'infeasible':
        return _assess_infeasible(result, suffix)
    if result.get('status') != 'completed':
        code = str(result.get('code') or 'solver_result_rejected')
        phase = str(result.get('phase') or '')
        return ([{'name': 'completed', 'passed': False}], code,
                f"未得到求解结果（{code}{'，阶段 ' + phase if phase else ''}）{suffix}")
    if result.get('code') in ('solver_authoritative_event_missing', 'solver_authoritative_event_mismatch'):
        reason = {'solver_authoritative_event_missing': '没有收到该求解调用的权威结果事件',
                  'solver_authoritative_event_mismatch': '求解工具结果与权威结果事件的证据不一致'}[result['code']]
        return [{'name': 'authoritative', 'passed': False}], result['code'], reason
    authoritative = result.get('authoritative') is True
    assertions = [{'name': 'authoritative', 'passed': authoritative}]
    if not authoritative:
        return assertions, 'solver_result_not_authoritative', '求解结果未经权威事件确认' + suffix
    if result.get('result_schema') == 'v2':
        missing = [key for key in V2_EVIDENCE if not str(result.get(key) or '').strip()]
        assertions.append({'name': 'evidence', 'missing': missing, 'passed': not missing})
        if missing:
            return assertions, 'solver_evidence_incomplete', '权威结果缺少证据 ' + '、'.join(missing)
        if not expect:
            return assertions, '', ''
        assessed, code, reason = _assess_expect(result, expect, specs)
        return assertions + assessed, code, reason
    infeasible = result.get('feasibility') == 'infeasible'
    required = list(REQUIRED_EVIDENCE)
    if (expected and not infeasible) or any(str(result.get(key) or '').strip() for key in CANDIDATE_EVIDENCE):
        required += CANDIDATE_EVIDENCE
    missing = [key for key in required if not str(result.get(key) or '').strip()]
    assertions.append({'name': 'evidence', 'missing': missing, 'passed': not missing})
    if missing:
        return assertions, 'solver_evidence_incomplete', '权威结果缺少证据 ' + '、'.join(missing)
    if expected is None:
        return assertions, '', ''
    actual = result.get('candidate_count')
    passed = actual == expected if actual is not None else infeasible
    assertions.append({'name': 'candidate_count', 'expected': expected, 'actual': actual, 'passed': passed})
    if passed:
        return assertions, '', ''
    if actual is None:
        code = str(result.get('candidate_results_error') or 'solver_candidate_count_mismatch')
        return assertions, code, f'无法读取候选结果（{code}），预期 {expected} 个候选'
    return assertions, 'solver_candidate_count_mismatch', f'候选数 {actual}，预期 {expected}'


def has_candidate_results(result):
    """An authoritative result that names candidate results consumer can count; v2 results have none."""
    is_v1_completed = result.get('status') == 'completed' and result.get('result_schema') != 'v2'
    if not is_v1_completed or not result.get('authoritative'):
        return False
    return bool(result.get('job_id') and result.get('candidate_results_artifact_ref'))


def settle(case, result, answer):
    """Write the verdict and public evidence into a case; the evidence keeps no tokens or connection details."""
    assertions, code, reason = assess(result, case.get('expected_candidate_count'), case.get('expect'),
                                      case.get('objective_specs'))
    evidence = {key: result[key] for key in EVIDENCE_FIELDS if key in result}
    case.update(answer=answer or NO_ANSWER, status='settled',
                judgement={'verdict': 'fail' if code else 'pass', 'reason': reason or '全部断言通过',
                           'source': 'solver_assertions', 'code': code or None},
                solver={**evidence, 'assertions': assertions, 'input_digest': case.get('input_digest')})
    return case


def unavailable_result(entry):
    return dict(status='error', code=entry['code'], phase='admission', authoritative=False, detail=entry['message'])


# ---- 摘要与产物 ----


def summary(run):
    cases = run['cases']
    failed = [case for case in cases if (case.get('judgement') or {}).get('verdict') != 'pass']
    first = failed[0] if failed else None
    code = ((first.get('judgement') or {}).get('code') or (first.get('error') or {}).get('code')) if first else None
    message = (first.get('judgement') or {}).get('reason') or (first.get('error') or {}).get('message') if first else None
    return dict(total=len(cases), passed=len(cases) - len(failed), failed=len(failed),
                first_failure_code=code, first_failure_message=clip(message, MAX_TEXT) if message else None)


def _cell(value):
    return str(value).replace('|', '\\|').replace('\n', ' ')


def render_report(run, stem, now):
    """Deterministic report of a solver validation run: per-case assertions and the guidance for each failure."""
    base, ran = run.get('base_ref') or {}, run.get('package_ref') or {}
    totals = summary(run)
    lines = [f"# 求解验证报告 — {datetime.fromtimestamp(now, CHINA).strftime('%Y-%m-%d %H:%M')}", '',
             '> 验证方式：独立评测服务从 Hub 固定版本取包，由智能体逐用例调用求解能力，按确定性断言判定（不经 Judge）',
             f"> 轮次：{run['id']}",
             *model_details(run),
             f"> 知识包版本：{base.get('version') or ran.get('version') or ''}",
             f"> 数据源：{run.get('data_source_name') or ''}", f"> 求解验证集：{run.get('solver_set_name') or ''}", '',
             '## 总览', '', f"- 用例：{totals['total']}", f"- 通过 {totals['passed']} / 未通过 {totals['failed']}"]
    if run['status'] != 'completed':
        lines.append(f"- ⚠️ 轮次未正常结束（{run['status']}），未执行的用例计为未通过")
    lines += ['', '## 逐用例明细', '']
    for index, case in enumerate(run['cases'], 1):
        judgement = case.get('judgement') or {}
        passed = judgement.get('verdict') == 'pass'
        error = case.get('error') if isinstance(case.get('error'), dict) else {}
        code = judgement.get('code') or error.get('code')
        reason = judgement.get('reason') or error.get('message') or '本用例未取得验证结果'
        lines += [f"### {index}. {'✅' if passed else '❌'} {case.get('name') or case.get('case_id')}（{case['solver_key']}）", '',
                  f"- **结论**：{'通过' if passed else '未通过'}" + (f'（{code}）' if code else ''),
                  f'- **说明**：{_cell(clip(reason, 1000))}', '']
        assertions = (case.get('solver') or {}).get('assertions') or []
        if assertions:
            lines += ['| 断言 | 结果 | 说明 |', '| --- | --- | --- |']
            for item in assertions:
                note = '、'.join(item.get('diff') or item.get('missing') or [])
                if item['name'] == 'candidate_count':
                    note = f"期望 {item.get('expected')}，实际 {item.get('actual')}"
                lines.append(f"| {item['name']} | {'✅' if item['passed'] else '❌'} | {_cell(note)} |")
            lines.append('')
        if not passed:
            lines += [f"- **修复指引**：{guidance(code)}", '']
    return '\n'.join(lines)


def render_guidance(run, stem, now):
    """Fix guidance derived from the failure codes; no model is asked."""
    totals = summary(run)
    lines = [f"# 求解验证修复指引 — {datetime.fromtimestamp(now, CHINA).strftime('%Y-%m-%d %H:%M')}", '',
             f"> 依据求解验证报告：reports/{stem}.md（轮次 {run['id']}）", '']
    if not totals['failed']:
        return '\n'.join(lines + [f"全部 {totals['total']} 条用例通过，无需修复。", ''])
    codes = {}
    for index, case in enumerate(run['cases'], 1):
        judgement = case.get('judgement') or {}
        if judgement.get('verdict') != 'pass':
            code = judgement.get('code') or (case.get('error') or {}).get('code') or 'not_settled'
            codes.setdefault(code, []).append(index)
    for code, numbers in codes.items():
        lines += [f'## {code}', '', f"- 涉及用例：{'、'.join(str(n) for n in numbers)}",
                  f"- 指引：{guidance(code)}", '']
    return '\n'.join(lines)
