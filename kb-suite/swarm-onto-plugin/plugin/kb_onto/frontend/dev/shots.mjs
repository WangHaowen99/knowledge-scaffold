// Side-by-side screenshots: the design prototype and the plugin preview driven through the same steps on a
// controlled clock, each pair saved with a pixel-difference panel.
//
//   PROTO_URL=http://127.0.0.1:8765 PREVIEW_URL=http://127.0.0.1:5381 OUT=/tmp/shots node dev/shots.mjs [name…]
//
// The prototype is served from its own folder (python3 -m http.server); the preview by `npm run dev`.
import fs from 'node:fs';
import path from 'node:path';
import { chromium } from 'playwright-core';

const PROTO = process.env.PROTO_URL || 'http://127.0.0.1:8765';
const PREVIEW = process.env.PREVIEW_URL || 'http://127.0.0.1:5381';
const OUT = process.env.OUT || path.resolve('dev/shots');
const ONLY = process.argv.slice(2);
const START = new Date('2026-11-30T09:00:00+08:00');

fs.mkdirSync(OUT, { recursive: true });

/** The two pages: where to go and what each step clicks, by the page's own markup. */
const SIDES = {
  proto: {
    url: (q) => `${PROTO}/#/task?${q}`,
    kb: '[data-k="cb:kb"]', pkg: '[data-k="cb:pkg"]', pkver: '[data-k="pkver"]',
    kbRow: '.pop .kr:not(.sub)', pkgRow: '.pop .pr', input: '#cin',
    dsAi: '[data-k="ds-ai"]', dsOk: '[data-k="ds-ok"]', opt0: '[data-k="dq-opt:0"]', dqOk: '[data-k="dq-ok"]', pub: '[data-k="pub"]',
    cite: '[data-k="cite:p12"]', evQ: '.evn[data-k="ev:q"]', evCalc: '.evn[data-k="ev:calc"]', drClose: '[data-k="dr-x"]',
    drawer: '.drawer', steps: '.steps', path: '.mcard:has(.pcv)', answer: '.am > .bd', chain: '.evcard',
    ds: '.mcard:has(.dopt)', material: '.mcard:has(.mrow)', question: '.mcard:has(.dq)', check: '.chkcard',
    publish: '.mcard:has(.pubcard)', publine: '.publine', open: '.am > .sumline', agents: '#ags',
  },
  preview: {
    url: (q) => `${PREVIEW}/?${q}`,
    kb: '.kbo-toolbar .kbo-tb:nth-child(1)', pkg: '.kbo-toolbar .kbo-tb:nth-child(2)', pkver: '.kbo-vs',
    kbRow: '.kbo-kr', kbConfirm: '.kbo-pickconfirm', pkgRow: '.kbo-pop .kbo-pr', input: '#cin',
    dsAi: '.kbo-dopt .kbo-o:first-child', dsOk: '.kbo-cact .kbo-pri', opt0: '.kbo-opt', dqOk: '.kbo-dq .kbo-pri',
    pub: '.kbo-pubact .kbo-pri', cite: '.kbo-ct[data-evidence="ev-p12"]', evQ: '.kbo-evn[data-evidence="ev-q"]',
    evCalc: '.kbo-evn[data-evidence="ev-calc"]', drClose: '.kbo-drawer .kbo-ib',
    drawer: '.kbo-drawer', steps: '.kbo-steps', path: '.kbo-mcard:has(.kbo-pcv)', answer: '.kbo-bd', chain: '.kbo-evcard',
    ds: '.kbo-mcard:has(.kbo-dopt)', material: '.kbo-mcard:has(.kbo-mrow)', question: '.kbo-mcard:has(.kbo-dq)',
    check: '.kbo-chkcard', publish: '.kbo-mcard:has(.kbo-pubcard)', publine: '.kbo-publine', open: '.kbo-sumline', agents: '.kbo-agents',
  },
};

const WELCOME = { x: 520, y: 108, width: 784, height: 470 };
const COMPOSER = { x: 520, y: 220, width: 800, height: 420 };

/** Each scenario drives a page and returns named captures: [name, region | selector]. */
const SCENARIOS = {
  async welcome(page, s, shot) {
    await open(page, s, 'agent=consume&cur=1.3.0');
    await shot('welcome-consume', WELCOME);
    await open(page, s, 'agent=model&cur=1.2.0');
    await shot('welcome-model', WELCOME);
  },
  async pickers(page, s, shot) {
    await open(page, s, 'agent=consume&cur=1.3.0');
    await click(page, s.kb, 400);
    await shot('popover-kb', COMPOSER);
    await click(page, s.kbRow, 300);
    if (s.kbConfirm) await click(page, s.kbConfirm, 300);
    await click(page, s.pkg, 400);
    await click(page, s.pkver, 400);
    await shot('popover-package-versions', { ...COMPOSER, width: 860 });
    await click(page, s.pkgRow, 300);
    await shot('chips-consume', { x: 520, y: 220, width: 784, height: 130 });
    await open(page, s, 'agent=model&cur=1.2.0');
    await click(page, s.pkg, 400);
    await click(page, s.pkgRow, 300);
    await shot('chips-model', { x: 520, y: 220, width: 784, height: 130 });
  },
  async consume(page, s, shot) {
    await open(page, s, 'agent=consume&cur=1.3.0');
    await page.fill(s.input, '3 号站昨天的失水率是多少？超限了吗？');
    await page.press(s.input, 'Enter');
    await run(page, 3000);
    await shot('consume-1-datasource', s.ds);
    await click(page, s.dsAi, 2200);
    await shot('consume-2-ai-log-midway', s.ds);
    await run(page, 2000);
    await shot('consume-3-ai-ready', s.ds);
    await click(page, s.dsOk, 2100);
    await shot('consume-4-steps-midway', s.steps);
    await run(page, 4800);
    await shot('consume-5-path-midway', s.path);
    await run(page, 6000);
    await shot('consume-6-answer-typing', s.answer);
    await run(page, 12000);
    await shot('consume-7-steps', s.steps);
    await shot('consume-8-path', s.path);
    await shot('consume-9-answer', s.answer);
    await shot('consume-10-evidence-chain', s.chain);
    await click(page, s.cite, 600);
    await shot('drawer-source', s.drawer);
    await click(page, s.drClose, 200);
    await click(page, s.evQ, 600);
    await shot('drawer-query', s.drawer);
    await click(page, s.drClose, 200);
    await click(page, s.evCalc, 600);
    await shot('drawer-calc', s.drawer);
  },
  async model(page, s, shot) {
    await open(page, s, 'agent=model&cur=1.2.0');
    await page.fill(s.input, '给换热站运维本体补齐二次网的规则');
    await page.press(s.input, 'Enter');
    await run(page, 2000);
    await shot('model-1-material-midway', s.material);
    await run(page, 5000);
    await shot('model-2-material', s.material);
    await shot('model-3-question', s.question);
    await click(page, s.opt0, 200);
    await click(page, s.dqOk, 8000);
    await shot('model-4-question-answered', s.question);
    await shot('model-5-check', s.check);
    await shot('model-6-publish', s.publish);
    await click(page, s.pub, 1500);
    await shot('model-7-published', s.publish);
    await shot('model-8-published-line', s.publine);
  },
};

async function run(page, ms) {
  await page.clock.runFor(ms);
  await page.waitForTimeout(60);
}

async function click(page, selector, after = 0) {
  await page.locator(selector).first().click();
  await run(page, after || 50);
}

const clocked = new WeakSet();

async function open(page, s, query) {
  if (!clocked.has(page)) {
    // paused: time moves only by run(), so both pages are photographed at the same moment of the flow
    await page.clock.install({ time: START });
    await page.clock.pauseAt(new Date(START.getTime() + 1000));
    clocked.add(page);
  }
  await page.goto(s.url(query));
  await page.waitForLoadState('networkidle');
  await run(page, 600);
}

async function capture(page, target) {
  await page.mouse.move(2, 2);
  await page.waitForTimeout(30);
  if (typeof target === 'string') {
    // the prototype repaints its stream every frame, so measure and clip instead of holding an element
    const box = await page.evaluate((selector) => {
      const el = document.querySelector(selector);
      if (!el) return null;
      el.scrollIntoView({ block: 'nearest' });
      const r = el.getBoundingClientRect();
      return { x: Math.floor(r.x), y: Math.floor(r.y), width: Math.ceil(r.width), height: Math.ceil(r.height) };
    }, target);
    if (!box) throw new Error(`${target} not found`);
    return page.screenshot({ clip: box });
  }
  return page.screenshot({ clip: target });
}

/** proto | preview | difference, one image. */
async function compose(browser, name, protoPng, previewPng) {
  const page = await browser.newPage({ deviceScaleFactor: 1 });
  const a = `data:image/png;base64,${protoPng.toString('base64')}`;
  const b = `data:image/png;base64,${previewPng.toString('base64')}`;
  await page.setContent(`<body style="margin:0;background:#e5e7eb;font:13px -apple-system,PingFang SC">
    <div id="row" style="display:flex;gap:16px;padding:16px;align-items:flex-start"></div></body>`);
  const stats = await page.evaluate(async ([srcA, srcB, title]) => {
    const load = (src) => new Promise((resolve) => { const img = new Image(); img.onload = () => resolve(img); img.src = src; });
    const [ia, ib] = await Promise.all([load(srcA), load(srcB)]);
    const w = Math.max(ia.width, ib.width), h = Math.max(ia.height, ib.height);
    const pix = (img) => { const c = document.createElement('canvas'); c.width = w; c.height = h; const x = c.getContext('2d');
      x.fillStyle = '#fff'; x.fillRect(0, 0, w, h); x.drawImage(img, 0, 0); return x.getImageData(0, 0, w, h); };
    const da = pix(ia), db = pix(ib);
    const diff = document.createElement('canvas'); diff.width = w; diff.height = h;
    const dx = diff.getContext('2d'); const out = dx.createImageData(w, h); let differ = 0;
    for (let i = 0; i < da.data.length; i += 4) {
      const d = Math.abs(da.data[i] - db.data[i]) + Math.abs(da.data[i + 1] - db.data[i + 1]) + Math.abs(da.data[i + 2] - db.data[i + 2]);
      const grey = (da.data[i] + da.data[i + 1] + da.data[i + 2]) / 3;
      if (d > 60) { differ += 1; out.data[i] = 230; out.data[i + 1] = 40; out.data[i + 2] = 40; }
      else { out.data[i] = out.data[i + 1] = out.data[i + 2] = 200 + grey * 0.2; }
      out.data[i + 3] = 255;
    }
    dx.putImageData(out, 0, 0);
    const row = document.getElementById('row');
    const panel = (label, node) => { const d = document.createElement('div'); d.innerHTML = `<div style="margin-bottom:6px;color:#374151">${label}</div>`;
      node.style.background = '#fff'; node.style.display = 'block'; d.appendChild(node); row.appendChild(d); };
    panel(`原型 · ${title}`, ia); panel('插件预览', ib); panel(`差异 ${(differ / (w * h) * 100).toFixed(2)}%`, diff);
    return { differ, total: w * h, w, h, wa: ia.width, ha: ia.height, wb: ib.width, hb: ib.height };
  }, [a, b, name]);
  await page.locator('#row').screenshot({ path: path.join(OUT, `${name}.png`) });
  if (process.env.PARTS) {
    fs.mkdirSync(path.join(OUT, 'parts'), { recursive: true });
    fs.writeFileSync(path.join(OUT, 'parts', `${name}.proto.png`), protoPng);
    fs.writeFileSync(path.join(OUT, 'parts', `${name}.preview.png`), previewPng);
    await page.locator('#row > div:nth-child(3) canvas').screenshot({ path: path.join(OUT, 'parts', `${name}.diff.png`) });
  }
  await page.close();
  return stats;
}

const browser = await chromium.launch();
const report = [];
for (const [scenario, drive] of Object.entries(SCENARIOS)) {
  if (ONLY.length && !ONLY.includes(scenario)) continue;
  const shots = {};
  for (const side of ['proto', 'preview']) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
    const page = await context.newPage();
    page.on('pageerror', (err) => console.error(`[${side}] ${err.message}`));
    await drive(page, SIDES[side], async (name, target) => {
      try {
        (shots[name] ??= {})[side] = await capture(page, target);
      } catch (err) {
        console.error(`[${side}] ${name}: ${err.message.split('\n')[0]}`);
      }
    });
    await context.close();
  }
  for (const [name, pair] of Object.entries(shots)) {
    if (!pair.proto || !pair.preview) continue;
    const stats = await compose(browser, name, pair.proto, pair.preview);
    report.push(`${name}\t${(stats.differ / stats.total * 100).toFixed(2)}%\tproto ${stats.wa}x${stats.ha}\tpreview ${stats.wb}x${stats.hb}`);
  }
}
await browser.close();
fs.writeFileSync(path.join(OUT, 'report.txt'), `${report.join('\n')}\n`);
console.log(report.join('\n'));
