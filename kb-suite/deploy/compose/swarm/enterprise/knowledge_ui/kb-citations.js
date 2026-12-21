// Check numeric references in current and restored messages against the same
// permission-checked source as the reader. Never use model text as evidence.
(() => {
  const route = /^#\/kbs\/(ojw_[\w-]{1,128})\/docs\/(ojw_[\w-]{1,128})\?evidence=([\w-]{1,128})$/;
  const link = 'a[href^="#/kbs/"]';
  const quantity = /(?<![\d.])([+-]?\d+(?:\.\d+)?)(万亿|亿|万|千|百)?(人次|人|户|件|台|元|吨|公斤|千克|千瓦时|千瓦|公里|米|平方米|公顷|亩|美元|百分点|%|‰)/gu;

  function measures(text) {
    const normalized = text.normalize('NFKC').replace(/(?<=\d),(?=\d{3}(?!\d))/g, '')
      .replace(/\s+/gu, '').replaceAll('−', '-');
    return Array.from(normalized.matchAll(quantity), match => match[0]);
  }

  function supported(claim, source) {
    const values = measures(claim);
    if (!values.length) return null;
    const found = new Set(measures(source.text || ''));
    if (!values.every(value => found.has(value))) return false;
    const years = text => Array.from(text.normalize('NFKC').replace(/(\d)\s+年/gu, '$1年').matchAll(/(?<!\d)((?:19|20)\d\d)年/gu), m => m[1]);
    const requested = new Set(years(claim));
    const dated = new Set(years(source.title || ''));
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
    if (!request) return localBatch(method, requests);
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

  function claimAt(a) {
    const block = a.closest('tr') || a.closest('p,li,blockquote') || a.parentElement;
    const range = document.createRange();
    range.selectNodeContents(block);
    for (const earlier of block.querySelectorAll(link)) {
      if (earlier === a) break;
      range.setStartAfter(earlier);
    }
    range.setEndBefore(a);
    // A Range flattens table cells without separators. Keep adjacent values distinct
    // even after measures() removes spaces, including when a row has several links.
    const text = block.cells && range.commonAncestorContainer === block
      ? Array.from(range.cloneContents().childNodes, node => node.textContent).join('|')
      : range.toString();
    const claim = text.replace(/【[^】]*】|《[^》]*》/gu, '').trim().slice(-1500);
    // Markdown often puts a single source on the line after the claim.
    const previous = block.previousElementSibling;
    if (!measures(claim).length && /^(?:依据|出处|来源|参考|$)/u.test(claim) &&
        previous?.matches('p') && !previous.querySelector(link) && block.querySelectorAll(link).length === 1) {
      return previous.textContent.slice(-1500);
    }
    return claim;
  }

  const checked = new WeakMap();
  const queue = new Map();
  let running = false;
  const mismatch = '原引用不符 · 在同一文档中查找数值';
  const retry = '暂时无法核对 · 点击重试';
  const changed = '出处版本已变化，请重新检索';
  function notice(a, state) {
    if (state) {
      a.dataset.kbCheck = state;
      a.setAttribute('aria-label', state);
      if (state === mismatch || state === retry) {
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
      claimAt(a) === item.claim;
  }

  // Only a user click can start a new search. Never silently replace an
  // original citation or send the conversation, title or prose as the query.
  async function locate(a, item) {
    notice(a, '正在同一文档中查找');
    try {
      const original = await requestOne('evidence.get', { anchor_id: item.anchor });
      if (!current(a, item)) return;
      if (!bound(original, item) || !activeBuild(original)) {
        notice(a, '出处已变化或不可用，请重新检索');
        return;
      }
      const query = measures(item.claim).slice(0, 4).join(' ').slice(0, 160);
      const result = await requestOne('search', { query, kb_ids: [item.kb], top_k: 8, include_wiki: false });
      if (!current(a, item)) return;
      const prefix = item.doc + ':ev:';
      const hits = (result?.items || []).filter(hit => hit.kb_id === item.kb &&
        hit.doc_id === item.doc && hit.anchor_id?.startsWith(prefix) && hit.anchor_id !== item.anchor &&
        /^[\w-]{1,128}$/.test(hit.anchor_id.slice(prefix.length)) && supported(item.claim, {
          title: hit.title, text: hit.content,
        }));
      if (hits.length === 1) {
        const anchor = hits[0].anchor_id;
        const candidate = await requestOne('evidence.get', { anchor_id: anchor });
        if (!current(a, item)) return;
        if (bound(candidate, { ...item, anchor }) && activeBuild(candidate) &&
            candidate.version_id === original.version_id && candidate.build_id === original.build_id &&
            supported(item.claim, candidate)) {
          notice(a, mismatch);
          return '#/kbs/' + item.kb + '/docs/' + item.doc + '?evidence=' + anchor.slice(prefix.length);
        }
      }
      notice(a, '未找到唯一匹配段落，请重新检索');
    } catch {
      if (current(a, item)) notice(a, retry);
    }
  }

  window.workswarmResolveKnowledgeCitation = a => {
    if (!a.closest('.chat-workspace, .chat-markdown')) return a.getAttribute('href');
    const item = checked.get(a);
    if (!item || !current(a, item)) {
      scan(a.parentElement);
      void flush();
    }
    if (!a.dataset.kbCheck) return a.getAttribute('href');
    if (!item || !current(a, item)) return;
    if (a.dataset.kbCheck === mismatch) return locate(a, item);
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
          if (a.isConnected) batch.set(a, item);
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
          } else if (!bound(source, item)) {
            notice(a, '出处不可核对，请重新检索');
          } else if (!activeBuild(source)) {
            notice(a, changed);
          } else {
            notice(a, supported(item.claim, source) ? '' : mismatch);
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
      if (last?.href === href && last.claim === claim) continue;
      const [, kb, doc, id] = match;
      const item = { href, claim, kb, doc, anchor: doc + ':ev:' + id };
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
    if (records && !records.some(({ target, addedNodes }) =>
      (target.parentElement?.closest('.chat-workspace, .chat-markdown') ||
       target.matches?.('.chat-workspace, .chat-markdown') ||
       Array.from(addedNodes).some(n => n.matches?.(link) || n.querySelector?.(link))))) return;
    timer = setTimeout(() => {
      timer = null;
      document.querySelectorAll('.chat-workspace, .chat-markdown:not(.chat-workspace *)').forEach(scan);
      void flush();
    }, 180);
  }
  new MutationObserver(refresh).observe(document.body, {
    childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['href'],
  });
  refresh();
})();
