import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist/legacy/build/pdf.mjs';
import { hold, readRange, readWhole, tooLarge, type Progress } from './fileStore';
import { MAX_PREVIEW_BYTES, bboxStyle, pagesAround, passageBoxes, type Focus, type PdfTextRun } from './preview';

type PdfJs = typeof import('pdfjs-dist/legacy/build/pdf.mjs');

let library: Promise<PdfJs> | null = null;

/** pdf.js (legacy build: polyfilled for older browsers), loaded only when a PDF is opened. */
function pdfjs(): Promise<PdfJs> {
  if (!library) {
    library = Promise.all([import('pdfjs-dist/legacy/build/pdf.mjs'), import('pdfjs-dist/legacy/build/pdf.worker.min.mjs?url')]).then(
      ([lib, worker]) => {
        lib.GlobalWorkerOptions.workerSrc = worker.default;
        return lib;
      },
    );
  }
  return library;
}

const FIRST_READ = 1024 * 1024;
const RANGE_CHUNK = 1024 * 1024;

/**
 * The document, held in the single file slot. A backend that reads ranges is read lazily (pdf.js asks
 * for the parts it needs); otherwise the whole file is read first.
 */
export function openPdf(docId: string, ranged: boolean, onProgress?: Progress, onError?: (err: unknown) => void): Promise<PDFDocumentProxy> {
  return hold(
    `${docId}|pdf`,
    async (stop, progress) => {
      const lib = await pdfjs();
      const common = {
        isEvalSupported: false,
        cMapUrl: new URL('pdfjs/cmaps/', document.baseURI).href,
        cMapPacked: true,
        standardFontDataUrl: new URL('pdfjs/standard_fonts/', document.baseURI).href,
      };
      if (!ranged) {
        return lib.getDocument({ ...common, data: await readWhole(docId, stop, progress) }).promise;
      }
      const first = await readRange(docId, 0, FIRST_READ);
      const total = first.total;
      if (total !== null && total > MAX_PREVIEW_BYTES) throw tooLarge();
      if (total === null || total <= first.bytes.length) {
        return lib.getDocument({ ...common, data: total === null ? await readWhole(docId, stop, progress) : first.bytes }).promise;
      }
      const transport = new lib.PDFDataRangeTransport(total, first.bytes);
      transport.requestDataRange = (begin: number, end: number) => {
        if (stop.cancelled) return;
        readRange(docId, begin, end)
          .then((part) => !stop.cancelled && transport.onDataRange(begin, part.bytes))
          .catch((err) => onError?.(err));
      };
      return lib.getDocument({ ...common, range: transport, length: total, rangeChunkSize: RANGE_CHUNK, disableAutoFetch: true, disableStream: true })
        .promise;
    },
    (pdf) => void pdf.loadingTask.destroy(),
    onProgress,
  );
}

type Size = { width: number; height: number };

/** A chunk's place on a page, drawn over the original. */
export interface ChunkBox {
  id: string;
  label: string;
  page: number;
  bbox: number[];
}

interface BoxLayer {
  boxes: ChunkBox[];
  active?: string | null;
  onPick?: (id: string) => void;
}

const NO_MARKS: number[][] = [];

function Page({
  pdf,
  n,
  scale,
  size,
  active,
  box,
  layer,
  marks = NO_MARKS,
}: {
  pdf: PDFDocumentProxy;
  n: number;
  scale: number;
  size: Size;
  active: boolean;
  box: number[] | null;
  layer?: BoxLayer;
  /** a passage found by its text (usePassageMarks), line by line */
  marks?: number[][];
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [own, setOwn] = useState<Size | null>(null);
  useEffect(() => {
    const el = canvas.current;
    if (!active || !el) return undefined;
    let task: { cancel: () => void } | null = null;
    let alive = true;
    void pdf.getPage(n).then((page) => {
      if (!alive) return;
      const ratio = window.devicePixelRatio || 1;
      const viewport = page.getViewport({ scale: scale * ratio });
      setOwn({ width: viewport.width / ratio, height: viewport.height / ratio });
      el.width = Math.floor(viewport.width);
      el.height = Math.floor(viewport.height);
      const render = page.render({ canvas: el, canvasContext: el.getContext('2d')!, viewport });
      task = render;
      render.promise.catch(() => undefined);
    });
    return () => {
      alive = false;
      task?.cancel();
      // a page far from view keeps no pixels
      el.width = 0;
      el.height = 0;
    };
  }, [pdf, n, scale, active]);
  const shown = own ?? size;
  const hit = box ? bboxStyle(box, scale, shown) : null;
  return (
    <div className="pdf-page" data-page={n} style={{ width: shown.width, height: shown.height }}>
      <canvas ref={canvas} style={{ width: shown.width, height: shown.height }} />
      {layer?.boxes
        .filter((b) => b.page === n)
        .map((b, i) => {
          const at = bboxStyle(b.bbox, scale, shown);
          if (!at) return null;
          return (
            <button
              key={`${b.id}:${i}`}
              type="button"
              className={`pdf-chunk ${layer.active === b.id ? 'pdf-chunk-active' : ''}`}
              style={at}
              title={`分块 #${b.label}`}
              onClick={() => layer.onPick?.(b.id)}
            >
              <span className="pdf-chunk-label num">{b.label}</span>
            </button>
          );
        })}
      {hit ? <div className="pdf-hit" style={hit} /> : null}
      {marks.map((m, i) => {
        const style = bboxStyle(m, scale, shown);
        return style ? <div key={i} className="pdf-mark" style={style} /> : null;
      })}
    </div>
  );
}

type Marks = { page: number; boxes: number[][] };

/**
 * A passage given as text (no box from the backend): looked up in the text of its page, then the pages next to
 * it, and marked line by line.
 */
function usePassageMarks(pdf: PDFDocumentProxy, focus?: Focus): Marks | null {
  const [marks, setMarks] = useState<Marks | null>(null);
  const text = focus?.bbox ? undefined : focus?.text;
  useEffect(() => {
    setMarks(null);
    if (!text) return undefined;
    let alive = true;
    void (async () => {
      for (const n of pagesAround(focus?.page, pdf.numPages)) {
        const page = await pdf.getPage(n);
        const viewport = page.getViewport({ scale: 1 });
        const content = await page.getTextContent();
        const runs = content.items.filter((item): item is PdfTextRun & typeof item => 'str' in item);
        const boxes = passageBoxes(runs, viewport.transform, text);
        if (!alive) return;
        if (boxes) {
          setMarks({ page: n, boxes });
          return;
        }
      }
    })().catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [pdf, focus?.page, text]);
  return marks;
}

// the pager under the page, and the stage's padding around it
const BAR_HEIGHT = 48;
const STAGE_PAD = 20;

/** The pane the original scrolls in: a drawer's or card's body, else the nearest element that scrolls. */
function scrollerOf(el: HTMLElement | null): HTMLElement | null {
  const known = el?.closest('.drawer-body') as HTMLElement | null;
  if (known) return known;
  for (let cur = el?.parentElement ?? null; cur; cur = cur.parentElement) {
    const { overflowY } = window.getComputedStyle(cur);
    if (overflowY === 'auto' || overflowY === 'scroll') return cur;
  }
  return null;
}

/**
 * One page at a time, as large as fits the pane (width and height), with the pager under it. A place to
 * show (search evidence) or a picked chunk turns to its page.
 */
export function PdfPages({ pdf, focus, layer }: { pdf: PDFDocumentProxy; focus?: Focus; layer?: BoxLayer }) {
  const root = useRef<HTMLDivElement>(null);
  const [base, setBase] = useState<Size | null>(null);
  const [room, setRoom] = useState<Size>({ width: 0, height: 0 });
  const [current, setCurrent] = useState(() => focus?.page ?? 1);
  const [typed, setTyped] = useState<string | null>(null);
  const marks = usePassageMarks(pdf, focus);
  const count = pdf.numPages;

  useEffect(() => {
    void pdf.getPage(1).then((page) => {
      const v = page.getViewport({ scale: 1 });
      setBase({ width: v.width, height: v.height });
    });
  }, [pdf]);

  useEffect(() => {
    const el = root.current;
    if (!el) return undefined;
    const pane = scrollerOf(el);
    const measure = () => {
      const height = (pane?.clientHeight ?? window.innerHeight * 0.75) - BAR_HEIGHT - STAGE_PAD * 2;
      setRoom({ width: Math.max(0, el.clientWidth - STAGE_PAD * 2), height: Math.max(320, height) });
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    if (pane) ro.observe(pane);
    return () => ro.disconnect();
  }, []);

  const go = (n: number) => setCurrent(Math.min(count, Math.max(1, n)));

  // evidence: its page, or the page its passage was found on
  useEffect(() => {
    const page = marks?.page ?? focus?.page;
    if (page) go(page);
  }, [focus?.page, marks?.page, count]);

  // a chunk picked elsewhere (the chunk list, a search hit): the page it starts on
  const activeBox = layer?.boxes.find((b) => b.id === layer.active);
  useEffect(() => {
    if (activeBox && activeBox.page !== current) go(activeBox.page);
  }, [activeBox?.id]);

  const fitWidth = base && room.width ? room.width / base.width : 1;
  const fitHeight = base && room.height ? room.height / base.height : fitWidth;
  const scale = Math.min(fitWidth, fitHeight);
  const size = base ? { width: base.width * scale, height: base.height * scale } : { width: room.width, height: room.width * 1.3 };
  return (
    <div className="pdf pdf-paged" ref={root}>
      <div className="pdf-stage">
        {base && room.width ? (
          <Page
            key={current}
            pdf={pdf}
            n={current}
            scale={scale}
            size={size}
            active
            box={focus?.page === current ? focus.bbox ?? null : null}
            layer={layer}
            marks={marks?.page === current ? marks.boxes : NO_MARKS}
          />
        ) : null}
      </div>
      <div className="pdf-bar">
        <button className="icon-btn" disabled={current <= 1} onClick={() => go(current - 1)} aria-label="上一页">
          <ChevronLeft size={15} />
        </button>
        <input
          className="input pdf-page-input num"
          value={typed ?? String(current)}
          onFocus={(e) => e.target.select()}
          onChange={(e) => setTyped(e.target.value.replace(/\D/g, ''))}
          onBlur={() => setTyped(null)}
          onKeyDown={(e) => {
            if (e.key !== 'Enter' || !typed) return;
            go(Number(typed));
            setTyped(null);
          }}
          aria-label="页码"
        />
        <span className="muted num">/ {count}</span>
        <button className="icon-btn" disabled={current >= count} onClick={() => go(current + 1)} aria-label="下一页">
          <ChevronRight size={15} />
        </button>
      </div>
    </div>
  );
}
