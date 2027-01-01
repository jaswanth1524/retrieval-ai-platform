/** Documents: listing, uploading, reading, tags, versions, refreshes. */
import { toJson } from '../utils/text';
import { ApiClientError } from './errors';
import { getWorkspace, listingTags, receivedTags } from './session';
import {
  LONG_RUNNING_TIMEOUT_MS,
  UPLOAD_PROGRESS_MIN_BYTES,
  documentPath,
  downloadBlob,
  request,
  sendWithProgress,
  uploadTimeoutMs,
} from './transport';
import type {
  ArchiveUploadResponse,
  DocumentContentResponse,
  DocumentDeleteResponse,
  DocumentJobAcceptedResponse,
  DocumentListResponse,
  DocumentOutlineResponse,
  DocumentPreviewResponse,
  DocumentRefreshResponse,
  DocumentRefreshSettingsResponse,
  DocumentReindexAllResponse,
  DocumentTagsResponse,
  DocumentVersionTextResponse,
  DocumentVersionsResponse,
  SitemapIngestResponse,
} from './types';

/** A page of GET /documents/{filename}/content. */
export interface ContentPage {
  /** Read in this workspace (a passage cited from another); the one in use when absent. */
  workspace?: string;
  around?: string;
  radius?: number;
  start?: number;
  end?: number;
}

export const documentsApi = {
  // The exact uploaded bytes (RAW_DOCUMENT_DIR on). Fetched, not linked: a plain link
  // can't carry the X-API-Key header.
  getDocumentOriginal: async (filename: string, signal?: AbortSignal, workspace?: string): Promise<Blob> =>
    (await downloadBlob(`/documents/${documentPath(filename)}/original`, signal, workspace)).blob,

  // `workspace` on the corpus calls below: the workspace the operation was started in
  // (see authHeaders); the one in use when absent.
  // null: the listing is the one last returned for this workspace (a 304 to its ETag).
  // The listing's ETag is remembered only once the caller applied it (rememberListing):
  // one whose body never arrived, or that was dropped, must not turn the next into a 304.
  listDocuments: async (signal?: AbortSignal, workspace?: string): Promise<DocumentListResponse | null> => {
    const space = workspace ?? getWorkspace();
    const known = listingTags.get(space);
    let tag: string | null = null;
    try {
      const listing = await request<DocumentListResponse>('/documents', {
        signal,
        workspace: space,
        ...(known ? { headers: { 'If-None-Match': known } } : {}),
        onResponse: (response) => {
          tag = response.headers?.get?.('ETag') ?? null;
        },
      });
      if (tag) receivedTags.set(listing, tag);
      return listing;
    } catch (err) {
      if (err instanceof ApiClientError && err.statusCode === 304) return null;
      throw err;
    }
  },

  // `tags` (optional) replace the document's tags; giving any re-indexes the same bytes.
  // ``onSent``: told the bytes sent as a large file goes up.
  uploadDocument: (
    file: File,
    signal?: AbortSignal,
    workspace?: string,
    tags?: string[],
    onSent?: (sent: number, total: number) => void,
  ) => {
    const form = new FormData();
    // Do NOT set Content-Type manually — the browser sets the multipart boundary.
    form.append('file', file);
    for (const tag of tags ?? []) form.append('tags', tag);
    if (onSent && file.size >= UPLOAD_PROGRESS_MIN_BYTES) {
      return sendWithProgress<DocumentJobAcceptedResponse>('/documents', form, {
        timeoutMs: uploadTimeoutMs(file.size),
        signal,
        workspace,
        onSent,
      });
    }
    return request<DocumentJobAcceptedResponse>('/documents', {
      method: 'POST',
      body: form,
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
      workspace,
    });
  },

  // A text as a new document: 409 when one of that name is indexed already.
  addNewDocument: (name: string, text: string, tags: string[], workspace?: string) => {
    const form = new FormData();
    form.append('file', new File([text], name.split('/').pop() ?? name, { type: 'text/markdown' }));
    form.append('name', name);
    form.append('if_absent', 'true');
    for (const tag of tags) form.append('tags', tag);
    return request<DocumentJobAcceptedResponse>('/documents', { method: 'POST', body: form, workspace });
  },

  // How a file would be indexed (its sections and first passages), indexing nothing.
  previewDocument: (file: File, signal?: AbortSignal, workspace?: string) => {
    const form = new FormData();
    form.append('file', file);
    return request<DocumentPreviewResponse>('/documents/preview', {
      method: 'POST',
      body: form,
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
      workspace,
    });
  },

  // The server fetches the URL's document and indexes it like an upload (URL_INGEST_ENABLED);
  // poll the job the same way. 400 names why a URL can't be fetched.
  // The server answers once it has fetched the document (up to URL_INGEST_TIMEOUT_SECONDS,
  // 30 s by default): the 15 s default reported a fetch still running as failed.
  uploadFromUrl: (url: string, signal?: AbortSignal, workspace?: string, tags?: string[]) =>
    request<DocumentJobAcceptedResponse>('/documents/from-url', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(tags && tags.length > 0 ? { url, tags } : { url }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // Re-chunks and re-embeds a document from its stored original; poll the job like an
  // upload's. 409 when the server keeps no originals, 404 when this one has none.
  reindexDocument: (filename: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobAcceptedResponse>(`/documents/${documentPath(filename)}/reindex`, {
      method: 'POST',
      signal,
      workspace,
    }),

  // Indexed again under the new name, the old one deleted last; the job names the new one.
  renameDocument: (filename: string, newName: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobAcceptedResponse>(`/documents/${documentPath(filename)}/rename`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ new_name: newName }),
      signal,
      workspace,
    }),

  // How often a fetched document is checked again: minutes, 0 = never, null = the
  // server's interval.
  setRefreshInterval: (
    filename: string,
    refreshMinutes: number | null,
    signal?: AbortSignal,
    workspace?: string,
  ) =>
    request<DocumentRefreshSettingsResponse>(
      `/documents/${documentPath(filename)}/refresh-settings`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: toJson({ refresh_minutes: refreshMinutes }),
        signal,
        workspace,
      },
    ),

  // Re-indexes every document chunked by an older chunker that has a stored original.
  reindexStaleDocuments: (signal?: AbortSignal, workspace?: string) =>
    // Long: it lists every document's chunker version before answering. With 15 s a slow
    // server finished the work after the client had already reported a failure.
    request<DocumentReindexAllResponse>('/documents/reindex', {
      method: 'POST',
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // Replaces a document's tags (an empty list clears them). Payload-only on the server.
  setDocumentTags: (filename: string, tags: string[], signal?: AbortSignal, workspace?: string) =>
    request<DocumentTagsResponse>(`/documents/${documentPath(filename)}/tags`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ tags }),
      // Rewrites the payload of every passage of the document.
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  deleteDocument: (filename: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentDeleteResponse>(`/documents/${documentPath(filename)}`, {
      method: 'DELETE',
      // A big document's points (and its stored original) take a while: a retry after a
      // client-side timeout met a 404 for a delete that had gone through.
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // Reconstructs a document from its stored chunks (ordinal order) for the source
  // viewer (getDocumentOriginal serves the uploaded bytes themselves).
  // With no page, the whole document; `around` + `radius` for the chunks either side
  // of a cited one, or `start`/`end` (1-based ordinals, inclusive) for a range.
  // A document's sections and page starts (no text), for the viewer's contents.
  documentOutline: (filename: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentOutlineResponse>(`/documents/${documentPath(filename)}/outline`, {
      signal,
      // The viewer's own workspace, for a document cited from another ("Also search").
      workspace,
    }),

  getDocumentContent: (filename: string, signal?: AbortSignal, page: ContentPage = {}) => {
    const query = new URLSearchParams();
    if (page.around !== undefined) query.set('around', page.around);
    if (page.radius !== undefined) query.set('radius', String(page.radius));
    if (page.start !== undefined) query.set('start', String(page.start));
    if (page.end !== undefined) query.set('end', String(page.end));
    // Not query.size: Safari before 17 lacks it, and the page window was dropped there
    // (the whole document, up to 2000 passages, was asked for instead).
    const encoded = query.toString();
    const suffix = encoded ? `?${encoded}` : '';
    return request<DocumentContentResponse>(
      `/documents/${documentPath(filename)}/content${suffix}`,
      // A whole document (up to 2000 passages) on a busy server ran past 15 s.
      { signal, workspace: page.workspace, timeoutMs: LONG_RUNNING_TIMEOUT_MS },
    );
  },

  // Fetches a URL-ingested document again: a job to poll, or `unchanged` (304).
  // `acceptRedirect`: take the page its address now leads to (a 409 said which).
  refreshDocument: (
    filename: string,
    signal?: AbortSignal,
    workspace?: string,
    acceptRedirect = false,
  ) =>
    request<DocumentJobAcceptedResponse | DocumentRefreshResponse>(
      `/documents/${documentPath(filename)}/refresh`,
      {
        method: 'POST',
        ...(acceptRedirect
          ? {
              headers: { 'Content-Type': 'application/json' },
              body: toJson({ accept_redirect: true }),
            }
          : {}),
        timeoutMs: LONG_RUNNING_TIMEOUT_MS,
        signal,
        workspace,
      },
    ),

  // A zip of documents, each indexed as its own.
  uploadArchive: (
    file: File,
    tags?: string[],
    signal?: AbortSignal,
    workspace?: string,
    options: { keepPaths?: boolean; background?: boolean } = {},
  ) => {
    const form = new FormData();
    form.append('file', file);
    for (const tag of tags ?? []) form.append('tags', tag);
    if (options.keepPaths) form.append('keep_paths', 'true');
    if (options.background) form.append('background', 'true');
    return request<ArchiveUploadResponse>('/documents/archive', {
      method: 'POST',
      body: form,
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
      workspace,
    });
  },

  // Which of these files aren't indexed with exactly those bytes (a folder sent again).
  missingDocuments: async (documents: { name: string; sha256: string }[]) =>
    (
      await request<{ missing: string[] }>('/documents/missing', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: toJson({ documents }),
      })
    ).missing,

  // A zip of documents the server fetches, imported in the background (each member its
  // own document); followed under Imports.
  addArchiveFromUrl: (url: string, tags?: string[], workspace?: string) =>
    request<ArchiveUploadResponse>('/documents/archive-from-url', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(tags && tags.length > 0 ? { url, tags } : { url }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      workspace,
    }),

  // A site's pages from its sitemap or feed, fetched in the background.
  addFromSitemap: (url: string, tags?: string[], signal?: AbortSignal, workspace?: string) =>
    request<SitemapIngestResponse>('/documents/from-sitemap', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(tags && tags.length > 0 ? { url, tags } : { url }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // Earlier originals of a document kept when it was replaced (RAW_DOCUMENT_VERSIONS).
  listDocumentVersions: (filename: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentVersionsResponse>(`/documents/${documentPath(filename)}/versions`, {
      signal,
      workspace,
    }),

  // A version's text section by section ("current": the original indexed now), to
  // compare two versions. Parsed on request: 429 while previews take the parse slots.
  getDocumentVersionText: (
    filename: string,
    version: string,
    signal?: AbortSignal,
    workspace?: string,
  ) =>
    request<DocumentVersionTextResponse>(
      `/documents/${documentPath(filename)}/versions/${encodeURIComponent(version)}/text`,
      // Both versions are read again from their originals: a long PDF takes minutes.
      { signal, workspace, timeoutMs: LONG_RUNNING_TIMEOUT_MS },
    ),

  // Puts an earlier version back: indexed like an upload of those bytes; poll the job.
  restoreDocumentVersion: (filename: string, version: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobAcceptedResponse>(
      `/documents/${documentPath(filename)}/versions/${encodeURIComponent(version)}/restore`,
      { method: 'POST', signal, workspace },
    ),
};
