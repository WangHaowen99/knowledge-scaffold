// The page's address `#/kbs/<kb>[/docs/<doc>][?page=&text=]`: other plugins' pages (the 本体包 page's lineage and
// graph) set it to open a document where a passage is. Hashes it does not know are left alone.
import type { Focus } from './preview';

export interface KbRoute {
  kb: string;
  doc?: string;
  /** where in the document: a page and/or the passage itself */
  focus?: Focus;
}

const ROUTE = /^#\/kbs\/([^/?]+)(?:\/docs\/([^/?]+))?\/?(?:\?(.*))?$/;

export function parseKbRoute(hash: string): KbRoute | null {
  const match = ROUTE.exec(hash);
  if (!match) return null;
  let kb: string;
  let doc: string | undefined;
  try {
    kb = decodeURIComponent(match[1]);
    doc = match[2] ? decodeURIComponent(match[2]) : undefined;
  } catch {
    return null;
  }
  if (!kb) return null;
  if (!doc) return { kb };
  const query = new URLSearchParams(match[3] ?? '');
  const focus: Focus = {};
  const page = Number(query.get('page'));
  if (Number.isInteger(page) && page > 0) focus.page = page;
  const text = query.get('text')?.trim();
  if (text) focus.text = text;
  return Object.keys(focus).length ? { kb, doc, focus } : { kb, doc };
}
