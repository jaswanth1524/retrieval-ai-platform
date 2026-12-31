import { memo, useDeferredValue, useMemo, useState } from 'react';
import { api, apiErrorMessage } from '../api/client';
import type { QueryLogEntryResponse, QueryRecheckResponse } from '../api/types';
import { useRequestSignal } from '../hooks/useRequestSignal';
import { formatRelativeTime } from '../utils/relativeTime';
import { isoTime, toCsv } from '../utils/csv';
import { downloadFile } from '../utils/exportChat';
import {
  QUERY_LOG_FETCH_LIMIT,
  UNCOVERED,
  groupQuestions,
  normalized,
  stillUnanswered,
} from '../utils/questions';
import './UnansweredPanel.css';
import AddAnswerForm from './AddAnswerForm';
import PanelError from './PanelError';
import SkeletonRows from './SkeletonRows';

interface UnansweredPanelProps {
  /** Every logged question and summary, newest first (GET /query-log). */
  questions: QueryLogEntryResponse[] | null;
  error: string | null;
  /** Load the list again after an error. */
  onRetry?: () => void;
  /** Put the question in the composer, to ask it again (after adding a document). */
  onAsk: (question: string) => void;
  /** Look for its passages in the Search panel. */
  onSearch: (question: string) => void;
  /** Write the answer the documents lack (full key): the new document's name. */
  onAddAnswer?: (question: string, answer: string) => Promise<string>;
  workspace?: string;
  /** Open its trace, while the server still has it. */
  onSelectTrace: (traceId: string) => void;
}

type View = 'unanswered' | 'all' | 'repeated';

/** What was asked (GET /query-log): the questions the documents didn't answer — what
 *  the corpus is missing — every question, or the most asked ones, each asked again,
 *  searched or traced from here. Needs QUERY_LOG_ENABLED and the full key. */
function UnansweredPanel({
  questions,
  error,
  onAsk,
  onSearch,
  onSelectTrace,
  onRetry,
  onAddAnswer,
  workspace,
}: UnansweredPanelProps) {
  const [view, setView] = useState<View>('unanswered');
  // POST /query-log/recheck: the unanswered ones searched again (after an upload).
  const [recheck, setRecheck] = useState<
    { running: true } | { result: QueryRecheckResponse } | { error: string } | null
  >(null);
  const recheckRequest = useRequestSignal();
  const runRecheck = () => {
    setRecheck({ running: true });
    const signal = recheckRequest.start();
    api.recheckUnanswered(undefined, signal).then(
      (result) => setRecheck({ result }),
      (err) => {
        if (!signal.aborted) setRecheck({ error: apiErrorMessage(err, 'Could not search them again.') });
      },
    );
  };
  // The question (as ``normalized``) whose answer is being written.
  const [answering, setAnswering] = useState<string | null>(null);
  const [filter, setFilter] = useState('');
  const needle = normalized(useDeferredValue(filter));
  const grouped = useMemo(() => groupQuestions(questions ?? []), [questions]);
  const shown = useMemo(() => {
    let rows = grouped;
    if (view === 'unanswered') rows = rows.filter(stillUnanswered);
    if (view === 'repeated') {
      rows = rows.filter((row) => row.count > 1).sort((a, b) => b.count - a.count);
    }
    return needle ? rows.filter((row) => normalized(row.question).includes(needle)) : rows;
  }, [grouped, view, needle]);

  if (error) {
    return <PanelError message={error} onRetry={onRetry} className="unanswered-panel__message" />;
  }
  if (questions === null) return <SkeletonRows rows={4} />;

  // The rate over the latest window only (older unanswered asks were fetched as well,
  // for the Unanswered view; counting them would skew it).
  const latest = questions.slice(0, QUERY_LOG_FETCH_LIMIT);
  const total = latest.length;
  const missed = latest.filter((entry) => entry.status === UNCOVERED).length;
  const answeredShare = total > 0 ? Math.round(((total - missed) / total) * 100) : 0;
  const capped = questions.length >= QUERY_LOG_FETCH_LIMIT;

  return (
    <>
      <p className="unanswered-panel__summary mono" data-testid="questions-summary">
        {total === 0
          ? 'Nothing asked yet.'
          : `${capped ? `Last ${total}` : total} asked · ${answeredShare}% answered from the documents · ${missed} not`}
      </p>
      <div className="unanswered-panel__controls">
        <span role="group" aria-label="Show">
          {(
            [
              ['unanswered', 'Unanswered'],
              ['all', 'All'],
              ['repeated', 'Most asked'],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              className="unanswered-panel__view"
              aria-pressed={view === value}
              onClick={() => setView(value)}
              data-testid={`questions-view-${value}`}
            >
              {label}
            </button>
          ))}
        </span>
        {shown.length > 0 && (
          <button
            type="button"
            className="unanswered-panel__view"
            onClick={() =>
              downloadFile(
                'docrag-questions.csv',
                'text/csv',
                toCsv(
                  ['question', 'times_asked', 'times_not_answered', 'last_asked', 'last_status', 'best_match', 'mode'],
                  shown.map((row) => [
                    row.question,
                    row.count,
                    row.unanswered,
                    isoTime(row.latest.created_at),
                    row.latest.status,
                    row.latest.top_score ?? '',
                    row.latest.mode,
                  ]),
                ),
              )
            }
            title="Download the questions shown as CSV"
            data-testid="questions-export"
          >
            CSV
          </button>
        )}
        <button
          type="button"
          className="unanswered-panel__view"
          onClick={runRecheck}
          disabled={recheck !== null && 'running' in recheck}
          title="Search the latest unanswered questions again, against the documents as they are now (no answer is written)"
          data-testid="questions-recheck"
        >
          {recheck !== null && 'running' in recheck ? 'Re-checking…' : 'Re-check'}
        </button>
        {recheck !== null && 'running' in recheck && (
          <button
            type="button"
            className="unanswered-panel__view"
            onClick={() => {
              recheckRequest.cancel();
              setRecheck(null);
            }}
            data-testid="questions-recheck-cancel"
          >
            Cancel
          </button>
        )}
        <input
          type="search"
          className="unanswered-panel__filter"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          placeholder="Filter…"
          aria-label="Filter questions"
          data-testid="questions-filter"
        />
      </div>
      {recheck !== null && 'error' in recheck && (
        <p className="unanswered-panel__message" role="alert">
          {recheck.error}
        </p>
      )}
      {recheck !== null && 'result' in recheck && (
        <div className="unanswered-panel__recheck" data-testid="questions-recheck-result" role="status">
          <p>
            {recheck.result.checked === 0
              ? 'No unanswered question to search again.'
              : `${recheck.result.covered_now} of ${recheck.result.checked} now find a passage above the bar.`}
          </p>
          {recheck.result.items.some((item) => item.covered_now) && (
            <ul>
              {recheck.result.items
                .filter((item) => item.covered_now)
                .map((item) => (
                  <li key={item.question} data-testid="questions-recheck-covered">
                    <button type="button" onClick={() => onAsk(item.question)} title="Ask it again">
                      {item.question}
                    </button>
                    {item.top_filename && <span className="mono"> · {item.top_filename}</span>}
                  </li>
                ))}
            </ul>
          )}
        </div>
      )}
      {shown.length === 0 ? (
        <p className="unanswered-panel__message">
          {view === 'unanswered' && !needle
            ? 'Nothing yet: every logged question was answered from the documents.'
            : view === 'repeated' && !needle
              ? 'No question was asked more than once.'
              : 'No question matches.'}
        </p>
      ) : (
        <ul className="unanswered-panel__list">
          {shown.map((row) => (
            <li
              key={normalized(row.question)}
              className="unanswered-panel__row"
              data-testid="unanswered-row"
            >
              <span className="unanswered-panel__question" dir="auto">
                {row.question}
              </span>
              <span className="unanswered-panel__meta mono">
                {row.count > 1 && <span data-testid="questions-count">×{row.count}</span>}
                {row.unanswered > 0 && (view !== 'unanswered' || row.count > 1) && (
                  <span className="unanswered-panel__missed">
                    {row.unanswered === row.count ? 'not answered' : `missed ${row.unanswered}×`}
                  </span>
                )}
                {row.latest.top_score !== null && (
                  <span>best match {row.latest.top_score.toFixed(2)}</span>
                )}
                {row.latest.mode === 'summary' && <span>summary</span>}
                <span className="unanswered-panel__spacer" />
                <span>{formatRelativeTime(row.latest.created_at * 1000)}</span>
              </span>
              <span className="unanswered-panel__actions">
                <button
                  type="button"
                  onClick={() => onAsk(row.question)}
                  aria-label={`Ask “${row.question}” again`}
                  data-testid="unanswered-ask"
                >
                  Ask
                </button>
                <button
                  type="button"
                  onClick={() => onSearch(row.question)}
                  aria-label={`Search the passages for “${row.question}”`}
                >
                  Search
                </button>
                {row.latest.trace_id && (
                  <button
                    type="button"
                    onClick={() => onSelectTrace(row.latest.trace_id!)}
                    aria-label={`Open the trace of “${row.question}”`}
                  >
                    Trace
                  </button>
                )}
                {onAddAnswer && stillUnanswered(row) && (
                  <button
                    type="button"
                    onClick={() =>
                      setAnswering((open) => (open === normalized(row.question) ? null : normalized(row.question)))
                    }
                    aria-expanded={answering === normalized(row.question)}
                    aria-label={`Write the answer to “${row.question}”`}
                    data-testid="unanswered-add-answer"
                  >
                    Add the answer
                  </button>
                )}
              </span>
              {onAddAnswer && answering === normalized(row.question) && (
                <AddAnswerForm
                  question={row.question}
                  workspace={workspace}
                  onAdd={onAddAnswer}
                  onAskAgain={() => onAsk(row.question)}
                  onClose={() => setAnswering(null)}
                />
              )}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

export default memo(UnansweredPanel);
