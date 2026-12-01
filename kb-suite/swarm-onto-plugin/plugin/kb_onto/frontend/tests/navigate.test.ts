// Page switches asked by the plugin's frames: only same-origin messages from its own frames, each target mapped
// to the right host page, an answer only for what was done.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const host = {
  fromPluginFrame: vi.fn(() => true),
  openConnectorTab: vi.fn(),
  openKbPage: vi.fn(),
  openPackageRoute: vi.fn(),
  startWithAgent: vi.fn(),
  fillComposer: vi.fn(),
  activeSessionId: vi.fn(() => null),
  ASSET_BASE: '/api/application-plugins/kb-onto/assets/',
};
vi.mock('../hostAdapter', () => host);
vi.mock('@/services/webClient', () => ({ webRequest: vi.fn() }));

const listeners: Array<(event: unknown) => void> = [];
const events: string[] = [];
vi.stubGlobal('window', {
  location: { origin: 'https://swarm.example.org' },
  addEventListener: (type: string, fn: (event: unknown) => void) => { if (type === 'message') listeners.push(fn); },
  removeEventListener: () => undefined,
  dispatchEvent: (event: { type: string }) => { events.push(event.type); return true; },
});
vi.stubGlobal('CustomEvent', class { constructor(public type: string) {} });

const nav = await import('../navigate');
const context = await import('../composer/context');

beforeEach(() => {
  for (const fn of Object.values(host)) if (typeof fn === 'function') (fn as ReturnType<typeof vi.fn>).mockClear();
  host.fromPluginFrame.mockReturnValue(true);
  context.resetContexts();
});

describe('targets', () => {
  it('opens a task with the agent, then hands the package to the new conversation', () => {
    expect(nav.navigateTo({ kind: 'task', agent: 'kb-consumer', intent: 'ask', package: { id: 'pkg_1', name: '包', version: '1.3.0' } })).toBe(true);
    expect(host.startWithAgent).toHaveBeenCalledWith('kb-consumer');
    expect(context.takePendingStart('consume')).toEqual({ package: { id: 'pkg_1', name: '包', version: '1.3.0' }, prompt: undefined });
    expect(nav.navigateTo({ kind: 'task', agent: 'kb-modeling', intent: 'new' })).toBe(true);
    expect(context.takePendingStart('model')).toBeNull();
    expect(nav.navigateTo({ kind: 'task', agent: 'someone-else' })).toBe(false);
  });

  it('hands over text for the composer with the package', () => {
    const prompt = '给对象「运行班组」（objects/运行班组.md）补出处';
    expect(nav.navigateTo({ kind: 'task', agent: 'kb-modeling', intent: 'build', package: { id: 'pkg_1', version: '1.4.0' }, prompt: `  ${prompt} ` })).toBe(true);
    expect(context.takePendingStart('model')).toEqual({ package: { id: 'pkg_1', version: '1.4.0' }, prompt });
    nav.navigateTo({ kind: 'task', agent: 'kb-modeling', prompt: 'x'.repeat(5000) });
    expect(context.takePendingStart('model')?.prompt?.length).toBe(2000);
  });

  it('hands over the knowledge bases for the conversation, each once and well-formed', () => {
    expect(nav.navigateTo({
      kind: 'task', agent: 'kb-modeling', intent: 'build', package: { id: 'pkg_1', version: '1.3.0' }, prompt: '补出处',
      kbs: [{ kb_id: 'kb_ops', name: '换热站运维知识库' }, { kb_id: 'kb_ops', name: '重复' }, { kb_id: 'kb_dev' },
        { name: '没有 id' } as never, null as never, { kb_id: 42 } as never],
    })).toBe(true);
    expect(context.takePendingStart('model')).toEqual({
      package: { id: 'pkg_1', version: '1.3.0' }, prompt: '补出处',
      kbs: [{ kb_id: 'kb_ops', name: '换热站运维知识库' }, { kb_id: 'kb_dev', name: 'kb_dev' }],
    });
    nav.navigateTo({ kind: 'task', agent: 'kb-modeling', package: { id: 'pkg_1' }, kbs: 'kb_ops' as never });
    expect(context.takePendingStart('model')).toEqual({ package: { id: 'pkg_1' } });
  });

  it('routes the package page and the connector tab by hash, refusing other hashes', () => {
    expect(nav.navigateTo({ kind: 'package', hash: '#/packages/pkg_1?ver=1.3.0&tab=ds' })).toBe(true);
    expect(host.openPackageRoute).toHaveBeenCalledWith('#/packages/pkg_1?ver=1.3.0&tab=ds');
    expect(nav.navigateTo({ kind: 'connector', hash: '#/connectors/new?type=neo4j' })).toBe(true);
    expect(host.openConnectorTab).toHaveBeenCalledWith('kb-onto-datasource');
    expect(events).toContain('kb-onto:connector-route');
    expect(nav.navigateTo({ kind: 'package', hash: 'javascript:alert(1)' })).toBe(false);
    expect(nav.navigateTo({ kind: 'connector', hash: '#/packages' })).toBe(false);
  });

  it('opens the knowledge base page at a document', () => {
    expect(nav.kbHash({ kb_id: 'kb 1', doc_id: 'd/1', page: 12, quote: ' 偏差超过 5% ' })).toBe(
      '#/kbs/kb%201/docs/d%2F1?page=12&text=%E5%81%8F%E5%B7%AE%E8%B6%85%E8%BF%87+5%25',
    );
    expect(nav.kbHash({ doc_id: 'd1' })).toBe('');
    expect(nav.navigateTo({ kind: 'kb', kb_id: 'kb1', doc_id: 'd1', page: 3 })).toBe(true);
    expect(host.openKbPage).toHaveBeenCalledWith('#/kbs/kb1/docs/d1?page=3');
  });

  // A provenance item whose material was never tied to ids (a seeded package's PDF) has only names. It used to
  // give an empty hash: the 知识库 page opened on its list. The 知识库 page's route test parses this same string.
  it('opens a document known only by names, for the 知识库 page to look up', () => {
    const target = {
      kind: 'kb' as const, kb_id: null, doc_id: null, kb_name: '换热站运维知识库', title: '一次网运行调度规程（2025 修订）.pdf',
      folder: '运行规程/一次网', page: 12, quote: '失水率',
    };
    const hash = '#/kbs?kb_name=%E6%8D%A2%E7%83%AD%E7%AB%99%E8%BF%90%E7%BB%B4%E7%9F%A5%E8%AF%86%E5%BA%93'
      + '&title=%E4%B8%80%E6%AC%A1%E7%BD%91%E8%BF%90%E8%A1%8C%E8%B0%83%E5%BA%A6%E8%A7%84%E7%A8%8B%EF%BC%882025+%E4%BF%AE%E8%AE%A2%EF%BC%89.pdf'
      + '&folder=%E8%BF%90%E8%A1%8C%E8%A7%84%E7%A8%8B%2F%E4%B8%80%E6%AC%A1%E7%BD%91&page=12&text=%E5%A4%B1%E6%B0%B4%E7%8E%87';
    expect(nav.kbHash(target)).toBe(hash);
    expect(nav.navigateTo(target)).toBe(true);
    expect(host.openKbPage).toHaveBeenCalledWith(hash);
    // a knowledge base id without a document id: the title is looked up in that knowledge base
    expect(nav.kbHash({ kb_id: 'kb1', title: 'a.pdf', page: 2 })).toBe('#/kbs/kb1?title=a.pdf&page=2');
    // ids win over names; a knowledge base alone carries no place
    expect(nav.kbHash({ kb_id: 'kb1', doc_id: 'd1', kb_name: '库', title: 'a.pdf' })).toBe('#/kbs/kb1/docs/d1');
    expect(nav.kbHash({ kb_id: 'kb1', page: 3 })).toBe('#/kbs/kb1');
    expect(nav.kbHash({ title: 'a.pdf', page: 3 })).toBe('');
  });
});

describe('messages', () => {
  const source = () => ({ postMessage: vi.fn() });
  const send = (data: unknown, origin = 'https://swarm.example.org') => {
    const from = source();
    nav.listenForNavigation();
    listeners.at(-1)?.({ origin, source: from, data });
    return from;
  };

  it('answers a frame of this plugin after switching', () => {
    const from = send({ type: 'kb-onto:navigate', id: 'nav_1', target: { kind: 'package', hash: '#/packages' } });
    expect(from.postMessage).toHaveBeenCalledWith({ type: 'kb-onto:navigate:ack', id: 'nav_1' }, 'https://swarm.example.org');
  });

  it('ignores other origins, other frames, other messages and unknown targets', () => {
    expect(send({ type: 'kb-onto:navigate', id: 'a', target: { kind: 'package', hash: '#/packages' } }, 'https://evil.example.com')
      .postMessage).not.toHaveBeenCalled();
    host.fromPluginFrame.mockReturnValue(false);
    expect(send({ type: 'kb-onto:navigate', id: 'b', target: { kind: 'package', hash: '#/packages' } }).postMessage).not.toHaveBeenCalled();
    host.fromPluginFrame.mockReturnValue(true);
    expect(send({ type: 'other', id: 'c' }).postMessage).not.toHaveBeenCalled();
    expect(send({ type: 'kb-onto:navigate', id: 'd', target: { kind: 'nowhere' } }).postMessage).not.toHaveBeenCalled();
    expect(host.openPackageRoute).not.toHaveBeenCalled();
  });
});
