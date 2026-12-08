import { describe, expect, it } from 'vitest';
import { knowledgeBaseRefs, toggleKnowledgeRef } from '../composer/knowledgeSelection';
import type { KbRef } from '../composer/context';

const FIRST: KbRef = { kb_id: 'synthetic_kb_a', name: '示例知识库 A' };
const SECOND: KbRef = { kb_id: 'synthetic_kb_b', name: '示例知识库 B' };

describe('multiple knowledge choices', () => {
  it('retains previous knowledge choices and removes only the unchecked choice', () => {
    const original = [FIRST];
    const selected = toggleKnowledgeRef(original, SECOND);
    expect(selected).toEqual([FIRST, SECOND]);
    expect(original).toEqual([FIRST]);
    expect(toggleKnowledgeRef(selected, { ...FIRST, name: '更新后的名称' })).toEqual([SECOND]);
  });

  it('shows legacy folder selections as one knowledge base and removes all references when unchecked', () => {
    const firstFolder = { ...FIRST, folder: { path: 'example', name: 'example' } };
    const secondFolder = { ...SECOND, folder: { path: 'example', name: 'example' } };
    const selected = [FIRST, firstFolder, secondFolder];
    expect(knowledgeBaseRefs(selected)).toEqual([FIRST, SECOND]);
    expect(toggleKnowledgeRef(selected, FIRST)).toEqual([SECOND]);
    expect(selected).toEqual([FIRST, firstFolder, secondFolder]);
  });

  it('allows deselection at the limit without accepting an extra choice', () => {
    const selected = Array.from({ length: 50 }, (_, index) => ({ kb_id: `synthetic_kb_${index}`, name: `示例 ${index}` }));
    expect(toggleKnowledgeRef(selected, FIRST)).toEqual(selected);
    const reduced = toggleKnowledgeRef(selected, selected[0]);
    expect(reduced).toHaveLength(49);
    expect(toggleKnowledgeRef(reduced, FIRST)).toHaveLength(50);
  });
});
