// Synthetic file names only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { unsupportedType } from '../src/fileTypes.ts';

test('a declared type passes, case-insensitively', () => {
  assert.equal(unsupportedType('合成报告.PDF', ['pdf', 'docx']), null);
});

test('an undeclared type or a name without extension is refused with the allowed list', () => {
  assert.equal(unsupportedType('截图.png', ['pdf', 'docx']), '不支持 .png 文件，这个知识库支持 PDF、DOCX');
  assert.match(unsupportedType('README', ['md']) ?? '', /^文件没有扩展名/);
  assert.match(unsupportedType('.hidden', ['md']) ?? '', /^文件没有扩展名/);
});

test('nothing is refused when the backend declares no types', () => {
  assert.equal(unsupportedType('任意.xyz', undefined), null);
  assert.equal(unsupportedType('任意.xyz', []), null);
});

test('a recording refused by a backend with media settings says where to switch the service on', () => {
  const types = ['pdf', 'md'];
  assert.match(unsupportedType('会议录音.MP3', types, true) ?? '', /^音频要先开启语音转写才能上传/);
  assert.match(unsupportedType('培训.mp4', types, true) ?? '', /^视频要先开启语音转写或视频理解才能上传/);
  assert.match(unsupportedType('培训.mp4', types, true) ?? '', /解析组件/);
  // other backends keep the plain refusal; a recording the backend takes passes
  assert.equal(unsupportedType('培训.mp4', types), '不支持 .mp4 文件，这个知识库支持 PDF、MD');
  assert.equal(unsupportedType('培训.mp4', [...types, 'mp4'], true), null);
  assert.match(unsupportedType('截图.png', types, true) ?? '', /^不支持 \.png 文件/);
  assert.match(unsupportedType('synthetic.png', types, true, true) ?? '', /MinerU/);
  assert.equal(unsupportedType('synthetic.png', [...types, 'png'], true, true), null);
});
