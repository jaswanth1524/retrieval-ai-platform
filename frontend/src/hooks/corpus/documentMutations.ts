import type { Dispatch, MutableRefObject, SetStateAction } from 'react';
import { api, apiErrorMessage, getWorkspace } from '../../api/client';
import { ApiClientError } from '../../api/errors';
import type { DocumentJobAcceptedResponse } from '../../api/types';
import type { UploadItem } from '../../components/CorpusPanel';
import { SITEMAP_STARTED_EVENT } from '../../components/corpus/SitemapImports';
import { newId } from '../../utils/id';
import { BACKGROUND_IMPORT_STARTED_EVENT } from '../../utils/zipOptions';
import type { CorpusCallbacks } from '../useCorpus';

/** What the document changes share with the rest of ``useCorpus``. */
export interface MutationContext {
  setUploads: Dispatch<SetStateAction<UploadItem[]>>;
  deps: MutableRefObject<CorpusCallbacks>;
  runIngestJob: (
    id: string,
    filename: string,
    workspace: string,
    start: (signal: AbortSignal) => Promise<DocumentJobAcceptedResponse>,
  ) => Promise<unknown>;
  refreshAfterIngest: (workspace: string) => Promise<void>;
  refreshDocuments: (signal?: AbortSignal) => Promise<unknown>;
  currentUploadTags: () => string[] | undefined;
}

/** Changes to documents already in (or added by URL to) the corpus: from a URL, a
 *  sitemap or a zip at a URL, re-index (one, several, every stale one), an earlier
 *  version restored, a URL fetched again and how often. Moved out of ``useCorpus``
 *  (pass 33); built once there, like the rest of its actions. */
export function documentMutations({
  setUploads,
  deps,
  runIngestJob,
  refreshAfterIngest,
  refreshDocuments,
  currentUploadTags,
}: MutationContext) {
  // The server fetches the document; the card shows the URL until it names the file.
  const startFromUrl =
    (id: string, url: string, workspace: string, tags?: string[]) =>
    async (signal: AbortSignal) => {
      const accepted = await api.uploadFromUrl(url, signal, workspace, tags);
      setUploads((prev) =>
        prev.map((item) => (item.id === id ? { ...item, filename: accepted.filename } : item)),
      );
      return accepted;
    };

  const handleUploadFromUrl = async (url: string) => {
    const id = newId();
    const workspace = getWorkspace();
    const tags = currentUploadTags();
    setUploads((prev) => [
      ...prev,
      { id, filename: url, status: 'uploading', sourceUrl: url, workspace, tags },
    ]);
    await runIngestJob(id, url, workspace, startFromUrl(id, url, workspace, tags));
    await refreshAfterIngest(workspace);
  };

  // A sitemap or feed: the server fetches and queues its pages one by one; they show
  // under server activity, and in the list as each is indexed.
  const handleAddSitemap = async (url: string) => {
    const workspace = getWorkspace();
    try {
      const added = await api.addFromSitemap(url, currentUploadTags(), undefined, workspace);
      // Its progress shows under server activity: read now, not at the next poll.
      window.dispatchEvent(new Event(SITEMAP_STARTED_EVENT));
      deps.current.pushToast({
        tone: added.urls.length > 0 ? 'good' : 'warn',
        title:
          added.urls.length > 0
            ? `Adding ${added.urls.length} page${added.urls.length === 1 ? '' : 's'}`
            : 'No pages to add',
        body:
          added.urls.length > 0
            ? `They are fetched one by one and appear as each is indexed${
                added.left_out ? `; ${added.left_out} left out (other sites, duplicates, or past the limit)` : ''
              }.`
            : 'The sitemap lists no pages on its own site.',
      });
    } catch (err) {
      if (deps.current.onAuthFailure(err)) return;
      deps.current.pushToast({
        tone: 'bad',
        title: 'The sitemap could not be read',
        body: apiErrorMessage(err, 'Check the address.'),
      });
    }
  };

  // A zip at a URL: fetched and imported by the server in the background, followed
  // under Imports like a zip uploaded with "in the background".
  const handleAddArchiveUrl = async (url: string) => {
    const workspace = getWorkspace();
    try {
      await api.addArchiveFromUrl(url, currentUploadTags(), workspace);
      window.dispatchEvent(new Event(BACKGROUND_IMPORT_STARTED_EVENT));
      deps.current.pushToast({
        tone: 'good',
        title: 'Importing the zip',
        body: 'The server fetches it, then indexes each document in it; follow it under Imports.',
      });
    } catch (err) {
      if (deps.current.onAuthFailure(err)) return;
      deps.current.pushToast({
        tone: 'bad',
        title: 'The zip could not be fetched',
        body: apiErrorMessage(err, 'Check the address.'),
      });
    }
  };

  const handleReindex = async (filename: string, workspace = getWorkspace()) => {
    const id = newId();
    setUploads((prev) => [...prev, { id, filename, status: 'uploading', reindex: true, workspace }]);
    await runIngestJob(id, filename, workspace, (signal) =>
      api.reindexDocument(filename, signal, workspace),
    );
    await refreshAfterIngest(workspace);
  };

  // Its card carries the new name; the old one's goes with the listing read at the end.
  const handleRename = async (filename: string, newName: string, workspace = getWorkspace()) => {
    const id = newId();
    setUploads((prev) => [...prev, { id, filename: newName, status: 'uploading', workspace }]);
    await runIngestJob(id, newName, workspace, (signal) =>
      api.renameDocument(filename, newName, signal, workspace),
    );
    await refreshAfterIngest(workspace);
  };

  // An earlier original put back (RAW_DOCUMENT_VERSIONS): indexed like an upload of
  // those bytes, and the version it replaces is kept in its turn.
  const handleRestoreVersion = async (
    filename: string,
    version: string,
    workspace = getWorkspace(),
  ) => {
    const id = newId();
    setUploads((prev) => [
      ...prev,
      { id, filename, status: 'uploading', reindex: true, restoreVersion: version, workspace },
    ]);
    await runIngestJob(id, filename, workspace, (signal) =>
      api.restoreDocumentVersion(filename, version, signal, workspace),
    );
    await refreshAfterIngest(workspace);
  };

  // A document fetched by URL, fetched again. The server asks conditionally: a source
  // that hasn't changed (304) starts no job.
  // Nor does one whose address now leads to another page, until that page is accepted.
  const handleRefreshFromUrl = async (
    filename: string,
    workspace = getWorkspace(),
    acceptRedirect = false,
  ) => {
    let result;
    try {
      result = await api.refreshDocument(filename, undefined, workspace, acceptRedirect);
    } catch (err) {
      if (err instanceof ApiClientError && err.redirectedTo) {
        deps.current.pushToast({
          tone: 'warn',
          title: `${filename} now leads to another page`,
          body: `Its address opens ${err.redirectedTo}. The document was kept as it is.`,
          sticky: true,
          action: {
            label: 'Use the new address',
            run: () => void handleRefreshFromUrl(filename, workspace, true),
          },
        });
        return;
      }
      if (!deps.current.onAuthFailure(err)) {
        deps.current.pushToast({
          tone: 'bad',
          title: `Couldn't refresh ${filename}`,
          body: apiErrorMessage(err, 'Try again in a moment.'),
        });
      }
      return;
    }
    if (!('job_id' in result)) {
      deps.current.pushToast({ tone: 'good', title: `${filename} is unchanged at its source` });
      return;
    }
    const accepted = result;
    const id = newId();
    setUploads((prev) => [
      ...prev,
      { id, filename, status: 'uploading', reindex: true, refreshFromUrl: true, workspace },
    ]);
    await runIngestJob(id, filename, workspace, async () => accepted);
    await refreshAfterIngest(workspace);
  };

  // How often a fetched document is checked again (minutes; 0 never; null the server's).
  const handleSetRefreshInterval = async (
    filename: string,
    minutes: number | null,
    workspace = getWorkspace(),
  ) => {
    try {
      await api.setRefreshInterval(filename, minutes, undefined, workspace);
    } catch (err) {
      if (!deps.current.onAuthFailure(err)) {
        deps.current.pushToast({
          tone: 'bad',
          title: `Couldn't change how often ${filename} is checked`,
          body: apiErrorMessage(err, 'Try again in a moment.'),
        });
      }
      return;
    }
    // The change was made; a listing that fails now is only a stale card (called
    // with void, a rejection here went unhandled).
    await refreshDocuments().catch((err: unknown) => deps.current.onAuthFailure(err));
  };

  // Several documents chosen at once: started together and followed together, with
  // one listing refresh at the end — handleReindex per document refreshed the whole
  // listing once per document.
  const handleReindexMany = async (filenames: string[], workspace = getWorkspace()) => {
    const items = filenames.map((filename) => ({ id: newId(), filename }));
    setUploads((prev) => [
      ...prev,
      ...items.map(
        ({ id, filename }): UploadItem => ({ id, filename, status: 'uploading', reindex: true, workspace }),
      ),
    ]);
    await Promise.allSettled(
      items.map(({ id, filename }) =>
        runIngestJob(id, filename, workspace, (signal) =>
          api.reindexDocument(filename, signal, workspace),
        ),
      ),
    );
    await refreshAfterIngest(workspace);
  };

  // No arguments: it is an onClick handler as it stands.
  const handleReindexAllStale = async () => {
    const workspace = getWorkspace();
    let response;
    try {
      response = await api.reindexStaleDocuments(undefined, workspace);
    } catch (err) {
      if (!deps.current.onAuthFailure(err)) {
        deps.current.pushToast({
          tone: 'bad',
          title: 'Re-index failed',
          body: apiErrorMessage(err, 'Could not start re-indexing.'),
        });
      }
      return;
    }
    if (response.deferred.length > 0) {
      deps.current.pushToast({
        tone: 'warn',
        title: `${response.deferred.length} document${response.deferred.length === 1 ? '' : 's'} not started`,
        body: 'The indexing queue is full. Re-index the rest once these finish.',
      });
    }
    // Fields an older server doesn't send.
    const failed = response.failed ?? [];
    if (failed.length > 0) {
      deps.current.pushToast({
        tone: 'bad',
        title: `${failed.length} document${failed.length === 1 ? '' : 's'} could not be re-indexed`,
        body: failed.slice(0, 3).join(', ') + (failed.length > 3 ? ', …' : ''),
      });
    }
    const noOriginal = response.no_original ?? [];
    if (noOriginal.length > 0) {
      deps.current.pushToast({
        tone: 'warn',
        title: `${noOriginal.length} document${noOriginal.length === 1 ? '' : 's'} must be uploaded again`,
        body:
          'No original is kept to re-index from: ' +
          noOriginal.slice(0, 3).join(', ') +
          (noOriginal.length > 3 ? ', …' : ''),
      });
    }
    const outdated = response.originals_outdated ?? [];
    if (outdated.length > 0) {
      deps.current.pushToast({
        tone: 'warn',
        title: `${outdated.length} document${outdated.length === 1 ? '' : 's'} must be uploaded again`,
        body:
          'The original kept is older than what is indexed: ' +
          outdated.slice(0, 3).join(', ') +
          (outdated.length > 3 ? ', …' : ''),
      });
    }
    const items: UploadItem[] = response.jobs.map((job) => ({
      id: newId(),
      filename: job.filename,
      status: 'uploading',
      reindex: true,
      workspace,
    }));
    setUploads((prev) => [...prev, ...items]);
    await Promise.allSettled(
      response.jobs.map((job, index) =>
        runIngestJob(items[index].id, job.filename, workspace, () => Promise.resolve(job)),
      ),
    );
    await refreshAfterIngest(workspace);
  };

  return {
    startFromUrl,
    handleUploadFromUrl,
    handleAddSitemap,
    handleAddArchiveUrl,
    handleReindex,
    handleRename,
    handleRestoreVersion,
    handleRefreshFromUrl,
    handleSetRefreshInterval,
    handleReindexMany,
    handleReindexAllStale,
  };
}
