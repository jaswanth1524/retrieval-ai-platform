import { useEffect, useRef, useState } from 'react';
import { api, apiErrorMessage } from '../../api/client';
import type { WatchFolderStatusResponse, WatchStatusResponse } from '../../api/types';
import { formatRelativeTime } from '../../utils/relativeTime';
import ConfirmInline from '../ConfirmInline';

/** How long after a pass was asked for its result is read: it runs on the server's own
 *  thread, and the answer to the request is still the pass before. */
export const WATCH_RESULT_DELAY_MS = 2_000;

interface WatchedFoldersProps {
  watch: WatchStatusResponse;
  /** The full key: may start a pass and allow deletions. */
  canScan: boolean;
  onStatus: (status: WatchStatusResponse) => void;
  /** A pass that may have deleted documents ended: the document list is out of date. */
  onDeleted: () => void;
}

/** The names shown when the question was asked: one held since is not part of the yes. */
interface Asking {
  workspace: string;
  names: string[];
}

const documents = (count: number) => (count === 1 ? '1 document' : `${count} documents`);

/** Every watched folder (WATCH_DIR, WATCH_DIRS, a bucket) as of its last pass, and the
 *  documents it keeps though their files are gone. */
function WatchedFolders({ watch, canScan, onStatus, onDeleted }: WatchedFoldersProps) {
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout>>(undefined);
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      clearTimeout(timerRef.current);
    };
  }, []);

  // An older server names only the first one.
  const folders: WatchFolderStatusResponse[] = watch.folders?.length
    ? watch.folders
    : [{ ...watch, workspace: 'default' }];
  const several = folders.length > 1;

  const scan = () => {
    setError(null);
    api.watchScan().then(onStatus, (err) => setError(apiErrorMessage(err, 'Could not start a pass.')));
  };

  const allow = ({ workspace, names }: Asking) => {
    setAsking(null);
    setError(null);
    setDeleting(workspace);
    api.watchScan({ allow_deletions: true, workspace, names }).then(
      () => {
        if (!aliveRef.current) return;
        timerRef.current = setTimeout(() => {
          setDeleting(null);
          api.watchStatus().then(onStatus, () => {});
          onDeleted();
        }, WATCH_RESULT_DELAY_MS);
      },
      (err) => {
        setDeleting(null);
        setError(apiErrorMessage(err, 'Could not delete them.'));
      },
    );
  };

  return (
    <div className="corpus-panel__watch" data-testid="watch-status">
      {folders.map((folder) => {
        const held = folder.held_deletions ?? [];
        const asked = asking?.workspace === folder.workspace ? asking : null;
        return (
          <div key={folder.workspace} className="corpus-panel__watch-folder" data-testid="watch-folder">
            <span className="mono">
              watching {folder.folder}
              {several ? ` (${folder.workspace})` : ''} · {folder.files} file{folder.files === 1 ? '' : 's'}
              {folder.last_scan_at ? ` · ${formatRelativeTime(folder.last_scan_at * 1000)}` : ''}
            </span>
            {folder.retrying.map((retry) => (
              <p key={retry.filename} className="corpus-panel__watch-note" title={retry.error}>
                retrying {retry.filename} (attempt {retry.attempts}): {retry.error}
              </p>
            ))}
            {folder.gave_up.length > 0 && (
              <p className="corpus-panel__watch-note">
                not indexed until changed: {folder.gave_up.join(', ')}
              </p>
            )}
            {(held.length > 0 || asked) && (
              <div className="corpus-panel__watch-note" data-testid="watch-held">
                <p className="corpus-panel__watch-note">
                  {documents(asked ? asked.names.length : held.length)} kept, though the{' '}
                  {(asked ? asked.names : held).length === 1 ? 'file is' : 'files are'} gone
                  {folder.held_reason ? ` (${folder.held_reason})` : ''}.
                </p>
                {asked ? (
                  <>
                    <ul className="corpus-panel__watch-names" data-testid="watch-held-names">
                      {asked.names.map((name) => (
                        <li key={name}>{name}</li>
                      ))}
                    </ul>
                    <ConfirmInline
                      prompt={`Were ${asked.names.length === 1 ? 'this file' : 'these files'} deleted on purpose?`}
                      confirmLabel={`Delete ${documents(asked.names.length)}`}
                      confirmTestId="watch-held-confirm"
                      returnTo="watch-held-delete"
                      leaves="heading"
                      onConfirm={() => allow(asked)}
                      onCancel={() => setAsking(null)}
                    />
                  </>
                ) : (
                  canScan && (
                    <button
                      type="button"
                      className="corpus-panel__bulk-button corpus-panel__bulk-delete"
                      onClick={() => setAsking({ workspace: folder.workspace, names: [...held] })}
                      disabled={deleting !== null}
                      data-testid="watch-held-delete"
                    >
                      {deleting === folder.workspace ? 'Deleting…' : 'Show and delete…'}
                    </button>
                  )
                )}
                {!canScan && <p className="corpus-panel__watch-note">{held.join(', ')}</p>}
              </div>
            )}
            {folder.deferred.length > 0 && (
              <p className="corpus-panel__watch-note" data-testid="watch-deferred">
                waiting for room in the indexing queue: {folder.deferred.join(', ')}
              </p>
            )}
            {folder.problems.map((problem) => (
              <p key={problem} className="corpus-panel__watch-note" data-testid="watch-problem">
                skipped {problem}
              </p>
            ))}
          </div>
        );
      })}
      {canScan && (
        <button type="button" className="corpus-panel__bulk-button" onClick={scan} data-testid="watch-scan">
          Scan now
        </button>
      )}
      {error && (
        <p className="corpus-panel__reject" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

export default WatchedFolders;
