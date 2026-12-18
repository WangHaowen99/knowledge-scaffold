// The page's address: other plugins' pages (the 本体包 page's lineage and graph) set it to open a document where a
// passage is. Hashes it does not know are left alone.
//   #/kbs/<kb>[/docs/<doc>][?page=&text=]                 by id
//   #/kbs/<kb>?title=&folder=[&page=&text=]                a document known by its title only
//   #/kbs?kb_name=[&title=&folder=][&page=&text=]          a knowledge base known by its name only
// Names are what a provenance item carries when its material was never tied to a document id (seeded packages);
// the page looks them up in its own lists.
import type { Focus } from './preview';

export interface KbRoute {
  /** the knowledge base's id, or its name when the id is not known */
  kb?: string;
  kbName?: string;
  /** the document's id, or its title (and folder, to tell same-titled ones apart) when the id is not known */
  doc?: string;
  title?: string;
  folder?: string;
  /** Opaque evidence identifier, never a passage or access credential. */
  evidence?: string;
  /** where in the document: a page and/or the passage itself */
  focus?: Focus;
}

const ROUTE = /^#\/kbs(?:\/([^/?]+)(?:\/docs\/([^/?]+))?)?\/?(?:\?(.*))?$/;

export function parseKbRoute(hash: string): KbRoute | null {
  const match = ROUTE.exec(hash);
  if (!match) return null;
  let kb: string | undefined;
  let doc: string | undefined;
  try {
    kb = match[1] ? decodeURIComponent(match[1]) : undefined;
    doc = match[2] ? decodeURIComponent(match[2]) : undefined;
  } catch {
    return null;
  }
  const query = new URLSearchParams(match[3] ?? '');
  const param = (name: string) => query.get(name)?.trim() || undefined;
  const route: KbRoute = {};
  if (kb) route.kb = kb;
  else if (param('kb_name')) route.kbName = param('kb_name');
  else return null;
  if (doc) route.doc = doc;
  else if (param('title')) {
    route.title = param('title');
    if (param('folder')) route.folder = param('folder');
  } else return route;
  if (query.has('evidence')) {
    const id = query.get('evidence') ?? '';
    if (!kb || !doc || !/^ojw_[\w-]{1,128}$/.test(kb) || !/^ojw_[\w-]{1,128}$/.test(doc)
        || !/^[\w-]{1,128}$/.test(id) || query.getAll('evidence').length !== 1) return null;
    return { kb, doc, evidence: id };
  }
  const focus: Focus = {};
  const page = Number(query.get('page'));
  if (Number.isInteger(page) && page > 0) focus.page = page;
  const text = param('text');
  if (text) focus.text = text;
  if (Object.keys(focus).length) route.focus = focus;
  return route;
}

export interface KbName {
  id: string;
  name: string;
}

export interface DocName {
  id: string;
  title: string;
  file_name?: string | null;
  folder_path?: string | null;
}

/** Where a route leads once ids are known; `kb` missing when no knowledge base matches, `doc` when no document does. */
export interface Arrival {
  kb?: string;
  doc?: string;
  focus?: Focus;
}

const EXT = /\.[a-z0-9]{1,8}$/i;
// a title written by hand or by a tool may differ in width, spacing or an underscore for a space
const loose = (name: string) => name.normalize('NFKC').replace(/[\s_]+/g, '').toLowerCase();
const trimSlashes = (path: string | null | undefined) => (path ?? '').replace(/^\/+|\/+$/g, '');

function sameName(doc: DocName, title: string): boolean {
  const want = loose(title);
  if (loose(doc.title) === want || (doc.file_name && loose(doc.file_name) === want)) return true;
  // a document titled without its extension
  return !EXT.test(doc.title) && loose(doc.title) === loose(title.replace(EXT, ''));
}

/** The document a title names: the same title (or file name) first, then the same up to width and spacing; the folder breaks ties. */
export function pickDocument(docs: DocName[], title: string, folder?: string): string | null {
  const exact = docs.filter((d) => d.title === title || d.file_name === title);
  const near = exact.length ? exact : docs.filter((d) => sameName(d, title));
  if (!near.length) return null;
  const want = trimSlashes(folder);
  return (want ? near.find((d) => trimSlashes(d.folder_path) === want) : undefined)?.id ?? near[0].id;
}

/**
 * Ids for a route. `list(kb, q)` lists a knowledge base's documents (filtered by `q` when given); a title is
 * looked up with its name as the query, then in the unfiltered list (a search may not match a title written
 * slightly differently).
 */
export async function resolveKbRoute(
  route: KbRoute,
  kbs: KbName[],
  list: (kb: string, q?: string) => Promise<DocName[]>,
): Promise<Arrival> {
  const name = route.kbName ?? '';
  const candidates = route.kb
    ? kbs.filter((k) => k.id === route.kb)
    : [...kbs.filter((k) => k.name.trim() === name), ...kbs.filter((k) => k.name.trim() !== name && loose(k.name) === loose(name))];
  if (!candidates.length) return {};
  if (route.doc) return { kb: candidates[0].id, doc: route.doc, focus: route.focus };
  if (!route.title) return { kb: candidates[0].id };
  for (const kb of candidates) {
    for (const q of [route.title.replace(EXT, ''), undefined]) {
      const found = pickDocument(await list(kb.id, q), route.title, route.folder);
      if (found) return { kb: kb.id, doc: found, focus: route.focus };
    }
  }
  return { kb: candidates[0].id };
}
