import { useEffect, useRef, useState } from 'react';
import { api, apiErrorMessage } from '../../api/client';
import type { ExtractionResponse } from '../../api/types';
import { useDialog } from '../../hooks/useDialog';
import { extractionCsv, MAX_EXTRACTION_FIELDS, parseFields } from '../../utils/extraction';
import { downloadFile } from '../../utils/exportChat';
import { batchStateLabel } from '../../utils/stateLabels';
import '../SummaryDialog.css';
import '../VerifyDialog.css';

const POLL_MS = 1500;
const FINISHED = new Set(['done', 'cancelled', 'failed']);
/** Named fields read out of each selected document in the background (one model call
 *  per document), shown as a table as rows come in: every value with the page it was
 *  read from, or marked when the model cited nothing. Saved as CSV or JSON. */
export default function ExtractionDialog({
  filenames,
  workspace: openedIn,
  onClose,
}: {
  filenames: string[];
  workspace?: string;
  onClose: () => void;
}) {
  const [workspace] = useState(openedIn);
  const dialogRef = useDialog(true, onClose);
  const [text, setText] = useState('');
  const [job, setJob] = useState<ExtractionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      if (timer.current !== null) clearTimeout(timer.current);
    };
  }, []);
  const fields = parseFields(text);

  const follow = (id: string) => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      api
        .extraction(id, undefined, workspace)
        .then((latest) => {
          if (!alive.current) return;
          setJob(latest);
          if (!FINISHED.has(latest.state)) follow(id);
        })
        .catch((err) => alive.current && setError(apiErrorMessage(err, 'Lost track of the extraction.')));
    }, POLL_MS);
  };

  const start = () => {
    setStarting(true);
    setError(null);
    api
      .startExtraction({ fields, filenames }, workspace)
      .then(({ extraction_id, total }) => {
        if (!alive.current) return;
        setJob({
          extraction_id,
          state: 'queued',
          fields: fields.map((field) => field.name),
          total,
          done: 0,
          rows: [],
          created_at: Date.now() / 1000,
        });
        follow(extraction_id);
      })
      .catch((err) => setError(apiErrorMessage(err, 'Could not start the extraction.')))
      .finally(() => alive.current && setStarting(false));
  };

  const running = job !== null && !FINISHED.has(job.state);
  return (
    <div
      className="summary-dialog__backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="summary-dialog verify-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Extract fields"
        ref={dialogRef}
        data-testid="extraction-dialog"
      >
        <h2 className="summary-dialog__title">Extract fields from {filenames.length} document(s)</h2>
        {job === null ? (
          <>
            <p className="verify-dialog__hint">
              One field per line, as <code>name: what to look for</code>, up to {MAX_EXTRACTION_FIELDS}. Each
              document is read once, in the background.
            </p>
            <textarea
              className="verify-dialog__text"
              value={text}
              onChange={(event) => setText(event.target.value)}
              placeholder={'value: the total contract value, with its currency\nstart_date: when the work starts'}
              aria-label="Fields, one per line"
              rows={6}
              autoFocus
              data-testid="extraction-fields"
            />
          </>
        ) : (
          <div data-testid="extraction-progress">
            <p className="verify-dialog__hint" role="status">
              {job.done} of {job.total} read · {batchStateLabel(job.state)}
              {job.error ? ` — ${job.error}` : ''}
            </p>
            <div className="extraction-dialog__table">
              <table>
                <thead>
                  <tr>
                    <th scope="col">Document</th>
                    {job.fields.map((field) => (
                      <th key={field} scope="col">
                        {field}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {job.rows.map((row) => (
                    <tr key={row.filename} data-testid="extraction-row">
                      <th scope="row">{row.filename}</th>
                      {row.error ? (
                        <td colSpan={job.fields.length}>
                          <em>Not read: {row.error}</em>
                        </td>
                      ) : (
                        job.fields.map((field) => {
                          const value = row.values?.find((item) => item.field === field);
                          return (
                            <td key={field} dir="auto">
                              {!value || value.status === 'not_found' ? (
                                <span className="verify-dialog__note">—</span>
                              ) : (
                                <>
                                  {value.value}{' '}
                                  <span className="verify-dialog__note">
                                    {value.status === 'unsupported'
                                      ? '(no source cited)'
                                      : `(p. ${[...new Set((value.sources ?? []).map((source) => source.page))].join(', ')})`}
                                  </span>
                                </>
                              )}
                            </td>
                          );
                        })
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
        {error && (
          <p className="verify-dialog__error" role="alert">
            {error}
          </p>
        )}
        <div className="summary-dialog__actions">
          {job === null && (
            <button
              type="button"
              className="summary-dialog__primary"
              onClick={start}
              disabled={starting || fields.length === 0}
              data-testid="extraction-start"
            >
              Extract
            </button>
          )}
          {running && job && (
            <button
              type="button"
              onClick={() => void api.cancelExtraction(job.extraction_id, workspace).catch(() => undefined)}
              data-testid="extraction-stop"
            >
              Stop
            </button>
          )}
          {job !== null && job.rows.length > 0 && (
            <>
              <button
                type="button"
                onClick={() => downloadFile('extraction.csv', 'text/csv', extractionCsv(job))}
                data-testid="extraction-csv"
              >
                Save as CSV
              </button>
              <button
                type="button"
                onClick={() =>
                  downloadFile('extraction.json', 'application/json', JSON.stringify(job, null, 2))
                }
              >
                Save as JSON
              </button>
            </>
          )}
          <button type="button" className="summary-dialog__cancel" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}
