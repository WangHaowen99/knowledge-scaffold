import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { Switcher } from '../switcher/Switcher';

vi.mock('../hostAdapter', () => ({
  useChosenTemplate: () => null,
  chooseAgent: vi.fn(),
  pluginRequest: vi.fn(),
}));
vi.mock('../api', () => ({ hubGet: vi.fn() }));
vi.mock('../AgentSettings', () => ({ AGENT_SETTINGS_CHANGED: 'settings-changed' }));

describe('task engine switcher before deployment settings load', () => {
  it('shows Jiuwen without flashing unconfirmed optional engines on the first render', () => {
    const html = renderToStaticMarkup(<Switcher hasHistory={false} />);
    expect(html).toContain('Jiuwen');
    expect(html.match(/role="radio"/g)).toHaveLength(1);
    for (const name of ['建模', '消费', 'DeepAnalyze']) expect(html).not.toContain(name);
  });

  it('keeps the switcher hidden for conversations with history', () => {
    expect(renderToStaticMarkup(<Switcher sessionId="session_demo" hasHistory />)).toBe('');
  });
});
