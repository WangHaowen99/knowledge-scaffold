// Check numeric references in current and restored messages against the same
// permission-checked source as the reader. Never use model text as evidence.
(() => {
  const route = /^#\/kbs\/(ojw_[\w-]{1,128})\/docs\/(ojw_[\w-]{1,128})\?evidence=([\w-]{1,128})$/;
  const link = 'a[href^="#/kbs/"]';
  const enterprise = Boolean(document.currentScript?.hasAttribute('data-kb-enterprise'));
  const quantity = /(?<![\d.])([+-]?\d+(?:\.\d+)?)(万亿|亿|万|千|百)?(人次|人|户|件|台|元|吨|公斤|千克|千瓦时|千瓦|公里|米|平方米|公顷|亩|美元|百分点|%|‰)/gu;
  const places = { 万亿: 12, 亿: 8, 万: 4, 千: 3, 百: 2 };

  // Shift the decimal point exactly. Never round a document value through Number.
  function measureKey([, number, scale, unit]) {
    const [integer, fraction = ''] = number.replace(/^[+-]/, '').split('.');
    const point = integer.length + (places[scale] || 0);
    const digits = (integer + fraction).padEnd(point, '0');
    const whole = digits.slice(0, point).replace(/^0+/, '') || '0';
    let end = digits.length;
    while (end > point && digits[end - 1] === '0') end--;
    return (number.startsWith('-') ? '-' : '') + whole + '.' + digits.slice(point, end) + unit;
  }

  function ungroup(text) {
    return text.normalize('NFKC').replace(/(?<=\d),(?=\d{3}(?!\d))/g, '');
  }

  function measures(text) {
    const normalized = ungroup(text).replace(/\s+/gu, '').replaceAll('−', '-');
    return Array.from(normalized.matchAll(quantity));
  }

  function years(text) {
    return new Set(Array.from(text.normalize('NFKC').replace(/(\d)\s+年/gu, '$1年')
      .matchAll(/(?<!\d)((?:19|20)\d\d)年/gu), match => match[1]));
  }

  function supported(claim, source) {
    const values = measures(claim);
    if (!values.length) return null;
    const found = new Set(measures(source.text || '').map(measureKey));
    if (!values.every(value => found.has(measureKey(value)))) return false;
    const requested = years(claim);
    const dated = years(source.title || '');
    return !(requested.size === 1 && dated.size === 1 && !dated.has([...requested][0]));
  }

  // Missing entries indicate a timeout, disconnect or temporary service error.
  // Keep explicit denials separate so that retry never enables a denied link.
  function temporary(status) {
    return status === 408 || status === 429 || status >= 500;
  }

  // One short-lived socket per visible batch, with no cross-user evidence cache.
  function localBatch(method, requests) {
    return new Promise(resolve => {
      const result = new Map();
      const url = new URL('/ws', location.origin);
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      try {
        const session = localStorage.getItem('jiuwenswarm.auth.sessionId');
        if (session) url.searchParams.set('auth_session', session);
      } catch { /* Cookie sessions also work when storage is disabled. */ }
      const ws = new WebSocket(url);
      const pending = new Map();
      const timer = setTimeout(finish, 9000);
      function finish() {
        clearTimeout(timer);
        ws.onclose = null;
        ws.close();
        resolve(result);
      }
      ws.onclose = finish;
      ws.onopen = () => requests.forEach((params, i) => {
        const id = 'kb_ref_' + i;
        pending.set(id, i);
        ws.send(JSON.stringify({ type: 'req', id, method: 'plugin.kb_manager.' + method, params }));
      });
      ws.onmessage = event => {
        let msg;
        try { msg = JSON.parse(event.data); } catch { return; }
        if (msg?.type !== 'res' || !pending.has(msg.id)) return;
        if (msg.ok) result.set(pending.get(msg.id), msg.payload?.result);
        else if (!temporary(msg.payload?.status)) result.set(pending.get(msg.id), null);
        pending.delete(msg.id);
        if (!pending.size) finish();
      };
    });
  }

  async function batchRequest(method, requests) {
    const request = window.workswarmEnterpriseKnowledgeRpc;
    if (!request) return enterprise ? new Map() : localBatch(method, requests);
    const result = new Map();
    await Promise.allSettled(requests.map(async (params, i) => {
      const response = await request(method, params, AbortSignal.timeout(9000));
      if (response.ok) result.set(i, (await response.json()).result);
      else if (!temporary(response.status)) result.set(i, null);
    }));
    return result;
  }

  async function sources(ids) {
    const results = await batchRequest('evidence.get', ids.map(anchor_id => ({ anchor_id })));
    return new Map(Array.from(results, ([i, value]) => [ids[i], value]));
  }

  async function requestOne(method, params) {
    const results = await batchRequest(method, [params]);
    if (!results.has(0)) throw new Error('Knowledge RPC unavailable');
    return results.get(0);
  }

  function bound(source, item) {
    return source && source.kb_id === item.kb && source.doc_id === item.doc &&
      source.anchor_id === item.anchor && typeof source.text === 'string';
  }

  function activeBuild(source) {
    return source.historical === false && source.version_id && source.build_id;
  }

  function withYear(claim, context) {
    if (!claim || years(claim).size) return claim;
    const dates = years(context);
    return dates.size === 1 ? [...dates][0] + '年 ' + claim : claim;
  }

  function nearbyClaim(text) {
    const claim = text.replace(/【[^】]*】|《[^》]*》/gu, '').trim().slice(-1500);
    const sentence = claim.split(/[。！？；;!?\n]|\.(?=\s)/u).findLast(part => measures(part).length);
    if (!sentence) return claim;
    // Do not carry values across clauses. Retain an explicit year for a later
    // clause in the same sentence, and leave thousands separators intact.
    const clause = ungroup(sentence).split(',').findLast(part => measures(part).length);
    return withYear(clause || sentence, sentence);
  }

  function claimAt(a) {
    const block = a.closest('tr') || a.closest('p,li,blockquote') || a.parentElement;
    const range = document.createRange();
    range.selectNodeContents(block);
    for (const earlier of block.querySelectorAll(link)) {
      if (earlier === a) break;
      range.setStartAfter(earlier);
    }
    range.setEndBefore(a);
    // Prefer this cell. A separate citation column refers to the nearest
    // preceding numeric cell since the last citation, never to the entire row.
    if (block.cells && range.commonAncestorContainer === block) {
      const cells = Array.from(range.cloneContents().childNodes, node => nearbyClaim(node.textContent));
      const value = cells.findLast(cell => measures(cell).length);
      return withYear(value || '', cells.join('|'));
    }
    const claim = nearbyClaim(range.toString());
    // Markdown often puts a single source on the line after the claim.
    const previous = block.previousElementSibling;
    if (!measures(claim).length && /^(?:依据|出处|来源|参考|$)/u.test(claim) &&
        previous?.matches('p') && !previous.querySelector(link) && block.querySelectorAll(link).length === 1) {
      return nearbyClaim(previous.textContent);
    }
    return claim;
  }

  const checked = new WeakMap();
  const searches = new Map();
  const queue = new Map();
  let running = false;
  const mismatch = '数值未核实 · 查看原引用';
  const noMatch = '未找到唯一匹配段落 · 查看原引用';
  const retry = '暂时无法核对 · 点击重试';
  const changed = '出处版本已变化，请重新检索';

  function searchAction(a, visible) {
    const button = searches.get(a);
    if (!visible) {
      button?.remove();
      searches.delete(a);
    } else if (!button || button.previousElementSibling !== a) {
      const action = button || document.createElement('button');
      action.type = 'button';
      action.dataset.kbSearch = '';
      action.setAttribute('aria-label', '同文档查找数值');
      a.after(action);
      searches.set(a, action);
    }
  }

  function notice(a, state) {
    const warning = state === mismatch || state === noMatch;
    searchAction(a, warning);
    if (state) {
      a.dataset.kbCheck = state;
      a.setAttribute('aria-label', state);
      if (warning || state === retry) {
        a.dataset.kbLocate = '';
        a.removeAttribute('aria-disabled');
      } else {
        delete a.dataset.kbLocate;
        a.setAttribute('aria-disabled', 'true');
      }
    } else if (a.dataset.kbCheck) {
      delete a.dataset.kbLocate;
      delete a.dataset.kbCheck;
      a.removeAttribute('aria-disabled');
      a.removeAttribute('aria-label');
    }
  }

  function current(a, item) {
    return a.isConnected && checked.get(a) === item && a.getAttribute('href') === item.href &&
      item.rpc === window.workswarmEnterpriseKnowledgeRpc && claimAt(a) === item.claim;
  }

  function verifyOriginal(source, item) {
    if (!bound(source, item)) return '出处不可核对，请重新检索';
    if (!activeBuild(source) || (item.version &&
        (item.version !== source.version_id || item.build !== source.build_id))) return changed;
    item.version = source.version_id;
    item.build = source.build_id;
    return '';
  }

  async function findAlternative(a, item) {
    // Only send the quantities, never the conversation or title.
    const query = measures(item.claim).slice(0, 4).map(match => match[0]).join(' ').slice(0, 160);
    const result = await requestOne('search', { query, kb_ids: [item.kb], top_k: 8, include_wiki: false });
    if (!current(a, item)) return;
    const prefix = item.doc + ':ev:';
    const hits = (result?.items || []).filter(hit => hit.kb_id === item.kb &&
      hit.doc_id === item.doc && hit.anchor_id?.startsWith(prefix) && hit.anchor_id !== item.anchor &&
      /^[\w-]{1,128}$/.test(hit.anchor_id.slice(prefix.length)) && supported(item.claim, {
        title: hit.title, text: hit.content,
      }));
    if (hits.length !== 1) return;
    const anchor = hits[0].anchor_id;
    const candidate = await requestOne('evidence.get', { anchor_id: anchor });
    if (bound(candidate, { ...item, anchor }) && activeBuild(candidate) &&
        candidate.version_id === item.version && candidate.build_id === item.build &&
        supported(item.claim, candidate)) {
      return '#/kbs/' + item.kb + '/docs/' + item.doc + '?evidence=' + anchor.slice(prefix.length);
    }
  }

  // Viewing a disputed source is independent of searching for another one.
  // Recheck authority, identity and the exact version before either action.
  async function openWarning(a, item, search) {
    const warning = a.dataset.kbCheck;
    notice(a, search ? '正在同一文档中查找' : '正在核对原引用');
    try {
      const original = await requestOne('evidence.get', { anchor_id: item.anchor });
      if (!current(a, item)) return;
      const error = verifyOriginal(original, item);
      if (error) return notice(a, error);
      if (!search) {
        notice(a, warning);
        return item.href;
      }
      const alternative = await findAlternative(a, item);
      if (!current(a, item)) return;
      notice(a, alternative ? mismatch : noMatch);
      return alternative;
    } catch {
      if (current(a, item)) notice(a, retry);
    }
  }

  window.workswarmResolveKnowledgeCitation = (a, searchButton) => {
    if (searchButton && searches.get(a) !== searchButton) return;
    if (!a.closest('.chat-workspace, .chat-markdown')) return a.getAttribute('href');
    const item = checked.get(a);
    if (!item || !current(a, item)) {
      scan(a.parentElement);
      void flush();
    }
    if (!a.dataset.kbCheck) return searchButton ? undefined : a.getAttribute('href');
    if (!item || !current(a, item)) return;
    if (a.dataset.kbCheck === mismatch || a.dataset.kbCheck === noMatch) {
      return openWarning(a, item, Boolean(searchButton));
    }
    if (a.dataset.kbCheck === retry) {
      notice(a, '核对引用中');
      queue.set(a, item);
      void flush();
    }
  };

  async function flush() {
    if (running) return;
    running = true;
    try {
      while (queue.size) {
        const batch = new Map();
        for (const [a, item] of queue) {
          queue.delete(a);
          if (a.isConnected && item.rpc === window.workswarmEnterpriseKnowledgeRpc) batch.set(a, item);
          if (batch.size === 16) break;
        }
        if (!batch.size) continue;
        const ids = [...new Set(Array.from(batch.values(), item => item.anchor))];
        const loaded = await sources(ids).catch(() => new Map());
        for (const [a, item] of batch) {
          if (!current(a, item)) continue;
          const source = loaded.get(item.anchor);
          if (!loaded.has(item.anchor)) {
            notice(a, retry);
          } else {
            const error = verifyOriginal(source, item);
            notice(a, error || (supported(item.claim, source) ? '' : mismatch));
          }
        }
      }
    } finally { running = false; }
  }

  function scan(root) {
    for (const a of root.querySelectorAll(link)) {
      const href = a.getAttribute('href');
      const match = route.exec(href);
      if (!match) continue;
      const claim = claimAt(a);
      const last = checked.get(a);
      const rpc = window.workswarmEnterpriseKnowledgeRpc;
      if (last?.href === href && last.claim === claim && last.rpc === rpc) {
        if (searches.has(a)) searchAction(a, true);
        continue;
      }
      const [, kb, doc, id] = match;
      const item = { href, claim, kb, doc, rpc, anchor: doc + ':ev:' + id };
      checked.set(a, item);
      if (measures(claim).length) {
        notice(a, '核对引用中');
        queue.set(a, item);
      } else {
        queue.delete(a);
        notice(a, '');
      }
    }
  }

  let timer;
  function refresh(records) {
    if (timer) return;
    if (records && !records.some(({ target, addedNodes, removedNodes }) =>
      (searches.size && removedNodes.length) ||
      (target.parentElement?.closest('.chat-workspace, .chat-markdown') ||
       target.matches?.('.chat-workspace, .chat-markdown') ||
       Array.from(addedNodes).some(n => n.matches?.(link) || n.querySelector?.(link))))) return;
    timer = setTimeout(() => {
      timer = null;
      for (const a of searches.keys()) {
        if (!a.isConnected || !route.test(a.getAttribute('href'))) {
          searchAction(a, false);
          checked.delete(a);
        }
      }
      document.querySelectorAll('.chat-workspace, .chat-markdown:not(.chat-workspace *)').forEach(scan);
      void flush();
    }, 180);
  }
  new MutationObserver(refresh).observe(document.body, {
    childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['href'],
  });
  window.addEventListener('workswarm:knowledge-rpc-ready', () => refresh());
  refresh();
})();
