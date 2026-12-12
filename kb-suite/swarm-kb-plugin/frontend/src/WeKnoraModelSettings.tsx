import { useEffect, useId, useRef, useState } from 'react';
import type { BackendInfo } from './backend';
import { rpc, RpcError } from './rpc';
import { errorText, useToast } from './toast';
import { Badge, Button, Field, Spinner, useConfirm } from './ui';
import {
  buildModelPayload, draftFromEntry, formatTestSummary, isModelDirty, needsReindexWarning, validateModelDraft,
  type WeKnoraModelDraft, type WeKnoraModelEntry, type WeKnoraModelKind,
  type WeKnoraModelSettingsData, type WeKnoraModelTestResult,
} from './weknoraModels';

const MODEL_INFO = {
  chat: {
    title: '对话 / 摘要模型（Chat）',
    hint: '用于文档摘要生成、问答对话，以及音视频解析留空地址时的默认回退；保存后对后续请求立即生效，无需重启。',
  },
  embedding: {
    title: '向量模型（Embedding）',
    hint: '用于文档分块向量化与检索；更换向量模型或维度后，已有文档需重新解析，否则旧向量与新查询向量不兼容。',
  },
};
const FAILURE_HINT = '配置未覆盖，请根据上游错误检查地址、模型名、协议或密钥。';
type Feedback = { ok: boolean; text: string; hint?: string };

function ModelCard({ kind, entry, providers, backendId }: {
  kind: WeKnoraModelKind; entry: WeKnoraModelEntry; providers: string[]; backendId: string;
}) {
  const notify = useToast();
  const confirm = useConfirm();
  const providerListId = useId();
  const [initial, setInitial] = useState(entry);
  const [draft, setDraft] = useState(() => draftFromEntry(kind, entry));
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [busy, setBusy] = useState<'test' | 'save' | null>(null);
  const pending = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const options = [...new Set([...providers, 'generic', 'volcengine', 'dashscope', 'openai', draft.provider].filter(Boolean))];
  const dirty = isModelDirty(kind, draft, initial);
  const edit = (change: Partial<WeKnoraModelDraft>) => {
    setDraft((current) => ({ ...current, ...change }));
    setFeedback(null);
  };

  const run = async (action: 'test' | 'save') => {
    if (pending.current) return;
    const problem = validateModelDraft(kind, draft);
    if (problem) {
      setFeedback({ ok: false, text: problem });
      return;
    }
    pending.current = true;
    setBusy(action);
    try {
      if (action === 'save' && needsReindexWarning(draft, initial)) {
        const accepted = await confirm({
          title: '更换向量模型',
          message: '更换向量模型或维度后，新上传文档会使用新模型向量化；已有文档如保留旧向量可能导致检索报错或结果不准确，需要重新解析已有文档。保存前会先执行一次最小连通性验证，确定继续吗？',
          confirmLabel: '验证并保存',
          danger: false,
        });
        if (!accepted || !mounted.current) return;
      }
      setFeedback(null);
      const payload = buildModelPayload(kind, draft, initial);
      if (action === 'test') {
        const result = await rpc.call<WeKnoraModelTestResult>('settings.test', { backend: backendId, values: { kind, ...payload } }, 150000);
        if (mounted.current) setFeedback({ ok: result.ok, text: formatTestSummary(kind, result), hint: result.ok ? undefined : FAILURE_HINT });
      } else {
        const saved = await rpc.call<WeKnoraModelSettingsData>('settings.put', { backend: backendId, values: { [kind]: payload } }, 150000);
        if (!mounted.current) return;
        // Only accept this card's entry: the other card may have an unsaved draft or an in-flight request.
        setInitial(saved[kind]);
        setDraft(draftFromEntry(kind, saved[kind]));
        const result = saved.test_results?.[kind];
        setFeedback({ ok: true, text: result ? `已保存。${formatTestSummary(kind, result)}` : '已保存，保存前连通性验证通过。' });
        notify('已保存');
      }
    } catch (err) {
      if (mounted.current) setFeedback({
        ok: false,
        text: errorText(err),
        hint: action === 'test' || (err instanceof RpcError && err.code === 'model_test_failed')
          ? FAILURE_HINT : '保存未确认，请检查上游错误；超时或连接中断后请重新打开设置核对保存结果。',
      });
    } finally {
      pending.current = false;
      if (mounted.current) setBusy(null);
    }
  };

  return (
    <section className="weknora-model-card" aria-label={MODEL_INFO[kind].title} aria-busy={busy !== null}>
      <div className="weknora-model-head">
        <h4>{MODEL_INFO[kind].title}</h4>
        <Badge tone={initial.configured ? 'success' : 'neutral'}>{initial.configured ? '已配置' : '未配置'}</Badge>
      </div>
      <p className="field-hint">{MODEL_INFO[kind].hint}</p>
      <div className="weknora-model-grid">
        <Field label="模型名称">
          <input className="input" value={draft.name} disabled={busy !== null} onChange={(e) => edit({ name: e.target.value })} />
        </Field>
        <Field label="接口地址">
          <input className="input" value={draft.base_url} placeholder="https://models.example.com/v1" disabled={busy !== null} onChange={(e) => edit({ base_url: e.target.value })} />
        </Field>
        <Field label="供应商 / 协议" hint="从列表选择，也可输入自定义协议。">
          <input className="input" list={providerListId} value={draft.provider} disabled={busy !== null} onChange={(e) => edit({ provider: e.target.value })} />
        </Field>
        <datalist id={providerListId}>{options.map((provider) => <option key={provider} value={provider} />)}</datalist>
        <Field label="API Key" hint="保持 ****** 不变沿用已保存密钥，留空会清除密钥。">
          <input className="input" type="password" autoComplete="new-password" value={draft.api_key} disabled={busy !== null}
            onFocus={(e) => draft.api_key === '******' && e.target.select()} onChange={(e) => edit({ api_key: e.target.value })} />
        </Field>
        {kind === 'embedding' ? (
          <Field label="向量维度">
            <input className="input" type="number" min={1} max={65536} step={1} value={draft.dimension} disabled={busy !== null} onChange={(e) => edit({ dimension: e.target.value })} />
          </Field>
        ) : null}
      </div>
      <div className="row-inline">
        <Button disabled={busy !== null} onClick={() => void run('test')}>{busy === 'test' ? <Spinner /> : null}{busy === 'test' ? '测试中…' : '测试连通性'}</Button>
        <Button variant="primary" disabled={!dirty || busy !== null} onClick={() => void run('save')}>{busy === 'save' ? <Spinner /> : null}{busy === 'save' ? '验证并保存中…' : '保存'}</Button>
      </div>
      {feedback ? (
        <div className={feedback.ok ? 'weknora-probe-ok' : 'error-box weknora-probe-err'} role={feedback.ok ? 'status' : 'alert'}>
          <div>{feedback.text}</div>
          {feedback.hint ? <div>{feedback.hint}</div> : null}
        </div>
      ) : null}
    </section>
  );
}

export default function WeKnoraModelSettings({ backend }: { backend: BackendInfo }) {
  const [loaded, setLoaded] = useState<{ backendId: string; data?: WeKnoraModelSettingsData; error?: string } | null>(null);
  useEffect(() => {
    let active = true;
    setLoaded(null);
    rpc.call<WeKnoraModelSettingsData>('settings.get', { backend: backend.id })
      .then((data) => { if (active) setLoaded({ backendId: backend.id, data }); })
      .catch((err) => { if (active) setLoaded({ backendId: backend.id, error: errorText(err) }); });
    return () => { active = false; };
  }, [backend.id]);
  const current = loaded?.backendId === backend.id ? loaded : null;
  return (
    <section className="backend-settings">
      <h3 className="section-title">{backend.label} 模型配置</h3>
      <div className="field-hint backend-settings-hint">仅知识库管理员可查看和修改；对该 WeKnora 后端下的知识库生效；保存前会先执行一次最小连通性验证，验证失败不会覆盖现有配置。</div>
      {current?.error ? <div className="error-box weknora-probe-err" role="alert">{current.error}</div> : current?.data ? (
        <div key={backend.id}>
          {(['chat', 'embedding'] as const).map((kind) => (
            <ModelCard key={kind} kind={kind} entry={current.data![kind]} providers={current.data!.providers} backendId={backend.id} />
          ))}
        </div>
      ) : <div className="empty"><Spinner /></div>}
    </section>
  );
}
