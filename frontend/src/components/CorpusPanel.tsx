import {
  Suspense,
  lazy,
  memo,
  useCallback,
  useDeferredValue,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { DragEvent, RefObject } from 'react';
import { api, apiErrorMessage } from '../api/client';
import type { SavedAnswer } from '../hooks/useChat';
import { useStableHandler } from '../hooks/useStableHandler';
import { formatRelativeTime } from '../utils/relativeTime';
import { writeStored } from '../utils/safeStorage';
import {
  acceptedExtensions,
  uploadExtensions,
  DEFAULT_MAX_UPLOAD_BYTES,
  extensionsLabel,
  formatBytes,
  validateUploads,
} from '../utils/uploadValidation';
import type { RejectedFile } from '../utils/uploadValidation';
import BulkBar from './corpus/BulkBar';
// Loaded when first opened: most sessions never extract.
const ExtractionDialog = lazy(() => import('./corpus/ExtractionDialog'));
import ConfirmInline from './ConfirmInline';
import { progressPercent } from './corpus/cardHelpers';
import DocumentCard from './corpus/DocumentCard';
import { corpusTotals } from './corpus/cardHelpers';
import {
  droppedEntries,
  filesUnder,
  folderPickNote,
  hasFolder,
  pickFolderFiles,
  unchangedNote,
  withoutUnchanged,
} from '../utils/folderFiles';
import UrlIngestForm from './corpus/UrlIngestForm';
import FilePreview from './corpus/FilePreview';
import { UploadTagsField, ZipOptionsField } from './corpus/UploadFields';
import { SORT_LABELS, SORT_STORAGE_KEY, compareCards, loadSort, type SortKey } from './corpus/sorting';
import { MAX_TAGS_PER_DOCUMENT } from '../utils/tags';
import type { DocCard, DocumentMeta, UploadItem } from './corpus/types';
import './CorpusPanel.css';
import Icon from './Icon';

export type { DocumentMeta, UploadItem } from './corpus/types';

interface CorpusPanelProps {
  /** Tags every upload from this tab is given (until changed); absent: not offered. */
  uploadTags?: string[];
  onUploadTagsChange?: (tags: string[]) => void;
  /** Indexed documents, in display order. */
  filenames: string[];
  /** Their metadata. A document indexed moments ago may have none yet (it arrives with
   *  the next refresh); its card shows what it can. */
  documents: Record<string, DocumentMeta>;
  uploads: UploadItem[];
  onUpload: (files: File[]) => Promise<void>;
  onDelete: (filename: string) => Promise<void>;
  maxUploadBytes?: number;
  /** Upload suffixes the server accepts; the built-in list when absent. */
  supportedExtensions?: readonly string[];
  disabled?: boolean;
  // Lets the context panel's header "Upload" action open this same file dialog.
  browseInputRef?: RefObject<HTMLInputElement | null>;
  onRetryUpload?: (uploadId: string) => void;
  onDismissUpload?: (uploadId: string) => void;
  /** Stop an upload or re-index that is waiting or hasn't started writing yet. */
  onCancelUpload?: (uploadId: string) => void;
  onReindex?: (filename: string) => void;
  /** Another name for a document whose original is stored. */
  onRename?: (filename: string, newName: string) => void;
  /** Re-index several documents at once (the bulk bar): one listing refresh at the end.
   *  Without it the bulk bar calls `onReindex` per document. */
  onReindexMany?: (filenames: string[]) => void;
  /** Re-index every stale document that has a stored original, in one request. */
  onReindexAllStale?: () => void;
  /** Replace a document's tags; rejects with a message to show on failure. */
  onSetTags?: (filename: string, tags: string[]) => Promise<void>;
  /** The read-only API key: no upload or delete (the server would answer 403). */
  readOnly?: boolean;
  /** Download a document's stored original (RAW_DOCUMENT_DIR); absent when none are kept. */
  onOpenOriginal?: (filename: string) => void;
  /** Open a document's indexed text in the viewer, from its first passage. */
  onRead?: (filename: string) => void;
  /** Summarize one document, or compare two, as a turn in the conversation. */
  onSummarize?: (filenames: string[]) => void;
  /** Scope the open conversation to these documents. */
  onAskAbout?: (filenames: string[]) => void;
  /** The most documents one brief covers (the server's SUMMARY_MAX_DOCUMENTS). */
  summaryMaxDocuments?: number;
  /** The server reads fields out of documents (EXTRACTION_ENABLED). */
  canExtract?: boolean;
  /** Open the viewer at a passage (an extracted value's source). */
  onOpenSource?: (filename: string, chunkId: string, highlights?: string[], workspace?: string) => void;
  /** The document viewer is open: an extraction dialog that opened it waits hidden. */
  viewerOpen?: boolean;
  /** Fetch a URL-ingested document again; absent when URL ingest is off. */
  onRefreshFromUrl?: (filename: string) => void;
  /** Set how often a fetched document is checked again (null = the server's). */
  onSetRefreshInterval?: (filename: string, minutes: number | null) => void;
  /** Put an earlier original back (RAW_DOCUMENT_VERSIONS on, full key). */
  onRestoreVersion?: (filename: string, version: string) => void;
  findAnswersCiting?: (filename: string) => SavedAnswer[];
  queryLogEnabled?: boolean;
  onOpenAnswer?: (conversationId: string, turnId: string) => void;
  /** The workspace the panel shows (for per-card requests). */
  workspace?: string;
  /** Summaries can't be asked right now (booting, the key was refused): the buttons
   *  stay, disabled, like the composer's Send. */
  summarizeDisabled?: boolean;
  /** Index a document the server fetches from a URL; absent when that is off. */
  onUploadFromUrl?: (url: string) => void;
  /** A sitemap or feed's pages, added in the background. */
  onAddSitemap?: (url: string) => void;
  /** A zip of documents at a URL, imported in the background. */
  onAddArchiveUrl?: (url: string) => void;
  /** Offer "Preview a file…" (POST /documents/preview, full key). */
  canPreview?: boolean;
}

// Shared, so a card with no tags doesn't get a fresh [] (and a re-render) every time.
const NO_TAGS: string[] = [];
/** The nearest ancestor that scrolls (null: the page). */
function scrollParent(element: HTMLElement): HTMLElement | null {
  for (let parent = element.parentElement; parent; parent = parent.parentElement) {
    const { overflowY } = getComputedStyle(parent);
    if (overflowY === 'auto' || overflowY === 'scroll') return parent;
  }
  return null;
}

// Document cards mounted at a time (CorpusPanel's shownCards).
const CARD_BATCH = 200;

// An indexed document's card (CorpusPanel's indexedCards).
function indexedCard(filename: string, meta: DocumentMeta | undefined, reindexAvailable: boolean): DocCard {
  const count = meta?.chunks ?? 0;
  const parts = [`${count} ${count === 1 ? 'chunk' : 'chunks'}`];
  if (meta?.pages) parts.push(`${meta.pages} page${meta.pages === 1 ? '' : 's'}`);
  if (meta?.bytes !== undefined) parts.push(formatBytes(meta.bytes));
  if (meta?.uploadedAt !== undefined) parts.push(formatRelativeTime(meta.uploadedAt * 1000));
  const hasOriginal = meta?.reindexable ?? false;
  const canReindex = reindexAvailable && hasOriginal;
  // Only flagged when it can be acted on. Without a stored original there is nothing
  // to re-index from, and a document indexed before versions were recorded counts as
  // stale even if the current chunker produced it — a label the user can't clear.
  const isIncomplete = canReindex && (meta?.incomplete ?? false);
  const isStale = canReindex && ((meta?.stale ?? false) || isIncomplete);
  if (isIncomplete) parts.push('incomplete — re-index');
  else if (isStale) parts.push('older chunking');
  // Both copies are searched, and citations split between them.
  if (meta?.sameAs?.length) parts.push(`same content as ${meta.sameAs.join(', ')}`);
  return {
    key: `doc:${filename}`,
    filename,
    stale: isStale,
    incomplete: isIncomplete,
    canReindex,
    hasOriginal,
    status: 'indexed' as const,
    detail: parts.join(' · '),
    pct: 100,
    tags: meta?.tags.length ? meta.tags : NO_TAGS,
    bytes: meta?.bytes,
    uploadedAt: meta?.uploadedAt,
    sourceUrl: meta?.sourceUrl,
    urlRefresh: meta?.urlRefresh,
    ...(meta?.sameAs?.length ? { sameAs: meta.sameAs } : {}),
    ...(meta?.copyOf ? { copyOf: meta.copyOf } : {}),
  };
}

function CorpusPanel({
  filenames,
  documents,
  uploads,
  onUpload,
  onDelete,
  maxUploadBytes = DEFAULT_MAX_UPLOAD_BYTES,
  supportedExtensions,
  disabled,
  browseInputRef,
  onRetryUpload,
  onDismissUpload,
  onCancelUpload,
  onReindex,
  onRename,
  onReindexMany,
  onReindexAllStale,
  onSetTags,
  readOnly = false,
  onOpenOriginal,
  onRead,
  onSummarize,
  onAskAbout,
  summaryMaxDocuments,
  canExtract = false,
  onOpenSource,
  viewerOpen = false,
  onRefreshFromUrl,
  onSetRefreshInterval,
  onRestoreVersion,
  findAnswersCiting,
  queryLogEnabled,
  onOpenAnswer,
  workspace,
  summarizeDisabled = false,
  onUploadFromUrl,
  onAddSitemap,
  onAddArchiveUrl,
  canPreview = false,
  uploadTags,
  onUploadTagsChange,
}: CorpusPanelProps) {
  const [stagedFiles, setStagedFiles] = useState<File[]>([]);
  const [folderNote, setFolderNote] = useState<string | null>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  const [rejectedFiles, setRejectedFiles] = useState<RejectedFile[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [tagFilter, setTagFilter] = useState<string | null>(null);
  const [sort, setSort] = useState<SortKey>(loadSort);
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  const internalInputRef = useRef<HTMLInputElement>(null);
  const inputRef = browseInputRef ?? internalInputRef;
  const cardsRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  // Where focus goes after a confirmed delete: the card now in the deleted one's place.
  // Its Confirm button unmounts with it, which otherwise dropped focus to <body>.
  const refocusIndexRef = useRef<number | null>(null);
  // Files of this browser's still being sent or indexed — not re-indexes or a backup's
  // documents (no file of their own), which used to disable the upload input, so ⌘U and
  // the Upload buttons silently did nothing for as long as a re-index ran.
  const submitting = uploads.some((item) => item.status === 'uploading' && item.file !== undefined);

  const handleFilesChange = (fileList: FileList | File[] | null) => {
    if (!fileList || fileList.length === 0) return;
    const { accepted, rejected } = validateUploads(
      Array.from(fileList),
      maxUploadBytes,
      uploadExtensions(supportedExtensions),
    );
    setRejectedFiles(rejected);
    setStagedFiles((prev) => [...prev, ...accepted]);
  };

  // A folder's documents (picked, or dropped): one per name, other types left out,
  // with one line saying so instead of a rejection per stray file.
  const handleFolderFiles = async (files: File[]) => {
    const pick = pickFolderFiles(files, acceptedExtensions(supportedExtensions));
    const changed = await withoutUnchanged(pick.files, api.missingDocuments, uploadTags);
    pick.files = changed.files;
    handleFilesChange(pick.files);
    setFolderNote(
      [folderPickNote(pick), unchangedNote(changed.unchanged)].filter(Boolean).join(' ') || null,
    );
  };

  const removeStagedFile = (index: number) => {
    setStagedFiles((prev) => prev.filter((_, i) => i !== index));
  };

  const handleSubmit = async () => {
    if (stagedFiles.length === 0 || submitting) return;
    const files = stagedFiles;
    setStagedFiles([]);
    setRejectedFiles([]);
    setFolderNote(null);
    if (inputRef.current) inputRef.current.value = '';
    await onUpload(files);
  };

  const handleDragOver = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault();
    setDragOver(true);
  };

  const handleDragLeave = () => setDragOver(false);

  // Staged even while an upload runs (Upload waits for it): the drop used to be
  // swallowed silently — marked handled, so the page-wide drop zone skipped it too.
  const handleDrop = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault();
    setDragOver(false);
    // Read during the event: the browser empties the item list once it returns.
    const entries = droppedEntries(event.dataTransfer);
    if (hasFolder(entries)) {
      void filesUnder(entries!).then(handleFolderFiles);
      return;
    }
    setFolderNote(null);
    handleFilesChange(event.dataTransfer.files);
  };

  const handleDelete = useStableHandler(async (filename: string) => {
    const cards = [...(cardsRef.current?.querySelectorAll<HTMLElement>('[data-corpus-card]') ?? [])];
    const index = cards.findIndex((card) => card.dataset.corpusCard === filename);
    setDeleting(filename);
    setDeleteError(null);
    // Set before the delete: the listing that drops the card can land while it runs.
    refocusIndexRef.current = index;
    try {
      await onDelete(filename);
    } catch (err) {
      refocusIndexRef.current = null;
      setDeleteError(apiErrorMessage(err, 'Failed to delete document.'));
    } finally {
      setDeleting(null);
      setConfirming(null);
    }
  });
  const cancelDelete = useCallback(() => setConfirming(null), []);
  const toggleSelect = useCallback((filename: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (!next.delete(filename)) next.add(filename);
      return next;
    });
  }, []);

  // An upload in flight for an already-indexed name (a re-upload) takes that document's
  // card over, so its progress shows; the index keeps serving the previous version.
  // Joined into a string, so the memo below survives the polls that don't change it.
  const inFlightKey = uploads
    .filter((item) => item.status === 'uploading')
    .map((item) => item.filename)
    .sort()
    .join('\n');
  // A Set, not Array.includes per upload card: with a large corpus that was a quadratic
  // scan on every render.
  const indexed = useMemo(() => new Set(filenames), [filenames]);
  // Each document's last card, reused while its metadata object is the same one
  // (useCorpus keeps an unchanged document's object across re-lists): one finished
  // upload rebuilt — and re-rendered — every card of a 5,000-document corpus.
  const cardCacheRef = useRef(new Map<string, { meta: DocumentMeta | undefined; reindex: boolean; card: DocCard }>());
  // Memoized, so an upload's progress poll keeps every indexed card's object (and so
  // its memoized DocumentCard) as it was.
  const indexedCards: DocCard[] = useMemo(() => {
    const inFlight = new Set(inFlightKey ? inFlightKey.split('\n') : []);
    const previous = cardCacheRef.current;
    const cache = new Map<string, { meta: DocumentMeta | undefined; reindex: boolean; card: DocCard }>();
    cardCacheRef.current = cache;
    const reindex = onReindex !== undefined;
    return filenames
      .filter((filename) => !inFlight.has(filename))
      .map((filename) => {
        const meta = documents[filename];
        const kept = previous.get(filename);
        if (kept && kept.meta === meta && kept.reindex === reindex) {
          cache.set(filename, kept);
          return kept.card;
        }
        const card = indexedCard(filename, meta, onReindex !== undefined);
        cache.set(filename, { meta, reindex, card });
        return card;
      });
  }, [filenames, documents, inFlightKey, onReindex]);



  // In-flight and failed uploads — including re-uploads of an indexed name, whose
  // failure leaves the previous version indexed (that card stays alongside). A
  // successful upload is shown by its indexed card, so it's left out here.
  const uploadCards: DocCard[] = uploads
    .filter((item) => item.status !== 'success')
    .map((item) => {
      const reindexing = indexed.has(item.filename);
      return item.status === 'error'
        ? {
            key: `upload:${item.id}`,
            uploadId: item.id,
            canRetry: item.file !== undefined || item.reindex === true || Boolean(item.sourceUrl),
            filename: item.filename,
            status: 'failed',
            detail: item.error ?? 'Ingestion failed.',
            pct: 0,
            error: item.error,
            tags: NO_TAGS,
          }
        : {
            key: `upload:${item.id}`,
            uploadId: item.id,
            filename: item.filename,
            status: 'indexing',
            cancelling: item.cancelling,
            detail: item.cancelling
              ? 'cancelling…'
              : item.progress?.state === 'waiting'
                ? 'waiting for room in the indexing queue…'
                : item.progress?.state === 'sending'
                  ? `sending ${progressPercent(item.progress)}%`
                  : `${reindexing ? 're-indexing' : 'indexing'} ${progressPercent(item.progress)}%`,
            pct: progressPercent(item.progress),
            tags: NO_TAGS,
          };
    });

  const availableTags = useMemo(
    () =>
      [...new Set(indexedCards.flatMap((card) => card.tags))].sort((a, b) =>
        a.localeCompare(b, undefined, { sensitivity: 'base' }),
      ),
    [indexedCards],
  );
  // A filter on a tag nobody carries any more would hide every card with no way back.
  const activeTag = tagFilter !== null && availableTags.includes(tagFilter) ? tagFilter : null;
  // Filtered a moment behind the typing: each keystroke in a 5,000-document corpus
  // unmounted or remounted thousands of cards before the next could show.
  const deferredQuery = useDeferredValue(searchQuery);
  const trimmedQuery = deferredQuery.trim().toLowerCase();
  const visibleIndexed = useMemo(() => {
    const matching = indexedCards.filter(
      (card) =>
        (trimmedQuery === '' || card.filename.toLowerCase().includes(trimmedQuery)) &&
        (activeTag === null || card.tags.includes(activeTag)),
    );
    const compare = compareCards(sort);
    return compare ? matching.sort(compare) : matching;
  }, [indexedCards, trimmedQuery, activeTag, sort]);
  const visibleUploads =
    trimmedQuery === ''
      ? uploadCards
      : uploadCards.filter((card) => card.filename.toLowerCase().includes(trimmedQuery));
  // The whole indexed corpus at a glance (pages and sizes only where the server
  // recorded them).
  const totals = useMemo(() => corpusTotals(filenames, documents), [filenames, documents]);
  // Uploads first: with a long corpus, a card at the end of the list (its progress, or
  // why it failed) was off screen, several thousand pixels down.
  const filteredCards = [...visibleUploads, ...visibleIndexed];
  const cardCount = indexedCards.length + uploadCards.length;

  // Selection is of the indexed documents on screen: one deleted (here or in another
  // tab) leaves it, and so does one the search or tag filter hides — "Delete 3" must
  // never include a document the user can't see.
  const selectedNames = useMemo(
    () => visibleIndexed.filter((card) => selected.has(card.filename)).map((card) => card.filename),
    [visibleIndexed, selected],
  );
  useEffect(() => {
    setSelected((prev) => {
      if (prev.size === 0) return prev;
      const visible = new Set(visibleIndexed.map((card) => card.filename));
      const kept = [...prev].filter((filename) => visible.has(filename));
      return kept.length === prev.size ? prev : new Set(kept);
    });
  }, [visibleIndexed]);
  // The read-only key selects too, but only to compare (the server allows it summaries);
  // the bar offers it nothing else.
  const canBulk =
    indexedCards.length > 1 &&
    (!readOnly || onSummarize !== undefined || onAskAbout !== undefined);
  const visibleNames = useMemo(() => visibleIndexed.map((card) => card.filename), [visibleIndexed]);
  const allVisibleSelected =
    visibleNames.length > 0 && visibleNames.every((filename) => selected.has(filename));
  const staleCount = useMemo(() => indexedCards.filter((card) => card.stale).length, [indexedCards]);
  // Every identical copy in the corpus but one of each set: what "delete the copies"
  // removes (the per-card "keep this" button does one set at a time).
  const copies = useMemo(
    () => indexedCards.filter((card) => card.copyOf).map((card) => card.filename),
    [indexedCards],
  );
  const [deletingCopies, setDeletingCopies] = useState<'confirm' | 'busy' | null>(null);
  // The documents the extraction dialog reads (open while set).
  const [extracting, setExtracting] = useState<string[] | null>(null);
  // The extraction last started in this workspace: reopening the dialog follows it.
  const [lastExtraction, setLastExtraction] = useState<{ id: string; workspace?: string } | null>(null);
  // The dialog opened the viewer at a value's passage: hidden (kept) until it closes.
  const [extractionAway, setExtractionAway] = useState(false);
  useEffect(() => {
    if (!viewerOpen) setExtractionAway(false);
  }, [viewerOpen]);
  // Cards mounted so far: CARD_BATCH more each time the end of the list nears the view,
  // from CARD_BATCH again when the filter or the order changes. A large corpus mounted
  // every card at once (seconds for 5,000) before the panel answered.
  const [shownCards, setShownCards] = useState(CARD_BATCH);
  useEffect(() => setShownCards(CARD_BATCH), [trimmedQuery, activeTag, sort]);
  const moreRef = useRef<HTMLDivElement>(null);
  const hasMore = filteredCards.length > shownCards;
  useEffect(() => {
    const sentinel = moreRef.current;
    if (!hasMore || !sentinel) return;
    if (typeof IntersectionObserver === 'undefined') {
      setShownCards(Number.POSITIVE_INFINITY);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setShownCards((shown) => shown + CARD_BATCH);
      },
      // The list scrolls inside its panel: with the viewport as root the panel clips
      // the sentinel, and the margin never mounted the next cards early.
      { root: scrollParent(sentinel), rootMargin: '800px 0px' },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasMore, shownCards]);

  const changeSort = (next: SortKey) => {
    setSort(next);
    writeStored(SORT_STORAGE_KEY, next);
  };

  useEffect(() => {
    const index = refocusIndexRef.current;
    if (index === null) return;
    refocusIndexRef.current = null;
    const cards = cardsRef.current?.querySelectorAll<HTMLElement>('[data-corpus-card]');
    const next = cards && cards.length > 0 ? cards[Math.min(index, cards.length - 1)] : null;
    (next?.querySelector<HTMLElement>('button, input') ?? searchRef.current)?.focus();
  }, [filenames]);

  // "Keep this, delete the others": a document's identical copies under other names,
  // deleted one at a time (each takes that document's write lock on the server).
  const deleteDuplicates = useStableHandler(async (others: string[]) => {
    const failed: string[] = [];
    for (const filename of others) {
      try {
        await onDelete(filename);
      } catch {
        failed.push(filename);
      }
    }
    setDeleteError(failed.length > 0 ? `Couldn't delete: ${failed.join(', ')}` : null);
  });

  const bulkDelete = async () => {
    const failed: string[] = [];
    // One at a time: each delete takes that document's write lock on the server.
    for (const filename of selectedNames) {
      try {
        await onDelete(filename);
      } catch {
        failed.push(filename);
      }
    }
    setSelected(new Set(failed));
    setDeleteError(failed.length > 0 ? `Couldn't delete: ${failed.join(', ')}` : null);
    // The bulk bar (and its focused Confirm) unmounts when nothing is left selected;
    // without this, focus fell to <body>.
    if (failed.length === 0) searchRef.current?.focus();
  };

  const bulkAddTag = async (tag: string) => {
    if (!onSetTags) return;
    const failed: string[] = [];
    for (const card of indexedCards.filter((candidate) => selected.has(candidate.filename))) {
      if (card.tags.some((existing) => existing.toLowerCase() === tag.toLowerCase())) continue;
      if (card.tags.length >= MAX_TAGS_PER_DOCUMENT) {
        failed.push(card.filename);
        continue;
      }
      try {
        await onSetTags(card.filename, [...card.tags, tag]);
      } catch {
        failed.push(card.filename);
      }
    }
    setDeleteError(failed.length > 0 ? `Couldn't tag: ${failed.join(', ')}` : null);
  };

  return (
    <>
      {readOnly && (
        <p className="corpus-panel__readonly" data-testid="corpus-readonly">
          Read-only key: you can search and ask, but not change documents.
        </p>
      )}
      {!readOnly && (
      <label
        className={`corpus-panel__dropzone${dragOver ? ' corpus-panel__dropzone--active' : ''}`}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        data-testid="upload-dropzone"
      >
        Drop files &middot; {extensionsLabel(uploadExtensions(supportedExtensions))}
        <input
          ref={inputRef}
          type="file"
          className="corpus-panel__input"
          accept={uploadExtensions(supportedExtensions).join(',')}
          multiple
          onChange={(event) => {
            handleFilesChange(event.target.files);
            // Cleared, so picking the same file again (after removing it from the
            // staged list, or after a size rejection) fires a change at all.
            event.target.value = '';
          }}
          disabled={submitting}
          data-testid="upload-input"
        />
      </label>
      )}
      {!readOnly && (
        <div className="corpus-panel__folder">
          {onUploadTagsChange && (
            <UploadTagsField tags={uploadTags ?? NO_TAGS} onChange={onUploadTagsChange} />
          )}
          <ZipOptionsField />
          <button
            type="button"
            className="corpus-panel__folder-button"
            onClick={() => folderInputRef.current?.click()}
            disabled={submitting}
            data-testid="upload-folder"
          >
            Upload a folder…
          </button>
          {canPreview && (
            <FilePreview
              accept={acceptedExtensions(supportedExtensions)}
              workspace={workspace ?? ''}
              disabled={submitting}
            />
          )}
          <input
            ref={folderInputRef}
            type="file"
            className="corpus-panel__folder-input"
            // Not in React's typings; the browsers that matter all take it.
            {...{ webkitdirectory: '', directory: '' }}
            multiple
            onChange={(event) => {
              handleFolderFiles(Array.from(event.target.files ?? []));
              event.target.value = '';
            }}
            aria-hidden="true"
            tabIndex={-1}
            data-testid="upload-folder-input"
          />
        </div>
      )}
      {folderNote && (
        <p className="corpus-panel__folder-note" role="status" data-testid="upload-folder-note">
          {folderNote}
        </p>
      )}
      {!readOnly && onUploadFromUrl && (
        <UrlIngestForm
          disabled={disabled}
          onSubmit={onUploadFromUrl}
          onSubmitSitemap={onAddSitemap}
          onSubmitArchive={onAddArchiveUrl}
        />
      )}

      {stagedFiles.length > 0 && (
        <div className="corpus-panel__staged" data-testid="upload-staged-list">
          <ul className="corpus-panel__staged-list">
            {stagedFiles.map((file, index) => (
              <li key={`${file.name}-${index}`} className="corpus-panel__staged-item" data-testid="upload-staged-item">
                <span className="corpus-panel__staged-name mono">{file.name}</span>
                <button
                  type="button"
                  className="corpus-panel__staged-remove"
                  onClick={() => removeStagedFile(index)}
                  aria-label={`Remove ${file.name}`}
                  data-testid="upload-staged-remove"
                >
                  <Icon name="close" size={12} />
                </button>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="corpus-panel__submit"
            onClick={() => void handleSubmit()}
            disabled={submitting}
            data-testid="upload-button"
          >
            {submitting ? 'Uploading…' : stagedFiles.length > 1 ? `Upload ${stagedFiles.length} files` : 'Upload'}
          </button>
        </div>
      )}

      {rejectedFiles.map((rejected) => (
        <p key={rejected.filename} className="corpus-panel__reject" role="alert" data-testid="upload-size-error">
          {rejected.message}
        </p>
      ))}

      {deleteError && (
        <div className="corpus-panel__error" role="alert">
          {deleteError}
        </div>
      )}

      {totals && (
        <p className="corpus-panel__totals mono" data-testid="corpus-totals">
          {totals}
        </p>
      )}

      {/* One card's ↻ is enough for one document; after a chunker upgrade every
          document is stale at once, and clicking each in turn doesn't scale. */}
      {onReindexAllStale && staleCount > 1 && (
        <button
          type="button"
          className="corpus-panel__reindex-all"
          onClick={onReindexAllStale}
          disabled={disabled}
          data-testid="reindex-all-stale"
        >
          ↻ Re-index {staleCount} documents with older chunking
          or missing passages
        </button>
      )}

      {/* Copies are searched as often as their originals and split the citations; a
          corpus with many is cleaned in one step, keeping one document of each set. */}
      {!readOnly && copies.length > 0 && (
        <div className="corpus-panel__copies" data-testid="delete-copies">
          {deletingCopies === null ? (
            <button
              type="button"
              className="corpus-panel__reindex-all"
              onClick={() => setDeletingCopies('confirm')}
              disabled={disabled}
              title={copies.join(', ')}
              data-testid="delete-copies-start"
            >
              {copies.length === 1
                ? 'Delete 1 duplicate copy (its original is kept)'
                : `Delete ${copies.length} duplicate copies (one of each set is kept)`}
            </button>
          ) : (
            <ConfirmInline
              prompt={
                copies.length <= 5
                  ? `Delete ${copies.join(', ')}?`
                  : `Delete these ${copies.length} documents?`
              }
              confirmLabel="Delete"
              busy={deletingCopies === 'busy'}
              disabled={disabled}
              onCancel={() => setDeletingCopies(null)}
              onConfirm={() => {
                setDeletingCopies('busy');
                void deleteDuplicates(copies).finally(() => setDeletingCopies(null));
              }}
              returnTo="delete-copies-start"
              confirmTestId="delete-copies-confirm"
            />
          )}
        </div>
      )}

      {cardCount > 0 && (
        <input
          ref={searchRef}
          type="search"
          className="corpus-panel__search"
          placeholder="Filter documents…"
          aria-label="Filter documents"
          value={searchQuery}
          onChange={(event) => setSearchQuery(event.target.value)}
          data-testid="corpus-panel-search"
        />
      )}

      {indexedCards.length > 1 && (
        <div className="corpus-panel__controls">
          {canBulk && (
            <label className="corpus-panel__control">
              <input
                type="checkbox"
                checked={allVisibleSelected}
                onChange={() =>
                  setSelected((prev) => {
                    const next = new Set(prev);
                    for (const filename of visibleNames) {
                      if (allVisibleSelected) next.delete(filename);
                      else next.add(filename);
                    }
                    return next;
                  })
                }
                disabled={disabled || visibleNames.length === 0}
                data-testid="corpus-select-all"
              />
              All
            </label>
          )}
          <label className="corpus-panel__control">
            Sort
            <select
              value={sort}
              onChange={(event) => changeSort(event.target.value as SortKey)}
              data-testid="corpus-sort"
            >
              {(Object.keys(SORT_LABELS) as SortKey[]).map((key) => (
                <option key={key} value={key}>
                  {SORT_LABELS[key]}
                </option>
              ))}
            </select>
          </label>
          {availableTags.length > 0 && (
            <label className="corpus-panel__control">
              Tag
              <select
                value={activeTag ?? ''}
                onChange={(event) => setTagFilter(event.target.value || null)}
                data-testid="corpus-tag-filter"
              >
                <option value="">All</option>
                {availableTags.map((tag) => (
                  <option key={tag} value={tag}>
                    {tag}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      )}

      {canBulk && selectedNames.length > 0 && (
        <BulkBar
          selected={selectedNames}
          disabled={disabled}
          reindexable={visibleIndexed
            .filter((card) => card.canReindex && selected.has(card.filename))
            .map((card) => card.filename)}
          onReindex={
            readOnly
              ? undefined
              : (onReindexMany ??
                (onReindex ? (names: string[]) => names.forEach((name) => onReindex(name)) : undefined))
          }
          onAddTag={onSetTags && !readOnly ? bulkAddTag : undefined}
          onCompare={onSummarize}
          onAskAbout={onAskAbout}
          onExtract={canExtract ? setExtracting : undefined}
          maxBrief={summaryMaxDocuments}
          compareDisabled={summarizeDisabled}
          onDelete={readOnly ? undefined : bulkDelete}
          onClear={() => setSelected(new Set())}
        />
      )}

      {(trimmedQuery !== '' || activeTag !== null) && filteredCards.length === 0 && (
        <p className="corpus-panel__empty-filter">
          {trimmedQuery !== ''
            ? `No documents match "${searchQuery.trim()}".`
            : `No documents tagged #${activeTag}.`}
        </p>
      )}

      <div className="corpus-panel__cards" ref={cardsRef}>
        {(hasMore ? filteredCards.slice(0, shownCards) : filteredCards).map((card) => (
          <DocumentCard
            key={card.key}
            card={card}
            disabled={disabled}
            readOnly={readOnly}
            confirming={confirming === card.key}
            deleting={deleting === card.filename}
            selectable={canBulk && card.status === 'indexed'}
            selected={selected.has(card.filename)}
            onToggleSelect={toggleSelect}
            onAskDelete={setConfirming}
            onCancelDelete={cancelDelete}
            onConfirmDelete={handleDelete}
            onDeleteDuplicates={readOnly ? undefined : deleteDuplicates}
            onRead={onRead}
            onAskAbout={onAskAbout}
            onSummarize={onSummarize}
            summarizeDisabled={summarizeDisabled}
            onOpenOriginal={onOpenOriginal}
            onReindex={onReindex}
            onRename={onRename}
            onCancelUpload={onCancelUpload}
            onRetryUpload={onRetryUpload}
            onDismissUpload={onDismissUpload}
            onSetTags={onSetTags}
            onRefreshFromUrl={onRefreshFromUrl}
            onSetRefreshInterval={onSetRefreshInterval}
            onRestoreVersion={onRestoreVersion}
            findAnswersCiting={findAnswersCiting}
            queryLogEnabled={queryLogEnabled}
            onOpenAnswer={onOpenAnswer}
            workspace={workspace}
          />
        ))}
      </div>
      {hasMore && <div ref={moreRef} className="corpus-panel__more" aria-hidden="true" />}
      {extracting && (
        <Suspense fallback={null}>
          <ExtractionDialog
            filenames={extracting}
            workspace={workspace}
            onClose={() => setExtracting(null)}
            resumeId={lastExtraction && lastExtraction.workspace === workspace ? lastExtraction.id : null}
            onStarted={(id) => setLastExtraction(id ? { id, workspace } : null)}
            onOpenSource={
              onOpenSource
                ? (filename, chunkId, highlights, where) => {
                    setExtractionAway(true);
                    onOpenSource(filename, chunkId, highlights, where);
                  }
                : undefined
            }
            hidden={extractionAway && viewerOpen}
          />
        </Suspense>
      )}
    </>
  );
}

// Memoized: App re-renders on every streamed token, and nothing here changes then.
export default memo(CorpusPanel);
