(function () {
  'use strict';
  var port, sequence = 0, pending = new Map(), queue = [], current, versions = [], notices = [], choices = {}, edits = {}, tab = 'overview', checked = false, selectionUpdate, busy = false, generation = 0;
  var $ = function (id) { return document.getElementById(id); };
  function node(tag, value, className) { var element = document.createElement(tag); if (value != null) element.textContent = value; if (className) element.className = className; return element; }
  function button(label, action, className) { var element = node('button', label, className || 'btn'); element.type = 'button'; element.addEventListener('click', function () { run(action); }); return element; }
  function call(method, params) {
    return new Promise(function (resolve, reject) {
      var id = 's' + (++sequence), message = { onto_ui: '1.2', id: id, method: method, params: params || {} };
      pending.set(id, { resolve: resolve, reject: reject });
      if (port) port.postMessage(message); else queue.push(message);
    });
  }
  window.addEventListener('message', function (event) {
    if (event.source !== window.parent || port || event.data?.event !== 'connected' || !event.ports[0]) return;
    port = event.ports[0];
    port.onmessage = function (event) { var value = event.data, task = pending.get(value.id); if (!task) return; pending.delete(value.id); if (value.ok) task.resolve(value.result); else task.reject(value.error); };
    queue.forEach(function (value) { port.postMessage(value); }); queue = [];
  });
  window.parent.postMessage({ onto_ui: '1.2', connect: true }, '*');
  function message(value) { $('message').textContent = value || ''; }
  function failure(error) {
    message(error.message || '操作失败，请重试。');
    if (['正在检查', '完整检查中'].includes($('update-badge').textContent)) { checked = false; $('update-badge').textContent = '检查失败，请重试'; $('check-result').replaceChildren(node('p', error.message || '检查失败，请重试。')); }
    if (error.code === 'update_input_changed') changed();
    if (error.code === 'update_check_failed' || Array.isArray(error.details?.findings)) {
      checked = false;
      $('update-badge').textContent = '检查未通过'; $('update-badge').className = 'badge amber';
      var findings = error.details?.findings || [];
      $('check-result').replaceChildren(node('p', '完整本体检查未通过，请修正以下内容后重新检查。'));
      findings.slice(0, 10).forEach(function (finding) {
        $('check-result').append(node('p', (finding.path ? finding.path + '：' : '') + (finding.message || finding.code || '检查未通过')));
      });
      if (findings.length > 10) $('check-result').append(node('p', '另有 ' + (findings.length - 10) + ' 项问题，请修正后重新检查。'));
    }
  }
  async function run(action) {
    if (busy) return;
    busy = true; $('inherited').setAttribute('aria-busy', 'true');
    var controls = Array.from(document.querySelectorAll('button, input, textarea, select')), original = controls.map(function (control) { return control.disabled; });
    controls.forEach(function (control) { control.disabled = true; });
    try { await action(); } catch (error) { failure(error); }
    finally { busy = false; $('inherited').removeAttribute('aria-busy'); controls.forEach(function (control, index) { if (control.isConnected) control.disabled = original[index]; }); if (current?.deps.public) renderVersions(); applyState(); }
  }
  function openPage(page, project) { return call('project.open', { page: page, ...(project ? { project_id: project } : {}) }); }
  function confirm(title, content, label, action) {
    $('confirm-title').textContent = title; $('confirm-body').replaceChildren(node('p', content)); $('confirm-error').textContent = '';
    $('confirm-accept').textContent = label;
    $('confirm-accept').onclick = function () {
      run(async function () {
        try { await action(); $('confirm').close(); }
        catch (error) { $('confirm-error').textContent = error.message || '操作失败'; throw error; }
      });
    };
    $('confirm').showModal();
  }
  function setTab(value) {
    tab = value;
    $('overview').hidden = value !== 'overview'; $('versions').hidden = value !== 'versions';
    ['overview', 'versions'].forEach(function (name) { $(name + '-tab').classList.toggle('active', name === value); if (name === value) $(name + '-tab').setAttribute('aria-current', 'page'); else $(name + '-tab').removeAttribute('aria-current'); });
  }
  function applyState() {
    if (!current) return;
    var source = current.deps.public, updating = !!current.update;
    $('empty').hidden = !!source; $('inherited').hidden = !source;
    if (!source) return;
    var level = current.protection.public, mode = level === 'readonly' ? '继承扩展' : level === 'retain' ? '继承定制' : '配置待恢复';
    $('base-version').textContent = source.version; $('base-name').textContent = current.sources?.public?.name || '公共本体';
    $('mode-label').textContent = mode; $('iteration').textContent = current.project?.version_label || '—';
    $('published').textContent = current.project?.published_version || '尚未发布';
    $('source-name').textContent = current.sources?.public?.name || '公共来源'; $('source-version').textContent = '当前采用 ' + source.version;
    $('source-mode').textContent = mode;
    $('mode-help').textContent = level === 'readonly' ? '继承定义只读，可增加本地属性、关系和条目。本地新增内容可编辑和删除。' : '允许修改继承定义，保留继承条目与成员。本地新增内容可编辑和删除。';
    $('customize').hidden = level !== 'readonly'; $('customize').disabled = updating;
    $('customized').hidden = level !== 'retain';
    $('initialize').disabled = updating || !!current.protection_error;
    $('source-open').disabled = !current.sources?.public?.id;
    $('update-panel').hidden = !updating; $('hero').classList.toggle('pause', updating);
    $('hero-title').textContent = updating ? '正在更新到公共版本 ' + current.update.target.version : '公共版本更新由本项目自主选择';
    $('hero-description').textContent = updating ? '当前仍采用 ' + source.version + '。完成或取消前，暂停其他编辑、构建和发布。' : '当前采用 ' + source.version + '。通知仅提示可更新，当前本体保持不变。';
    $('hero-action').textContent = updating ? '查看更新进度' : '查看上游版本';
    $('notice-count').textContent = notices.filter(function (item) { return !item.read; }).length || '';
    if (updating) $('update-target').textContent = source.version + ' → ' + current.update.target.version + ' · 当前内容尚未切换';
    $('complete').disabled = !checked;
    if (busy) document.querySelectorAll('button').forEach(function (control) { control.disabled = true; });
  }
  async function refresh() {
    message('正在读取场景本体与公共版本，请稍候…');
    var previousUpdate = current?.update?.update_id;
    current = await call('deps.summary');
    if (previousUpdate !== current.update?.update_id) checked = false;
    var goal = current.project?.goal;
    $('goal').textContent = goal?.trim() ? goal : '未填写建模目标';
    applyState();
    var materials = $('materials'), materialNames = current.materials || [];
    materials.replaceChildren();
    materials.hidden = !materialNames.length;
    materialNames.forEach(function (name) {
      var row = node('li', null, 'source-file'), icon = node('span', '▤', 'file-icon');
      icon.setAttribute('aria-hidden', 'true');
      row.append(icon, node('b', name));
      materials.append(row);
    });
    var materialsNote = $('materials-note');
    materialsNote.textContent = '';
    if (!current.material_count) {
      materialsNote.textContent = '暂无增量资料';
    } else if (current.material_count > materialNames.length) {
      materialsNote.textContent = '共 ' + current.material_count + ' 份资料，在资料区查看全部内容。';
    }
    materialsNote.hidden = !materialsNote.textContent;
    $('ontology-counts').replaceChildren();
    [['object', '对象'], ['rule', '规则'], ['operation', '操作']].forEach(function (item) { var box = node('div'); box.append(node('small', item[1]), node('strong', current.counts?.[item[0]] ?? '—')); $('ontology-counts').append(box); });
    $('activity').replaceChildren();
    (current.activity || []).forEach(function (item) { var li = node('li'); li.append(node('time', item.at ? new Date(item.at * 1000).toLocaleString() : item.version || ''), node('b', item.message)); $('activity').append(li); });
    if (!current.activity?.length) $('activity').append(node('li', '尚无活动记录'));
    if (!current.deps.public) { message(''); return; }
    try {
      var result = await call('deps.versions'); versions = result.items || [];
      var offset = result.next_offset;
      for (var page = 0; offset != null && page < 9; page++) { result = await call('deps.versions', { offset: offset }); versions.push(...(result.items || [])); offset = result.next_offset; }
      $('versions-note').textContent = offset != null ? '版本较多，请在来源项目查看更早版本。' : '';
    } catch (error) { $('versions-note').textContent = error.message || '暂时无法读取来源版本，当前本体保留。'; }
    try { notices = (await call('notices.list')).items || []; } catch { notices = []; }
    renderVersions(); applyState(); setTab(tab); message('');
  }
  function renderVersions() {
    $('version-rows').replaceChildren();
    var source = current.deps.public;
    $('versions-title').textContent = (current.sources?.public?.name || '公共来源') + '的发布版本';
    versions.forEach(function (item) {
      var row = node('tr'), title = node('th', item.version); title.scope = 'row';
      if (item.release_id === source.release_id) title.append(node('span', '当前采用', 'version-current'));
      var description = node('td', item.summary || item.description || item.change_summary || '查看该固定版本的发布信息');
      var state = node('td'), label = { notified: '已通知', stopped: '已停止推荐', unnotified: '未通知' }[item.recommendation] || '未通知';
      state.append(node('span', label, 'badge ' + (item.recommendation === 'notified' ? 'green' : item.recommendation === 'stopped' ? 'amber' : 'gray')));
      if (item.reason) state.append(node('p', item.reason, 'helper'));
      var actions = node('td'), choose = button('选择更新', async function () {
        confirm('更新到公共版本 ' + item.version + '？', '发起后固定使用此版本进行合并，期间暂停其他编辑、构建、回退和发布。你可以检查并处理冲突，也可以取消本次更新。', '发起更新', async function () {
          await call('deps.begin', { release_id: item.release_id }); choices = {}; edits = {}; checked = false; await refresh(); await preview();
        });
      }, 'btn small primary');
      choose.disabled = !!current.update || !item.selectable || item.release_id === source.release_id;
      actions.append(choose); row.append(title, description, state, actions); $('version-rows').append(row);
    });
  }
  function choiceValue(value) { return typeof value === 'object' ? value.action : value; }
  function display(value) { return value == null ? '不存在' : typeof value === 'string' ? value : JSON.stringify(value, null, 2); }
  function changed() { generation++; checked = false; $('complete').disabled = true; $('update-badge').textContent = '需要重新检查'; $('update-badge').className = 'badge amber'; }
  function renderConflict(conflict, index) {
    var names = { added_key: '新增条目标识冲突', added_member: '新增成员标识冲突', modified_member: '继承成员修改冲突', deleted_member: '上游删除成员', deleted_modified_or_referenced: '上游删除但本地仍在使用', modified_body: '正文修改冲突', modified: '条目修改冲突', parse_failed: '对象结构需人工核对' };
    var card = node('fieldset', null, 'conflict-card'); card.append(node('legend', names[conflict.kind] || '内容冲突'), node('p', conflict.path, 'helper'));
    var compare = node('div', null, 'compare');
    [['before', '原公共底座'], ['local', '当前场景'], ['upstream', '目标公共版本']].forEach(function (item) { var side = node('section'); side.append(node('h3', item[1]), node('pre', display(conflict[item[0]]))); compare.append(side); }); card.append(compare);
    var options = node('div', null, 'resolution-grid');
    conflict.choices.forEach(function (choice) {
      if (choice === 'manual' && conflict.candidate_truncated) return;
      var input = document.createElement('input'), label = node('label', null, 'option-row'); input.type = 'radio'; input.id = 'choice-' + index + '-' + choice; input.name = 'choice-' + index;
      input.checked = choiceValue(choices[conflict.id]) === choice;
      var labels = { upstream: '采用上游定义', local: conflict.kind.startsWith('deleted') ? '保留为本地内容' : '保留当前本地覆盖', rename: '本地项改 key，保留两份', manual: '人工编辑合并候选' };
      label.htmlFor = input.id; label.append(input, node('span', labels[choice])); options.append(label);
      input.addEventListener('change', function () { choices[conflict.id] = choice === 'rename' ? { action: 'rename', key: '' } : choice; changed(); });
      if (choice === 'rename') {
        var field = node('div', null, 'candidate-editor'), keyLabel = node('label', '新的本地 key'), keyInput = document.createElement('input'); keyInput.id = input.id + '-key'; keyInput.name = 'local_key'; keyInput.maxLength = 120; keyInput.spellcheck = false; keyInput.autocapitalize = 'none'; keyLabel.htmlFor = keyInput.id; keyInput.value = choices[conflict.id]?.key || '';
        keyInput.addEventListener('input', function () { choices[conflict.id] = { action: 'rename', key: keyInput.value }; input.checked = true; changed(); });
        field.append(keyLabel, keyInput, node('p', '将迁移本地内容中指向此条目的明确链接；同名歧义会被拦截，完成前仍需通过完整检查。', 'helper')); options.append(field);
        if (conflict.reference_changes?.length) field.append(node('p', '已调整引用：' + conflict.reference_changes.join('、'), 'helper'));
      }
      if (choice === 'manual') {
        var field = node('div', null, 'candidate-editor'), editLabel = node('label', '本文件合并候选'), area = document.createElement('textarea'), path = conflict.path.replace(/^ontology\//, ''); area.id = input.id + '-content'; area.name = 'candidate'; area.rows = 10; area.maxLength = 512000; editLabel.htmlFor = area.id; area.value = edits[path] ?? conflict.candidate;
        area.addEventListener('input', function () { edits[path] = area.value; choices[conflict.id] = 'manual'; input.checked = true; changed(); });
        input.addEventListener('change', function () { edits[path] = area.value; }); field.append(editLabel, area); options.append(field);
      }
    }); card.append(options); return card;
  }
  async function preview() {
    checked = false; message('正在拉取公共版本并检查合并候选，请稍候…');
    $('update-badge').textContent = '正在检查'; $('update-badge').className = 'badge amber';
    var revision = generation, id = current.update.update_id, selection = selectionUpdate === id ? { choices: choices, edits: edits } : {};
    var result = await call('deps.preview', { update_id: id, ...selection });
    if (revision !== generation) { message('合并选择已变化，请重新检查。'); return { conflict_count: 1, problems: [] }; }
    selectionUpdate = id;
    if (result.selection) { choices = result.selection.choices; edits = result.selection.edits; }
    $('conflicts').replaceChildren(...(result.review || result.conflicts).map(renderConflict));
    checked = !result.conflict_count && !result.problems.length;
    message(checked ? '合并候选检查通过。' : '合并候选需要处理，请查看检查结果。');
    $('update-badge').textContent = checked ? '候选检查通过' : '需要处理';
    $('update-badge').className = 'badge ' + (checked ? 'green' : 'amber');
    $('check-result').replaceChildren(node('p', result.conflict_count ? '还有 ' + result.conflict_count + ' 处冲突需要确认。' : checked ? '底座检查已通过。完成时将再次核对输入，并执行完整本体检查。' : '候选未通过底座检查。'));
    result.problems.slice(0, 10).forEach(function (problem) { $('check-result').append(node('p', (problem.path || '') + '：' + problem.message)); });
    applyState(); return result;
  }
  $('overview-tab').onclick = function () { setTab('overview'); }; $('versions-tab').onclick = function () { setTab('versions'); };
  $('hero-action').onclick = function () { if (current.update) $('update-panel').scrollIntoView({ block: 'start' }); else setTab('versions'); };
  $('refresh').onclick = function () { run(refresh); };
  [['settings-open', 'proj-settings'], ['materials-open', 'resources'], ['studio-open', 'studio'], ['publish-open', 'publish']].forEach(function (item) { $(item[0]).onclick = function () { run(function () { return openPage(item[1]); }); }; });
  $('source-open').onclick = function () { run(function () { return openPage('studio', current.sources.public.id); }); };
  $('customize').onclick = function () { confirm('开启场景定制？', '开启后允许本地修改继承定义，继承条目和成员仍须保留。此配置为单向切换，不能再改回继承扩展。', '开启场景定制', async function () { await call('settings.set', { values: { mode: 'customizable' } }); await refresh(); message('已开启场景定制。'); }); };
  $('initialize').onclick = function () { run(async function () { await call('chat.command', { command: '/scenario-builder-init', args: {}, text: '核对公共来源和当前本体' }); message('已启动继承输入核对。'); }); };
  $('preview').onclick = function () { run(preview); };
  $('complete').onclick = function () { run(async function () { if (!checked) { var result = await preview(); if (result.conflict_count || result.problems.length) return; } checked = false; message('正在执行完整本体检查并保存新迭代，请稍候…'); $('update-badge').textContent = '完整检查中'; $('update-badge').className = 'badge amber'; $('check-result').replaceChildren(node('p', '正在执行完整本体检查并保存新迭代，请稍候…')); await call('deps.switch', { update_id: current.update.update_id }); choices = {}; edits = {}; await refresh(); message('公共版本更新已保存为新迭代，尚未发布。'); }); };
  $('cancel').onclick = function () { confirm('取消本次公共版本更新？', '本次合并候选和冲突选择将失效，主线继续采用原公共版本，无需回退。', '取消本次更新', async function () { await call('write.resume', { update_id: current.update.update_id }); checked = false; choices = {}; edits = {}; await refresh(); message('本次更新已取消，可继续基于原版本工作。'); }); };
  $('confirm-close').onclick = $('confirm-cancel').onclick = function () { $('confirm').close(); };
  run(async function () { var theme = await call('theme.get'); Object.entries(theme.vars || {}).forEach(function (item) { document.documentElement.style.setProperty(item[0], item[1]); }); await refresh(); if (current.update) await preview(); });
}());
