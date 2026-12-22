import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const entryCss = readFileSync(new URL('../src/styles/entry.css', import.meta.url), 'utf8');
const projectsPage = readFileSync(new URL('../src/pages/projects/ProjectsPage.jsx', import.meta.url), 'utf8');

function ruleBody(css, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = css.match(new RegExp(`(^|\\n)${escaped}\\{([^}]*)\\}`));
  assert.ok(match, `expected CSS rule for ${selector}`);
  return match[2];
}

test('项目列表网格使用等宽轨道、等高行且允许卡片收缩', () => {
  const grid = ruleBody(entryCss, '.en-pg');
  assert.match(grid, /display:grid/);
  assert.match(grid, /grid-template-columns:repeat\(3,minmax\(0,1fr\)\)/);
  assert.match(grid, /grid-auto-rows:1fr/);

  const gridChildren = ruleBody(entryCss, '.en-pg>*');
  assert.match(gridChildren, /min-width:0/);
});

test('项目卡片与新建占位卡充满单元格高度且底栏固定贴底', () => {
  const card = ruleBody(entryCss, '.en-pc');
  assert.match(card, /display:flex/);
  assert.match(card, /flex-direction:column/);
  assert.match(card, /height:100%/);
  assert.match(card, /overflow-wrap:anywhere/);

  const body = ruleBody(entryCss, '.en-pc .en-pc-body');
  assert.match(body, /flex:1/);
  assert.match(body, /min-width:0/);

  const footer = ruleBody(entryCss, '.en-pc .ft');
  assert.match(footer, /margin-top:auto/);

  const ghost = ruleBody(entryCss, '.en-ghost');
  assert.match(ghost, /height:100%/);
  assert.doesNotMatch(ghost, /min-height:220px/);
});

test('项目卡片文本区域具备省略或折行约束，长名称、行业和描述不撑破卡片', () => {
  const goal = ruleBody(entryCss, '.en-pc .goal');
  assert.match(goal, /height:40px/);
  assert.match(goal, /overflow:hidden/);
  assert.match(goal, /-webkit-line-clamp:2/);
  assert.match(goal, /overflow-wrap:anywhere/);

  assert.match(projectsPage, /<h3 className="ell" title=\{p\.name\}>\{p\.name\}<\/h3>/);
  assert.match(projectsPage, /<div className="xs muted ell" title=\{p\.industry_label \|\| undefined\}>/);
  assert.match(projectsPage, /<div className="en-pc-body">/);
});
