// Leaving this page: asking the Swarm host to switch pages.
//
// The host keeps its navigation in React state (no URL routing), so an iframe
// page cannot switch it by itself. The page posts
//   {type: 'kb-onto:navigate', id, target}
// to the parent (same origin only) and the host side of the kb-onto plugin
// answers {type: 'kb-onto:navigate:ack', id} after it switched. Without an
// answer within 500 ms the page falls back: package and connector pages open
// inside this iframe (it serves both routes), the rest shows a hint.

import type { Provenance } from './api/types.ts';
import { connectorHash, packageHash } from './logic/route.ts';
import { sourceTarget, type KbRef, type KbTarget } from './logic/sources.ts';
import { toast } from './ui/common.tsx';

export type NavTarget =
  // the task page with an agent picked, the package (and version) and knowledge bases chosen and, with `prompt`, the composer filled
  | {
      kind: 'task';
      agent: 'kb-modeling' | 'kb-consumer';
      intent: 'new' | 'ask' | 'build';
      package?: { id: string; name: string; version: string | null };
      kbs?: KbRef[];
      prompt?: string;
    }
  // the 本体包 navigation page at a hash route
  | { kind: 'package'; hash: string }
  // 扩展 › 连接器广场 › 数据源 at a hash route
  | { kind: 'connector'; hash: string }
  // the knowledge base page with a document opened at a place
  | KbTarget;

const ACK_MS = 500;
let seq = 0;

function inIframe(): boolean {
  try {
    return window.parent !== window;
  } catch {
    return true;
  }
}

function askHost(target: NavTarget): Promise<boolean> {
  if (!inIframe()) return Promise.resolve(false);
  seq += 1;
  const id = `nav_${Date.now().toString(36)}_${seq}`;
  return new Promise((resolve) => {
    const done = (ok: boolean) => {
      window.removeEventListener('message', onMsg);
      window.clearTimeout(timer);
      resolve(ok);
    };
    const onMsg = (e: MessageEvent) => {
      if (e.origin !== window.location.origin || e.source !== window.parent) return;
      const d = e.data as { type?: string; id?: string } | null;
      if (d?.type === 'kb-onto:navigate:ack' && d.id === id) done(true);
    };
    const timer = window.setTimeout(() => done(false), ACK_MS);
    window.addEventListener('message', onMsg);
    window.parent.postMessage({ type: 'kb-onto:navigate', id, target }, window.location.origin);
  });
}

const AGENT_NAME = { 'kb-modeling': '建模', 'kb-consumer': '消费' } as const;

export async function navigate(target: NavTarget): Promise<void> {
  if (await askHost(target)) return;
  if (target.kind === 'package' || target.kind === 'connector') {
    window.location.hash = target.hash;
    return;
  }
  if (target.kind === 'task') {
    const pkg = target.package ? `，再选本体包「${target.package.name}」` : '';
    toast(`到「任务」选「${AGENT_NAME[target.agent]}」${pkg}`);
    return;
  }
  toast(`到「知识库」打开 ${target.title ?? '原文'}${target.page ? ` 第 ${target.page} 页` : ''}`);
}

/** The 知识库 page at a provenance item's document; a source outside the knowledge bases says so instead. */
export function openSource(p: Provenance): Promise<void> {
  const target = sourceTarget(p);
  if (target) return navigate(target);
  toast('这份资料不在知识库里');
  return Promise.resolve();
}

export function openPackage(r: Parameters<typeof packageHash>[0]): Promise<void> {
  return navigate({ kind: 'package', hash: packageHash(r) });
}

export function openConnector(r: Parameters<typeof connectorHash>[0]): Promise<void> {
  return navigate({ kind: 'connector', hash: connectorHash(r) });
}
