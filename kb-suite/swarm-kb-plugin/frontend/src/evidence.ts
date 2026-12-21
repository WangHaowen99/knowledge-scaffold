import { focusOf, matchesCitation, type Focus } from './preview';
import { rpc } from './rpc';
import type { DocumentItem, Locator } from './types';

type Evidence = {
  doc_id: string;
  kb_id?: string;
  anchor_id?: string;
  version_id?: string;
  build_id?: string;
  historical?: boolean;
  text?: string | null;
  locators?: (Locator & { line_start?: number; line_end?: number; time_start?: number })[];
};

/**
 * Where an anchored passage is: the backend's evidence (contract 9.6) when it offers it, otherwise what the
 * hit or chunk itself says (its locators and line).
 */
export async function locate(
  anchorId: string | null,
  own: { locators?: Locator[] | null; line_start?: number | null },
  withEvidence: boolean,
): Promise<Focus> {
  if (anchorId && withEvidence) {
    try {
      return focusOf(await rpc.call<Evidence>('evidence.get', { anchor_id: anchorId }));
    } catch {
      // an anchor the backend no longer knows: the hit's own position still helps
    }
  }
  return focusOf({ locators: own.locators, line_start: own.line_start });
}

/** An OJW citation must belong to the same active build as the document the reader will show. */
export async function citationFocus(doc: DocumentItem, id: string): Promise<Focus> {
  const anchor = doc.id + ':ev:' + id;
  const source = await rpc.call<Evidence>('evidence.get', { anchor_id: anchor });
  if (source.kb_id !== doc.kb_id || source.doc_id !== doc.id || source.anchor_id !== anchor) {
    throw new Error('出处已失效或无权访问');
  }
  const { version_id: version, build_id: build } = source;
  if (source.historical !== false || !version || !build) throw new Error('出处版本已变化，请重新检索');
  const citation = { kb: source.kb_id, doc: source.doc_id, version, build };
  if (!matchesCitation(doc, citation)) throw new Error('出处版本已变化，请重新检索');
  return { ...focusOf(source), citation };
}
