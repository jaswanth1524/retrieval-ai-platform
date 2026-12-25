import { useState } from 'react';
import ConfirmInline from '../ConfirmInline';

interface BulkBarProps {
  selected: string[];
  disabled?: boolean;
  /** Names among the selection with a stored original (re-indexable). */
  reindexable: string[];
  onReindex?: (filenames: string[]) => void;
  onAddTag?: (tag: string) => Promise<void>;
  /** Compare the selection, offered when exactly two documents are selected. */
  onCompare?: (filenames: string[]) => void;
  /** Scope the open conversation to the selection. */
  onAskAbout?: (filenames: string[]) => void;
  /** Read named fields out of each selected document (EXTRACTION_ENABLED). */
  onExtract?: (filenames: string[]) => void;
  /** Three documents up to this many get "Brief" (one summary across them, via
   *  onCompare); absent on a server that doesn't offer briefs. */
  maxBrief?: number;
  /** Can't compare right now (booting, the key was refused) — like the composer. */
  compareDisabled?: boolean;
  /** Absent for the read-only key, which can only compare. */
  onDelete?: () => Promise<void>;
  onClear: () => void;
}

/** What to do with every selected document at once. */
export default function BulkBar({
  selected,
  disabled,
  reindexable,
  onReindex,
  onAddTag,
  onCompare,
  onAskAbout,
  onExtract,
  maxBrief,
  compareDisabled,
  onDelete,
  onClear,
}: BulkBarProps) {
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [busy, setBusy] = useState(false);
  const [tagDraft, setTagDraft] = useState('');
  const count = selected.length;
  const label = `${count} document${count === 1 ? '' : 's'}`;

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    try {
      await work();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="corpus-panel__bulk" role="group" aria-label="Selected documents" data-testid="corpus-bulk">
      <span className="corpus-panel__bulk-count mono">{count} selected</span>
      {confirmingDelete && onDelete ? (
        <ConfirmInline
          className="corpus-panel__confirm"
          prompt={`Delete ${label}?`}
          confirmLabel="Delete"
          onCancel={() => setConfirmingDelete(false)}
          onConfirm={() =>
            void run(async () => {
              await onDelete();
              setConfirmingDelete(false);
            })
          }
          busy={busy}
          returnTo="corpus-bulk-delete"
          confirmTestId="corpus-bulk-delete-confirm"
        />
      ) : (
        <>
          {onAddTag && (
            <form
              className="corpus-panel__bulk-tag"
              onSubmit={(event) => {
                event.preventDefault();
                const tag = tagDraft.trim();
                if (!tag) return;
                void run(async () => {
                  await onAddTag(tag);
                  setTagDraft('');
                });
              }}
            >
              <input
                type="text"
                className="corpus-panel__bulk-input"
                value={tagDraft}
                onChange={(event) => setTagDraft(event.target.value)}
                placeholder="tag"
                aria-label={`Tag to add to ${label}`}
                disabled={disabled || busy}
                data-testid="corpus-bulk-tag-input"
              />
              <button
                type="submit"
                className="corpus-panel__bulk-button"
                disabled={disabled || busy || !tagDraft.trim()}
                data-testid="corpus-bulk-tag"
              >
                + tag
              </button>
            </form>
          )}
          {onAskAbout && (
            <button
              type="button"
              className="corpus-panel__bulk-button"
              onClick={() => onAskAbout(selected)}
              disabled={disabled}
              data-testid="corpus-bulk-ask"
            >
              Ask about these
            </button>
          )}
          {onExtract && (
            <button
              type="button"
              className="corpus-panel__bulk-button"
              onClick={() => onExtract(selected)}
              disabled={disabled || busy || compareDisabled || count > 50}
              title="Read named fields out of each selected document, as a table"
              data-testid="corpus-bulk-extract"
            >
              Extract fields
            </button>
          )}
          {onCompare && count === 2 && (
            <button
              type="button"
              className="corpus-panel__bulk-button"
              onClick={() => onCompare(selected)}
              disabled={disabled || busy || compareDisabled}
              title="Compare the two selected documents"
              data-testid="corpus-bulk-compare"
            >
              Compare
            </button>
          )}
          {onCompare && maxBrief !== undefined && count >= 3 && count <= maxBrief && (
            <button
              type="button"
              className="corpus-panel__bulk-button"
              onClick={() => onCompare(selected)}
              disabled={disabled || busy || compareDisabled}
              title="One summary across the selected documents"
              data-testid="corpus-bulk-brief"
            >
              Brief
            </button>
          )}
          {onReindex && reindexable.length > 0 && (
            <button
              type="button"
              className="corpus-panel__bulk-button"
              onClick={() => onReindex(reindexable)}
              disabled={disabled || busy}
              data-testid="corpus-bulk-reindex"
            >
              ↻ Re-index {reindexable.length}
            </button>
          )}
          {onDelete && (
            <button
              type="button"
              className="corpus-panel__bulk-button corpus-panel__bulk-delete"
              onClick={() => setConfirmingDelete(true)}
              disabled={disabled || busy}
              data-testid="corpus-bulk-delete"
            >
              Delete {count}
            </button>
          )}
          <button
            type="button"
            className="corpus-panel__bulk-button"
            onClick={onClear}
            disabled={busy}
            data-testid="corpus-bulk-clear"
          >
            Clear
          </button>
        </>
      )}
    </div>
  );
}
