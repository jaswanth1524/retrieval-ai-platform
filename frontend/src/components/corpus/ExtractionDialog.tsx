import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ApiClientError, api, apiErrorMessage } from '../../api/client';
import type { ExtractedValueResponse, ExtractionResponse } from '../../api/types';
import { useDialog } from '../../hooks/useDialog';
import {
  deleteFieldList,
  extractionCsv,
  loadFieldLists,
  MAX_EXTRACTION_FIELDS,
  parseFields,
  rowNote,
  saveFieldList,
  type FieldList,
} from '../../utils/extraction';
import { downloadFile } from '../../utils/exportChat';
import { batchStateLabel } from '../../utils/stateLabels';
import '../SummaryDialog.css';
import '../VerifyDialog.css';

const POLL_MS = 1500;
// Polls that may fail in a row (backing off) before the dialog stops and offers Resume.
const MAX_POLL_FAILURES = 5;
const FINISHED = new Set(['done', 'cancelled', 'failed']);

export interface ExtractionDialogProps {
  filenames: string[];
  workspace?: string;
  onClose: () => void;
  /** The extraction last started here: reopening the dialog follows it again (it goes
   *  on running on the server after the dialog closes). */
  resumeId?: string | null;
  /** An extraction was started (its id, for ``resumeId`` next time), or the one kept
   *  is done with (null: New extraction, or the server no longer has it). */
  onStarted?: (extractionId: string | null) => void;
  /** Opens the document viewer at a cited passage (a value's page). */
  onOpenSource?: (filename: string, chunkId: string, highlights?: string[], workspace?: string) => void;
  /** Hidden, not closed, while the viewer it opened shows: the table is kept. */
  hidden?: boolean;
}

/** Named fields read out of each selected document in the background (one model call
 *  per document, a few for a long one with many fields), shown as a table as rows come
 *  in: every value with the page it was read from (opening the passage), or marked when
 *  the model cited nothing. Saved as CSV or JSON; field lists can be kept in this browser
 *  and used again. */
export default function ExtractionDialog({
  filenames,
  workspace: openedIn,
  onClose,
  resumeId,
  onStarted,
  onOpenSource,
  hidden = false,
}: ExtractionDialogProps) {
  // Fixed when the dialog opens: a switch meanwhile mustn't send its reads elsewhere.
  const [workspace] = useState(openedIn);
  const dialogRef = useDialog(!hidden, onClose);
  const [text, setText] = useState('');
  const [job, setJob] = useState<ExtractionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [lost, setLost] = useState<string | null>(null);
  const [lists, setLists] = useState<FieldList[]>(() => loadFieldLists());
  const [listName, setListName] = useState('');
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const alive = useRef(true);
  const shownRef = useRef(false);
  shownRef.current = job !== null;
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      if (timer.current !== null) clearTimeout(timer.current);
    };
  }, []);
  const fields = parseFields(text);

  const follow = (id: string, failures = 0, delay = POLL_MS) => {
    // One chain of polls at a time: Resume and Start could each begin one.
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      api
        .extraction(id, undefined, workspace)
        .then((latest) => {
          if (!alive.current) return;
          setJob(latest);
          setError(null);
          if (!FINISHED.has(latest.state)) follow(id);
        })
        .catch((err) => {
          if (!alive.current) return;
          if (err instanceof ApiClientError && err.statusCode === 404) {
            // Gone from the server (a restart, or forgotten): not resumed again.
            onStarted?.(null);
            if (!shownRef.current) return;
            setError(apiErrorMessage(err, 'Lost track of the extraction.'));
            setJob((current) => (current && !FINISHED.has(current.state) ? { ...current, state: 'failed' } : current));
            return;
          }
          // One failed poll (a blip, a restart) must not stop the dialog following.
          if (failures + 1 < MAX_POLL_FAILURES) {
            follow(id, failures + 1, Math.min(POLL_MS * 2 ** (failures + 1), 30_000));
            return;
          }
          setError(apiErrorMessage(err, 'Lost track of the extraction.'));
          setLost(id);
        });
    }, delay);
  };
  // Reopened: the extraction started last time, as it is now.
  useEffect(() => {
    if (resumeId) follow(resumeId, 0, 0);
    // Once, on open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const start = () => {
    setStarting(true);
    setError(null);
    setLost(null);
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
        onStarted?.(extraction_id);
        follow(extraction_id);
      })
      .catch((err) => setError(apiErrorMessage(err, 'Could not start the extraction.')))
      .finally(() => alive.current && setStarting(false));
  };

  const openValue = (value: ExtractedValueResponse) => {
    const source = value.sources?.[0];
    if (!source || !onOpenSource) return;
    const quotes = (value.sources ?? [])
      .filter((item) => item.chunk_id === source.chunk_id)
      .flatMap((item) => (item.spans ?? []).map((span) => span.quote))
      .filter(Boolean);
    onOpenSource(source.filename, source.chunk_id, quotes.length ? quotes : undefined, workspace);
  };

  const running = job !== null && !FINISHED.has(job.state);
  const chosen = lists.find((item) => item.name === listName);
  // On the page itself, not inside the corpus panel that opens it: there it took the
  // dark panel's text colour, and in the narrow-screen drawer it was positioned against
  // the drawer, its left part cut off.
  return createPortal(
    <div
      className="summary-dialog__backdrop"
      hidden={hidden}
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
        <h2 className="summary-dialog__title">
          {job === null ? `Extract fields from ${filenames.length} document(s)` : 'Extract fields'}
        </h2>
        {job === null ? (
          <>
            <p className="verify-dialog__hint">
              One field per line, as <code>name: what to look for</code>, up to {MAX_EXTRACTION_FIELDS}. Each
              document is read once, in the background.
            </p>
            {lists.length > 0 && (
              <div className="extraction-dialog__lists">
                <select
                  value={listName}
                  onChange={(event) => {
                    setListName(event.target.value);
                    const picked = lists.find((item) => item.name === event.target.value);
                    if (picked) setText(picked.text);
                  }}
                  aria-label="Saved field lists"
                  data-testid="extraction-lists"
                >
                  <option value="">Saved field lists…</option>
                  {lists.map((item) => (
                    <option key={item.name} value={item.name}>
                      {item.name}
                    </option>
                  ))}
                </select>
                {chosen && (
                  <button
                    type="button"
                    onClick={() => {
                      setLists(deleteFieldList(chosen.name));
                      setListName('');
                    }}
                    data-testid="extraction-list-delete"
                  >
                    Delete “{chosen.name}”
                  </button>
                )}
              </div>
            )}
            <textarea
              className="verify-dialog__text"
              value={text}
              onChange={(event) => setText(event.target.value)}
              placeholder={'value: the total contract value, with its currency\nstart_date: when the work starts'}
              aria-label="Fields, one per line"
              rows={6}
              autoFocus
              dir="auto"
              data-testid="extraction-fields"
            />
            {fields.length > 0 && (
              <div className="extraction-dialog__lists">
                <input
                  type="text"
                  value={listName}
                  onChange={(event) => setListName(event.target.value)}
                  placeholder="Name this list"
                  aria-label="Name for this field list"
                  maxLength={80}
                  data-testid="extraction-list-name"
                />
                <button
                  type="button"
                  disabled={!listName.trim()}
                  onClick={() => setLists(saveFieldList(listName, text))}
                  data-testid="extraction-list-save"
                >
                  Save list
                </button>
              </div>
            )}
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
                      <th scope="row">
                        {row.filename}
                        {rowNote(row) && (
                          <span className="verify-dialog__note" data-testid="extraction-truncated">
                            {' '}
                            ({rowNote(row)})
                          </span>
                        )}
                      </th>
                      {row.error ? (
                        <td colSpan={job.fields.length}>
                          <em>Not read: {row.error}</em>
                        </td>
                      ) : (
                        job.fields.map((field) => {
                          const value = row.values?.find((item) => item.field === field);
                          const pages = [...new Set((value?.sources ?? []).map((source) => source.page))];
                          return (
                            <td key={field} dir="auto">
                              {!value || value.status === 'not_found' ? (
                                <span className="verify-dialog__note">—</span>
                              ) : (
                                <>
                                  {value.value}{' '}
                                  {value.status === 'unsupported' ? (
                                    <span className="verify-dialog__note">(no source cited)</span>
                                  ) : onOpenSource ? (
                                    <button
                                      type="button"
                                      className="verify-dialog__note extraction-dialog__source"
                                      onClick={() => openValue(value)}
                                      aria-label={`Open the passage ${field} was read from (p. ${pages.join(', ')})`}
                                      data-testid="extraction-source"
                                    >
                                      (p. {pages.join(', ')})
                                    </button>
                                  ) : (
                                    <span className="verify-dialog__note">(p. {pages.join(', ')})</span>
                                  )}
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
              disabled={starting || fields.length === 0 || filenames.length === 0}
              data-testid="extraction-start"
            >
              Extract
            </button>
          )}
          {running && job && (
            <button
              type="button"
              onClick={() =>
                void api
                  .cancelExtraction(job.extraction_id, workspace)
                  .then((latest) => alive.current && setJob(latest))
                  .catch((err) => alive.current && setError(apiErrorMessage(err, 'Could not stop the extraction.')))
              }
              data-testid="extraction-stop"
            >
              Stop
            </button>
          )}
          {lost !== null && (
            <button
              type="button"
              onClick={() => {
                setLost(null);
                setError(null);
                follow(lost, 0, 0);
              }}
              data-testid="extraction-resume"
            >
              Resume
            </button>
          )}
          {job !== null && !running && (
            <button
              type="button"
              onClick={() => {
                setJob(null);
                setError(null);
                onStarted?.(null);
              }}
              data-testid="extraction-new"
            >
              New extraction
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
    </div>,
    document.body,
  );
}
