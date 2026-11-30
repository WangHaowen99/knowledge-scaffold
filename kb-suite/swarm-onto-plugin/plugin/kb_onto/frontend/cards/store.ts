// Card states (ontology-agent/v1 §6.2): fetched once per card, kept current by one event stream per run, and
// changed through card actions. Every mounted kb-card block of a card reads the same entry.
import { useEffect, useSyncExternalStore } from 'react';
import { ApiError, ask, seg } from '../api';
import { streams } from '../stream';
import { clockFor } from './timeline';
import type { CardClock } from './timeline';
import type { Card, Evidence } from './types';

export interface CardView {
  card?: Card;
  clock?: CardClock;
  error?: ApiError;
}

interface Entry {
  view: CardView;
  /** latest event data that came before the card itself was loaded */
  early?: Partial<Card>;
  loading?: Promise<void>;
  listeners: Set<() => void>;
}

interface RunFeed {
  stop: () => void;
  users: number;
  release?: number;
}

const RELEASE_AFTER_MS = 30_000;
const entries = new Map<string, Entry>();
const feeds = new Map<string, RunFeed>();

function entry(cardId: string): Entry {
  let found = entries.get(cardId);
  if (!found) {
    found = { view: {}, listeners: new Set() };
    entries.set(cardId, found);
  }
  return found;
}

function publish(found: Entry, view: CardView): void {
  found.view = view;
  for (const listener of found.listeners) listener();
}

function liveHint(card: Card, via: 'get' | 'event' | 'action'): boolean {
  if (via !== 'get') return true;
  // an answer without times is fresh only while it is still being written
  return card.type !== 'answer' || (card.state as { streaming?: boolean }).streaming === true;
}

/** A newer state of a card; older revisions are ignored. */
export function putCard(card: Card, via: 'get' | 'event' | 'action' = 'event'): void {
  const found = entry(card.card_id);
  const current = found.view.card;
  if (current && current.rev > card.rev) return;
  const clock = found.view.clock ?? clockFor(card.state, Date.now(), liveHint(card, via));
  publish(found, { card, clock });
}

function onCardEvent(data: unknown): void {
  const update = data as Partial<Card> & { card_id?: string };
  if (!update?.card_id || typeof update.rev !== 'number') return;
  const found = entry(update.card_id);
  const current = found.view.card;
  if (!current) {
    if (!found.early || (found.early.rev ?? -1) < update.rev) found.early = update;
    return;
  }
  putCard({ ...current, ...update, actions: update.actions ?? current.actions } as Card, 'event');
}

function attachRun(runId: string): () => void {
  let feed = feeds.get(runId);
  if (!feed) {
    const stop = streams().subscribe('hub', `/v1/runs/${seg(runId)}/cards/events`, {
      onEvent: (event) => {
        if (event.event === 'card') onCardEvent(event.data);
      },
    });
    feed = { stop, users: 0 };
    feeds.set(runId, feed);
  }
  const held = feed;
  window.clearTimeout(held.release);
  held.users += 1;
  return () => {
    held.users -= 1;
    if (held.users > 0) return;
    held.release = window.setTimeout(() => {
      if (held.users > 0) return;
      held.stop();
      feeds.delete(runId);
    }, RELEASE_AFTER_MS);
  };
}

function load(cardId: string): Promise<void> {
  const found = entry(cardId);
  if (found.view.card) return Promise.resolve();
  found.loading ??= ask<Card>('hub', 'GET', `/v1/cards/${seg(cardId)}`)
    .then((card) => {
      const early = found.early;
      found.early = undefined;
      putCard(early && (early.rev ?? -1) > card.rev ? ({ ...card, ...early } as Card) : card, 'get');
    })
    .catch((error: unknown) => {
      publish(found, { ...found.view, error: error instanceof ApiError ? error : new ApiError('unavailable', String(error), 503) });
    })
    .finally(() => {
      found.loading = undefined;
    });
  return found.loading;
}

/** The current view of a card, without subscribing. */
export function cardView(cardId: string): CardView {
  return entry(cardId).view;
}

/** A card by ID: loads it, follows its run, re-renders on every change. */
export function useCard(cardId: string): CardView {
  const found = entry(cardId);
  const view = useSyncExternalStore(
    (listener) => {
      found.listeners.add(listener);
      return () => found.listeners.delete(listener);
    },
    () => found.view,
  );
  useEffect(() => {
    void load(cardId);
  }, [cardId]);
  const runId = view.card?.run_id;
  useEffect(() => (runId ? attachRun(runId) : undefined), [runId]);
  return view;
}

/** Run a card action; the answer is the card's new state. */
export async function act(cardId: string, actionId: string, args?: Record<string, unknown>): Promise<void> {
  const card = await ask<Card>('hub', 'POST', `/v1/cards/${seg(cardId)}/actions/${seg(actionId)}`,
    { body: args ? { args } : {} });
  if (card?.card_id) putCard(card, 'action');
}

export function actionEnabled(card: Card | undefined, actionId: string): boolean {
  const action = card?.actions?.find((item) => item.id === actionId);
  return Boolean(action && action.enabled !== false);
}

// ---- evidence (§6.4) --------------------------------------------------------------------------------------

const evidence = new Map<string, Promise<Evidence>>();

export function loadEvidence(id: string): Promise<Evidence> {
  let found = evidence.get(id);
  if (!found) {
    found = ask<Evidence>('hub', 'GET', `/v1/evidence/${seg(id)}`);
    found.catch(() => evidence.delete(id));
    evidence.set(id, found);
  }
  return found;
}

// ---- the evidence drawer: one per page ------------------------------------------------------------------------

export interface DrawerState {
  id: string;
  at: number;
}

let drawer: DrawerState | null = null;
const drawerListeners = new Set<() => void>();

function setDrawer(next: DrawerState | null): void {
  drawer = next;
  for (const listener of drawerListeners) listener();
}

export function openEvidence(id: string): void {
  setDrawer({ id, at: Date.now() });
}

export function closeEvidence(): void {
  setDrawer(null);
}

export function useDrawer(): DrawerState | null {
  return useSyncExternalStore(
    (listener) => {
      drawerListeners.add(listener);
      return () => drawerListeners.delete(listener);
    },
    () => drawer,
  );
}

/** Test seam: forget every card, feed and drawer. */
export function resetStore(): void {
  for (const feed of feeds.values()) feed.stop();
  feeds.clear();
  entries.clear();
  evidence.clear();
  drawer = null;
}
