import { useEffect, useRef, useState } from 'react';
import { findQuote } from '../../utils/pdfQuote';
import './PdfQuotePane.css';

/** Pages rendered at most: the cited page and the ones a passage crossing pages spans. */
const MAX_PAGES = 3;

type PdfJs = typeof import('pdfjs-dist');

let pdfjsPromise: Promise<PdfJs> | null = null;

/** pdf.js, loaded on first use (its own chunk), with its worker: a same-origin module
 *  script the build emits, so the page's Content-Security-Policy (script-src 'self')
 *  allows it as it is. */
function loadPdfJs(): Promise<PdfJs> {
  pdfjsPromise ??= import('pdfjs-dist')
    .then((pdfjs) => {
      if (!pdfjs.GlobalWorkerOptions.workerPort) {
        pdfjs.GlobalWorkerOptions.workerPort = new Worker(
          new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url),
          { type: 'module' },
        );
      }
      return pdfjs;
    })
    .catch((error: unknown) => {
      // Forgotten, so the next PDF tries again: a load that failed once (a network
      // blip, a deploy that replaced the chunk) left every later one on the fallback.
      pdfjsPromise = null;
      throw error;
    });
  return pdfjsPromise;
}

// The document last shown, while the shared worker closes it: one opened meanwhile was
// refused, and the pane fell back to the browser's viewer, without the marks.
let closing: Promise<unknown> = Promise.resolve();

type Found = 'searching' | 'found' | 'missing';

/** The cited page(s) of a PDF original drawn with pdf.js, the passage's quoted
 *  sentences marked on them (found in the page's own text, see ``findQuote``). Calls
 *  ``onFailed`` when pdf.js can't show the file, so the viewer falls back to the
 *  browser's PDF viewer at the page. */
export interface PdfQuotePaneProps {
  filename: string;
  blob: Blob;
  page: number;
  pageEnd?: number | null;
  quotes: readonly string[];
  onFailed: () => void;
  onBrowserViewer: () => void;
}

export default function PdfQuotePane({
  filename,
  blob,
  page,
  pageEnd,
  quotes,
  onFailed,
  onBrowserViewer,
}: PdfQuotePaneProps) {
  const pagesRef = useRef<HTMLDivElement>(null);
  const [found, setFound] = useState<Found>('searching');
  const quoteKey = quotes.join('\u0000');

  useEffect(() => {
    let cancelled = false;
    let destroy: (() => void) | null = null;
    const host = pagesRef.current;
    if (!host) return undefined;
    host.replaceChildren();
    setFound('searching');
    (async () => {
      const pdfjs = await loadPdfJs();
      const data = new Uint8Array(await blob.arrayBuffer());
      await closing;
      // Each await is a point where a newer run (another page, another document) or
      // closing the viewer may have taken over: this one stops there, touching nothing.
      if (cancelled) return;
      // No WebAssembly (the policy has no 'wasm-unsafe-eval'): pdf.js decodes images in
      // JavaScript instead. Its own console output is off: a file it half-reads is
      // shown as well as it can be, or handed to the browser's viewer.
      const task = pdfjs.getDocument({ data, useWasm: false, verbosity: -1, enableXfa: false });
      destroy = () => {
        closing = Promise.allSettled([closing, task.destroy()]);
      };
      const pdf = await task.promise;
      if (cancelled) return;
      const first = Math.min(Math.max(page, 1), pdf.numPages);
      const last = Math.min(Math.max(pageEnd ?? first, first), first + MAX_PAGES - 1, pdf.numPages);
      const marked: HTMLElement[] = [];
      for (let number = first; number <= last && !cancelled; number += 1) {
        const pdfPage = await pdf.getPage(number);
        if (cancelled) return;
        const width = pdfPage.getViewport({ scale: 1 }).width;
        const scale = Math.min(Math.max((host.clientWidth || 800) / width, 0.5), 3);
        const viewport = pdfPage.getViewport({ scale });
        const sheet = document.createElement('div');
        sheet.className = 'pdf-quote__page';
        sheet.style.width = `${viewport.width}px`;
        sheet.style.height = `${viewport.height}px`;
        sheet.style.setProperty('--total-scale-factor', String(scale));
        sheet.dataset.page = String(number);
        const canvas = document.createElement('canvas');
        const ratio = window.devicePixelRatio || 1;
        canvas.width = Math.floor(viewport.width * ratio);
        canvas.height = Math.floor(viewport.height * ratio);
        canvas.style.width = `${viewport.width}px`;
        canvas.style.height = `${viewport.height}px`;
        const text = document.createElement('div');
        text.className = 'textLayer';
        sheet.append(canvas, text);
        host.append(sheet);
        await pdfPage.render({
          canvas,
          viewport,
          transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0],
        }).promise;
        const content = await pdfPage.getTextContent();
        if (cancelled) return;
        const layer = new pdfjs.TextLayer({ textContentSource: content, container: text, viewport });
        await layer.render();
        if (cancelled) return;
        for (const quote of quotes) {
          for (const index of findQuote(layer.textContentItemsStr, quote) ?? []) {
            const div = layer.textDivs[index];
            if (!div) continue;
            div.classList.add('pdf-quote__mark');
            marked.push(div);
          }
        }
      }
      if (cancelled) return;
      setFound(marked.length > 0 ? 'found' : 'missing');
      marked[0]?.scrollIntoView({ block: 'center' });
    })().catch(() => {
      if (!cancelled) onFailed();
    });
    return () => {
      cancelled = true;
      destroy?.();
    };
    // quoteKey stands for quotes (a new array each render with the same strings).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [blob, page, pageEnd, quoteKey, onFailed]);

  return (
    <div className="pdf-quote" data-testid="viewer-pdf-quote">
      <p className="pdf-quote__status" role="status">
        {found === 'searching' && 'Finding the quote on the page…'}
        {found === 'found' && 'The quoted passage is marked.'}
        {found === 'missing' &&
          "The quote isn't in this page's text (it may be in a table, a picture or a scan)."}{' '}
        <button
          type="button"
          className="document-viewer__pdf-keys-back"
          onClick={onBrowserViewer}
          data-testid="viewer-pdf-browser"
        >
          Open in the browser's PDF viewer
        </button>
      </p>
      <div
        ref={pagesRef}
        className="pdf-quote__pages"
        aria-label={`${filename}, page ${page}`}
        data-testid="viewer-pdf-pages"
      />
    </div>
  );
}
