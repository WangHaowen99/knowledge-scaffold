// 新建项目（设计稿 create）：四步向导。P-03 名称检查、U-01 资料暂存、PL-01 包目录、C-06 引擎、A-09 模型配置、P-02 创建
import { useEffect, useMemo, useRef, useState } from 'react';
import { useApp } from '../../app/context.js';
import { navigate, pagePath, useRoute } from '../../app/router.js';
import { toast } from '../../app/toast.jsx';
import { errorText } from '../../api/errors.js';
import { ShellG } from '../../shell/Shell.jsx';
import { Button, Chip, Field, Icon, Menu, Prog, Toggle, cx, useOutside } from '../../ui/index.jsx';
import { uiChip } from '../plugins/catalogModel.js';
import { rejectedResourceMessage, uploadRules, validateResourceFiles } from '../../lib/resourceUpload.js';
import { createBody, defaultPurpose, objectSourceApplies } from './createBody.js';
import { deterministicDependency, deterministicDependencyMissing } from './deterministicDependency.js';
import { modelDisplayName } from '../settings/settingsModel.js';
import { NameCount, NameLimitHint, limitProjectName, nameAtLimit } from '../projects/NameCount.jsx';
import InheritanceFields from './InheritanceFields.jsx';

const STEPS = ['目标', '起点与资料', '行业与能力', '引擎与构建方式'];
const EXAMPLES = ['店长一句话说明需求，按规则自动生成补货单', '根据业主报修判断故障紧急程度并派维修工单', '按订单预测和站点约束求解骑手排班方案'];
const PURPOSES = [['auto', '由助手判断'], ['goal', '建模目标依据'], ['evidence', '通用业务依据'], ['schema', '数据 Schema'], ['term', '术语表']];
const PURPOSE_LABEL = Object.fromEntries(PURPOSES);
const isRequired = (p) => p.required || p.project_status === 'required';
const CAP_ICON = { core: 'cube', trace: 'flask', codegen: 'code', diagram: 'branch' };
// 对象来源（schema 模式设计第 6 节）：默认业务资料
const OBJECT_SOURCES = [['schema', 'table', '数据表', '一张表一个对象'], ['free', 'filetext', '业务资料', '按业务建对象，再和表对照']];

function useNameCheck(api, name) {
  const [res, setRes] = useState(null);
  useEffect(() => {
    if (!name.trim()) { setRes({ available: false, reason: 'empty' }); return undefined; }
    let alive = true;
    const t = setTimeout(() => api.nameCheck(name).then((r) => alive && setRes(r)).catch(() => {}), 200);
    return () => { alive = false; clearTimeout(t); };
  }, [api, name]);
  return res;
}

function FileRow({ f, fallback = 'auto', onPurpose, onRemove }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  useOutside(ref, () => setOpen(false), open);
  const isTable = /\.(xlsx?|xlsm|csv)$/i.test(f.name);
  const purpose = f.purpose && f.purpose !== 'auto' ? f.purpose : (fallback !== 'auto' ? fallback : (f.upload?.detected?.purpose || 'auto'));
  return (
    <div className="en-fl">
      <span style={{ color: 'var(--blue)' }}><Icon name={isTable ? 'table' : 'filetext'} size={14} /></span>
      <span className="grow ell">{f.name}</span>
      {f.progress != null && f.progress < 100 ? (
        <><span className="xs muted">上传中 {f.progress}%</span><span style={{ width: 80 }}><Prog p={f.progress} thin /></span></>
      ) : f.error ? <span className="xs" style={{ color: 'var(--red)' }}>{f.error}</span> : (
        <span className="xs faint">{f.purpose && f.purpose !== 'auto' ? '已手动指定' : '自动识别'}</span>
      )}
      <span ref={ref} style={{ position: 'relative' }}>
        <span className={cx('chip sm', purpose === 'schema' ? 'teal' : 'blue')} style={{ cursor: 'pointer' }} onClick={() => setOpen((v) => !v)}>
          {PURPOSE_LABEL[purpose]}<Icon name="chevd" />
        </span>
        {open ? (
          <Menu
            style={{ position: 'absolute', right: 0, top: 26, zIndex: 30 }}
            items={PURPOSES.map(([k, t]) => ({ label: t, hint: k === purpose ? '当前' : '', onClick: () => onPurpose(k) }))}
            onPick={() => setOpen(false)}
          />
        ) : null}
      </span>
      <Button size="xs" kind="ghost" icon="x" onClick={onRemove} title="移除" />
    </div>
  );
}

export default function CreatePage() {
  const { api, services, config } = useApp();
  const rules = useMemo(() => uploadRules(config), [config]);
  const route = useRoute();
  const fileRef = useRef(null);
  const [step, setStep] = useState(1);
  const [name, setName] = useState('');
  const [nameTouched, setNameTouched] = useState(false);
  const [goal, setGoal] = useState('');
  const [starts, setStarts] = useState(() => (route.query.start === 'example' ? ['example'] : ['upload']));
  const [files, setFiles] = useState([]);
  const [packs, setPacks] = useState([]);
  const [industries, setIndustries] = useState([]);
  const [systems, setSystems] = useState([]);
  const [caps, setCaps] = useState({});
  const [engines, setEngines] = useState(null);
  const [engine, setEngine] = useState('claude');
  const [model, setModel] = useState(null);
  const [buildMode, setBuildMode] = useState('L2');
  const [schemaMode, setSchemaMode] = useState('free');
  const [busy, setBusy] = useState(false);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);
  const [inheritOptions, setInheritOptions] = useState([]);
  const [inheritance, setInheritance] = useState(null);
  const chk = useNameCheck(api, name);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    api.packs({ category: 'industry,system,capability' }).then((r) => {
      const items = r.items || [];
      setPacks(items);
      setIndustries(items.filter((p) => p.category === 'industry' && p.default_on).map((p) => p.name));
      setSystems(items.filter((p) => p.category === 'system' && p.default_on).map((p) => p.name));
      setCaps(Object.fromEntries(items.filter((p) => p.category === 'capability' && !isRequired(p))
        .map((p) => [p.name, !!p.default_on && p.project_status !== 'offline'])));
    }).catch((e) => toast(errorText(e), 'alert'));
    api.engines().then((r) => { setEngines(r); setEngine(r.default || 'claude'); }).catch(() => {});
    api.modelSettings().then(setModel).catch(() => {});
    api.dependencyCreateOptions().then((r) => setInheritOptions(r.items || [])).catch(() => {});
  }, [api]);

  const addFiles = (list) => {
    // 格式不对、太大的不加入列表，一条错误提示列出（与资料区同一份规则）
    const { accepted, rejected } = validateResourceFiles(list, rules);
    if (rejected.length) toast(rejectedResourceMessage(rejected), 'alert');
    accepted.forEach((file) => {
      const key = `${file.name}-${file.size}-${Math.random()}`;
      setFiles((fs) => [...fs, { key, name: file.name, progress: 0, purpose: 'auto' }]);
      services.upload(file, 'material', {
        onProgress: (p) => setFiles((fs) => fs.map((x) => (x.key === key ? { ...x, progress: p } : x))),
      }).then((up) => setFiles((fs) => fs.map((x) => (x.key === key ? { ...x, upload: up, progress: 100 } : x))))
        .catch((e) => setFiles((fs) => fs.map((x) => (x.key === key ? { ...x, error: errorText(e), progress: null } : x))));
    });
  };
  const removeFile = (f) => {
    if (f.upload) api.deleteUpload(f.upload.upload_id).catch(() => {});
    setFiles((fs) => fs.filter((x) => x.key !== f.key));
  };

  // 对象来源选了「数据表」：拖放区与表格文件的默认用途都按数据表引导
  const tablesFirst = !inheritance && schemaMode === 'schema' && objectSourceApplies(starts);
  const conflict = chk?.reason === 'conflict';
  const sysPacks = packs.filter((p) => p.category === 'system');
  const capPacks = packs.filter((p) => p.category === 'capability');
  const selectedPages = capPacks.filter((p) => p.ui?.kind === 'page' && caps[p.name]).flatMap((p) => p.ui.pages.map((x) => x.title));
  const deterministicRequires = deterministicDependency(capPacks);
  const deterministicMissingCodegen = deterministicDependencyMissing(caps);
  const engineModel = model?.engines?.[engine];
  const modelName = modelDisplayName(engineModel);
  const uploading = files.some((f) => f.progress != null && f.progress < 100);

  const create = async () => {
    if (submittingRef.current || uploading) return;
    if (!name.trim()) { setStep(1); setNameTouched(true); toast('请输入项目名称', 'alert'); return; }
    if (!goal.trim()) { setStep(1); toast('请写一句话目标', 'alert'); return; }
    if (deterministicMissingCodegen) {
      setStep(3);
      toast(`“${deterministicRequires?.pack.label || '确定性执行'}”依赖“${deterministicRequires?.label || '代码生成与求解'} ${deterministicRequires?.range || '>=0.9'}”，请先开启该能力包`, 'alert');
      return;
    }
    if (inheritance && !inheritance.source) { setStep(2); toast('请选择已通知的公共版本', 'alert'); return; }
    submittingRef.current = true;
    setBusy(true);
    let meta;
    try {
      const finalName = conflict && chk.conflict?.candidates?.[0] ? chk.conflict.candidates[0] : name;
      meta = inheritance
        ? await api.createDependencyProject({ ...createBody({ name: finalName, goal, starts, files, industries, systems, caps, engine, buildMode }), option: inheritance.option,
          source: inheritance.source, settings: { mode: inheritance.mode }, engine, build_mode: buildMode,
          materials: files.filter((f) => f.upload).map((f) => ({ upload_id: f.upload.upload_id, purpose: f.purpose || 'auto' })) })
        : await api.createProject(createBody({ name: finalName, goal, starts, files, industries, systems, caps, engine, buildMode, schemaMode }));
    } catch (e) {
      submittingRef.current = false;
      if (!mountedRef.current) return;
      setBusy(false);
      if (e.code?.startsWith('project_name')) setStep(1);
      toast(errorText(e), 'alert');
      return;
    }
    // 创建已经成功：后续初始化或路由处理不能重新放开建项入口。
    if (!mountedRef.current) return;
    toast(`项目已创建：${meta.name}`, 'check');
    if (meta.inheritance_init) {
      try {
        await api.sendCommand(meta.id, { command: meta.inheritance_init.command, args: {},
          origin: { page: 'create', label: '初始化本体继承', pack: meta.inheritance_init.pack } });
      } catch (error) {
        if (mountedRef.current) toast('项目已创建，初始化核对未启动，可在场景本体页重试。', 'alert');
      }
    }
    if (mountedRef.current) navigate(pagePath(meta.landing_page || 'wb-materials', meta.id));
  };

  const nameHint = !chk || (chk.reason === 'empty' && !nameTouched) ? null : chk.reason === 'empty'
    ? <span className="row g4" style={{ color: 'var(--red)' }}>请输入项目名称</span>
    : conflict
      ? <span className="row g4" style={{ color: 'var(--red)' }}><Icon name="alert" size={12} />你已经有一个叫「{name.trim()}」的项目</span>
      : chk.reason === 'too_long'
        ? <span className="row g4" style={{ color: 'var(--red)' }}>项目名称不能超过 200 个字符</span>
        : nameAtLimit(name) ? <NameLimitHint /> : <span className="row g4" style={{ color: 'var(--teal)' }}><Icon name="check" size={12} />包名：<span className="mono">{chk.package_name}</span></span>;

  const startItems = [
    ['upload', 'upload', '上传资料', ''],
    ['industry_pack', 'layers', '从行业包开始', ''],
    ['import_package', 'pkg', '导入已有知识包', ''],
    ['example', 'play', '看示例项目', ''],
  ];

  // 只给带页面的能力包标「带页面：xx」（同插件中心 pl-10）；后端的 ui.note 说明不显示（口径 5）
  const uiTag = (p) => {
    const kind = p.ui?.kind;
    if (kind !== 'page' && kind !== 'subpages') return null;
    const chip = uiChip(p.ui);
    return <span className={`en-ui ${kind === 'page' ? 'page' : 'sub'}`}><Icon name={chip.icon} size={12} />{chip.text}</span>;
  };

  return (
    <ShellG active="projects" flush>
      <div className="en-cr">
        <div className="en-cr-l">
          <a className="link row g4 sm" href="#/projects"><Icon name="arrowl" size={14} />返回我的项目</a>
          <div className="mt12"><h1 style={{ fontSize: 18, fontWeight: 700 }}>新建项目</h1></div>
          <div className="en-steps">
            {STEPS.map((t, i) => {
              const n = i + 1;
              return (
                <div key={t} className={cx('s', n === step ? 'on' : n < step && 'done')} onClick={() => setStep(n)}>
                  <span className="n">{n < step ? <Icon name="check" size={12} /> : n}</span>
                  <div><div className="t">{t}</div></div>
                </div>
              );
            })}
          </div>
        </div>
        <div className="card en-cr-m">
          <div className="bd">
            {step === 1 ? (
              <div>
                <h2>先说说这个知识包要解决什么问题</h2>
                <div className="mt20">
                  <Field label="项目名称" req hint={nameHint}>
                    <div className={cx('inp', (conflict || chk?.reason === 'too_long') && 'err')}><Icon name="edit" size={14} /><input value={name} onChange={(e) => { setName(limitProjectName(e.target.value)); setNameTouched(true); }} placeholder="给项目起个名字" autoFocus /><NameCount value={name} /></div>
                  </Field>
                </div>
                <div className="mt16">
                  <Field label="一句话目标" req>
                    <div className="inp area" style={{ minHeight: 92 }}><textarea style={{ height: 72 }} value={goal} maxLength={2000} onChange={(e) => setGoal(e.target.value)} placeholder="谁在用、给什么输入、要什么输出" /></div>
                  </Field>
                </div>
                <div className="row wrap mt8" style={{ gap: 6 }}>
                  <span className="xs muted">参考写法：</span>
                  {EXAMPLES.map((t) => <span key={t} className="chip line en-ex" style={{ cursor: 'pointer' }} onClick={() => setGoal(t)}><Icon name="sparkle" />{t}</span>)}
                </div>
              </div>
            ) : null}
            {step === 2 ? (
              <div>
                <h2>从哪里开始？</h2>
                <div className="grid3 mt16" style={{ gridTemplateColumns: `repeat(${startItems.length},1fr)`, gap: 10 }}>
                  {startItems.map(([k, i, t, d]) => {
                    const on = starts.includes(k);
                    return (
                      <div key={k} className={cx('en-pick', on && 'on')} onClick={() => { if (k === 'import_package') { navigate('/projects/import'); return; } setStarts((s) => (on ? s.filter((x) => x !== k) : [...s, k])); }}>
                        <span className={cx('ck chk', on && 'on')} />
                        <span className="pi"><Icon name={i} size={18} /></span>
                        <div className="t mt8">{t}</div>
                        {d ? <div className="c">{d}</div> : null}
                      </div>
                    );
                  })}
                </div>
                <InheritanceFields api={api} options={inheritOptions} value={inheritance} onChange={setInheritance} />
                {!inheritance && objectSourceApplies(starts) ? (
                  <>
                    <div className="sec-t" style={{ marginTop: 16 }}><Icon name="cube" size={14} />对象来源</div>
                    <div className="grid2" style={{ gap: 12 }}>
                      {OBJECT_SOURCES.map(([k, icon, title, desc]) => (
                        <div key={k} className={cx('en-mode', schemaMode === k && 'on')} onClick={() => setSchemaMode(k)}>
                          <div className="row"><b style={{ fontSize: 15 }}>{title}</b><span className="sp" /><span className={cx('rad', schemaMode === k && 'on')} /></div>
                          <ul><li><Icon name={icon} size={12} />{desc}</li></ul>
                        </div>
                      ))}
                    </div>
                  </>
                ) : null}
                <input ref={fileRef} type="file" multiple hidden accept={rules.accept} onChange={(e) => { addFiles(e.target.files); e.target.value = ''; }} />
                <div className="en-drop mt16" onClick={() => fileRef.current?.click()} onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); addFiles(e.dataTransfer.files); }}>
                  <div className="ic"><Icon name="upload" size={20} /></div>
                  <b style={{ color: 'var(--ink)' }}>{tablesFirst ? '把数据表拖到这里，或点击选择' : '把资料拖到这里，或点击选择'}</b>
                  <div className="sm mt4">Markdown / TXT / PDF / Word / Excel / CSV / Drawio / 图片 · 单个文件不超过 20 MB</div>
                </div>
                {files.length ? (
                  <>
                    <div className="sec-t" style={{ marginTop: 16 }}>
                      已选 {files.length} 份<span className="sp" />
                      <a className="link xs" onClick={() => files.forEach(removeFile)}>全部移除</a>
                    </div>
                    <div className="col" style={{ gap: 6 }}>
                      {files.map((f) => (
                        <FileRow key={f.key} f={f} fallback={defaultPurpose(f.name, tablesFirst ? 'schema' : null)} onRemove={() => removeFile(f)} onPurpose={(p) => setFiles((fs) => fs.map((x) => (x.key === f.key ? { ...x, purpose: p } : x)))} />
                      ))}
                    </div>
                  </>
                ) : null}
              </div>
            ) : null}
            {step === 3 ? (
              <div>
                <h2>选行业和能力</h2>
                <div className="sec-t" style={{ marginTop: 16 }}><Icon name="layers" size={14} />行业包<span className="sp" /><a className="link xs" href="#/plugins">去插件中心看更多 <Icon name="chev" size={12} /></a></div>
                <div className="grid3" style={{ gap: 10 }}>
                  {packs.filter((p) => p.category === 'industry').map((p) => {
                    const on = industries.includes(p.name);
                    return (
                      <div key={p.name} className={cx('en-pick', on && 'on')} onClick={() => setIndustries((s) => (on ? s.filter((x) => x !== p.name) : [...s, p.name]))}>
                        <span className={cx('ck chk', on && 'on')} />
                        <div className="t">{p.label}</div>
                        <div className="c mt4">{p.description}</div>
                      </div>
                    );
                  })}
                </div>
                {sysPacks.length ? (
                  <>
                    <div className="sec-t" style={{ marginTop: 16 }}><Icon name="server" size={14} />系统知识包</div>
                    <div className="row wrap" style={{ gap: 8 }}>
                      {sysPacks.map((p) => {
                        const on = systems.includes(p.name);
                        return (
                          <span key={p.name} className={cx('chip', on ? 'blue' : 'line')} style={{ height: 30, padding: '0 11px', cursor: 'pointer' }} onClick={() => setSystems((s) => (on ? s.filter((x) => x !== p.name) : [...s, p.name]))}>
                            <Icon name={on ? 'check' : 'plus'} />{p.label}
                          </span>
                        );
                      })}
                    </div>
                  </>
                ) : null}
                <div className="sec-t" style={{ marginTop: 16 }}><Icon name="puzzle" size={14} />能力包</div>
                <div className="grid2" style={{ gap: 8 }}>
                  {capPacks.map((p) => {
                    const required = isRequired(p);
                    const offline = p.project_status === 'offline';
                    const on = required || !!caps[p.name];
                    const deterministic = p.name === 'deterministic-execution';
                    return (
                      <div key={p.name} className={cx('en-cap', on && 'on', required && 'lock')}>
                        <span className="pi"><Icon name={CAP_ICON[p.name] || 'puzzle'} size={16} /></span>
                        <div className="grow" style={{ minWidth: 0 }}>
                          <div className="row g4"><b>{p.label}</b>{p.badges?.includes('recommended') ? <Chip tone="blue" sm>推荐</Chip> : null}</div>
                          <div className="xs muted">{p.description}</div>
                          {deterministic && deterministicRequires ? <div className="xs muted mt4">依赖：{deterministicRequires.label} {deterministicRequires.range}</div> : null}
                          {deterministic ? <div className="xs muted mt4">入口：代码生成 → 确定性执行</div> : null}
                          {deterministic && on && deterministicMissingCodegen ? <div className="xs mt4" style={{ color: 'var(--red)' }}>请先开启“代码生成与求解”，否则无法创建项目。</div> : null}
                          {uiTag(p)}
                        </div>
                        {required ? <span className="chip gray sm"><Icon name="lock" />必装</span>
                          : offline ? <span className="chip gray sm">离线部署禁用</span>
                            : <Toggle on={on} onChange={(v) => setCaps((c) => ({ ...c, [p.name]: v }))} />}
                      </div>
                    );
                  })}
                </div>
                <div className="en-rpv">
                  <span className="xs muted" style={{ marginRight: 2 }}>建好后的左栏</span>
                  {[['layout', '工作台'], ['graph', 'Studio'], ['folder', '资料'], ['upload', '发布']].map(([i, t]) => <span key={t} className="it"><Icon name={i} size={12} />{t}</span>)}
                  <span className="dv" />
                  <span className="xs muted">插件</span>
                  {selectedPages.length ? selectedPages.map((t) => <span key={t} className="it pl"><Icon name="puzzle" size={12} />{t}</span>) : <span className="xs faint">没有带页面的能力</span>}
                </div>
              </div>
            ) : null}
            {step === 4 ? (
              <div>
                <h2>用什么跑、怎么跑</h2>
                <div className="sec-t" style={{ marginTop: 16, minHeight: 42 }}><Icon name="cpu" size={14} />会话引擎<span className="sp" /></div>
                <div className="grid2" style={{ gap: 10 }}>
                  {(engines?.items || []).map((e) => {
                    const on = engine === e.id;
                    const dis = !e.installed;
                    return (
                      <div key={e.id} className={cx('en-pick', on && 'on', dis && 'dis')} onClick={() => !dis && setEngine(e.id)}>
                        <span className={cx('ck rad', on && 'on')} />
                        <div className="row g12">
                          <span className="pi"><Icon name={e.channel === 'stable' ? 'shieldok' : 'zap'} size={18} /></span>
                          <div>
                            <div className="t">{e.label}</div>
                            <div className="c">{dis ? <span style={{ color: 'var(--amber)' }}>{e.unavailable_reason || '当前部署未安装'}</span> : e.channel === 'stable' ? '功能最完整，推荐' : '新引擎，部分能力还在完善'}</div>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
                {/* 模型跟着个人设置走，这里只读：不画成下拉框，旁边给改的入口 */}
                <div className="en-model mt12">
                  <span className="xs muted">模型</span>
                  <Icon name="sparkle" size={14} />
                  <b className="sm ell">{modelName}</b>
                  <a className="link xs" href="#/me?section=model">改我的模型配置</a>
                </div>
                <div className="sec-t" style={{ marginTop: 20 }}><Icon name="compass" size={14} />构建方式</div>
                <div className="grid2" style={{ gap: 12 }}>
                  <div className={cx('en-mode', buildMode === 'L2' && 'on')} onClick={() => setBuildMode('L2')}>
                    <div className="row"><b style={{ fontSize: 15 }}>陪伴建模</b><span className="sp" /><span className={cx('rad', buildMode === 'L2' && 'on')} /></div>
                    <ul>
                      <li><Icon name="hand" size={12} />每个决定等你确认</li>
                    </ul>
                  </div>
                  <div className={cx('en-mode l4', buildMode === 'L4' && 'on')} onClick={() => setBuildMode('L4')}>
                    <div className="row"><b style={{ fontSize: 15 }}>自主构建</b><span className="sp" /><span className={cx('rad', buildMode === 'L4' && 'on')} /></div>
                    <ul>
                      <li><Icon name="rocket" size={12} />一路建完，结束后集中复核</li>
                    </ul>
                  </div>
                </div>
                {buildMode === 'L4' ? (
                  <div className="en-l4n">
                    <div className="row g8"><Icon name="info" size={14} /><span className="sm">范围在「项目设置 › 构建方式」里调</span></div>
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
          <div className="ftr">
            <Button kind="ghost" onClick={() => navigate('/projects')}>取消</Button>
            <span className="sp" />
            <Button icon="arrowl" disabled={step === 1} onClick={() => setStep((s) => Math.max(1, s - 1))}>上一步</Button>
            {step < 4 ? (
              <Button kind="primary" after={<Icon name="arrow" size={14} />} onClick={() => setStep((s) => s + 1)}>下一步</Button>
            ) : (
              <Button kind={buildMode === 'L4' ? 'l4' : 'primary'} icon={buildMode === 'L4' ? 'rocket' : 'play'} disabled={busy || uploading} onClick={create}>
                {busy ? '正在创建并进入项目…' : conflict ? '改名并创建' : '创建并开始建模'}
              </Button>
            )}
          </div>
        </div>
      </div>
    </ShellG>
  );
}
