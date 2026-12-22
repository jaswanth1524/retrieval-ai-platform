import { api, getWorkspace } from '../api/client';
import type { PublicConfigResponse } from '../api/types';
import type { RailPanel } from '../components/IconRail';
import { folderPickNote, pickFolderFiles, unchangedNote, withoutUnchanged } from '../utils/folderFiles';
import {
  acceptedExtensions,
  uploadExtensions,
  DEFAULT_MAX_UPLOAD_BYTES,
  validateUploads,
} from '../utils/uploadValidation';
import type { ToastInput } from './useToasts';
import { useStableHandler } from './useStableHandler';
import { useWindowFileDrop } from './useWindowFileDrop';

interface DroppedUploadsOptions {
  /** Whether a drop uploads at all (the server reachable, a key that may change things). */
  enabled: boolean;
  config: PublicConfigResponse | null;
  uploadTags: string[];
  onUpload: (files: File[]) => Promise<unknown> | void;
  showPanel: (panel: RailPanel) => void;
  pushToast: (toast: ToastInput) => unknown;
}

/** Files and folders dropped anywhere outside the corpus panel's own dropzone upload
 *  directly (that dropzone stages them for review instead). Returns whether files are
 *  being dragged over the window. */
export function useDroppedUploads({
  enabled,
  config,
  uploadTags,
  onUpload,
  showPanel,
  pushToast,
}: DroppedUploadsOptions): boolean {
  // A dropped folder: its documents only (one per name, at most MAX_FOLDER_FILES),
  // with a note of what was left out rather than one rejection per stray file.
  const uploadFolder = useStableHandler(async (files: File[]) => {
    const pick = pickFolderFiles(files, acceptedExtensions(config?.supported_extensions));
    // Hashing a big folder takes seconds: say so at once, and send it to the workspace
    // it was dropped in (a switch meanwhile sent it to the new one).
    const droppedIn = getWorkspace();
    if (pick.files.length > 0) {
      showPanel('corpus');
      pushToast({
        tone: 'info',
        title: `Checking ${pick.files.length} file${pick.files.length === 1 ? '' : 's'} from the folder…`,
      });
    }
    const changed = await withoutUnchanged(pick.files, api.missingDocuments, uploadTags);
    if (getWorkspace() !== droppedIn) {
      pushToast({
        tone: 'warn',
        title: 'Folder not uploaded',
        body: 'The workspace changed while its files were checked. Drop the folder again.',
      });
      return;
    }
    pick.files = changed.files;
    const note = [folderPickNote(pick), unchangedNote(changed.unchanged)].filter(Boolean).join(' ') || null;
    const maxBytes = config?.max_upload_bytes ?? DEFAULT_MAX_UPLOAD_BYTES;
    const { accepted, rejected } = validateUploads(
      pick.files,
      maxBytes,
      acceptedExtensions(config?.supported_extensions),
    );
    if (note || rejected.length > 0) {
      pushToast({
        tone: 'warn',
        title: `${accepted.length} file${accepted.length === 1 ? '' : 's'} from the folder uploading`,
        body: [note, ...rejected.map((item) => item.message)].filter(Boolean).join(' '),
      });
    }
    if (accepted.length > 0) {
      showPanel('corpus');
      void onUpload(accepted);
    }
  });
  return useWindowFileDrop(enabled, (files) => {
    const { accepted, rejected } = validateUploads(
      files,
      config?.max_upload_bytes ?? DEFAULT_MAX_UPLOAD_BYTES,
      uploadExtensions(config?.supported_extensions),
    );
    if (rejected.length > 0) {
      pushToast({
        tone: 'warn',
        title: `${rejected.length} file${rejected.length === 1 ? '' : 's'} not uploaded`,
        body: rejected.map((item) => item.message).join(' '),
      });
    }
    if (accepted.length > 0) {
      showPanel('corpus');
      void onUpload(accepted);
    }
  }, uploadFolder);
}
