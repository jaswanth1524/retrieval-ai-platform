import { usePreviewTrigger } from '../hooks/usePreviewTrigger';
import { SOURCE_CHANGE_HINTS, SOURCE_CHANGE_LABELS, type SourceChange } from '../utils/citationFreshness';
import type { CitedCalculation } from '../api/types';
import { calculationNote } from '../utils/calculation';
import { pageLabel } from '../utils/pages';
import './CitationCard.css';

interface CitationCardProps {
  sourceNumber: number;
  filename: string;
  page: number;
  pageEnd?: number | null;
  section: string;
  onOpen?: () => void;
  onHoverStart?: () => void;
  onHoverEnd?: () => void;
  /** Rate this source as not relevant to the answer (feedback on); once per source. */
  onNotRelevant?: () => void;
  markedNotRelevant?: boolean;
  /** The cross-encoder's score for the passage (0-1); shown when known. */
  score?: number | null;
  /** Ask the question again with this passage left out. */
  onAskWithout?: () => void;
  /** Asking can't start now (an answer is streaming). */
  askDisabled?: boolean;
  /** The document was deleted or uploaded again since the answer. */
  change?: SourceChange | null;
  /** The figure was worked out over the passage's whole sheet. */
  calculation?: CitedCalculation | null;
  /** Its row of a register that fit the question. */
  registerRow?: string | null;
}

function CitationCard({
  sourceNumber,
  filename,
  page,
  pageEnd,
  section,
  onOpen,
  onHoverStart,
  onHoverEnd,
  onNotRelevant,
  markedNotRelevant = false,
  score,
  onAskWithout,
  askDisabled = false,
  change = null,
  calculation,
  registerRow,
}: CitationCardProps) {
  const trigger = usePreviewTrigger({ onOpen, onHoverStart, onHoverEnd });
  const card = (
    <button
      type="button"
      className="citation-card"
      {...trigger}
      data-testid="citation-card"
      // The label replaces the button's content for a screen reader: everything the
      // card shows that matters goes in it (the score and the freshness flag had only
      // a title, which isn't read).
      aria-label={[
        `Open ${filename} at source ${sourceNumber}`,
        pageLabel(page, pageEnd),
        section || null,
        typeof score === 'number' ? `match ${score.toFixed(2)}` : null,
        calculation ? calculationNote(calculation) : null,
        registerRow ? 'from a register' : null,
        change ? SOURCE_CHANGE_LABELS[change] : null,
      ]
        .filter(Boolean)
        .join(', ')}
    >
      <span className="citation-card__index mono">{sourceNumber}</span>
      <span className="citation-card__file">{filename}</span>
      <span className="citation-card__loc mono">
        {pageLabel(page, pageEnd)} &middot; {section}
        {typeof score === 'number' && (
          <span
            className="citation-card__score"
            title="How closely the passage matched the question (cross-encoder, 0 to 1)"
            data-testid="citation-score"
          >
            {' '}
            &middot; {score.toFixed(2)}
          </span>
        )}
      </span>
      {calculation && (
        <span
          className="citation-card__calculation"
          title={calculation.text}
          data-testid="citation-calculation"
        >
          {calculationNote(calculation)}
        </span>
      )}
      {registerRow && (
        <span className="citation-card__calculation" title={registerRow} data-testid="citation-register">
          from a register
        </span>
      )}
      {change && (
        <span
          className="citation-card__changed"
          title={SOURCE_CHANGE_HINTS[change]}
          data-testid="citation-changed"
        >
          {SOURCE_CHANGE_LABELS[change]}
        </span>
      )}
    </button>
  );
  if (!onNotRelevant && !markedNotRelevant && !onAskWithout) return card;
  return (
    <span className="citation-card-wrap">
      {card}
      {onAskWithout && (
        <button
          type="button"
          className="citation-card__irrelevant"
          aria-disabled={askDisabled || undefined}
          onClick={() => !askDisabled && onAskWithout()}
          aria-label={`Ask again without source ${sourceNumber}`}
          title="Ask again without this passage"
          data-testid="citation-ask-without"
        >
          ↻ without
        </button>
      )}
      {(onNotRelevant || markedNotRelevant) && (
      <button
        type="button"
        className="citation-card__irrelevant"
        // aria-disabled, not disabled: a disabled button drops keyboard focus to the
        // page the moment it is marked.
        onClick={() => !markedNotRelevant && onNotRelevant?.()}
        aria-disabled={markedNotRelevant || !onNotRelevant || undefined}
        aria-pressed={markedNotRelevant}
        aria-label={
          markedNotRelevant
            ? `Source ${sourceNumber} marked not relevant`
            : `Mark source ${sourceNumber} not relevant`
        }
        title={markedNotRelevant ? 'Marked not relevant' : 'Not relevant to this answer'}
        data-testid="citation-not-relevant"
      >
        {markedNotRelevant ? '✓ not relevant' : '✕'}
      </button>
      )}
    </span>
  );
}

export default CitationCard;
