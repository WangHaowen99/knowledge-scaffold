import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { AgentSettings, AgentSettingsRows, type AgentSettingsData } from '../AgentSettings';

describe('deployment-aware agent settings', () => {
  it('renders avatars, real versions, disabled services and the independent engine switch', () => {
    const data = { agents: [
      { id: 'kb-modeling', name: '建模', description: '本体包构建', version: '0.1.0', available: false, enabled: false, status: '暂未启用' },
      { id: 'deepanalyze', name: 'DeepAnalyze', description: '长程分析', version: '1.2.3', available: true, enabled: true, status: '' },
    ] } as AgentSettingsData;
    const html = renderToStaticMarkup(<AgentSettingsRows data={data} busy="" onToggle={() => undefined} />);
    expect(html).toContain('本体包构建 · v0.1.0 · 暂未启用');
    expect(html).toContain('长程分析 · v1.2.3');
    expect(html).toContain('aria-label="建模启用" aria-checked="false"');
    expect(html).toContain('aria-label="DeepAnalyze启用" aria-checked="true"');
    expect(html.match(/disabled=""/g)).toHaveLength(1);
    expect(html.match(/<img/g)).toHaveLength(2);
  });
});

describe('agent settings before the first answer', () => {
  it('shows every shared setting as still reading instead of an empty configuration', () => {
    const html = renderToStaticMarkup(<AgentSettings />);
    expect(html).toContain('正在读取智能体配置');
    expect(html.match(/读取中…/g)).toHaveLength(4);
    for (const madeUp of ['未设置', '未开启', '暂未启用']) expect(html).not.toContain(madeUp);
  });
});
