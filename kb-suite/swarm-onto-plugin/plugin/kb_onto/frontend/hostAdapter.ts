// Host integration except for the agent catalog in agents.ts. Everything else in the plugin goes through these functions,
// so a host change is fixed here. Swarm compiles this file with its own aliases ('@' = its src/); the
// standalone type check maps '@' to the stubs in types/host.
import { useSessionStore } from '@/stores/sessionStore';
import { useChatStore } from '@/stores/chatStore';
import { webRequest } from '@/services/webClient';
import { NEW_CONVERSATION_ID } from '@/multi-session/state/newConversationLifecycle';

export const NEW_SESSION_ID = NEW_CONVERSATION_ID;
export const NAV_KEY = 'app:kb-onto';
export const KB_NAV_KEY = 'app:kb-manager';
const CONNECTOR_NAV_KEY = 'connectorMarket';
export const ASSET_BASE = '/api/application-plugins/kb-onto/assets/';
export const KB_ASSET_BASE = '/api/application-plugins/kb-manager/assets/';
// the host keeps its login session here; plugin sockets pass it like the host's own /ws does
const AUTH_SESSION_KEY = 'jiuwenswarm.auth.sessionId';
const NEW_SESSION_BUTTON = '[data-testid="session-sidebar-new-session-button"]';
const PLUGIN_FRAME = 'iframe.application-plugin-frame';
// the task page's conversation layout; Swarm unmounts it when another page of its left-hand navigation shows
const TASK_PAGE = '.chat-layout';
const CONNECTOR_TAB = (key: string) => `button[data-testid="connector-market-tab"][data-variant="plugin:${key}"]`;
const CONNECTOR_TAB_EVENT = 'jiuwenswarm:connector-market:open-tab';
const WAIT_MS = 4000;

export interface HostError extends Error {
  code?: string;
  payload?: unknown;
}

/** One plugin RPC on the host's /ws; resolves with the payload, rejects with the host's error. */
export function pluginRequest<T>(method: string, params: Record<string, unknown>): Promise<T> {
  return webRequest<T>(method, params, { timeoutMs: 70_000 });
}

/** Execution engine of the current expert selection; attaching a persona keeps its engine. */
export function executionTemplateName(runtime: {
  mode: string; agentSelectionIntent: { kind: string; id?: string; runtimeTemplateId?: string };
} | undefined): string | null {
  if (!runtime || runtime.mode !== 'agent') return null;
  const intent = runtime.agentSelectionIntent;
  return intent.kind === 'select' ? intent.runtimeTemplateId || intent.id || null : null;
}

/** The execution engine chosen for the task; null is Jiuwen. */
export function useChosenTemplate(sessionId: string | undefined): string | null {
  return useSessionStore((state) => executionTemplateName(state.runtimes[sessionId || NEW_CONVERSATION_ID]));
}

export function activeSessionId(): string | null {
  const id = useChatStore.getState().activeSessionId;
  return id && id !== NEW_CONVERSATION_ID ? id : null;
}

/** Start a new conversation the way the sidebar's "new task" does; falls back to the /chat/new route. */
function startNewConversation(): void {
  const button = document.querySelector<HTMLElement>(NEW_SESSION_BUTTON);
  if (button) {
    button.click();
    return;
  }
  window.history.pushState(null, '', '/chat/new');
  window.dispatchEvent(new PopStateEvent('popstate'));
}

/**
 * Choose an agent for the conversation being written. A conversation that has messages keeps its agent
 * (Swarm binds a third-party expert for good), so choosing then starts a new conversation.
 */
export function chooseAgent(sessionId: string | undefined, hasHistory: boolean, template: string | null): void {
  let target = sessionId || NEW_CONVERSATION_ID;
  if (hasHistory) {
    startNewConversation();
    target = NEW_CONVERSATION_ID;
  }
  const store = useSessionStore.getState();
  if (template) {
    store.setMode(target, 'agent');
    store.setAgentSelectionIntent(target, { kind: 'select', id: template });
  } else {
    store.setAgentSelectionIntent(target, { kind: 'clear' });
  }
}

/** Switch Swarm's left-hand navigation (the host keeps it in React state; this event is its own way in). */
export function openNav(navKey: string): void {
  window.dispatchEvent(new CustomEvent('jiuwen:nav', { detail: navKey }));
}

/** The application-plugin frame whose address starts with `assetBase`, once the page shows it. */
export function pluginFrame(assetBase: string): HTMLIFrameElement | null {
  for (const frame of document.querySelectorAll<HTMLIFrameElement>(PLUGIN_FRAME)) {
    if ((frame.getAttribute('src') || '').startsWith(assetBase)) return frame;
  }
  return null;
}

/** Whether a message came from one of this plugin's frames (the 本体包 page or the 数据源 tab). */
export function fromPluginFrame(source: MessageEventSource | null): boolean {
  if (!source) return false;
  for (const frame of document.querySelectorAll<HTMLIFrameElement>('iframe')) {
    if (frame.contentWindow === source && (frame.getAttribute('src') || '').startsWith(ASSET_BASE)) return true;
  }
  return false;
}

/**
 * Calls `left` once the task page is no longer shown (another page of the left-hand navigation was picked, by the
 * user or by a page switch). Watches only while the task page is there to begin with, so a host that lays it out
 * differently never closes anything. Returns the remover.
 */
export function whenTaskPageLeft(left: () => void): () => void {
  if (typeof MutationObserver === 'undefined' || !document.querySelector(TASK_PAGE)) return () => undefined;
  const observer = new MutationObserver(() => {
    if (document.querySelector(TASK_PAGE)) return;
    observer.disconnect();
    left();
  });
  observer.observe(document.body, { childList: true, subtree: true });
  return () => observer.disconnect();
}

/** Calls `found` with the first element matching `find()` within a few seconds of a page switch. */
export function whenPresent<T>(find: () => T | null, found: (value: T) => void): void {
  const until = Date.now() + WAIT_MS;
  const look = () => {
    const value = find();
    if (value) found(value);
    else if (Date.now() < until) window.setTimeout(look, 50);
  };
  look();
}

/** Set a same-origin frame's hash route once it has loaded (the apps follow hashchange). */
export function routeFrame(frame: HTMLIFrameElement, hash: string): void {
  const apply = () => {
    try {
      const win = frame.contentWindow;
      if (win && win.location.hash !== hash) win.location.hash = hash;
    } catch {
      // not same-origin: leave the frame as it is
    }
  };
  let ready = false;
  try {
    ready = frame.contentDocument?.readyState === 'complete' && frame.contentWindow?.location.href !== 'about:blank';
  } catch {
    ready = false;
  }
  if (ready) apply();
  else frame.addEventListener('load', apply, { once: true });
}

/** The 本体包 page at a hash route of the manager app (`#/packages/<pid>?ver=&tab=&sel=`). */
export function openPackageRoute(hash: string): void {
  openNav(NAV_KEY);
  whenPresent(() => pluginFrame(`${ASSET_BASE}manager/`), (frame) => routeFrame(frame, hash));
}

export interface PackageTarget {
  package_id?: string;
  version?: string;
  tab?: string;
  sel?: string;
  /** open the overview's version-by-version comparison */
  diff?: boolean;
}

/** The 本体包 page at a package, version and tab. */
export function openPackagePage(target?: PackageTarget): void {
  if (!target?.package_id) {
    openPackageRoute(target?.tab === 'ds' ? '#/packages?tab=ds' : '#/packages');
    return;
  }
  const query = new URLSearchParams();
  if (target.version) query.set('ver', target.version);
  if (target.tab && target.tab !== 'ov') query.set('tab', target.tab);
  if (target.sel) query.set('sel', target.sel);
  if (target.diff) query.set('diff', '1');
  const qs = query.toString();
  openPackageRoute(`#/packages/${encodeURIComponent(target.package_id)}${qs ? `?${qs}` : ''}`);
}

function tabActive(button: HTMLElement): boolean {
  return button.getAttribute('aria-selected') === 'true' || button.classList.contains('is-active');
}

/**
 * 扩展 › 连接器广场, on a tab a plugin added: the host's open-tab event, sent again once the page shows (it may
 * mount after the switch); a host without the event gets its tab button clicked.
 */
export function openConnectorTab(tabKey: string): void {
  const ask = () => window.dispatchEvent(new CustomEvent(CONNECTOR_TAB_EVENT, { detail: { key: tabKey } }));
  openNav(CONNECTOR_NAV_KEY);
  ask();
  whenPresent(() => document.querySelector<HTMLElement>(CONNECTOR_TAB(tabKey)), (button) => {
    if (tabActive(button)) return;
    ask();
    window.setTimeout(() => {
      if (!tabActive(button)) button.click();
    }, 100);
  });
}

/** The 知识库 page, routed to a document when it understands the route. */
export function openKbPage(hash: string): void {
  openNav(KB_NAV_KEY);
  whenPresent(() => pluginFrame(KB_ASSET_BASE), (frame) => routeFrame(frame, hash));
}

/**
 * Put text in a session's composer, the way the host puts an unsent message back: its draft in the chat store
 * (which moves with the draft when the new conversation becomes a session) and the event that refreshes an open
 * composer. No session yet is the new conversation.
 */
export function fillComposer(sessionId: string | null, text: string): void {
  const target = sessionId || NEW_CONVERSATION_ID;
  useChatStore.getState().setInputValue(target, text);
  window.dispatchEvent(new CustomEvent('chat-input-sync', { detail: { sessionId: target, value: text } }));
}

/** Start a new conversation with an expert chosen, the way the switcher does. */
export function startWithAgent(template: string): void {
  chooseAgent(undefined, true, template);
}

/** The plugin socket's address, with the host's login session like the host's own /ws. */
export function pluginSocketUrl(path: string): string {
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
  const query = new URLSearchParams();
  try {
    const session = window.localStorage.getItem(AUTH_SESSION_KEY);
    if (session) query.set('auth_session', session);
  } catch {
    // storage blocked: the cookie still identifies the browser
  }
  const qs = query.toString();
  return `${proto}://${window.location.host}${path}${qs ? `?${qs}` : ''}`;
}
