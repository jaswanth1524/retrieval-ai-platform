import { useState } from 'react';
import { api, apiErrorMessage } from '../../api/client';
import { useImportPolling } from './useImportPolling';

/** Fired (on window) when this tab starts an import: the list is read at once. */
export const SITEMAP_STARTED_EVENT = 'docrag-sitemap-started';

const read = (signal: AbortSignal, workspace: string) => api.listSitemapImports(signal, workspace);

/** Sitemap imports going on (and those just finished): pages done of the listed ones,
 *  how many were queued, unchanged, failed — and Cancel. The pages show as jobs too;
 *  this says where the import as a whole is. */
export default function SitemapImports({
  workspace,
  canCancel,
}: {
  workspace: string;
  canCancel: boolean;
}) {
  const [imports, setImports] = useImportPolling(read, SITEMAP_STARTED_EVENT, workspace);
  const [error, setError] = useState<string | null>(null);

  if (imports.length === 0) return null;
  return (
    <div className="corpus-panel__sitemaps" data-testid="sitemap-imports">
      {imports.map((item) => (
        <p key={item.id} className="corpus-panel__watch-note" data-testid="sitemap-import">
          <span className="mono">{host(item.url)}</span>: {item.done} of {item.total} page(s)
          {` — ${item.queued} added, ${item.unchanged} unchanged`}
          {item.failed ? `, ${item.failed} failed` : ''}
          {item.skipped ? `, ${item.skipped} skipped` : ''}
          {item.state === 'cancelled' ? ' (cancelled)' : item.state === 'cancelling' ? ' (stopping…)' : ''}
          {item.finished_at == null && canCancel && item.state === 'running' && (
            <>
              {' '}
              <button
                type="button"
                className="corpus-panel__bulk-button"
                onClick={() => {
                  setError(null);
                  api
                    .cancelSitemapImport(item.id, workspace)
                    .then((next) =>
                      setImports((prev) => prev.map((each) => (each.id === next.id ? next : each))),
                    )
                    .catch((err) => setError(apiErrorMessage(err, 'Could not cancel it.')));
                }}
                data-testid="sitemap-import-cancel"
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

function host(url: string): string {
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}
