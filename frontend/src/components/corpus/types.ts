// Corpus types shared by the panel, its cards and useCorpus.
import type {
  DocumentIngestResponse,
  IngestJobState,
  UrlRefreshStatusResponse,
} from '../../api/types';

// Structural details of UploadItem below.
export type UploadItemStatus = 'uploading' | 'success' | 'error';

export interface UploadProgress {
  // 'waiting': the server's indexing queue was full (503); retrying after its Retry-After.
  // 'sending': a large file still going up; the chunk counts are its bytes.
  state: IngestJobState | 'waiting' | 'sending';
  chunksDone: number;
  chunksTotal: number;
}

export interface UploadItem {
  id: string;
  filename: string;
  status: UploadItemStatus;
  progress?: UploadProgress;
  result?: DocumentIngestResponse;
  error?: string;
  /** Kept until the upload succeeds or is dismissed, so a failed one can be retried. */
  file?: File;
  /** A re-index of the stored original rather than an upload — retried the same way. */
  reindex?: boolean;
  /** With reindex: an earlier original put back (this version id) — a retry restores it
   *  again, not a plain re-index of the current original. */
  restoreVersion?: string;
  /** With reindex: fetched again from its source URL — a retry fetches again. */
  refreshFromUrl?: boolean;
  /** Fetched by the server from this URL (POST /documents/from-url) — retried the same way. */
  sourceUrl?: string;
  /** The workspace it was sent to ('' or absent = the default): a retry, a cancel and
   *  its job polls go there, whichever is in use by then. */
  workspace?: string;
  /** Cancel was pressed and hasn't settled yet. */
  cancelling?: boolean;
  /** Tags it was sent with (replacing the document's): a retry sends them again. */
  tags?: string[];
}

/** One indexed document's metadata, from GET /documents. */
export interface DocumentMeta {
  chunks: number;
  // Absent for a document indexed before this metadata was stamped at ingest time —
  // the detail line simply omits it.
  pages?: number;
  bytes?: number;
  /** Seconds since the epoch. */
  uploadedAt?: number;
  /** Indexed by an older chunker. */
  stale: boolean;
  /** Some of its passages are missing, or left from an earlier version (a write cut
   *  off part way): re-indexing repairs it. */
  incomplete?: boolean;
  /** Has a stored original the server can re-index from (and serve back). */
  reindexable: boolean;
  tags: string[];
  /** Where a document fetched by URL came from (absent for uploads). */
  sourceUrl?: string;
  /** Its scheduled refresh (fetched documents only). */
  urlRefresh?: UrlRefreshStatusResponse;
  /** Other indexed documents with exactly the same bytes. */
  sameAs?: string[];
  /** For a copy: the document of its set that is kept (the first of the server's
   *  duplicate group, as `docrag dedupe --delete` keeps it). Absent on that one. */
  copyOf?: string;
}


/** What one card in the corpus panel shows (an indexed document or an upload). */
export interface DocCard {
  key: string;
  filename: string;
  /** Set for cards backed by an upload (in flight or failed) rather than the index. */
  uploadId?: string;
  canRetry?: boolean;
  cancelling?: boolean;
  status: 'indexed' | 'indexing' | 'failed';
  stale?: boolean;
  incomplete?: boolean;
  canReindex?: boolean;
  hasOriginal?: boolean;
  detail: string;
  pct: number;
  error?: string;
  tags: string[];
  bytes?: number;
  uploadedAt?: number;
  sourceUrl?: string;
  urlRefresh?: UrlRefreshStatusResponse;
  /** Other indexed documents with exactly the same bytes. */
  sameAs?: string[];
  /** For a copy: the document of its set that is kept (the first of the server's
   *  duplicate group, as `docrag dedupe --delete` keeps it). Absent on that one. */
  copyOf?: string;
}
