// Bridge chat citations to the existing, permission-checked kb-manager frame.
// Never navigate to a URL supplied by the model or pass credentials to a frame.
(() => {
  const route = /^#\/kbs\/ojw_[\w-]{1,128}\/docs\/ojw_[\w-]{1,128}\?evidence=[\w-]{1,128}$/;
  const assets = '/api/application-plugins/kb-manager/assets/';
  let generation = 0;

  function openCitation(hash) {
    const current = ++generation;
    const end = performance.now() + 7000;
    window.dispatchEvent(new CustomEvent('jiuwen:nav', { detail: 'app:kb-manager' }));
    function follow() {
      if (generation !== current) return;
      const frame = document.querySelector('iframe.application-plugin-frame[src^="' + assets + '"]');
      if (frame && frame.contentDocument?.readyState === 'complete') {
        const url = new URL(frame.contentDocument.URL);
        if (url.origin === location.origin && url.pathname.startsWith(assets)) {
          frame.contentWindow.location.hash = hash;
          return;
        }
      }
      if (performance.now() < end) window.setTimeout(follow, 80);
    }
    follow();
  }

  function repairAutoLink(anchor) {
    // A Chinese prose delimiter can become part of an automatically linked URL.
    // Leave named Markdown links, balanced parentheses and query strings alone.
    if (!anchor.closest('.chat-markdown, .chat-workspace') || !/^https?:$/.test(anchor.protocol)) return;
    if (anchor.search || anchor.hash || !/%EF%BC%89$/i.test(anchor.pathname)) return;
    const label = anchor.textContent.trim();
    if (!label.endsWith('）') || label.split('）').length <= label.split('（').length) return;
    try {
      if (new URL(label).href === anchor.href) anchor.href = anchor.href.slice(0, -9);
    } catch {
      // A human-readable link label does not have to be a URL.
    }
  }

  // The host dismisses its floating panel on pointerdown, before the
  // browser fires click. Keep the link under the pointer until then.
  let held;
  function release() {
    if (held) delete held.dataset.kbHold;
    held = null;
  }
  document.addEventListener('pointerdown', event => {
    release();
    if (!(event.target instanceof Element)) return;
    const workspace = event.target.closest('a[href],button[data-kb-search]')?.closest('.chat-workspace');
    if (workspace?.querySelector('.tool-panel-floating')) {
      held = workspace;
      held.dataset.kbHold = '';
    }
  }, true);
  document.addEventListener('pointerup', () => {
    if (held) window.setTimeout(release, 80);
  }, true);
  document.addEventListener('pointercancel', release, true);

  function onLink(event) {
    if (!(event.target instanceof Element)) return;
    const link = event.target.closest('a[href]');
    const search = link ? null : event.target.closest('button[data-kb-search]');
    const a = link || search?.previousElementSibling;
    if (!a) return;
    const href = a.getAttribute('href');
    if (route.test(href) && (event.type === 'click' || event.type === 'auxclick')) {
      event.preventDefault();
      event.stopPropagation();
      const resolve = window.workswarmResolveKnowledgeCitation;
      if (!resolve) {
        if (!search && !a.hasAttribute('data-kb-check')) openCitation(href);
        return;
      }
      const current = ++generation;
      const target = resolve(a, search);
      if (target === href) openCitation(href);
      else if (target) void target.then(hash => {
        if (generation === current && a.isConnected && a.getAttribute('href') === href &&
            hash && route.test(hash) && hash.split('?')[0] === href.split('?')[0]) openCitation(hash);
      });
    } else if (link) {
      repairAutoLink(a);
    }
  }
  for (const type of ['click', 'focusin', 'pointerover', 'contextmenu', 'auxclick']) {
    document.addEventListener(type, onLink, true);
  }
})();
