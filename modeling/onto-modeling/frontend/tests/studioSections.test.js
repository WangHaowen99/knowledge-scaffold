import assert from 'node:assert/strict';
import test from 'node:test';
import { formFromEntry, summarizeFormChanges } from '../src/pages/studio/studioModel.js';

// All entries and source references below are synthetic.
for (const level of [1, 2]) {
  test(`rule sections at heading level ${level} remain visible and unchanged`, () => {
    const entry = {
      kind: 'rule', name: 'rule_demo', key: 'rule_demo', description: '合成规则',
      sections: [
        { level, title: '规则描述', content_md: '合成规则\n\n补充说明' },
        { level, title: '约束表达', content_md: 'value > 0' },
        { level, title: '来源', content_md: 'research/source_demo.md#rule_demo' },
        { level, title: '原始资料来源', content_md: 'resource/others/source_demo.md#L2' },
        { level, title: '例外情况', content_md: '' },
      ],
    };
    const form = formFromEntry(entry);
    assert.deepEqual(Object.keys(form.sections), entry.sections.map((section) => section.title));
    assert.equal(form.sections['原始资料来源'], entry.sections[3].content_md);
    assert.deepEqual(summarizeFormChanges(entry, form), []);
    assert.deepEqual(summarizeFormChanges(entry, {
      ...form, sections: { ...form.sections, 来源: 'research/revised_demo.md#rule_demo' },
    }), ['修改「来源」']);
  });
}

test('old drafts gain missing sections while keeping edits and explicit empty content', () => {
  const entry = { kind: 'rule', key: 'rule_demo', name: 'rule_demo', description: '合成规则',
    sections: [{ level: 1, title: '来源', content_md: '合成来源' },
      { level: 1, title: '原始资料来源', content_md: 'resource/others/source_demo.md#L2' }] };
  const form = formFromEntry(entry, { description: '草稿说明', sections: { 来源: '' } });
  assert.equal(form.description, '草稿说明');
  assert.equal(form.sections['来源'], '');
  assert.equal(form.sections['原始资料来源'], entry.sections[1].content_md);
  assert.deepEqual(summarizeFormChanges(entry, { ...formFromEntry(entry), sections: {} }), []);
  assert.deepEqual(summarizeFormChanges(entry, form), ['修改描述', '修改「来源」']);
});
