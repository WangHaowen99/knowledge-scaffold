import { Alert, AutoComplete, Button, Input, Spin } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { Editor, Field, Heading, Panel } from './Controls.jsx';
import { errorText, requestManagement } from './management.js';
import {
  MASK, isModelDirty, modelDraft, modelPayload, needsReindexWarning, probeSummary, validateModelDraft,
} from './weknoraModels.js';

const models = {
  chat: ['对话 / 摘要模型（Chat）', '用于知识问答和文档摘要。'],
  embedding: ['向量模型（Embedding）', '用于文档向量化和检索。'],
};

function ModelCard({ kind, entry, providers, denied }) {
  const [saved, setSaved] = useState(entry);
  const [draft, setDraft] = useState(() => modelDraft(kind, entry));
  const [feedback, setFeedback] = useState();
  const [busy, setBusy] = useState('');
  const [confirm, setConfirm] = useState(false);
  const pending = useRef(null);
  useEffect(() => () => pending.current?.abort(), []);
  const dirty = isModelDirty(kind, draft, saved);
  const edit = (key, value) => {
    setDraft((current) => ({ ...current, [key]: value }));
    setFeedback(undefined);
  };
  const input = (key) => ({
    id: kind + '-' + key, value: draft[key], disabled: !!busy,
    onChange: (event) => edit(key, event.target.value),
  });

  const run = async (action) => {
    if (pending.current) return;
    const problem = validateModelDraft(draft, saved);
    if (problem) {
      setFeedback({ ok: false, text: problem });
      return;
    }
    const saving = action === 'put';
    if (saving && !confirm && needsReindexWarning(draft, saved)) {
      setConfirm(true);
      return;
    }
    setConfirm(false);
    setBusy(action);
    setFeedback(undefined);
    const controller = new AbortController();
    pending.current = controller;
    const payload = modelPayload(draft, saved);
    const body = saving ? { [kind]: payload } : { kind, ...payload };
    try {
      const response = await requestManagement('weknora-settings/' + action, body, controller.signal);
      if (controller.signal.aborted) return;
      if (saving) {
        const next = response[kind];
        setDraft(modelDraft(kind, next));
        setSaved(next);
        const result = response.test_results?.[kind];
        setFeedback({ ok: true, text: '已保存。' + (result ? probeSummary(result) : '连通性验证通过。') });
      } else {
        setFeedback({ ok: response.ok, text: probeSummary(response) });
      }
    } catch (ex) {
      if (controller.signal.aborted) return;
      if (ex.status === 401 || ex.status === 403) return denied(ex);
      const hint = ex.code === 'model_test_failed' ? '原配置未更改。'
        : saving && (!ex.status || ex.status >= 500) ? '请刷新页面核对保存结果。' : '';
      setFeedback({ ok: false, text: errorText(ex), hint });
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy('');
    }
  };

  return (
    <Panel className="model-card" title={models[kind][0]} subtitle={models[kind][1]}
      tools={<span className={'badge ' + (saved.configured ? 'green' : 'sand')}>
        {saved.configured ? '已配置' : '未配置'}
      </span>}
      footer={<>
        <span>{dirty && '有未保存的修改'}</span>
        <div className="controls">
          <Button loading={busy === 'test'} disabled={!!busy} onClick={() => run('test')}>测试连通性</Button>
          <Button type="primary" loading={busy === 'put'} disabled={!dirty || !!busy} onClick={() => run('put')}>
            {busy === 'put' ? '验证并保存中' : '保存'}
          </Button>
        </div>
      </>}>
      <div className="model-fields">
        <Field label="模型名称" id={kind + '-name'}>
          <Input {...input('name')} maxLength={200} placeholder="输入模型名称" />
        </Field>
        <Field label="接口地址" id={kind + '-base_url'} tip="HTTP / HTTPS">
          <Input {...input('base_url')} maxLength={512} placeholder="https://service.example.net/v1" />
        </Field>
        <Field label="供应商 / 协议" id={kind + '-provider'} tip="可选择或自行输入">
          <AutoComplete id={kind + '-provider'} value={draft.provider} disabled={!!busy}
            options={providers} onChange={(value) => edit('provider', value)}>
            <Input maxLength={64} />
          </AutoComplete>
        </Field>
        <Field label="API Key" id={kind + '-api_key'}>
          <Input {...input('api_key')} type="password" autoComplete="new-password" maxLength={1024}
            onFocus={(e) => { if (draft.api_key === MASK) e.target.select(); }} />
          <small>保留 ****** 沿用已保存的密钥，留空会清除密钥。</small>
        </Field>
        {kind === 'embedding' && <Field label="向量维度" id="embedding-dimension" tip="1 至 65536 的整数">
          <Input {...input('dimension')} inputMode="numeric" />
        </Field>}
        {feedback && <Alert showIcon type={feedback.ok ? 'success' : 'error'}
          message={feedback.text} description={feedback.hint} />}
      </div>
      {confirm && <Editor title="确认更换向量模型" width={510} onClose={() => setConfirm(false)}
        onSave={() => run('put')} saveText="验证并保存">
        <p>更换向量模型或维度后，已有文档需要重新解析。旧向量与新模型可能不兼容，导致检索报错或结果不准确。</p>
        <div className="hint warn">保存不会自动重建索引。请在保存后安排重新解析已有文档。</div>
      </Editor>}
    </Panel>
  );
}

export default function WeKnoraModels({ denied }) {
  const [settings, setSettings] = useState();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    requestManagement('weknora-settings/get', {}, signal).then((view) => {
      if (!signal.aborted) setSettings(view);
    }).catch((ex) => {
      if (signal.aborted) return;
      if (ex.status === 401 || ex.status === 403) denied(ex);
      else setError(errorText(ex));
    });
    return () => controller.abort();
  }, [retry, denied]);
  const providers = [...new Set([...(settings?.providers || []), 'generic', 'openai', 'dashscope', 'volcengine'])]
    .map((value) => ({ value }));
  return (
    <>
      <Heading title="WeKnora 模型"
        description="仅平台知识管理员可查看和修改。配置对本部署的所有 WeKnora 知识库生效。保存前会执行最小连通性验证，验证失败不会覆盖现有配置。" />
      {error ? <Alert showIcon type="error" message={error} action={<Button size="small"
        onClick={() => { setError(''); setRetry(retry + 1); }}>重新加载</Button>} />
        : !settings ? <div className="empty"><Spin /><p>正在读取模型配置…</p></div>
          : <div className="model-cards">
            {Object.keys(models).map((kind) => <ModelCard key={kind} kind={kind} entry={settings[kind]}
              providers={providers} denied={denied} />)}
          </div>}
    </>
  );
}
