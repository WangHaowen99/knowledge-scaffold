import assert from 'node:assert/strict';
import test from 'node:test';
import { inheritedRelation, inheritanceEditing } from '../src/pages/studio/inheritanceEditing.js';

test('extension operations, rules and metrics expose no editing actions', () => {
  for (const kind of ['operation', 'rule', 'metric', 'script']) {
    const entry = { kind, base_protection: { readonly: true, attributes: [], relations: [] } };
    assert.equal(inheritanceEditing(entry).wholeEntryReadonly, true);
    assert.equal(inheritanceEditing(entry).rawReadonly, true);
    assert.equal(inheritedRelation(entry, { key: 'object_01' }), true);
    assert.match(inheritanceEditing(entry).notice, /不能修改关联/);
  }
});

test('extension objects still add local members while inherited relations stay protected', () => {
  const entry = { kind: 'object', base_protection: { readonly: true, relations: [['object_01','links_to','object_02']] } };
  assert.equal(inheritanceEditing(entry).wholeEntryReadonly, false);
  assert.equal(inheritanceEditing(entry).rawReadonly, true);
  assert.equal(inheritedRelation(entry, { key: 'object_02' }), true);
  assert.equal(inheritedRelation(entry, { key: 'object_03' }), false);
});

test('customization and local entries preserve editing behavior', () => {
  for (const kind of ['object', 'operation', 'rule', 'metric']) {
    for (const base_protection of [undefined, { readonly: false, relations: [] }]) {
      const entry = { kind, base_protection };
      assert.equal(inheritanceEditing(entry).wholeEntryReadonly, false);
      assert.equal(inheritanceEditing(entry).rawReadonly, false);
      assert.equal(inheritedRelation(entry, { key: 'object_01' }), false);
    }
  }
});

test('active upstream update pauses every entry including local object extensions', () => {
  for (const kind of ['object', 'operation', 'rule', 'metric']) {
    for (const base_protection of [undefined, { readonly: false }, { readonly: true }]) {
      const entry = { kind, base_protection, write_pause: { update_id: 'update_demo', target_version: '0.1.1' } };
      assert.equal(inheritanceEditing(entry).wholeEntryReadonly, true);
      assert.equal(inheritanceEditing(entry).rawReadonly, true);
      assert.match(inheritanceEditing(entry).notice, /0\.1\.1.*暂停编辑、草稿和保存/);
      assert.equal(inheritedRelation(entry, { key: 'local_item' }), true);
      assert.equal(inheritanceEditing({ ...entry, write_pause: null }).wholeEntryReadonly,
        !!base_protection?.readonly && kind !== 'object');
    }
  }
});

// Fully synthetic protection states; ambiguity is independent of customization.
test('ambiguous inherited objects are wholly readonly in extension and customization modes', () => {
  for (const readonly of [true, false]) {
    const entry = { kind: 'object', base_protection: { readonly, parse_valid: false, relations: [] } };
    const state = inheritanceEditing(entry);
    assert.equal(state.wholeEntryReadonly, true);
    assert.equal(state.rawReadonly, true);
    assert.equal(inheritedRelation(entry, { key: 'local_item' }), true);
    assert.match(state.notice, /无法唯一识别继承成员，当前条目只读/);
    assert.doesNotMatch(state.notice, /可以新增|可修改/);
    assert.match(inheritanceEditing({ ...entry, write_pause: { target_version: '0.1.1' } }).notice,
      /暂停编辑、草稿和保存/);
  }
});

test('valid and legacy protection responses preserve local object extensions', () => {
  for (const parse_valid of [true, undefined]) {
    for (const readonly of [true, false]) {
      const entry = { kind: 'object', base_protection: { readonly, parse_valid, relations: [] } };
      assert.equal(inheritanceEditing(entry).wholeEntryReadonly, false);
      assert.equal(inheritanceEditing(entry).rawReadonly, readonly);
      assert.equal(inheritedRelation(entry, { key: 'local_item' }), false);
    }
  }
});
