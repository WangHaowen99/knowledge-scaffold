import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileTypeSummary, stepNumber, uploadTargetLabel, uploadTypeTag } from '../src/uploadHelpers.ts';

test('declared file types are summarised by category, 等 for the rest', () => {
  const declared = ['bmp', 'csv', 'doc', 'docx', 'epub', 'htm', 'html', 'jpg', 'json', 'md', 'pdf', 'png', 'ppt', 'pptx', 'tsv', 'txt', 'xls', 'xlsx'];
  assert.equal(fileTypeSummary(declared, 200), '支持 PDF、Word、PPT、Excel、CSV、Markdown、TXT、HTML、图片 等，单个不超过 200MB');
  assert.equal(fileTypeSummary(['PDF', '.docx'], 50), '支持 PDF、Word，单个不超过 50MB');
  assert.equal(fileTypeSummary(['tsv', 'markdown'], 10), '支持 CSV、Markdown，单个不超过 10MB');
});

test('types outside every category are listed, and nothing declared keeps the default wording', () => {
  assert.equal(fileTypeSummary(['png', 'wav', 'mp4'], 20), '支持 图片、音频、视频，单个不超过 20MB');
  assert.equal(fileTypeSummary(['epub'], 20), '支持 EPUB，单个不超过 20MB');
  assert.equal(fileTypeSummary([], 200), '支持 PDF、Word、PPT、Excel、CSV、Markdown、TXT、HTML，单个不超过 200MB');
  assert.equal(fileTypeSummary(undefined, 100), '支持 PDF、Word、PPT、Excel、CSV、Markdown、TXT、HTML，单个不超过 100MB');
});

test('the upload target is the folder path, or the knowledge base at its top level', () => {
  assert.equal(uploadTargetLabel('示例库', ''), '示例库');
  assert.equal(uploadTargetLabel('示例库', '规程/一次网'), '规程 / 一次网');
  assert.equal(uploadTargetLabel('示例库', '规程'), '规程');
});

test('an uploading file is tagged by its extension', () => {
  assert.equal(uploadTypeTag('管网图.pdf'), 'PDF');
  assert.equal(uploadTypeTag('规程/操作规程.docx'), 'DOCX');
  assert.equal(uploadTypeTag('拓扑.vsdx'), 'VSDX');
  assert.equal(uploadTypeTag('README'), 'FILE');
  assert.equal(uploadTypeTag('a.b/说明'), 'FILE');
  assert.equal(uploadTypeTag('.env'), 'FILE');
});

test('stepping a number stays within its bounds', () => {
  assert.equal(stepNumber(800, 50, 100, 4000), 850);
  assert.equal(stepNumber(3990, 50, 100, 4000), 4000);
  assert.equal(stepNumber(100, -50, 100, 4000), 100);
  assert.equal(stepNumber(Number.NaN, 1, 1, 10), 2);
  assert.equal(stepNumber(Number.NaN, -10), -10);
});
