import { memo, useState } from 'react';
import type { FeedbackItemResponse, FeedbackKind, FeedbackRating } from '../api/types';
import { formatRelativeTime } from '../utils/relativeTime';
import { isoTime, toCsv } from '../utils/csv';
import { downloadFile } from '../utils/exportChat';
import './FeedbackPanel.css';
import PanelError from './PanelError';
import SkeletonRows from './SkeletonRows';

interface FeedbackPanelProps {
  feedback: FeedbackItemResponse[] | null;
  error: string | null;
  /** Open the trace of a rated answer, when it is still on the server. */
  onSelectTrace: (traceId: string) => void;
  /** Load the list again after an error. */
  onRetry?: () => void;
}

type Filter = 'all' | FeedbackRating;

// The emoji is decoration: read aloud it made "thumbs down Down".
const FILTERS: { key: Filter; label: string; glyph?: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'down', label: 'Down', glyph: '👎' },
  { key: 'up', label: 'Up', glyph: '👍' },
];

type KindFilter = 'all' | FeedbackKind | 'citation';

const KIND_FILTERS: { key: KindFilter; label: string }[] = [
  { key: 'all', label: 'Every kind' },
  { key: 'question', label: 'Questions' },
  { key: 'follow_up', label: 'Follow-ups' },
  { key: 'summary', label: 'Summaries' },
  { key: 'citation', label: 'Single sources' },
];

function matchesKind(item: FeedbackItemResponse, kind: KindFilter): boolean {
  if (kind === 'all') return true;
  if (kind === 'citation') return item.citation_source_number !== null;
  return item.citation_source_number === null && (item.kind ?? 'question') === kind;
}

function exportFeedback(rows: FeedbackItemResponse[]) {
  downloadFile(
    'docrag-feedback.csv',
    'text/csv',
    toCsv(
      ['created_at', 'rating', 'kind', 'source', 'question', 'answer_excerpt', 'cited_files', 'trace_id', 'key'],
      rows.map((item) => [
        isoTime(item.created_at),
        item.rating,
        item.kind ?? 'question',
        item.citation_source_number ?? '',
        item.question,
        item.answer_excerpt,
        item.cited_filenames.join('; '),
        item.trace_id ?? '',
        item.key_name ?? '',
      ]),
    ),
  );
}

/** Recorded answer ratings (GET /feedback), newest first — thumbs-down rows are the
 *  questions the corpus or the prompt is failing. */
function FeedbackPanel({ feedback, error, onSelectTrace, onRetry }: FeedbackPanelProps) {
  const [filter, setFilter] = useState<Filter>('all');
  const [kind, setKind] = useState<KindFilter>('all');
  if (error) {
    return <PanelError message={error} onRetry={onRetry} className="feedback-panel__message" />;
  }
  if (feedback === null) return <SkeletonRows rows={4} />;

  const rows = feedback.filter(
    (item) => (filter === 'all' || item.rating === filter) && matchesKind(item, kind),
  );
  const downCount = feedback.filter((item) => item.rating === 'down').length;
  return (
    <>
      <div className="feedback-panel__filters" role="group" aria-label="Show ratings">
        {FILTERS.map((option) => (
          <button
            key={option.key}
            type="button"
            className={`feedback-panel__filter${filter === option.key ? ' feedback-panel__filter--active' : ''}`}
            aria-pressed={filter === option.key}
            onClick={() => setFilter(option.key)}
          >
            {option.glyph && <span aria-hidden="true">{option.glyph} </span>}
            {option.label}
          </button>
        ))}
      </div>
      <select
        className="feedback-panel__kind"
        value={kind}
        onChange={(event) => setKind(event.target.value as KindFilter)}
        aria-label="Show ratings of"
        data-testid="feedback-kind-filter"
      >
        {KIND_FILTERS.map((option) => (
          <option key={option.key} value={option.key}>
            {option.label}
          </option>
        ))}
      </select>
      <p className="feedback-panel__summary mono">
        {feedback.length} rating{feedback.length === 1 ? '' : 's'} · {downCount} down
        {rows.length > 0 && (
          <button
            type="button"
            className="feedback-panel__filter"
            onClick={() => exportFeedback(rows)}
            title="Download the ratings shown as CSV"
            data-testid="feedback-export"
          >
            CSV
          </button>
        )}
      </p>
      {/* What a filter left, said to a screen reader (the list changes silently). */}
      <p className="visually-hidden" role="status">
        {feedback.length > 0 ? `${rows.length} of ${feedback.length} ratings shown` : ''}
      </p>
      {rows.length === 0 && <p className="feedback-panel__message">No ratings here yet.</p>}
      {rows.map((item) => {
        const body = (
          <>
            <span className="feedback-panel__question">
              {/* role="img": an aria-label on a bare span is not announced. */}
              <span role="img" aria-label={item.rating === 'up' ? 'Rated up' : 'Rated down'}>
                {item.rating === 'up' ? '👍' : '👎'}
              </span>{' '}
              {item.question}
            </span>
            {item.answer_excerpt && (
              <span className="feedback-panel__excerpt">{item.answer_excerpt}</span>
            )}
            <span className="feedback-panel__meta mono">
              <span>{item.cited_filenames.join(', ') || 'no sources'}</span>
              <span className="feedback-panel__spacer" />
              {/* Named keys only: "full"/"read" say nothing about who it was. */}
              {item.key_name && !['full', 'read', 'open', 'system'].includes(item.key_name) && (
                <span data-testid="feedback-key">{item.key_name} ·</span>
              )}
              <span>{formatRelativeTime(item.created_at * 1000)}</span>
            </span>
          </>
        );
        return item.trace_id ? (
          <button
            key={item.id}
            type="button"
            className="feedback-panel__row"
            onClick={() => onSelectTrace(item.trace_id!)}
            title="Open this answer's trace"
            data-testid="feedback-panel-row"
          >
            {body}
          </button>
        ) : (
          <div key={item.id} className="feedback-panel__row" data-testid="feedback-panel-row">
            {body}
          </div>
        );
      })}
    </>
  );
}

// Memoized: App re-renders on every streamed frame, and none of this depends on it.
export default memo(FeedbackPanel);
