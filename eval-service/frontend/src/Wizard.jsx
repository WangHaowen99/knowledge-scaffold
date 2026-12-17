import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { allPages, api, requestId } from './api.js';
import {
  RUN_TYPES,
  concurrencyLimits,
  judgeMissingReason,
  modelOptionGroups,
  modelOptionLabel,
  needsScope,
  packageReference,
  publicationLabel,
  trialDeadline,
  requiresSourcePreview,
  requiresLocalMapping,
  solverNeedsGraph,
  sourceSummary,
  sourceWorkspace,
} from './domain.js';
import { Alert, Badge, Button, Confirm, Empty, Field, Heading, Icon, Skeleton, useAction } from './ui.jsx';
import { CaseEditor } from './CaseEditor.jsx';
import { DatasetSettings } from './DatasetSettings.jsx';
import { SolverCaseEditor } from './SolverCaseEditor.jsx';
import { GraphScopeStatus, MappingConflicts, MappingPreview, SourceEditor, SourcePreview } from './SourceEditor.jsx';
import { SourceScope } from './SourceScope.jsx';
import { WorkspaceBinding } from './WorkspaceBinding.jsx';

// 选择数据源这一步，数据源卡片与底部操作栏之间留出的间隔（px）
const FOOTER_GAP = 16;
// 选中外部连接数据源后，隔离范围填好并保存才能进入下一步
const SCOPE_BLOCKS = {
  loading: '正在读取数据源配置',
  error: '请先处理工作空间或隔离范围校验失败的问题',
  missing: '请先选择或新建工作空间',
  dirty: '请先保存评测隔离范围的修改',
  ready: '',
};
const STEPS = {
  data: [
    ['知识包版本', '固定本轮版本'],
    ['选择数据源', '复用已存配置'],
    ['选择评测集', '可编辑后执行'],
    ['准备与确认', '预览映射并启动'],
  ],
  solver: [
    ['知识包版本', '固定本轮版本'],
    ['选择数据源', '业务数据'],
    ['求解验证集', '可编辑后执行'],
    ['准备与确认', '确认后启动'],
  ],
};
const GRAPH_REPLACE_REASONS = {
  data_changed: {
    title: '数据源数据发生了改变，是否重新导入覆盖？',
    detail: '数据源中上传的文件与上次导入图库时不同（知识包的对象映射也可能有变化）。',
  },
  mapping_changed: {
    title: '知识包映射发生了改变，是否重新导入覆盖？',
    detail: '数据源中的文件没有变化，但本轮知识包的对象映射与上次导入时不同，需要按新映射重新导入。',
  },
  graph_changed: {
    title: '图数据与上次导入时不一致，是否重新导入覆盖？',
    detail: '图中的节点或关系在上次导入后有变动，或无法确认它们未被修改。',
  },
  unrecorded: {
    title: '图中已有其他来源的数据，是否导入覆盖？',
    detail: '这个范围内的数据没有本服务的导入记录。',
  },
};
export function Wizard({
  sets: allSets,
  solverSets = [],
  sources,
  session,
  refreshDefinitions,
  navigate,
  from,
  launch,
  release: chosen,
  runType: initialRunType,
  registerDirty,
}) {
  const query = new URLSearchParams(launch || '');
  const [runType, setRunType] = useState(initialRunType === 'solver' || query.get('run_type') === 'solver' ? 'solver' : 'data'),
    [solverSetId, setSolverSetId] = useState(''),
    [solverSet, setSolverSet] = useState(null),
    [operations, setOperations] = useState(null);
  const solver = runType === 'solver',
    steps = STEPS[runType],
    limits = concurrencyLimits(runType);
  const [step, setStep] = useState(0),
    [packages, setPackages] = useState([]),
    [versions, setVersions] = useState([]);
  const [packageId, setPackageId] = useState(query.get('ontology_id') || ''),
    [releaseId, setReleaseId] = useState(query.get('release_id') || '');
  const [sourceId, setSourceId] = useState(null),
    [workspaceId, setWorkspaceId] = useState(''),
    [priorBinding, setPriorBinding] = useState(null),
    [workspaceStatus, setWorkspaceStatus] = useState('missing'),
    [setId, setSetId] = useState(''),
    [evalSet, setEvalSet] = useState(null);
  const chosenSet = solver ? solverSet : evalSet;
  const [prep, setPrep] = useState(null),
    [loading, setLoading] = useState(true),
    [versionLoading, setVersionLoading] = useState(false),
    [caseLoading, setCaseLoading] = useState(false);
  const [sourceEditor, setSourceEditor] = useState(null),
    [sourceDirty, setSourceDirty] = useState(false),
    [caseDirty, setCaseDirty] = useState(false),
    [changeSet, setChangeSet] = useState(null),
    [graphCheck, setGraphCheck] = useState(null),
    [replaceGraph, setReplaceGraph] = useState(null),
    [sourcePreview, setSourcePreview] = useState(null),
    [previewAttempt, setPreviewAttempt] = useState(0),
    [scopeStatus, setScopeStatus] = useState('loading');
  const [packageSearch, setPackageSearch] = useState(''),
    [concurrency, setConcurrency] = useState(limits.default),
    [modelId, setModelId] = useState(''),
    [models, setModels] = useState(null),
    [judgeMissing, setJudgeMissing] = useState(false);
  const { busy, error, setError, details, act } = useAction(),
    generation = useRef(0),
    pendingRun = useRef(null),
    init = useRef(false),
    pageRef = useRef(null),
    mainRef = useRef(null),
    footerRef = useRef(null);
  const release = versions.find((r) => r.release_id === releaseId),
    source = sources.find((s) => s.id === sourceId);
  const withoutSource = sourceId === '' || source?.mode === 'none';
  const referenced = source?.mode === 'workspace';
  const needsMapping = requiresLocalMapping(source, solver);
  const mcp = (source?.workspace_ref?.purpose || source?.purpose) === 'search';
  const sets = allSets.filter((item) => item.id === setId || (item.execution_kind === 'mcp') === mcp);
  const incompatibleSet = !solver && evalSet && (evalSet.execution_kind === 'mcp') !== mcp;
  const [familyId, setFamilyId] = useState('');
  const [bindings, setBindings] = useState([]), [bindingId, setBindingId] = useState('');
  const selectedBinding = solver ? undefined : bindings.find((item) => item.key === bindingId);
  const initialBindingApplied = useRef(false);
  const emptySet = () => mcp ? { name: '', execution_kind: 'mcp', cases: [{ case_id: 'case_1', tool: 'property_filter',
    arguments: { queries: [{ query_id: 'q1', element_class: '', element_type: 'NODE', filter_dict: {}, return_properties: [], limit: 10 }] },
    assertions: { row_count: 1, mapping_used: true } }] } : { name: '', cases: [{ question: '', reference: '' }] };
  useEffect(() => {
    if (!packages.length || solver) return;
    let live = true;
    Promise.all([allPages('/mapping-drafts'), Promise.all(packages.map((item) => allPages(`/mappings?ontology_id=${encodeURIComponent(item.ontology_id)}`)))])
      .then(([drafts, pages]) => {
        if (!live) return;
        const options = pages.flat().filter((item) => item.status !== 'withdrawn')
          .map((item) => ({ key: item.mapping_id, group: item.family_id || item.mapping_id, name: item.family_name || `M${item.seq}`,
            mode: item.mode, ontology: item.ontology_id, release: item.base_release_id, version: item.version_label || `M${item.seq}`,
            label: [item.version_label || `M${item.seq}`, publicationLabel(item),
            item.created_at && `发布于 ${new Date(item.created_at).toLocaleString()}`, item.note].filter(Boolean).join(' · '), input: { mapping_id: item.mapping_id } }));
        for (const item of drafts) {
          const expiresAt = trialDeadline(item.checks?.trial);
          if (expiresAt <= Date.now()) continue;
          options.push({ key: item.id, group: item.family_id || item.id, name: item.family_name || '未命名草稿',
            mode: item.mode, ontology: item.package_ref.ontology_id, release: item.package_ref.release_id, version: `草稿 · 修订 ${item.revision}`,
            label: `草稿 · 待发布 · 修订 ${item.revision} · ${new Date(item.checks.trial.checked_at * 1000).toLocaleString()}`, expiresAt,
            input: { draft_id: item.id, draft_revision: item.revision } });
        }
        setBindings(options);
        if (!initialBindingApplied.current && (priorBinding?.mapping || query.get('mapping_id') || query.get('draft_id'))) {
          initialBindingApplied.current = true;
          const prior = priorBinding?.mapping || { mapping_id: query.get('mapping_id'), draft_id: query.get('draft_id'),
            draft_revision: Number(query.get('draft_revision')) };
          const match = options.find((item) => item.key === (prior.mapping_id || prior.draft_id)
            && (!prior.draft_id || item.input.draft_revision === prior.draft_revision));
          if (match) { setFamilyId(match.group); setBindingId(match.key); }
          else setError('原映射已不可用或草稿已变化，请重新确认映射。');
        }
      }).catch((reason) => live && setError(reason.message));
    return () => { live = false; };
  }, [packages, solver, priorBinding]);
  useEffect(() => {
    const nearest = Math.min(...bindings.filter((item) => item.expiresAt).map((item) => item.expiresAt));
    if (!Number.isFinite(nearest) || prep) return;
    const timer = setTimeout(() => {
      const now = Date.now();
      setBindings((items) => items.filter((item) => !item.expiresAt || item.expiresAt > now));
      if (bindings.some(item => item.key === bindingId && item.expiresAt <= now)) {
        setBindingId('');
        if (!solver) setError('草稿试查已过期，请重新试查或选择已发布的 Mapping。');
      }
    }, Math.max(0, nearest - Date.now()));
    return () => clearTimeout(timer);
  }, [bindings, bindingId, prep, solver]);
  const requireScope = needsScope(source) && ((!selectedBinding && !needsMapping) || source.provider === 'neo4j');
  const scopeBlock = requireScope ? SCOPE_BLOCKS[scopeStatus] : withoutSource ? SCOPE_BLOCKS[workspaceStatus] : '';
  const boundWorkspace = requireScope && !selectedBinding
    ? source.workspace_id
    : withoutSource ? workspaceId : '';
  const registerDirtyRef = useRef(registerDirty);
  registerDirtyRef.current = registerDirty;
  useEffect(() => {
    registerDirtyRef.current(caseDirty || sourceDirty);
    return () => registerDirtyRef.current(false);
  }, [caseDirty, sourceDirty]);
  useEffect(() => {
    pageRef.current?.scrollIntoView({ block: 'start' });
  }, [!!sourceEditor]);
  // 选择数据源这一步，主栏向下延伸到底部操作栏上方并留一点间隔，数据源卡片占满这段高度：
  // 选中数据源后在其下方展开的隔离范围有地方完整显示。高度写进 --fill-height，单栏布局时样式不采用；
  // 主栏上方的提示出现或消失、窗口缩放时重新计算
  useLayoutEffect(() => {
    const main = mainRef.current,
      footer = footerRef.current;
    if (step !== 1 || !main || !footer) return undefined;
    const fit = () => {
      const top = main.getBoundingClientRect().top + (main.closest('.content')?.scrollTop || 0);
      main.style.setProperty('--fill-height', `${Math.max(0, footer.getBoundingClientRect().top - FOOTER_GAP - top)}px`);
    };
    fit();
    window.addEventListener('resize', fit);
    return () => {
      window.removeEventListener('resize', fit);
      main.style.removeProperty('--fill-height');
    };
  }, [step, !!sourceEditor, loading, !!error, !!details]);
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const items = await allPages('/packages');
        if (!live) return;
        setPackages(items);
        if (from) {
          const run = await api(`/runs/${encodeURIComponent(from)}`);
          if (!live) return;
          setPackageId(run.package_ref.ontology_id);
          // Re-evaluating on the version modeling published from this run's suggestions keeps the run's other settings.
          setReleaseId(chosen || run.package_ref.release_id);
          const priorSourceId = sources.some((s) => s.id === run.summary.inputs.data_source_id)
            ? run.summary.inputs.data_source_id
            : run.summary.inputs.data_source_id ? null : '';
          setSourceId(priorSourceId);
          const priorWorkspaceId = run.workspace_binding?.id || (!run.managed_workspace && run.workspace) || '';
          setWorkspaceId(priorWorkspaceId);
          setPriorBinding({ sourceId: priorSourceId, workspaceId: priorWorkspaceId, mapping: run.mapping && run.mapping_snapshot });
          setSetId(allSets.some((item) => item.id === run.eval_set_id) ? run.eval_set_id : '');
          setRunType(run.run_type === 'solver' ? 'solver' : 'data');
          setSolverSetId(solverSets.some((s) => s.id === run.solver_set_id) ? run.solver_set_id : '');
          setConcurrency(run.concurrency || concurrencyLimits(run.run_type).default);
          setModelId(run.model_profile_id || '');
        }
        init.current = true;
      } catch (e) {
        if (live) setError(e.message);
      } finally {
        if (live) setLoading(false);
      }
    })();
    return () => {
      live = false;
    };
  }, []);
  useEffect(() => {
    const sequence = ++generation.current;
    setPrep(null);
    setVersions([]);
    if (!packageId) return;
    setVersionLoading(true);
    (async () => {
      try {
        const values = await allPages(`/packages/${encodeURIComponent(packageId)}/releases`);
        if (releaseId && !values.some((r) => r.release_id === releaseId))
          values.unshift(
            await api(`/packages/${encodeURIComponent(packageId)}/releases/${encodeURIComponent(releaseId)}`),
          );
        const selected = values.find((r) => r.release_id === releaseId);
        if (
          !from &&
          query.get('release_id') === releaseId &&
          query.get('package_digest') &&
          selected?.package_digest !== query.get('package_digest')
        )
          throw new Error('指定版本与已发布的知识包内容不一致，请重新选择版本');
        if (sequence === generation.current) setVersions(values);
      } catch (e) {
        if (sequence === generation.current) {
          setError(e.message);
          setReleaseId('');
        }
      } finally {
        if (sequence === generation.current) setVersionLoading(false);
      }
    })();
    return () => {
      generation.current += 1;
    };
  }, [packageId]);
  useEffect(() => {
    setPrep(null);
    setGraphCheck(null);
    setReplaceGraph(null);
    pendingRun.current = null;
  }, [packageId, releaseId, sourceId, source?.revision, boundWorkspace, bindingId, runType]);
  useEffect(() => {
    pendingRun.current = null;
  }, [concurrency, modelId, runType]);
  useEffect(() => {
    setOperations(null);
    if (!solver || !packageId || !releaseId) return undefined;
    let live = true;
    api(`/packages/${encodeURIComponent(packageId)}/releases/${encodeURIComponent(releaseId)}/solver-operations`)
      .then((value) => live && setOperations(value.operations))
      .catch((e) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [solver, packageId, releaseId]);
  useEffect(() => {
    let live = true;
    setSolverSet(null);
    if (!solverSetId) return undefined;
    api(`/solver-sets/${solverSetId}`)
      .then((value) => {
        if (live) {
          setSolverSet(value);
          setCaseDirty(false);
        }
      })
      .catch((e) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [solverSetId]);
  useEffect(() => {
    if (step !== 3 || models || mcp) return undefined;
    let live = true;
    api('/consumer-models')
      .then((value) => {
        if (!live) return;
        setModels(value);
        // A model copied from an earlier run may have been disabled since.
        if (value.available) setModelId((id) => (value.items.some((item) => item.id === id) ? id : ''));
      })
      .catch((error) => {
        if (!live) return;
        setError(error.status === 403 ? '权限不足，请检查账号权限或完成账号要求的操作' : error.message);
      });
    return () => {
      live = false;
    };
  }, [step]);
  useEffect(() => {
    let live = true;
    if (!setId) {
      setCaseLoading(false);
      return;
    }
    setEvalSet(null);
    setCaseLoading(true);
    api(`/eval-sets/${setId}`)
      .then((r) => {
        if (live) {
          setEvalSet(r);
          setCaseDirty(false);
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setCaseLoading(false);
      });
    return () => {
      live = false;
    };
  }, [setId]);
  const ref = release
    ? {
        ontology_id: packageId,
        release_id: releaseId,
        package_digest: release.package_digest,
      }
    : null;
  const packageDigest = release?.package_digest;
  const previewKey = release && !referenced && !selectedBinding && requiresSourcePreview(source)
    ? JSON.stringify([packageId, releaseId, packageDigest, sourceId, source.revision, previewAttempt])
    : '';
  const currentPreview = previewKey && sourcePreview?.key === previewKey ? sourcePreview : null;
  const preview = currentPreview?.result;
  const previewError = currentPreview?.error;
  const modes = source?.target?.mapping_modes || [source?.provider === 'neo4j' ? 'graph' : 'sql'];
  const stepBlock = (selectedBinding && (selectedBinding.ontology !== packageId || selectedBinding.release !== releaseId) && 'Mapping 与所选知识包或版本不一致。') ||
    (selectedBinding && (sourceId === null || withoutSource) && '已选择 Mapping，请选择本轮评测使用的数据源。') ||
    (sourceId === null && '请选择本轮评测使用的数据源，或明确选择不使用数据源。') ||
    (solver && source?.provider !== 'neo4j' && '求解验证需要 Neo4j 业务数据源。') ||
    (selectedBinding && !modes.includes(selectedBinding.mode) && 'Mapping 与评测数据源的查询方式不一致，请更换数据源或 Mapping。') ||
    (!solver && familyId && !selectedBinding && '请选择 Mapping 版本。') ||
    (needsMapping && !selectedBinding && '请选择已发布的 Mapping 或试查通过的草稿。没有可选版本？请前往 Mapping 管理。') ||
    (referenced && (solver ? '工作空间引用支持问答或工具评测，请切换到数据评测。'
    : source.workspace_ref.ontology_id !== packageId ? '引用的数据源属于其他知识包。'
      : source.target.mapping_requirement === 'required' && !selectedBinding ? '请在 Mapping 管理中生成并试查草稿。' : '')) ||
    (sourceId && !source ? SCOPE_BLOCKS.loading : scopeBlock) ||
    (previewKey && !preview ? (previewError ? '请修正数据源映射或选择其他数据源' : '请等待数据源预览完成') : '');
  const shouldPreview = step === 1 && !scopeBlock && !sourceEditor && !!previewKey && !currentPreview;
  useEffect(() => {
    if (!shouldPreview) return undefined;
    const controller = new AbortController();
    api('/data-source-previews', {
      data_source_id: sourceId,
      package_ref: { ontology_id: packageId, release_id: releaseId, package_digest: packageDigest || '' },
    }, 'POST', true, 'json', undefined, { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setSourcePreview({ key: previewKey, result });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setSourcePreview({ key: previewKey, error });
      });
    return () => controller.abort();
  }, [shouldPreview, previewKey, sourceId, packageId, releaseId, packageDigest]);
  async function editSource(id = '') {
    const item = id ? await api(`/data-sources/${id}`) : null;
    setSourceEditor({ record: item });
  }
  async function prepare() {
    if (stepBlock) throw new Error(stepBlock);
    if (caseDirty) throw new Error('请先保存当前评测集修改');
    const input = {
      package_ref: {
        ontology_id: packageId,
        release_id: releaseId,
        package_digest: release.package_digest,
      },
      data_source_id: sourceId,
      ...(solver ? { run_type: 'solver' } : {}),
      ...(referenced || source?.direct_runtime || selectedBinding ? { execution_kind: mcp ? 'mcp' : 'qa', ...selectedBinding?.input } : {}),
      ...(boundWorkspace ? { workspace_id: boundWorkspace } : {}),
    };
    const key = requestId('prepare', JSON.stringify({ ...input, revision: source?.revision }));
    const result = await api('/package-preparations', { ...input, request_id: key.id });
    setPrep(result);
    key.done();
  }
  async function checkGraph(preparationId = '') {
    const check = await api('/graph-import-checks', {
      data_source_id: sourceId,
      package_ref: packageReference(ref),
      preparation_id: preparationId,
    });
    setGraphCheck(check);
    return check;
  }
  async function createRun(check, replaceExisting = false) {
    if (!prep || !chosenSet || caseDirty) throw new Error(`请确认准备结果和已保存的${solver ? '求解验证集' : '评测集'}`);
    if (!pendingRun.current) {
      const input = {
        preparation_id: prep.id,
        ...(solver
          ? { run_type: 'solver', solver_set_id: solverSet.id, solver_set_revision: solverSet.revision }
          : { eval_set_id: evalSet.id, eval_set_revision: evalSet.revision }),
        concurrency,
        ...(!mcp && modelId ? { model_profile_id: modelId } : {}),
        ...(check ? { graph_check_id: check.id, replace_existing_graph: replaceExisting } : {}),
      };
      const key = requestId('run', JSON.stringify({ ...input, case_revision: chosenSet.revision }));
      pendingRun.current = { input: { ...input, request_id: key.id }, key };
    }
    const pending = pendingRun.current;
    let result;
    try {
      result = await api('/runs', pending.input);
    } catch (e) {
      if (e.status >= 400 && e.status < 500) {
        pending.key.done();
        pendingRun.current = null;
      }
      throw e;
    }
    pending.key.done();
    pendingRun.current = null;
    registerDirty(false);
    navigate(`/runs/${result.id}`);
  }
  async function start() {
    if (pendingRun.current) return createRun();
    if (source?.provider === 'neo4j' && source.import_data) {
      const check = await checkGraph(prep.id);
      if (check.import_state === 'unchanged') {
        await createRun(check);
        return;
      }
      if (check.boundary_relationship_count) throw new Error('此范围存在跨范围关系，请处理关系或调整隔离范围后再试');
      if (check.node_count) {
        setReplaceGraph(check);
        return;
      }
      await createRun(check);
    } else await createRun();
  }
  function chooseSet(id) {
    if (caseDirty) setChangeSet(id);
    else {
      setEvalSet(null);
      setSetId(id);
    }
  }
  const selectSource = (id) => {
    if (id === sourceId) return;
    setScopeStatus('loading');
    setWorkspaceStatus('loading');
    setSourcePreview(null);
    setSourceId(id);
  };
  async function next() {
    if (step === 0 && !release) throw new Error('请选择知识包与发布版本');
    if (step === 1 && stepBlock) throw new Error(stepBlock);
    if (step === 2 && incompatibleSet) throw new Error('评测集与当前数据源的评测方式不一致，请更换评测集。');
    if (step === 2 && (!chosenSet?.id || caseDirty))
      throw new Error(`请选择并保存${solver ? '求解验证集' : '评测集'}后继续`);
    setStep(step + 1);
  }
  function chooseRunType(type) {
    if (type === runType) return;
    setRunType(type);
    setConcurrency(concurrencyLimits(type).default);
    setCaseDirty(false);
  }
  const solverGraphRequired = solver && solverNeedsGraph(operations);
  const needsGraphAlert = solverGraphRequired && source?.provider !== 'neo4j';
  if (sourceEditor)
    return (
      <div className="wizard-page" ref={pageRef}>
        <SourceEditor
          key={sourceEditor.record?.id || 'new'}
          record={sourceEditor.record}
          packageRef={ref}
          parentLabel="新建评测"
          onDirty={setSourceDirty}
          onClose={() => setSourceEditor(null)}
          onSaved={async (item, close) => {
            await refreshDefinitions();
            selectSource(item.id);
            if (close) setSourceEditor(null);
          }}
        />
      </div>
    );
  return (
    <div className="wizard-page" ref={pageRef}>
      <Heading title="新建评测" actions={<Button onClick={() => navigate('/')}>退出</Button>}>
        沿用已保存的配置，几步完成一次评测。
      </Heading>
      <div className="wizard-steps">
        {steps.map(([title, subtitle], i) => (
          <button
            type="button"
            key={title}
            className={`step ${i < step ? 'done' : ''} ${i === step ? 'current' : ''}`}
            disabled={i > step || busy}
            aria-current={i === step ? 'step' : undefined}
            onClick={() => setStep(i)}
          >
            <span className="step-node">{i < step ? <Icon name="check" /> : i + 1}</span>
            <span>
              {title}
              <small>{subtitle}</small>
            </span>
          </button>
        ))}
      </div>
      {error && <Alert tone="red">{error}</Alert>}
      <MappingConflicts details={details} />
      {loading ? (
        <Skeleton />
      ) : (
        <div className="wizard-grid">
          <div className={`wizard-main ${step === 1 ? 'fill-to-footer' : ''}`} ref={mainRef}>
            {step === 0 && (
              <section className="panel">
                <div className="section-title">
                  <h2>选择知识包和版本</h2>
                </div>
                <p className="help-text">评测始终使用固定发布版本，后续发布新版本不会改变本轮输入。</p>
                <Field label="评测类型">
                  <select value={runType} onChange={(e) => chooseRunType(e.target.value)}>
                    {Object.entries(RUN_TYPES).map(([key, label]) => (
                      <option key={key} value={key}>
                        {label}
                      </option>
                    ))}
                  </select>
                </Field>
                <p className="help-text">
                  {solver
                    ? '求解验证：智能体逐条调用知识包的求解能力，按工具调用、入参与权威结果做确定性判定。'
                    : '数据评测：智能体逐条回答问题，由判分模型对照参考答案判分。'}
                </p>
                {packages.length > 6 && (
                  <label className="search-input option-search">
                    <Icon name="search" />
                    <input
                      aria-label="搜索知识包"
                      placeholder="搜索知识包"
                      value={packageSearch}
                      onChange={(e) => setPackageSearch(e.target.value)}
                    />
                  </label>
                )}
                <div className="option-list" role="radiogroup" aria-label="知识包">
                  {packages
                    .filter((p) =>
                      `${p.name || ''} ${p.ontology_id}`.toLowerCase().includes(packageSearch.toLowerCase()),
                    )
                    .map((p) => (
                      <button
                        type="button"
                        role="radio"
                        aria-checked={packageId === p.ontology_id}
                        key={p.ontology_id}
                        className={`option-row ${packageId === p.ontology_id ? 'selected' : ''}`}
                        onClick={() => {
                          if (packageId === p.ontology_id) return;
                          setReleaseId('');
                          setPackageId(p.ontology_id);
                        }}
                      >
                        <span className="radio-mark" />
                        <span className="source-icon">
                          <Icon name="box" />
                        </span>
                        <span className="option-text">
                          <strong>{p.name || p.ontology_id}</strong>
                          <small>{p.ontology_id}</small>
                        </span>
                        {packageId === p.ontology_id && release
                          ? <span className="version-tag">本轮 {release.version}</span>
                          : p.version && p.kind !== 'evaluation_snapshot' && (
                            <span className="version-tag">最新发布 {p.version}</span>
                          )}
                      </button>
                    ))}
                </div>
                <div className="form-grid">
                  <Field label="发布版本 *">
                    <select
                      value={releaseId}
                      disabled={!packageId || versionLoading}
                      onChange={(e) => setReleaseId(e.target.value)}
                    >
                      <option value="">{versionLoading ? '正在加载版本…' : '选择固定版本'}</option>
                      {versions.map((r) => (
                        <option key={r.release_id} value={r.release_id}>
                          {r.version}
                        </option>
                      ))}
                    </select>
                  </Field>
                </div>
                {!packages.length && (
                  <Empty title="暂无可评测的知识包" icon="box">
                    请先在建模工作台发布知识包，再返回此处刷新。
                  </Empty>
                )}
                {release && (
                  <div className="version-receipt">
                    <div className="section-title">
                      <strong>{release.version}</strong>
                      <Badge tone="green">已发布版本</Badge>
                    </div>
                    <dl>
                      <dt>知识包 ID</dt>
                      <dd>
                        {release.ontology_id ||
                          packages.find((p) => p.ontology_id === packageId)?.ontology_id}
                      </dd>
                      <dt>版本标识</dt>
                      <dd>{release.release_id}</dd>
                      <dt>内容摘要</dt>
                      <dd>
                        <code>{release.package_digest}</code>
                      </dd>
                    </dl>
                    <p className="help-text">更换版本会使原准备结果失效，已编辑的评测集保留。</p>
                  </div>
                )}
              </section>
            )}
            {source?.provider === 'neo4j' && source.import_data && [1, 3].includes(step) && (
              <section className="panel">
                <div className="section-title">
                  <h3>图导入前检查</h3>
                  <Button busy={busy} onClick={() => act(() => checkGraph(prep?.id || ''))}>
                    检查旧图数据
                  </Button>
                </div>
                <p className="help-text">按 Workspace 与当前知识包的 Ontology 值同时匹配。保存配置不会删除图数据。</p>
                <GraphScopeStatus check={graphCheck} />
              </section>
            )}
            {step === 1 && (
              <section className="panel">
                <div className="section-title">
                  <h2>选择本轮使用的数据源</h2>
                  <Button icon="plus" variant="text" onClick={() => act(() => editSource())}>
                    新建数据源
                  </Button>
                </div>
                <p className="help-text">选择已有配置，或新建后重复使用。</p>
                {!solver && <>
                  <Field label="Mapping"><select value={familyId} onChange={(event) => { setFamilyId(event.target.value); setBindingId(''); }}>
                    <option value="">{source?.target && source.target.mapping_requirement !== 'required' ? '原生问答，不使用 Mapping' : '请选择 Mapping'}</option>
                    {[...new Map(bindings.map((item) => [item.group, item.name]))].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
                  </select></Field>
                  <Field label="Mapping 版本" hint="仅用于本轮评测，不改变消费端选用。草稿试查通过后 10 分钟内可选。">
                    <select disabled={!familyId} value={bindingId} onChange={(event) => setBindingId(event.target.value)}>
                      <option value="">请选择版本</option>
                      {bindings.filter((item) => item.group === familyId).map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
                    </select>
                  </Field>
                  {stepBlock && <Alert>{stepBlock}</Alert>}
                </>}
                {source?.mode === 'dataset' && source?.provider !== 'neo4j' && <DatasetSettings key={sourceId} compact />}
                {needsGraphAlert && (
                  <Alert tone="amber" title="求解验证需要 Neo4j 业务数据源">
                    求解验证需要 Neo4j。请选择 Neo4j 连接，按需导入图数据或使用已有的 Workspace 隔离范围。
                  </Alert>
                )}
                <div className="option-list source-options" role="radiogroup" aria-label="数据源">
                  {sources.map((s) => (
                    <React.Fragment key={s.id}>
                    <div className={`option-row ${sourceId === s.id ? 'selected' : ''}`}>
                      <button
                        type="button"
                        role="radio"
                        className="option-choice"
                        aria-checked={sourceId === s.id}
                        onClick={() => selectSource(s.id)}
                      >
                        <span className="radio-mark" />
                        <span className="source-icon">
                          <Icon name={s.mode === 'connection' ? 'link' : 'db'} />
                        </span>
                        <span className="option-text">
                          <strong>{s.name}</strong>
                          <small>{sourceSummary(s)}</small>
                        </span>
                        <small className="option-hint">{sourceWorkspace(s)}</small>
                      </button>
                      <Button variant="text" onClick={() => act(() => editSource(s.id))}>
                        编辑
                      </Button>
                    </div>
                    {sourceId === s.id && requireScope && (
                      <SourceScope
                        key={s.id}
                        sourceId={s.id}
                        revision={s.revision}
                        packageRef={ref}
                        initialWorkspaceId={priorBinding?.sourceId === s.id ? priorBinding.workspaceId : ''}
                        onSaved={async () => refreshDefinitions()}
                        onStatus={setScopeStatus}
                      />
                    )}
                    </React.Fragment>
                  ))}
                  <div className={`option-row ${sourceId === '' ? 'selected' : ''}`}>
                    <button
                      type="button"
                      role="radio"
                      className="option-choice"
                      aria-checked={sourceId === ''}
                      onClick={() => selectSource('')}
                    >
                      <span className="radio-mark" />
                      <span className="source-icon">
                        <Icon name="box" />
                      </span>
                      <span className="option-text">
                        <strong>不使用数据源</strong>
                        <small>只验证知识包的结构和语义，不查询数据</small>
                      </span>
                      <small className="option-hint">{sourceWorkspace(null)}</small>
                    </button>
                  </div>
                </div>
                {withoutSource && !selectedBinding && !solver && <WorkspaceBinding
                  key={sourceId}
                  value={workspaceId}
                  onChange={setWorkspaceId}
                  ontologyId={packageId}
                  onStatus={setWorkspaceStatus}
                />}
                {previewKey && !scopeBlock && (
                  <SourcePreview
                    preview={preview}
                    error={previewError}
                    graph={source.provider === 'neo4j'}
                    onRetry={() => setPreviewAttempt((attempt) => attempt + 1)}
                  />
                )}
              </section>
            )}
            {step === 2 && solver && (
              <section className="panel">
                <div className="section-title">
                  <h2>选择求解验证集</h2>
                  <Button
                    variant="text"
                    onClick={() => {
                      setSolverSetId('');
                      setSolverSet({ name: '', cases: [] });
                    }}
                  >
                    新建求解验证集
                  </Button>
                </div>
                <Field label="已保存的求解验证集">
                  <select value={solverSetId} onChange={(e) => setSolverSetId(e.target.value)}>
                    <option value="">选择求解验证集</option>
                    {solverSets.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name} · {item.case_count ?? 0} 条
                      </option>
                    ))}
                  </select>
                </Field>
                {solverSet ? (
                  <SolverCaseEditor
                    embedded
                    key={`${solverSet.id || 'new'}-${operations ? 'ready' : 'loading'}`}
                    record={solverSet}
                    operations={operations}
                    packageRef={packageId && releaseId ? { packageId, releaseId } : null}
                    onDirty={setCaseDirty}
                    onSaved={(item) => {
                      setSolverSet(item);
                      setCaseDirty(false);
                      if (solverSetId !== item.id) setSolverSetId(item.id);
                      refreshDefinitions();
                    }}
                  />
                ) : (
                  <Empty
                    title="请选择或创建求解验证集"
                    icon="set"
                    action={
                      <Button icon="plus" onClick={() => setSolverSet({ name: '', cases: [] })}>
                        新建求解验证集
                      </Button>
                    }
                  >
                    每条用例点名一个求解操作并给出入参，可导入建模侧导出的验证用例 JSON。
                  </Empty>
                )}
              </section>
            )}
            <section hidden={step !== 2 || solver} className="panel">
              <div className="section-title">
                <h2>选择评测集</h2>
                {incompatibleSet && <Alert tone="red">当前评测集与数据源不兼容，请更换评测集。</Alert>}
                <Button
                  variant="text"
                  onClick={() => {
                    if (caseDirty) setChangeSet('__new__');
                    else {
                      setSetId('');
                      setEvalSet(emptySet());
                    }
                  }}
                >
                  新建评测集
                </Button>
              </div>
              <p className="help-text">{mcp ? '工具评测按返回字段、行数和分页断言判分，不调用问答模型或 Judge。' : '有参考答案的题由模型判分，没有参考答案的题等人工判定。选中后可以在下方直接修改用例。'}</p>
              <div className="option-list" role="radiogroup" aria-label="评测集">
                {sets.map((s) => (
                  <button
                    type="button"
                    role="radio"
                    aria-checked={setId === s.id}
                    key={s.id}
                    className={`option-row ${setId === s.id ? 'selected' : ''}`}
                    onClick={() => setId !== s.id && chooseSet(s.id)}
                  >
                    <span className="radio-mark" />
                    <span className="source-icon">
                      <Icon name="set" />
                    </span>
                    <span className="option-text">
                      <strong>{s.name}</strong>
                      <small>{s.case_count ?? s.cases?.length ?? 0} 条用例</small>
                    </span>
                  </button>
                ))}
              </div>
              {caseLoading ? (
                <Skeleton />
              ) : evalSet ? (
                <CaseEditor
                  key={evalSet.id || 'new'}
                  embedded
                  record={evalSet}
                  onDirty={setCaseDirty}
                  onSaved={(item) => {
                    setEvalSet(item);
                    setCaseDirty(false);
                    if (setId !== item.id) setSetId(item.id);
                    refreshDefinitions();
                  }}
                />
              ) : (
                <Empty
                  title="请选择或创建评测集"
                  icon="set"
                  action={
                    <Button
                      icon="plus"
                      onClick={() => setEvalSet(emptySet())}
                    >
                      新建评测集
                    </Button>
                  }
                >
                  可逐条填写问题与参考答案，或导入 JSON。
                </Empty>
              )}
            </section>
            {step === 3 && (
              <section className="panel">
                <div className="section-title">
                  <h2>{prep ? '准备完成，请确认后启动' : '准备知识包与映射'}</h2>
                  {prep && <Badge tone="green">准备就绪</Badge>}
                </div>
                <div className="preparation-flow">
                  <span>固定知识包版本</span>
                  <Icon name="arrow" />
                  <span>冻结数据源配置</span>
                  <Icon name="arrow" />
                  <span>{selectedBinding ? `${selectedBinding.name} · ${selectedBinding.label}` : referenced ? '原生问答，无需映射' : source?.mode === 'none' || (solver && !source?.import_data) ? '无需新映射' : '生成本轮映射'}</span>
                </div>
                {!prep ? (
                  <Empty
                    title="确认输入，准备本轮评测"
                    icon="shield"
                    action={
                      <Button variant="primary" busy={busy} disabled={!!stepBlock} onClick={() => act(prepare)}>
                        准备知识包与映射
                      </Button>
                    }
                  >
                    {stepBlock ? '请返回选择数据源，确认配置与映射后再准备。' : selectedBinding
                      ? '核对知识包、数据源和所选映射，准备成功后再启动任务。'
                      : '读取固定版本并核对本轮配置，准备成功后再启动任务。'}
                  </Empty>
                ) : (
                  <>
                    {selectedBinding && <Alert title="本轮映射已固定">{selectedBinding.label}，在独立评测空间执行。</Alert>}
                    {prep.mapping && !selectedBinding && <MappingPreview preview={source?.provider === 'neo4j' && preview ? preview : prep.preview} />}
                    {!prep.mapping && (
                      <Alert title="沿用所选知识包版本">当前数据源不需要新的映射，评测直接使用固定版本。</Alert>
                    )}
                    <ul className="check-list">
                      <li>
                        <Icon name="check" />
                        知识包版本已确认
                      </li>
                      <li>
                        <Icon name="check" />
                        {solver ? '求解验证集' : '评测集'}已保存：{chosenSet?.cases.length} 条
                      </li>
                      {solver || mcp ? (
                        <li>
                          <Icon name="check" />
                          按确定性断言判定，不需要判分模型
                        </li>
                      ) : (
                      <li>
                        <Icon name={session.judge?.configured ? 'check' : 'info'} />
                        {session.judge?.configured
                          ? `评测判分模型已配置：${session.judge.model}（${session.judge.source === 'personal' ? '我的配置' : '默认配置'}）`
                          : session.judge?.source === 'disabled'
                            ? '管理员已停用默认判分模型，请先在评测判分模型配置中填写你自己的判分模型'
                            : '评测判分模型尚未配置，请先前往评测判分模型配置'}
                      </li>
                      )}
                    </ul>
                  </>
                )}
              </section>
            )}
            {step === 3 && (
              <section className="panel">
                <div className="section-title">
                  <h2>执行设置</h2>
                </div>
                <div className="form-grid">
                  <Field label="单轮用例并发" hint={`可同时执行的问题数，默认 ${limits.default}`}>
                    <select value={concurrency} onChange={(e) => setConcurrency(Number(e.target.value))}>
                      {Array.from({ length: limits.max }, (_, i) => i + 1).map((n) => (
                        <option key={n} value={n}>
                          {n}
                        </option>
                      ))}
                    </select>
                  </Field>
                  {!mcp && <Field label="问答模型" hint="可选全局或个人模型池中已启用的模型">
                    <select value={modelId} disabled={!models} onChange={(e) => setModelId(e.target.value)}>
                      <option value="">默认问答模型</option>
                      {modelOptionGroups(models?.items).map((group) => (
                        <optgroup key={group.label} label={group.label}>
                          {group.items.map((item) => (
                            <option key={item.id} value={item.id}>
                              {modelOptionLabel(item)}
                            </option>
                          ))}
                        </optgroup>
                      ))}
                    </select>
                  </Field>}
                </div>
                {!mcp && models && !models.available && (
                  <Alert tone="amber">未能读取模型池，本轮将使用默认问答模型。</Alert>
                )}
                {source?.mode === 'connection' && (
                  <p className="help-text">
                    评测会在为该数据源保存的工作空间中导入并激活本轮知识包版本。
                  </p>
                )}
              </section>
            )}
          </div>
          <aside className="panel summary-panel">
            <h3>本轮评测</h3>
            <dl>
              <dt>知识包</dt>
              <dd title={packageId}>
                {(() => {
                  const chosen = packages.find((p) => p.ontology_id === packageId);
                  return chosen ? chosen.name || chosen.ontology_id : packageId || '尚未选择';
                })()}
              </dd>
              <dt>固定版本</dt>
              <dd>{release?.version || '尚未选择'}</dd>
              <dt>数据源</dt>
              <dd>{source?.name || (sourceId === '' ? '不使用数据源' : '尚未选择')}</dd>
              {!solver && <><dt>Mapping</dt><dd>{selectedBinding ? `${selectedBinding.name} · ${selectedBinding.version}`
                : familyId ? '请选择版本' : needsMapping ? '尚未选择' : '未选择'}</dd></>}
              <dt>评测类型</dt>
              <dd>{RUN_TYPES[runType]}</dd>
              <dt>{solver ? '求解验证集' : '评测集'}</dt>
              <dd>
                {solver
                  ? solverSet?.name || solverSets.find((s) => s.id === solverSetId)?.name || '尚未选择'
                  : evalSet?.name || sets.find((s) => s.id === setId)?.name || '尚未选择'}
              </dd>
              <dt>并发数</dt>
              <dd>{concurrency}</dd>
              <dt>{mcp ? '执行方式' : '问答模型'}</dt>
              <dd>
                {mcp ? 'MCP 工具调用' : modelId
                  ? modelOptionLabel(models?.items.find((item) => item.id === modelId) || { id: modelId })
                  : '默认问答模型'}
              </dd>
            </dl>
            <hr />
            <h3>判分方式</h3>
            {mcp ? <p>逐步核对工具结果、字段与运行回执，不调用判分模型。</p> : solver ? (
              <p>按求解工具调用、入参与权威结果做确定性判定，不需要判分模型，也不提供人工改判。</p>
            ) : (
              <p>
                有参考答案：模型自动判分
                <br />
                无参考答案：等待人工判定
              </p>
            )}
            {!solver && !mcp && evalSet && (
              <>
                <hr />
                <p>
                  有参考答案{' '}
                  <b className="float-right">{evalSet.cases.filter((c) => c.reference?.trim()).length} 条</b>
                  <br />
                  无参考答案{' '}
                  <b className="float-right">{evalSet.cases.filter((c) => !c.reference?.trim()).length} 条</b>
                </p>
              </>
            )}
            <hr />
            <p className="help-text">创建成功后进入执行详情。离开页面后，可从「评测任务」找回本轮评测。</p>
          </aside>
        </div>
      )}
      <footer className="wizard-footer" ref={footerRef}>
        <span>{step === 3 ? '任务创建成功后自动进入执行详情' : '已保存的配置可在后续评测中重复使用'}</span>
        <div className="actions">
          <Button disabled={busy || !step} onClick={() => setStep(step - 1)}>
            上一步
          </Button>
          {step < 3 ? (
            <Button
              variant="primary"
              icon="arrow"
              busy={busy}
              disabled={
                loading ||
                versionLoading ||
                caseLoading ||
                (step === 0 && !release) ||
                (step === 1 && !!stepBlock) ||
                (step === 2 && (!chosenSet?.id || caseDirty))
              }
              title={step === 1 && stepBlock ? stepBlock : undefined}
              onClick={() => act(next)}
            >
              下一步：{steps[step + 1][0]}
            </Button>
          ) : (
            <Button
              variant="primary"
              busy={busy}
              disabled={!prep || !!stepBlock || !chosenSet?.id}
              onClick={() => (solver || mcp || session.judge?.configured ? act(start) : setJudgeMissing(true))}
            >
              开始{RUN_TYPES[runType]} · {chosenSet?.cases.length || 0} 条
            </Button>
          )}
        </div>
      </footer>
      {judgeMissing && (
        <Confirm
          title="评测判分模型未配置"
          label="前往配置"
          onClose={() => setJudgeMissing(false)}
          onConfirm={() => navigate('/settings')}
        >
          <p>{judgeMissingReason(session.judge)}</p>
          <p>前往配置会离开当前向导，配置完成后需重新发起评测。</p>
        </Confirm>
      )}
      {changeSet !== null && (
        <Confirm
          title="放弃未保存的用例修改？"
          label="切换评测集"
          onClose={() => setChangeSet(null)}
          onConfirm={async () => {
            setCaseDirty(false);
            registerDirty(false);
            setSetId(changeSet === '__new__' ? '' : changeSet);
            if (changeSet === '__new__') setEvalSet(emptySet());
          }}
        >
          <p>当前用例修改尚未保存，切换后将丢失这些修改。</p>
        </Confirm>
      )}
      {replaceGraph && (
        <Confirm
          title={GRAPH_REPLACE_REASONS[replaceGraph.import_state]?.title || '删除旧图数据并导入新数据？'}
          label="重新导入并开始评测"
          danger
          onClose={() => setReplaceGraph(null)}
          onConfirm={() => createRun(replaceGraph, true)}
        >
          {GRAPH_REPLACE_REASONS[replaceGraph.import_state] && <p>{GRAPH_REPLACE_REASONS[replaceGraph.import_state].detail}</p>}
          <p>
            即将替换同时匹配工作空间「{prep?.workspace_binding?.name || '本轮所选工作空间'}」（{replaceGraph.scope.workspace_property}）
            和知识包（{replaceGraph.scope.ontology_property} = {replaceGraph.scope.ontology_value}）的旧图数据。
          </p>
          <p>
            删除 {replaceGraph.node_count} 个节点及 {replaceGraph.relationship_count} 条范围内关系后，
            导入当前选择的数据表。确认后无法恢复旧数据；取消后保留原数据，本轮不会启动。
          </p>
        </Confirm>
      )}
    </div>
  );
}
