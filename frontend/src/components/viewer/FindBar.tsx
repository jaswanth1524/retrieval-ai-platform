import type { RefObject } from 'react';
import Icon from '../Icon';

/** Find in the loaded passages: the query, which match of how many, previous/next. */
export default function FindBar({
  inputRef,
  query,
  onQuery,
  index,
  matches,
  passages,
  onStep,
  onClose,
  onSearchAll,
  searchingAll,
}: {
  inputRef: RefObject<HTMLInputElement | null>;
  query: string;
  onQuery: (value: string) => void;
  index: number;
  /** How many matches, and in how many passages. */
  matches: number;
  passages: number;
  onStep: (direction: 1 | -1) => void;
  onClose: () => void;
  /** Set while passages are left unloaded: load them all, so the find covers them. */
  onSearchAll?: () => void;
  searchingAll: boolean;
}) {
  return (
    <div className="document-viewer__find" role="search" data-testid="viewer-find">
      <input
        ref={inputRef}
        type="search"
        value={query}
        onChange={(event) => onQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter') {
            event.preventDefault();
            onStep(event.shiftKey ? -1 : 1);
          } else if (event.key === 'Escape') {
            // Closes the find bar, not the viewer.
            event.stopPropagation();
            onClose();
          }
        }}
        placeholder="Find in the passages…"
        aria-label="Find in this document"
        data-testid="viewer-find-input"
      />
      <span className="mono" role="status" data-testid="viewer-find-count">
        {query.trim()
          ? matches > 0
            ? `${(index % matches) + 1} of ${matches}${passages > 1 ? ` in ${passages} passages` : ''}`
            : 'no passage'
          : ''}
      </span>
      <button type="button" onClick={() => onStep(-1)} aria-label="Previous match" disabled={matches === 0}>
        ‹
      </button>
      <button
        type="button"
        onClick={() => onStep(1)}
        aria-label="Next match"
        disabled={matches === 0}
        data-testid="viewer-find-next"
      >
        ›
      </button>
      {onSearchAll && (
        <button
          type="button"
          onClick={onSearchAll}
          disabled={searchingAll}
          title="Only the loaded passages are searched"
          data-testid="viewer-find-load-all"
        >
          Search the whole document
        </button>
      )}
      <button type="button" onClick={onClose} aria-label="Close find">
        <Icon name="close" size={12} />
      </button>
    </div>
  );
}
