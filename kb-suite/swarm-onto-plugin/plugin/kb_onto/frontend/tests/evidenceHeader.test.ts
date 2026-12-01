import { describe, expect, it } from 'vitest';
import { headerParts } from '../drawer/EvidenceDrawer';

describe('the source page running head', () => {
  it('shows the document then its chapter, as onto-hub sends them', () => {
    expect(headerParts({ title: '一次网运行调度规程（2025 修订）', section: '第四章　失水与补水' }))
      .toEqual(['一次网运行调度规程（2025 修订）', '第四章　失水与补水']);
    expect(headerParts({ title: '失水补水管理规定', section: '' })).toEqual(['失水补水管理规定']);
    expect(headerParts(undefined)).toEqual([]);
  });
});
