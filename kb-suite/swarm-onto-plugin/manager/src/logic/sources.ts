// Where a package's sources lead (ontology-package/v1 §6): a provenance item to the 知识库 page at its document,
// the package's knowledge bases to a modeling conversation that has to find text in them.

import type { LineageGroup, Provenance } from '../api/types.ts';

/** The 知识库 page at a document: by ids, or by names when the material was never tied to ids (the page looks them up). */
export type KbTarget = {
  kind: 'kb';
  kb_id?: string; doc_id?: string; kb_name?: string; title?: string; folder?: string; page?: number; quote?: string;
};

export type KbRef = { kb_id: string; name: string };

const MAX_KBS = 20;
const given = (value: string | null | undefined) => (value && value.trim() ? value.trim() : undefined);

/** Null when the source is not a knowledge base document (an upload, a table) or names no knowledge base. */
export function sourceTarget(p: Provenance): KbTarget | null {
  const d = p.doc;
  if (d.kind !== 'kb') return null;
  const kbId = given(d.kb_id);
  const kbName = given(d.kb_name);
  if (!kbId && !kbName) return null;
  const target: KbTarget = { kind: 'kb', title: d.title };
  if (kbId) target.kb_id = kbId;
  if (kbName) target.kb_name = kbName;
  const docId = given(d.doc_id);
  if (docId) target.doc_id = docId;
  const folder = given(d.folder);
  if (folder) target.folder = folder;
  if (d.page != null) target.page = d.page;
  const quote = given(p.quote);
  if (quote) target.quote = quote;
  return target;
}

/** The knowledge bases a package's materials come from, each once; groups without an id cannot be chosen. */
export function packageKbs(groups: LineageGroup[] | undefined): KbRef[] {
  const out: KbRef[] = [];
  for (const g of groups ?? []) {
    const kbId = g.kind === 'kb' ? given(g.kb_id) : undefined;
    if (!kbId || out.some((kb) => kb.kb_id === kbId)) continue;
    out.push({ kb_id: kbId, name: g.name });
  }
  return out.slice(0, MAX_KBS);
}
