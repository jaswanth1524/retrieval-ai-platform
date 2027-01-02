import { useState } from 'react';
import { BACKGROUND_IMPORT_STARTED_EVENT } from '../../utils/zipOptions';
import { api, apiErrorMessage } from '../../api/client';
import { useImportPolling } from './useImportPolling';

const read = (signal: AbortSignal, workspace: string) => api.listBackgroundImports(signal, workspace);

/** Zips and backups the server imports in the background (`background=true`): how many
 *  documents it has queued, skipped and failed so far — and Cancel. */
const IMPORT_KINDS: Record<string, string> = {
  restore: 'backup',
  archive: 'zip',
  rebuild: 'rebuild',
  migrate: 'server bundle',
};

export default function BackgroundImports({
  workspace,
  canCancel,
}: {
  workspace: string;
  canCancel: boolean;
}) {
  const [imports, setImports] = useImportPolling(read, BACKGROUND_IMPORT_STARTED_EVENT, workspace);
  const [error, setError] = useState<string | null>(null);

  if (imports.length === 0) return null;
  return (
    <div className="corpus-panel__sitemaps" data-testid="background-imports">
      {imports.map((item) => (
        <p key={item.id} className="corpus-panel__watch-note" data-testid="background-import">
          <span className="mono">{item.name}</span> ({IMPORT_KINDS[item.kind] ?? item.kind}):{' '}
          {item.queued ?? 0} queued
          {item.indexed ? `, ${item.indexed} indexed` : ''}
          {item.skipped ? `, ${item.skipped} skipped` : ''}
          {item.failed ? `, ${item.failed} failed` : ''}
          {item.state === 'cancelled'
            ? ' (cancelled)'
            : item.state === 'cancelling'
              ? ' (stopping…)'
              : item.state === 'waiting'
                ? ' (waiting for another import to finish)'
                : item.state === 'running'
                  ? ' so far'
                  : ' — done'}
          {(item.state === 'running' || item.state === 'waiting') && canCancel && (
            <>
              {' '}
              <button
                type="button"
                className="corpus-panel__bulk-button"
                onClick={() => {
                  setError(null);
                  api
                    .cancelBackgroundImport(item.id, workspace)
                    .then((next) =>
                      setImports((prev) => prev.map((each) => (each.id === next.id ? next : each))),
                    )
                    .catch((err) => setError(apiErrorMessage(err, 'Could not cancel it.')));
                }}
                data-testid="background-import-cancel"
              >
                Cancel
              </button>
            </>
          )}
          {item.problems && item.problems.length > 0 && (
            <span className="corpus-panel__sitemap-problems" title={item.problems.join('\n')}>
              {' '}
              · {item.problems[0]}
              {item.problems.length > 1 ? ` (and ${item.problems.length - 1} more)` : ''}
            </span>
          )}
        </p>
      ))}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
