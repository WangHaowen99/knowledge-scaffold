import type { KbRef } from './context';

export function knowledgeBaseRefs(selected: KbRef[]): KbRef[] {
  const references = new Map<string, KbRef>();
  for (const item of selected) {
    references.set(item.kb_id, { kb_id: item.kb_id, name: item.name });
  }
  return [...references.values()];
}

export function toggleKnowledgeRef(selected: KbRef[], reference: KbRef): KbRef[] {
  const references = knowledgeBaseRefs(selected);
  if (references.some((item) => item.kb_id === reference.kb_id)) {
    return references.filter((item) => item.kb_id !== reference.kb_id);
  }
  if (references.length >= 50) return references;
  return [...references, { kb_id: reference.kb_id, name: reference.name }];
}
