import { useEffect, useRef, useState } from 'react';

/** The document's original (a PDF) at the cited page, or why it isn't shown. */
export default function OriginalPane({
  filename,
  page,
  original,
}: {
  filename: string;
  page: number;
  original: { url: string | null; error: string | null; retry?: () => void } | null | undefined;
}) {
  const frameRef = useRef<HTMLIFrameElement>(null);
  // Keys pressed inside the browser's PDF viewer never reach this page: after a click
  // into the PDF, Escape can't close the viewer and Tab stays in the PDF. Said while
  // it holds focus, with a way back (the frame is out of the Tab order otherwise).
  const [pdfHasKeys, setPdfHasKeys] = useState(false);
  useEffect(() => {
    const onBlur = () => {
      // The window loses focus to the frame a moment before activeElement says so.
      setTimeout(() => setPdfHasKeys(document.activeElement === frameRef.current), 0);
    };
    const onFocus = () => setPdfHasKeys(false);
    window.addEventListener('blur', onBlur);
    window.addEventListener('focus', onFocus);
    return () => {
      window.removeEventListener('blur', onBlur);
      window.removeEventListener('focus', onFocus);
    };
  }, []);
  return (
    <div className="document-viewer__pdf" data-testid="viewer-original">
      {original?.error && (
        <p className="document-viewer__error" role="alert">
          {original.error}{' '}
          {original.retry && (
            <button
              type="button"
              className="document-viewer__pdf-keys-back"
              onClick={original.retry}
              data-testid="viewer-original-retry"
            >
              Try again
            </button>
          )}
        </p>
      )}
      {!original?.error && !original?.url && (
        <p className="document-viewer__loading">Loading the original…</p>
      )}
      {original?.url && pdfHasKeys && (
        <p className="document-viewer__pdf-keys" role="status" data-testid="viewer-pdf-keys">
          Keys go to the PDF now.{' '}
          <button
            type="button"
            className="document-viewer__pdf-keys-back"
            onClick={() => setPdfHasKeys(false)}
          >
            Back to the viewer
          </button>{' '}
          (then Escape closes it)
        </p>
      )}
      {original?.url && (
        <iframe
          ref={frameRef}
          className="document-viewer__pdf-frame"
          title={`${filename}, page ${page}`}
          src={`${original.url}#page=${page}`}
          // Out of the Tab order: keys pressed inside the PDF never reach the viewer's
          // dialog, so tabbing in left Escape and the Tab trap dead. A click still
          // scrolls and zooms it (and says how to get back).
          tabIndex={-1}
          data-testid="viewer-original-frame"
        />
      )}
    </div>
  );
}
