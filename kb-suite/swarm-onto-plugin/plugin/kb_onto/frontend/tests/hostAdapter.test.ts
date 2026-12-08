// The host side of page switches: the 本体包 page at a hash route (with the comparison open), and the
// connector market on the plugin's tab through the host's event, with the tab button as the fallback.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/services/webClient', () => ({ webRequest: vi.fn() }));

const events: Array<{ type: string; detail?: unknown }> = [];
let frames: Array<Record<string, unknown>> = [];
let buttons: Array<Record<string, unknown>> = [];

beforeEach(() => {
  vi.useFakeTimers();
  events.length = 0;
  frames = [];
  buttons = [];
  vi.stubGlobal('CustomEvent', class { constructor(public type: string, init?: { detail?: unknown }) { Object.assign(this, init); } });
  vi.stubGlobal('window', {
    setTimeout, clearTimeout,
    dispatchEvent: (event: { type: string; detail?: unknown }) => { events.push({ type: event.type, detail: event.detail }); return true; },
  });
  vi.stubGlobal('document', {
    querySelectorAll: (selector: string) => (selector.startsWith('iframe') ? frames : []),
    querySelector: (selector: string) => buttons.find((button) => selector.includes(String(button.variant))) ?? null,
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function frame(src: string) {
  const win = { location: { hash: '', href: `https://swarm.example.org${src}` } };
  const el = {
    getAttribute: () => src, contentWindow: win, contentDocument: { readyState: 'complete' },
    addEventListener: vi.fn(),
  };
  frames.push(el);
  return win;
}

describe('page switches', () => {
  it('opens the package page at a version overview with the comparison open', async () => {
    const host = await import('../hostAdapter');
    const win = frame('/api/application-plugins/kb-onto/assets/manager/index.html');
    host.openPackagePage({ package_id: 'pkg 1', version: '1.3.0', tab: 'ov', diff: true });
    expect(events[0]).toEqual({ type: 'jiuwen:nav', detail: 'app:kb-onto' });
    expect(win.location.hash).toBe('#/packages/pkg%201?ver=1.3.0&diff=1');
    host.openPackagePage({ package_id: 'p', tab: 'ds', sel: '补水泵' });
    expect(win.location.hash).toBe(`#/packages/p?tab=ds&sel=${encodeURIComponent('补水泵')}`);
  });

  it('waits for the frame to show and leaves other frames alone', async () => {
    const host = await import('../hostAdapter');
    const other = frame('/api/application-plugins/kb-manager/assets/index.html');
    host.openPackageRoute('#/packages');
    expect(other.location.hash).toBe('');
    const late = frame('/api/application-plugins/kb-onto/assets/manager/index.html');
    vi.advanceTimersByTime(60);
    expect(late.location.hash).toBe('#/packages');
  });

  it('asks the host for the connector tab and clicks it when the host does not switch', async () => {
    const host = await import('../hostAdapter');
    const click = vi.fn();
    buttons.push({ variant: 'plugin:kb-onto-datasource', getAttribute: () => 'false', classList: { contains: () => false }, click });
    host.openConnectorTab('kb-onto-datasource');
    expect(events.map((e) => e.type)).toEqual(['jiuwen:nav', 'jiuwenswarm:connector-market:open-tab',
      'jiuwenswarm:connector-market:open-tab']);
    expect(events[1].detail).toEqual({ key: 'kb-onto-datasource' });
    vi.advanceTimersByTime(150);
    expect(click).toHaveBeenCalledTimes(1);
  });

  it('does not click a tab the host already switched to', async () => {
    const host = await import('../hostAdapter');
    const click = vi.fn();
    buttons.push({ variant: 'plugin:kb-onto-datasource', getAttribute: () => 'true', classList: { contains: () => true }, click });
    host.openConnectorTab('kb-onto-datasource');
    vi.advanceTimersByTime(150);
    expect(click).not.toHaveBeenCalled();
  });
});

describe('composer text', () => {
  it('goes into the session draft and the event that refreshes an open composer', async () => {
    const host = await import('../hostAdapter');
    const { useChatStore } = await import('@/stores/chatStore');
    host.fillComposer('web_1', '补出处');
    host.fillComposer(null, '新会话');
    expect((useChatStore.getState() as unknown as { inputs: Record<string, string> }).inputs).toMatchObject({ web_1: '补出处', new: '新会话' });
    expect(events.filter((e) => e.type === 'chat-input-sync').map((e) => e.detail)).toEqual([
      { sessionId: 'web_1', value: '补出处' }, { sessionId: 'new', value: '新会话' },
    ]);
  });
});

describe('leaving the task page', () => {
  let observed: Array<{ callback: () => void; disconnected: boolean }> = [];
  let page: object | null = null;

  beforeEach(() => {
    observed = [];
    page = {};
    vi.stubGlobal('MutationObserver', class {
      entry: { callback: () => void; disconnected: boolean };
      constructor(callback: () => void) { this.entry = { callback, disconnected: false }; observed.push(this.entry); }
      observe() { return undefined; }
      disconnect() { this.entry.disconnected = true; }
    });
    vi.stubGlobal('document', { body: {}, querySelector: (selector: string) => (selector === '.chat-layout' ? page : null) });
  });

  it('tells once the conversation is gone, not while it shows', async () => {
    const host = await import('../hostAdapter');
    const left = vi.fn();
    host.whenTaskPageLeft(left);
    observed[0].callback(); // the drawer itself or the answer changed: still on the task page
    expect(left).not.toHaveBeenCalled();
    page = null; // another page of the navigation
    observed[0].callback();
    expect(left).toHaveBeenCalledTimes(1);
    expect(observed[0].disconnected).toBe(true);
  });

  it('watches nothing where the task page is not laid out as expected', async () => {
    const host = await import('../hostAdapter');
    page = null;
    const stop = host.whenTaskPageLeft(vi.fn());
    expect(observed).toEqual([]);
    stop();
  });
});


describe('execution engine identity', () => {
  it('keeps the DeepAnalyze switch selected when a native expert is attached', async () => {
    const host = await import('../hostAdapter');
    const { useSessionStore } = await import('@/stores/sessionStore');
    useSessionStore.getState().setMode('session_demo', 'agent');
    useSessionStore.getState().setAgentSelectionIntent('session_demo', {
      kind: 'select', id: 'expert_demo', runtimeTemplateId: 'deepanalyze',
    });
    expect(host.executionTemplateName(useSessionStore.getState().runtimes.session_demo)).toBe('deepanalyze');
    useSessionStore.getState().setAgentSelectionIntent('session_demo', { kind: 'clear' });
    expect(host.executionTemplateName(useSessionStore.getState().runtimes.session_demo)).toBeNull();
  });
});
