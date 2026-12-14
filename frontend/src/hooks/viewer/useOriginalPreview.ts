import { useEffect, useRef, useState } from 'react';
import { ApiClientError, api } from '../../api/client';

export interface OriginalPreview {
  filename: string;
  url: string | null;
  error: string | null;
  /** The PDF's bytes (set with ``url``), for the pane that marks a quote on its page. */
  blob?: Blob;
  /** Fetch it again (set with ``error``): a failure used to stick for the document. */
  retry?: () => void;
}

// The original's download and blob URL, owned per document (see the effects below).
interface OriginalFetch {
  filename: string;
  controller: AbortController;
  url: string | null;
}

/** ``filename``'s stored original (a PDF) as a blob URL for the viewer's frame, fetched
 *  once ``wanted`` (the Original mode) first asks for it; null until then, and for any
 *  other document than ``filename``. */
export function useOriginalPreview(
  filename: string,
  wanted: boolean,
  workspace?: string,
): OriginalPreview | null {
  const [originalState, setOriginal] = useState<OriginalPreview | null>(null);
  // Bumped by retry: the effect below fetches again for the same document.
  const [attempt, setAttempt] = useState(0);
  const original = originalState?.filename === filename ? originalState : null;
  const originalFetchRef = useRef<OriginalFetch | null>(null);

  // The original is fetched the first time it is asked for, once per document: the
  // browser's PDF viewer shows it from a blob URL, since an <iframe src> to the API
  // couldn't send the X-API-Key header. The download and the URL belong to the document,
  // not the mode: switching to Passages and back shows the same copy (revoking it there
  // left the frame pointing at a dead URL), and only another document or closing the
  // viewer cancels the download and frees the URL.
  useEffect(
    () => () => {
      const fetched = originalFetchRef.current;
      originalFetchRef.current = null;
      fetched?.controller.abort();
      if (fetched?.url) URL.revokeObjectURL(fetched.url);
    },
    [filename, workspace],
  );
  useEffect(() => {
    if (!wanted || originalFetchRef.current?.filename === filename) return;
    const fetched: OriginalFetch = { filename, controller: new AbortController(), url: null };
    originalFetchRef.current = fetched;
    const { signal } = fetched.controller;
    setOriginal({ filename, url: null, error: null });
    api
      .getDocumentOriginal(filename, signal, workspace)
      .then((blob) => {
        if (signal.aborted) return;
        // Typed explicitly: the browser shows a PDF only for application/pdf.
        const pdf = new Blob([blob], { type: 'application/pdf' });
        fetched.url = URL.createObjectURL(pdf);
        setOriginal({ filename, url: fetched.url, error: null, blob: pdf });
      })
      .catch((err) => {
        if (signal.aborted) return;
        // Forgotten, so asking again (retry, or Original chosen again) fetches again.
        if (originalFetchRef.current === fetched) originalFetchRef.current = null;
        const missing = err instanceof ApiClientError && err.statusCode === 404;
        setOriginal({
          filename,
          url: null,
          retry: missing ? undefined : () => setAttempt((count) => count + 1),
          error:
            err instanceof ApiClientError && err.statusCode === 404
              ? 'The original file is not stored for this document.'
              : err instanceof ApiClientError
                ? err.message
                : 'Could not load the original.',
        });
      });
  }, [wanted, filename, workspace, attempt]);
  return original;
}
