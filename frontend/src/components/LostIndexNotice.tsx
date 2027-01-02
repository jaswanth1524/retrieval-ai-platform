import { useEffect, useState } from 'react';
import { ApiClientError, api, apiErrorMessage } from '../api/client';
import type { LostIndexResponse } from '../api/types';
import { BACKGROUND_IMPORT_STARTED_EVENT } from '../utils/zipOptions';
import ConfirmInline from './ConfirmInline';

interface LostIndexNoticeProps {
  /** What /health/ready said: names, or "(hidden)" where the server needs a key. */
  reported: readonly string[];
  workspacesEnabled?: boolean;
}

/** Workspaces whose index is empty while their originals are kept (a wiped Qdrant
 *  volume), with the way back. Said only in the server's log and `docrag doctor` before. */
function LostIndexNotice({ reported, workspacesEnabled }: LostIndexNoticeProps) {
  const [lost, setLost] = useState<LostIndexResponse[]>([]);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [starting, setStarting] = useState<string | null>(null);
  const [said, setSaid] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const key = reported.join('\n');

  useEffect(() => {
    const controller = new AbortController();
    api.lostIndexes(controller.signal).then(
      (response) => setLost(response.lost),
      (err) => {
        if (controller.signal.aborted) return;
        // A server from before this route: the names it gives everyone, when it does.
        const older = err instanceof ApiClientError && err.statusCode === 404;
        const names = older ? key.split('\n').filter((name) => name !== '(hidden)') : [];
        setLost(names.map((workspace) => ({ workspace, originals: 0 })));
      },
    );
    return () => controller.abort();
  }, [key]);

  const rebuild = (workspace: string) => {
    setConfirming(null);
    setStarting(workspace);
    setError(null);
    api
      .rebuild(workspace)
      .then((started) => {
        setSaid((before) => ({
          ...before,
          [workspace]: started.import_id
            ? `Indexing ${started.originals} document${started.originals === 1 ? '' : 's'} again. The documents panel shows how far it is.`
            : 'Nothing to rebuild: every stored original has its document.',
        }));
        window.dispatchEvent(new Event(BACKGROUND_IMPORT_STARTED_EVENT));
      })
      .catch((err) => setError(apiErrorMessage(err, 'Could not start the rebuild.')))
      .finally(() => setStarting(null));
  };

  if (lost.length === 0) return null;
  const files = (count: number) =>
    count === 0 ? 'original files' : count === 1 ? '1 original file' : `${count} original files`;
  const [first] = lost;
  const title =
    lost.length > 1
      ? `The indexes of ${lost.length} workspaces are empty, but their original files are still stored.`
      : `The index${workspacesEnabled ? ` of the workspace “${first.workspace}”` : ''} is empty, but ${files(first.originals)} ${first.originals === 1 ? 'is' : 'are'} still stored.`;
  return (
    <div className="server-notice server-notice--bad" role="alert" data-testid="lost-index">
      <p className="server-notice__title">{title}</p>
      <p className="server-notice__body">
        This happens when Qdrant’s data is wiped or moved. Rebuilding reads the stored files again;
        nothing is deleted.
      </p>
      <ul className="server-notice__rows">
        {lost.map(({ workspace, originals }) => (
          <li key={workspace} data-testid="lost-index-row">
            {lost.length > 1 && (
              <span>
                {workspace} · {files(originals)}
              </span>
            )}
            {said[workspace] ? (
              <span className="server-notice__body" role="status" data-testid="lost-index-started">
                {said[workspace]}
              </span>
            ) : confirming === workspace ? (
              <ConfirmInline
                prompt="Index the stored files again?"
                confirmLabel="Rebuild"
                tone="main"
                confirmTestId="lost-index-confirm"
                returnTo="lost-index-rebuild"
                onConfirm={() => rebuild(workspace)}
                onCancel={() => setConfirming(null)}
              />
            ) : (
              <button
                type="button"
                className="server-notice__action"
                onClick={() => setConfirming(workspace)}
                disabled={starting !== null}
                aria-label={lost.length > 1 ? `Rebuild ${workspace} from originals` : undefined}
                data-testid="lost-index-rebuild"
              >
                {starting === workspace ? 'Starting…' : 'Rebuild from originals'}
              </button>
            )}
          </li>
        ))}
      </ul>
      {error && (
        <p className="server-notice__body" data-testid="lost-index-error">
          {error}
        </p>
      )}
    </div>
  );
}

export default LostIndexNotice;
