import { useCallback, useEffect, useRef, useSyncExternalStore } from 'react';
import type { CitationResponse } from '../api/types';
import { CITATION_PREFETCH_DWELL_MS } from '../appHelpers';
import { prefetchCitationContent } from '../utils/contentPrefetch';
import { modalDialogOpen } from '../utils/openDialog';

/** The hovered citation, held outside React state: as App state every pointer move on
 *  or off a citation re-rendered the whole app. Only the preview layer subscribes. */
export interface HoveredCitationStore {
  get: () => CitationResponse | null;
  set: (citation: CitationResponse | null) => void;
  subscribe: (listener: () => void) => () => void;
}

function hoveredCitationStore(): HoveredCitationStore {
  let current: CitationResponse | null = null;
  const listeners = new Set<() => void>();
  return {
    get: () => current,
    set: (citation) => {
      if (citation === current) return;
      current = citation;
      listeners.forEach((listener) => listener());
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}

/** The citation the pointer (or focus) rests on, previewed over the answer, and the
 *  viewer page it would open, fetched ahead once it has rested there a moment. */
export function useCitationPreview() {
  const storeRef = useRef<HoveredCitationStore | null>(null);
  storeRef.current ??= hoveredCitationStore();
  const store = storeRef.current;
  const setHoveredCitation = store.set;
  // A citation's viewer page is fetched once the pointer (or focus) rests on it a
  // moment: tabbing through an answer used to request a 61-chunk page per tab stop.
  const prefetchTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(prefetchTimerRef.current), []);
  const handleCitationLeave = useCallback(() => {
    clearTimeout(prefetchTimerRef.current);
    store.set(null);
  }, [store]);
  // A pointer or focus on a citation usually precedes a click on it: the viewer's code
  // and its first page start loading now, so the click opens it without waiting.
  const handleCitationHover = useCallback(
    (citation: CitationResponse) => {
      store.set(citation);
      clearTimeout(prefetchTimerRef.current);
      prefetchTimerRef.current = setTimeout(() => {
        void import('../components/DocumentViewer');
        // A passage of another workspace ("Also search") is read there by the viewer; a
        // prefetch here would ask the workspace in use for it (a 404).
        if (typeof citation.workspace !== 'string') {
          prefetchCitationContent(citation.filename, citation.chunk_id);
        }
      }, CITATION_PREFETCH_DWELL_MS);
    },
    [store],
  );

  return { hoveredCitationStore: store, setHoveredCitation, handleCitationHover, handleCitationLeave };
}

/** The hovered citation (re-rendering only the caller when it changes), dismissed by
 *  Escape while shown. */
export function useHoveredCitation(store: HoveredCitationStore): CitationResponse | null {
  const hovered = useSyncExternalStore(store.subscribe, store.get, store.get);
  // Escape dismisses the preview (WCAG 1.4.13: content shown on hover or focus can be
  // dismissed without moving the pointer or focus).
  useEffect(() => {
    if (!hovered) return;
    // Captured, and stopped there: this Escape is the preview's alone. Reaching the
    // composer too, it also stopped the answer being written.
    // A preview shown inside a dialog (the Inspector's overlay) keeps its Escape.
    const inDialog = modalDialogOpen();
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      if (!inDialog && modalDialogOpen()) {
        // A dialog opened over it (⌘K while still hovering): this Escape is the
        // dialog's, which took a second press when the preview kept it.
        store.set(null);
        return;
      }
      event.stopPropagation();
      event.preventDefault();
      store.set(null);
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [hovered, store]);
  return hovered;
}
