import { useEffect, useMemo, useState } from 'react';
import BackendSettings from './BackendSettings';
import WeKnoraModelSettings from './WeKnoraModelSettings';
import { DeleteKbSection } from './DeleteKbModal';
import SchemaForm, { schemaDefaults, schemaProblems } from './SchemaForm';
import { ADJUSTED_NOTICE, SettingsNav, saveKb } from './SettingsTab';
import { has, offers, type BackendInfo, type JsonSchema } from './backend';
import { libraryConfigSchema, managedOwner } from './permissions';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import type { KnowledgeBase } from './types';
import { Button, Field, Spinner } from './ui';

type Section = 'basic' | 'backend' | 'danger';

const withDefaults = (schema: JsonSchema | null, kb: KnowledgeBase): Record<string, unknown> => ({
  ...schemaDefaults(schema),
  ...(kb.config ?? {}),
});

/** Name, description and configuration declared by the knowledge backend. */
export default function GenericSettings({
  kb,
  backend,
  onSaved,
  onDeleted,
}: {
  kb: KnowledgeBase;
  backend: BackendInfo | undefined;
  onSaved: () => void;
  onDeleted: () => void;
}) {
  const notify = useToast();
  const schema = libraryConfigSchema(backend, rpc.enterprise);
  // what the server holds: the list's copy, or what was read back right after saving
  const [base, setBase] = useState<KnowledgeBase>(kb);
  useEffect(() => setBase(kb), [kb]);
  const initial = useMemo(() => withDefaults(schema, base), [schema, base]);
  const [section, setSection] = useState<Section>('basic');
  const [name, setName] = useState(kb.name);
  const [description, setDescription] = useState(kb.description);
  const [config, setConfig] = useState<Record<string, unknown>>(initial);
  const [busy, setBusy] = useState(false);
  const writable = has(kb, 'kbs.write');
  const dirty = name !== base.name || description !== base.description || JSON.stringify(config) !== JSON.stringify(initial);
  const invalid = schemaProblems(schema, config).length > 0;
  const backendSchema = !rpc.enterprise && offers(kb, 'settings') ? backend?.settings_schema ?? null : null;
  const canDelete = writable && (!rpc.enterprise || managedOwner(kb, rpc.enterprise));
  const nav: { key: Section; label: string; group: string }[] = [
    { key: 'basic', label: '基本信息', group: '基础' },
    ...(backend && backendSchema ? [{ key: 'backend' as const, label: backend.label, group: '知识后端' }] : []),
    ...(canDelete ? [{ key: 'danger' as const, label: '删除知识库', group: '管理' }] : []),
  ];
  const shown = nav.some((n) => n.key === section) ? section : 'basic';

  const save = async () => {
    setBusy(true);
    try {
      const sent = JSON.stringify(config);
      const saved = await saveKb(kb.id, { name: name.trim(), description, ...(schema ? { config } : {}) });
      if (saved) {
        setBase(saved);
        setName(saved.name);
        setDescription(saved.description);
        setConfig(withDefaults(schema, saved));
      }
      notify(schema && saved && JSON.stringify(withDefaults(schema, saved)) !== sent ? ADJUSTED_NOTICE : '已保存');
      onSaved();
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="settings">
      <SettingsNav items={nav} value={shown} onChange={setSection} />
      <div className="settings-body">
        {shown === 'basic' ? (
          <>
            {backendSchema ? null : (
              <div className="field-hint" style={{ marginBottom: 12 }}>
                {!rpc.enterprise ? <>这个知识库在「{kb.backend?.label ?? '外部知识后端'}」上，解析、分块和检索参数由该后端管理。</>
                  : schema ? '可修改名称、说明、分块大小、分块重叠和 Wiki 开关。全局模型由管理后台统一配置。'
                  : '此库支持修改名称和说明。解析、分块和检索参数由知识后端统一管理。'}
              </div>
            )}
            <Field label="名称">
              <input className="input" value={name} maxLength={100} disabled={!writable} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field label="说明" hint="写清楚这个知识库装了什么，agent 会据此判断要不要检索它。">
              <textarea className="textarea" value={description} disabled={!writable} onChange={(e) => setDescription(e.target.value)} />
            </Field>
            {schema && writable ? <SchemaForm schema={schema} value={config} onChange={setConfig} /> : null}
            {writable ? (
              <div className="settings-foot">
                <Button variant="primary" disabled={!dirty || !name.trim() || invalid || busy} onClick={save}>
                  {busy ? <Spinner /> : null}保存
                </Button>
              </div>
            ) : (
              <div className="field-hint">这个知识后端以只读方式接入，不能在这里修改。</div>
            )}
          </>
        ) : null}
        {shown === 'backend' && backend && backendSchema ? (
          backend.type === 'weknora' ? <WeKnoraModelSettings key={backend.id} backend={backend} /> : <BackendSettings backend={backend} schema={backendSchema} />
        ) : null}
        {shown === 'danger' ? <DeleteKbSection kb={kb} onDeleted={onDeleted} /> : null}
      </div>
    </div>
  );
}
