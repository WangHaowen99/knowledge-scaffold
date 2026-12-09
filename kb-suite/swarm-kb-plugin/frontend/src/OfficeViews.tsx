// Original-file viewers for Office and text formats, after DeepAnalyze's preview renderers (Apache-2.0,
// Copyright 2025-2026 leotangcw): PowerPoint slide by slide, Excel as a paged grid, CSV as a paged table, HTML in an
// isolated frame, Markdown and text step by step. The large libraries load only when such a file is opened.
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import type { PptxViewer } from '@aiden0z/pptx-renderer';
import { CSV_PREVIEW_MAX_ROWS, CSV_PREVIEW_PAGE_ROWS, decodeCsvBytes, delimiterLabel, parseCsvTable, type CsvTable } from './csvTable';
import { Loading, type Load } from './FileLoading';
import { loadBlob, readRange, type LoadedFile } from './fileStore';
import Markdown from './Markdown';
import { TEXT_STEP_BYTES, WHOLE_TEXT_MAX_BYTES, nextTextOffset } from './preview';
import type { Workbook } from './sheet';
import { errorText } from './toast';
import type { DocumentItem } from './types';
import { Button, Empty } from './ui';
import { PlainText } from './views';

const TOO_LARGE = '文件超过 10 MB，请用上方的下载按钮下载原文件查看';

/** The whole original, read once per document (kept by fileStore while the drawer shows it). */
function useOriginal(doc: DocumentItem, attempt = 0): { file: LoadedFile | null; error: string | null; load: Load | null } {
  const [file, setFile] = useState<LoadedFile | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [load, setLoad] = useState<Load | null>(null);
  useEffect(() => {
    let alive = true;
    setFile(null);
    setError(null);
    loadBlob(doc.id, doc.file_type, (read, total) => alive && setLoad({ read, total }))
      .then((f) => alive && setFile(f))
      .catch((err) => alive && setError(errorText(err)));
    return () => {
      alive = false;
    };
  }, [doc.id, doc.file_type, attempt]);
  return { file, error, load };
}

function Status({ children }: { children: string }) {
  return (
    <p role="status" className="preview-status">
      {children}
    </p>
  );
}

// ---- PowerPoint ---------------------------------------------------------------------------------------------

// The slides are drawn into a frame without scripts: links in a presentation cannot navigate the page.
const SLIDE_FRAME = `<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data: blob:; font-src data: blob:; media-src blob:">
<style>html,body{margin:0;height:100%;background:#e8ecf2;color:#111827}body{padding:16px;box-sizing:border-box;overflow:auto}*{box-sizing:border-box}</style>
</head><body></body></html>`;

/** A .pptx one slide at a time, scaled to the panel, with page navigation (DA's PowerPointPreview). */
export function PptxView({ doc }: { doc: DocumentItem }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [frameDoc, setFrameDoc] = useState<Document | null>(null);
  const viewerRef = useRef<PptxViewer | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [count, setCount] = useState(0);
  const [page, setPage] = useState(0);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [partial, setPartial] = useState(false);
  const [load, setLoad] = useState<Load | null>(null);

  useEffect(() => {
    if (!frameDoc) return undefined;
    const controller = new AbortController();
    let viewer: PptxViewer | undefined;
    const host = frameDoc.createElement('div');
    frameDoc.body.replaceChildren(host);
    setCount(0);
    setPage(0);
    setBusy(true);
    setError('');
    setPartial(false);
    const blockNavigation = (event: Event) => {
      event.preventDefault();
      event.stopPropagation();
    };
    frameDoc.addEventListener('click', blockNavigation, true);
    (async () => {
      let read = false;
      try {
        const file = await loadBlob(doc.id, doc.file_type, (r, total) => !controller.signal.aborted && setLoad({ read: r, total }));
        const buffer = await file.blob.arrayBuffer();
        read = true;
        const { PptxViewer, RECOMMENDED_ZIP_LIMITS } = await import('@aiden0z/pptx-renderer');
        if (controller.signal.aborted) return;
        viewer = new PptxViewer(host, {
          fitMode: 'contain',
          zipLimits: RECOMMENDED_ZIP_LIMITS,
          lazySlides: true,
          lazyMedia: true,
          // the optional EMF/PDF fallback would load a second PDF.js; it stays off as in DA
          pdfjs: false,
          onSlideChange: (index) => !controller.signal.aborted && setPage(index),
          onNodeError: () => !controller.signal.aborted && setPartial(true),
          onSlideError: () => !controller.signal.aborted && setError('这一页没能显示，可以重试或下载原文件'),
        });
        viewerRef.current = viewer;
        await viewer.open(buffer, { renderMode: 'slide', signal: controller.signal });
        if (controller.signal.aborted) return;
        if (!viewer.slideCount) throw new Error('empty presentation');
        setCount(viewer.slideCount);
      } catch (err) {
        if (!controller.signal.aborted) setError(read ? '演示文稿没能显示，可以重试或下载原文件' : `原文件读取失败：${errorText(err)}`);
      } finally {
        if (!controller.signal.aborted) setBusy(false);
      }
    })();
    return () => {
      controller.abort();
      if (viewerRef.current === viewer) viewerRef.current = null;
      viewer?.destroy();
      host.remove();
      frameDoc.removeEventListener('click', blockNavigation, true);
    };
  }, [frameDoc, doc.id, doc.file_type, attempt]);

  // fit a whole slide into the frame's height; the renderer measures its container again after a resize
  useEffect(() => {
    const element = frame.current;
    const viewer = viewerRef.current;
    const host = frameDoc?.body.firstElementChild as HTMLElement | null;
    if (!count || !element || !viewer || !host) return undefined;
    let lastWidth = 0;
    let disposed = false;
    const fit = () => {
      host.style.maxWidth = `${Math.floor((Math.max(1, element.clientHeight - 34) * viewer.slideWidth) / viewer.slideHeight)}px`;
      host.style.margin = '0 auto';
      const width = host.clientWidth;
      if (width > 0 && width !== lastWidth) {
        lastWidth = width;
        void viewer.renderSlide(viewer.currentSlideIndex).catch(() => !disposed && setError('这一页没能显示，可以重试或下载原文件'));
      }
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(element);
    return () => {
      disposed = true;
      observer.disconnect();
    };
  }, [count, frameDoc, attempt]);

  const goTo = async (index: number) => {
    const viewer = viewerRef.current;
    if (!viewer || busy || index < 0 || index >= count) return;
    setBusy(true);
    setError('');
    setPartial(false);
    try {
      await viewer.goToSlide(index);
    } catch {
      if (viewerRef.current === viewer) setError('这一页没能显示，可以重试或下载原文件');
    } finally {
      if (viewerRef.current === viewer) setBusy(false);
    }
  };

  const status = error || (busy && !count ? '正在读取演示文稿…' : partial ? `第 ${page + 1} / ${count} 页（部分元素没能显示）` : `第 ${page + 1} / ${count} 页`);
  return (
    <section className="ppt-view" aria-label="PowerPoint 预览">
      {count > 0 ? (
        <nav className="preview-nav" aria-label="翻页">
          <Button size="sm" disabled={busy || page === 0} aria-label="上一页" icon={<ChevronLeft size={15} />} onClick={() => void goTo(page - 1)} />
          <label>
            幻灯片
            <select className="select" aria-label="选择幻灯片" value={page} disabled={busy} onChange={(e) => void goTo(Number(e.target.value))}>
              {Array.from({ length: count }, (_, i) => (
                <option key={i} value={i}>
                  第 {i + 1} 页
                </option>
              ))}
            </select>
            <span className="num"> / {count}</span>
          </label>
          <Button size="sm" disabled={busy || page === count - 1} aria-label="下一页" icon={<ChevronRight size={15} />} onClick={() => void goTo(page + 1)} />
        </nav>
      ) : null}
      <Status>{status}</Status>
      {busy && !count && load ? <Loading load={load} /> : null}
      {error ? (
        <div className="preview-retry">
          <Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
            重试
          </Button>
        </div>
      ) : null}
      <iframe
        ref={frame}
        title="幻灯片"
        className="ppt-frame"
        sandbox="allow-same-origin"
        srcDoc={SLIDE_FRAME}
        onLoad={(e) => setFrameDoc(e.currentTarget.contentDocument)}
      />
    </section>
  );
}

// ---- Excel --------------------------------------------------------------------------------------------------

type SheetTools = typeof import('./sheet');

/** An .xlsx / .xls as a grid of at most 100 rows × 20 columns at a time, with sheet and cell navigation (DA's ExcelPreview). */
export function SheetView({ doc }: { doc: DocumentItem }) {
  const [attempt, setAttempt] = useState(0);
  const { file, error: readError, load } = useOriginal(doc, attempt);
  const [loaded, setLoaded] = useState<{ book: Workbook; tools: SheetTools } | null>(null);
  const [error, setError] = useState('');
  const [sheetIndex, setSheetIndex] = useState(0);
  const [rowPage, setRowPage] = useState(0);
  const [colPage, setColPage] = useState(0);
  const [address, setAddress] = useState('');
  const [addressError, setAddressError] = useState('');
  const [selected, setSelected] = useState('');
  const grid = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!file) return undefined;
    let alive = true;
    setLoaded(null);
    setError('');
    (async () => {
      try {
        const [bytes, tools] = await Promise.all([file.blob.arrayBuffer(), import('./sheet')]);
        const book = tools.readWorkbook(bytes);
        if (!alive) return;
        setSheetIndex(Math.max(0, book.sheets.findIndex((s) => !s.hidden)));
        setRowPage(0);
        setColPage(0);
        setSelected('');
        setAddress('');
        setLoaded({ book, tools });
      } catch (err) {
        if (alive) setError(`表格没能打开：${errorText(err)}`);
      }
    })();
    return () => {
      alive = false;
    };
  }, [file]);

  useEffect(() => {
    if (selected) grid.current?.querySelector<HTMLElement>(`[data-cell="${selected}"]`)?.scrollIntoView({ block: 'center', inline: 'center' });
  }, [selected, rowPage, colPage]);

  if (readError) return <div className="error-box">{readError}</div>;
  if (!file) return <Loading load={load} />;
  if (error) {
    return (
      <>
        <div className="error-box">{error}</div>
        <div className="preview-retry">
          <Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
            重试
          </Button>
        </div>
      </>
    );
  }
  if (!loaded) return <Status>正在打开表格…</Status>;

  const { book, tools } = loaded;
  const sheet = book.sheets[sheetIndex];
  const ROWS = tools.SHEET_ROWS;
  const COLS = tools.SHEET_COLS;
  const rowStart = rowPage * ROWS;
  const colStart = colPage * COLS;
  const rowEnd = Math.min(sheet.range.e.r, rowStart + ROWS - 1);
  const colEnd = Math.min(sheet.range.e.c, colStart + COLS - 1);

  const pickSheet = (index: number) => {
    setSheetIndex(index);
    setRowPage(0);
    setColPage(0);
    setSelected('');
    setAddress('');
    setAddressError('');
  };
  const jump = (event: FormEvent) => {
    event.preventDefault();
    let cell = tools.parseCellAddress(address, sheet);
    if (!cell) {
      setAddressError('请输入这张表范围内的单元格地址，如 B12');
      return;
    }
    cell = tools.mergeAt(sheet, cell.r, cell.c)?.s ?? cell;
    const target = tools.cellAddress(cell);
    setAddressError('');
    setSelected(target);
    setRowPage(Math.floor(cell.r / ROWS));
    setColPage(Math.floor(cell.c / COLS));
    grid.current?.querySelector<HTMLElement>(`[data-cell="${target}"]`)?.scrollIntoView({ block: 'center', inline: 'center' });
  };

  return (
    <section className="sheet-view" aria-label="Excel 预览">
      <div className="preview-nav preview-nav-start">
        <label>
          工作表
          <select className="select" aria-label="工作表" value={sheetIndex} onChange={(e) => pickSheet(Number(e.target.value))}>
            {book.sheets.map((s, i) => (
              <option key={`${i}-${s.name}`} value={i}>
                {s.name}
                {s.hidden ? '（隐藏）' : ''}
              </option>
            ))}
          </select>
        </label>
        <form className="sheet-jump" onSubmit={jump}>
          <input className="input" aria-label="单元格地址" placeholder="如 B12" value={address} onChange={(e) => setAddress(e.target.value)} />
          <Button size="sm" type="submit">
            跳转
          </Button>
        </form>
        {addressError ? (
          <span role="alert" className="field-error">
            {addressError}
          </span>
        ) : null}
      </div>
      <div className="preview-nav preview-nav-start muted">
        <Button size="sm" disabled={!rowPage} onClick={() => setRowPage(rowPage - 1)}>
          上 {ROWS} 行
        </Button>
        <span className="num">
          第 {rowStart + 1}–{rowEnd + 1} 行
        </span>
        <Button size="sm" disabled={rowEnd >= sheet.range.e.r} onClick={() => setRowPage(rowPage + 1)}>
          下 {ROWS} 行
        </Button>
        {sheet.range.e.c >= COLS ? (
          <>
            <Button size="sm" disabled={!colPage} onClick={() => setColPage(colPage - 1)}>
              左 {COLS} 列
            </Button>
            <span className="num">
              {tools.columnName(colStart)}–{tools.columnName(colEnd)} 列
            </span>
            <Button size="sm" disabled={colEnd >= sheet.range.e.c} onClick={() => setColPage(colPage + 1)}>
              右 {COLS} 列
            </Button>
          </>
        ) : null}
        <span className="sheet-size num">{sheet.cells.size ? `${sheet.range.e.r + 1} 行 × ${sheet.range.e.c + 1} 列` : '空工作表'}</span>
      </div>
      <div className="preview-grid" ref={grid}>
        <table aria-label={`工作表 ${sheet.name}`}>
          <thead>
            <tr>
              <th aria-label="行号" />
              {Array.from({ length: colEnd - colStart + 1 }, (_, i) => (
                <th key={i} scope="col">
                  {tools.columnName(colStart + i)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Array.from({ length: rowEnd - rowStart + 1 }, (_, ri) => {
              const row = rowStart + ri;
              return (
                <tr key={row}>
                  <th scope="row">{row + 1}</th>
                  {Array.from({ length: colEnd - colStart + 1 }, (_, ci) => {
                    const col = colStart + ci;
                    const here = tools.cellAddress({ r: row, c: col });
                    const merge = tools.mergeAt(sheet, row, col);
                    // a merged range is drawn once, from its first cell on this page
                    if (merge && (row !== Math.max(merge.s.r, rowStart) || col !== Math.max(merge.s.c, colStart))) return null;
                    const source = merge ? tools.cellAddress(merge.s) : here;
                    const cell = sheet.cells.get(source);
                    const title = [source, merge ? `合并单元格 ${tools.rangeAddress(merge)}` : '', cell?.formula ? `公式 =${cell.formula}` : '']
                      .filter(Boolean)
                      .join('  ');
                    return (
                      <td
                        key={col}
                        data-cell={here}
                        data-selected={selected === here || undefined}
                        rowSpan={merge ? Math.min(merge.e.r, rowEnd) - row + 1 : undefined}
                        colSpan={merge ? Math.min(merge.e.c, colEnd) - col + 1 : undefined}
                        title={title}
                        onClick={() => {
                          setSelected(here);
                          setAddress(here);
                          setAddressError('');
                        }}
                      >
                        {cell?.text ?? ''}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="preview-note muted">公式显示 Excel 保存时的计算结果，不在页面里重新计算；悬停单元格可以看到地址和公式。</p>
    </section>
  );
}

// ---- CSV ----------------------------------------------------------------------------------------------------

/** A .csv as the table it holds, 100 rows a page, decoded and split here (DA's CsvPreview). */
export function CsvView({ doc }: { doc: DocumentItem }) {
  const tooLarge = (doc.file_size ?? 0) > WHOLE_TEXT_MAX_BYTES;
  return tooLarge ? <Empty title={TOO_LARGE} /> : <CsvTableView doc={doc} />;
}

function CsvTableView({ doc }: { doc: DocumentItem }) {
  const { file, error: readError, load } = useOriginal(doc);
  const [table, setTable] = useState<CsvTable | null>(null);
  const [error, setError] = useState('');
  const [page, setPage] = useState(0);
  const grid = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!file) return undefined;
    let alive = true;
    setTable(null);
    setPage(0);
    file.blob
      .arrayBuffer()
      .then((bytes) => {
        if (!alive) return;
        if (bytes.byteLength > WHOLE_TEXT_MAX_BYTES) setError(TOO_LARGE);
        else setTable(parseCsvTable(decodeCsvBytes(bytes)));
      })
      .catch((err) => alive && setError(`CSV 没能打开：${errorText(err)}`));
    return () => {
      alive = false;
    };
  }, [file]);

  if (readError || error) return <div className="error-box">{readError || error}</div>;
  if (!file) return <Loading load={load} />;
  if (!table) return <Status>正在打开 CSV…</Status>;
  if (!table.headers.length) return <Empty title="原文件是空的" />;

  const total = table.rows.length;
  const start = page * CSV_PREVIEW_PAGE_ROWS;
  const end = Math.min(total, start + CSV_PREVIEW_PAGE_ROWS);
  const cut = table.truncatedRows ? `；只显示前 ${CSV_PREVIEW_MAX_ROWS.toLocaleString()} 行，后面还有 ${table.truncatedRows.toLocaleString()} 行` : '';
  const turn = (to: number) => {
    setPage(to);
    grid.current?.scrollTo(0, 0);
  };
  return (
    <section className="csv-view" aria-label="CSV 预览">
      <Status>{`分隔符「${delimiterLabel(table.delimiter)}」，共 ${total.toLocaleString()} 行 × ${table.headers.length} 列${cut}`}</Status>
      {total > 0 ? (
        <div className="preview-nav preview-nav-start muted">
          <Button size="sm" disabled={!page} onClick={() => turn(page - 1)}>
            上一页
          </Button>
          <span className="num">
            第 {start + 1}–{end} 行
          </span>
          <Button size="sm" disabled={end >= total} onClick={() => turn(page + 1)}>
            下一页
          </Button>
        </div>
      ) : null}
      <div className="preview-grid" ref={grid}>
        <table aria-label={`${doc.title} 的数据`}>
          <thead>
            <tr>
              <th aria-label="行号" />
              {table.headers.map((h, i) => (
                <th key={i} scope="col">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {table.rows.slice(start, end).map((row, offset) => (
              <tr key={start + offset}>
                <th scope="row">{start + offset + 1}</th>
                {table.headers.map((_, i) => (
                  <td key={i}>{row[i] ?? ''}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// ---- HTML ---------------------------------------------------------------------------------------------------

/**
 * An .html / .htm as a browser shows it, in a frame sandboxed with `allow-scripts` and without `allow-same-origin`:
 * the page gets an opaque origin, so its scripts cannot reach this page, its storage or its cookies. Do not add
 * `allow-same-origin` (it would turn an uploaded page into stored XSS), and do not open it in a tab of its own.
 */
export function HtmlView({ doc }: { doc: DocumentItem }) {
  const tooLarge = (doc.file_size ?? 0) > WHOLE_TEXT_MAX_BYTES;
  return tooLarge ? <Empty title={TOO_LARGE} /> : <HtmlFrame doc={doc} />;
}

function HtmlFrame({ doc }: { doc: DocumentItem }) {
  const { file, error, load } = useOriginal(doc);
  const [html, setHtml] = useState<string | null>(null);
  useEffect(() => {
    if (!file) return undefined;
    let alive = true;
    void file.blob.text().then((text) => alive && setHtml(text));
    return () => {
      alive = false;
    };
  }, [file]);
  if (error) return <div className="error-box">{error}</div>;
  if (!file || html === null) return <Loading load={load} />;
  return (
    <section className="html-view" aria-label="网页预览">
      <Status>网页在隔离的区域里显示，离线时外部图片、样式可能加载不出来</Status>
      <iframe className="html-frame" title={doc.title} sandbox="allow-scripts" srcDoc={html} />
    </section>
  );
}

// ---- Markdown and text --------------------------------------------------------------------------------------

/** A .md / .txt read 256 KB at a time; Markdown opens in the reading view and switches to its source (DA's TextFilePreview). */
export function TextView({ doc, ranged }: { doc: DocumentItem; ranged: boolean }) {
  const markdown = /^(md|markdown)$/i.test(doc.file_type ?? '');
  const [text, setText] = useState('');
  const [next, setNext] = useState<number | null>(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [source, setSource] = useState(!markdown);
  const decoder = useRef(new TextDecoder('utf-8'));
  const generation = useRef(0);

  const step = useCallback(
    async (begin: number) => {
      const mine = generation.current;
      setBusy(true);
      try {
        if (!ranged) {
          const file = await loadBlob(doc.id, doc.file_type);
          const all = new TextDecoder('utf-8').decode(await file.blob.arrayBuffer());
          if (mine !== generation.current) return;
          setText(all);
          setNext(null);
          return;
        }
        const { bytes, total } = await readRange(doc.id, begin, begin + TEXT_STEP_BYTES);
        if (mine !== generation.current) return;
        const after = nextTextOffset(begin, bytes.length, total);
        // streaming keeps a character split across two steps whole
        const chunk = decoder.current.decode(bytes, { stream: after !== null });
        setText((cur) => cur + chunk);
        setNext(after);
      } catch (err) {
        if (mine === generation.current) setError(`原文件读取失败：${errorText(err)}`);
      } finally {
        if (mine === generation.current) setBusy(false);
      }
    },
    [doc.id, doc.file_type, ranged],
  );

  useEffect(() => {
    generation.current += 1;
    decoder.current = new TextDecoder('utf-8');
    setText('');
    setNext(0);
    setError('');
    setSource(!markdown);
    void step(0);
  }, [step, markdown]);

  const view = markdown && !source ? 'Markdown 阅读视图' : '原始文本';
  const status = error || (!text && busy ? '正在读取原文件…' : `${view}${next !== null ? '，还有后续内容，可点「加载下一段」' : ''}`);
  const body = useMemo(() => (markdown && !source ? <Markdown text={text} /> : <PlainText text={text} />), [markdown, source, text]);
  return (
    <section className="text-view" aria-label="文本预览">
      <div className="preview-nav preview-nav-start">
        {markdown && text ? (
          <Button size="sm" aria-pressed={source} onClick={() => setSource(!source)}>
            {source ? '阅读视图' : '查看原始文本'}
          </Button>
        ) : null}
        {next !== null && next > 0 ? (
          <Button size="sm" disabled={busy} onClick={() => void step(next)}>
            {busy ? '加载中…' : '加载下一段'}
          </Button>
        ) : null}
      </div>
      <Status>{status}</Status>
      {text ? body : !busy && !error ? <Empty title="原文件是空的" /> : null}
    </section>
  );
}
