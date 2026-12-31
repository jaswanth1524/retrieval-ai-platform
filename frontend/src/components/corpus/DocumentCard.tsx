import { memo, useEffect, useRef, useState } from 'react';
import ConfirmInline from '../ConfirmInline';
import OverflowMenu from '../OverflowMenu';
import { useCompactActions } from '../../hooks/useCompactActions';
import TagEditor from './TagEditor';
import RenameForm from './RenameForm';
import DocumentUsage from './DocumentUsage';
import VersionHistory from './VersionHistory';
import type { SavedAnswer } from '../../hooks/useChat';
import { extensionOf } from './cardHelpers';
import { REFRESH_CHOICES, refreshSummary } from '../../utils/urlRefresh';
import type { DocCard } from './types';
import Icon from '../Icon';

interface DocumentCardProps {
  card: DocCard;
  disabled?: boolean;
  readOnly: boolean;
  confirming: boolean;
  deleting: boolean;
  selectable: boolean;
  selected: boolean;
  onToggleSelect: (filename: string) => void;
  onAskDelete: (key: string) => void;
  onCancelDelete: () => void;
  onConfirmDelete: (filename: string) => void;
  /** Delete this document's identical copies under other names (it is kept). */
  onDeleteDuplicates?: (others: string[]) => Promise<void>;
  onRead?: (filename: string) => void;
  /** Scope the open conversation to this document, ready to ask about it. */
  onAskAbout?: (filenames: string[]) => void;
  onSummarize?: (filenames: string[]) => void;
  /** Summarize can't run right now (booting, the key was refused) — like the composer. */
  summarizeDisabled?: boolean;
  onOpenOriginal?: (filename: string) => void;
  onReindex?: (filename: string) => void;
  onRename?: (filename: string, newName: string) => void;
  onCancelUpload?: (uploadId: string) => void;
  onRetryUpload?: (uploadId: string) => void;
  onDismissUpload?: (uploadId: string) => void;
  onSetTags?: (filename: string, tags: string[]) => Promise<void>;
  /** Fetch a URL-ingested document again (URL ingest on, full key). */
  onRefreshFromUrl?: (filename: string) => void;
  onSetRefreshInterval?: (filename: string, minutes: number | null) => void;
  /** Put an earlier original back (RAW_DOCUMENT_VERSIONS on, full key). */
  onRestoreVersion?: (filename: string, version: string) => void;
  /** The workspace the card is shown in, for the versions request. */
  workspace?: string;
  /** Answers in this browser's conversations citing a document (read when opened). */
  findAnswersCiting?: (filename: string) => SavedAnswer[];
  /** QUERY_LOG_ENABLED with the full key: the server's logged questions are asked too. */
  queryLogEnabled?: boolean;
  onOpenAnswer?: (conversationId: string, turnId: string) => void;
}

/** The interval choices, with the document's own when it isn't one of them. */
function refreshOptions(current: number | null | undefined) {
  if (current == null || REFRESH_CHOICES.some((choice) => choice.minutes === current)) {
    return REFRESH_CHOICES;
  }
  return [...REFRESH_CHOICES, { label: `every ${current} min`, minutes: current }];
}

/** The source's host, for a short link label ("example.com"). */
function hostOf(url: string): string {
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}

/** One document (or upload) card. Memoized with stable card objects and callbacks, so
 *  an upload's progress poll re-renders that card, not every card in a large corpus. */
const DocumentCard = memo(function DocumentCard({
  card,
  disabled,
  readOnly,
  confirming,
  deleting,
  selectable,
  selected,
  onToggleSelect,
  onAskDelete,
  onCancelDelete,
  onConfirmDelete,
  onDeleteDuplicates,
  onRead,
  onAskAbout,
  onSummarize,
  summarizeDisabled,
  onOpenOriginal,
  onReindex,
  onRename,
  onCancelUpload,
  onRetryUpload,
  onDismissUpload,
  onSetTags,
  onRefreshFromUrl,
  onSetRefreshInterval,
  onRestoreVersion,
  workspace,
  findAnswersCiting,
  queryLogEnabled = false,
  onOpenAnswer,
}: DocumentCardProps) {
  const compactActions = useCompactActions();
  const [showVersions, setShowVersions] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [resolving, setResolving] = useState<'confirm' | 'busy' | null>(null);
  // Read when opened: the answers citing it, as they were then.
  const [usage, setUsage] = useState<SavedAnswer[] | null>(null);
  // Cancel unmounts with the confirm: focus goes back to what asked to delete (the button,
  // or the menu it is in), not to <body>. Only then: asking to delete another card closes
  // this one's confirm too, with focus already there.
  const cardRef = useRef<HTMLElement>(null);
  const refocusRef = useRef(false);
  useEffect(() => {
    if (confirming || !refocusRef.current) return;
    refocusRef.current = false;
    cardRef.current
      ?.querySelector<HTMLElement>('.corpus-panel__remove, .overflow-menu__toggle')
      ?.focus();
  }, [confirming]);
  const renamingBefore = useRef(false);
  useEffect(() => {
    if (renamingBefore.current && !renaming) {
      cardRef.current
        ?.querySelector<HTMLElement>('.corpus-panel__rename, .overflow-menu__toggle')
        ?.focus();
    }
    renamingBefore.current = renaming;
  }, [renaming]);
  return (
    <article
      ref={cardRef}
      className={`corpus-panel__card${selected ? ' corpus-panel__card--selected' : ''}`}
      data-testid="corpus-panel-item"
      data-corpus-card={card.filename}
    >
      <div className="corpus-panel__card-top">
        {selectable && (
          <input
            type="checkbox"
            className="corpus-panel__select"
            checked={selected}
            onChange={() => onToggleSelect(card.filename)}
            disabled={disabled}
            aria-label={`Select ${card.filename}`}
            data-testid="corpus-select"
          />
        )}
        <span className="corpus-panel__ext">{extensionOf(card.filename)}</span>
        <span className="corpus-panel__name">{card.filename}</span>
        {confirming ? (
          <ConfirmInline
            className="corpus-panel__confirm"
            prompt="Delete?"
            confirmLabel="Confirm"
            onCancel={() => {
              refocusRef.current = true;
              onCancelDelete();
            }}
            onConfirm={() => onConfirmDelete(card.filename)}
            busy={deleting}
          />
        ) : card.status === 'indexed' ? (
          <div className="corpus-panel__card-actions">
            {onRead && (
              <button
                type="button"
                className="corpus-panel__read"
                onClick={() => onRead(card.filename)}
                aria-label={`Read ${card.filename}`}
                title="Read the indexed text"
                data-testid="corpus-read"
              >
                ☰
              </button>
            )}
            {onAskAbout && (
              <button
                type="button"
                className="corpus-panel__read"
                onClick={() => onAskAbout([card.filename])}
                aria-label={`Ask about ${card.filename}`}
                title="Ask about this document only"
                data-testid="corpus-ask-about"
              >
                ?
              </button>
            )}
            {compactActions ? (
              <OverflowMenu
                tone="rail"
                label={`More actions for ${card.filename}`}
                testId="corpus-menu"
                items={[
                  ...(onSummarize
                    ? [
                        {
                          label: 'Summarize',
                          onSelect: () => onSummarize([card.filename]),
                          disabled: disabled || summarizeDisabled,
                          testId: 'corpus-menu-summarize',
                        },
                      ]
                    : []),
                  ...(card.hasOriginal && onOpenOriginal
                    ? [{ label: 'Download the original', onSelect: () => onOpenOriginal(card.filename) }]
                    : []),
                  ...(findAnswersCiting && onOpenAnswer
                    ? [
                        {
                          label: usage !== null ? 'Hide the questions that cited it' : 'Questions that cited it',
                          onSelect: () => setUsage((open) => (open ? null : findAnswersCiting(card.filename))),
                        },
                      ]
                    : []),
                  ...(card.hasOriginal && onRestoreVersion
                    ? [
                        {
                          label: showVersions ? 'Hide earlier versions' : 'Earlier versions',
                          onSelect: () => setShowVersions((open) => !open),
                        },
                      ]
                    : []),
                  ...(card.canReindex
                    ? [
                        {
                          label: card.stale || card.incomplete ? 'Re-index (out of date)' : 'Re-index',
                          onSelect: () => onReindex?.(card.filename),
                          disabled,
                          testId: 'corpus-menu-reindex',
                        },
                      ]
                    : []),
                  ...(card.hasOriginal && onRename
                    ? [
                        {
                          label: 'Rename',
                          onSelect: () => setRenaming(true),
                          disabled,
                          testId: 'corpus-menu-rename',
                        },
                      ]
                    : []),
                  ...(!readOnly
                    ? [
                        {
                          label: 'Delete',
                          onSelect: () => onAskDelete(card.key),
                          disabled,
                          testId: 'corpus-menu-delete',
                        },
                      ]
                    : []),
                ]}
              />
            ) : (
              <>
              {onSummarize && (
                <button
                  type="button"
                  className="corpus-panel__read"
                  // aria-disabled, not disabled: the summary dialog returns focus here as
                  // the summary starts (which disables summarizing), and a disabled button
                  // can't take it — focus fell to the page.
                  onClick={() => !(disabled || summarizeDisabled) && onSummarize([card.filename])}
                  aria-disabled={disabled || summarizeDisabled || undefined}
                  aria-label={`Summarize ${card.filename}`}
                  title="Summarize the whole document"
                  data-testid="corpus-summarize"
                >
                  ∑
                </button>
              )}
              {card.hasOriginal && onOpenOriginal && (
                <button
                  type="button"
                  className="corpus-panel__open-original"
                  onClick={() => onOpenOriginal(card.filename)}
                  aria-label={`Download the original of ${card.filename}`}
                  title="Download the uploaded file"
                >
                  ⇱
                </button>
              )}
              {card.status === 'indexed' && findAnswersCiting && onOpenAnswer && (
                <button
                  type="button"
                  className="corpus-panel__read"
                  onClick={() => setUsage((open) => (open ? null : findAnswersCiting(card.filename)))}
                  aria-expanded={usage !== null}
                  aria-label={`Questions that cited ${card.filename}`}
                  title="Questions that cited this document"
                  data-testid="corpus-usage-toggle"
                >
                  ❝
                </button>
              )}
              {card.hasOriginal && onRestoreVersion && (
                <button
                  type="button"
                  className="corpus-panel__read"
                  onClick={() => setShowVersions((open) => !open)}
                  aria-expanded={showVersions}
                  aria-label={`Earlier versions of ${card.filename}`}
                  title="Earlier versions of the original"
                  data-testid="corpus-versions-toggle"
                >
                  ⧗
                </button>
              )}
              {card.canReindex && (
                <button
                  type="button"
                  className={`corpus-panel__reindex${card.stale ? ' corpus-panel__reindex--stale' : ''}`}
                  onClick={() => onReindex?.(card.filename)}
                  disabled={disabled}
                  aria-label={`Re-index ${card.filename}`}
                  title={
                    card.incomplete
                      ? 'Some passages are missing or left from an earlier version — re-index from the stored original'
                      : card.stale
                        ? 'Indexed by an older chunker — re-index from the stored original'
                        : 'Re-index from the stored original'
                  }
                >
                  ↻
                </button>
              )}
              {card.hasOriginal && onRename && (
                <button
                  type="button"
                  className="corpus-panel__read corpus-panel__rename"
                  onClick={() => setRenaming((open) => !open)}
                  disabled={disabled}
                  aria-expanded={renaming}
                  aria-label={`Rename ${card.filename}`}
                  title="Give it another name"
                  data-testid="corpus-rename"
                >
                  ✎
                </button>
              )}
              {!readOnly && (
                <button
                  type="button"
                  className="corpus-panel__remove"
                  onClick={() => onAskDelete(card.key)}
                  disabled={disabled}
                  aria-label={`Delete ${card.filename}`}
                >
                  <Icon name="close" size={12} />
                </button>
              )}
              </>
            )}
          </div>
        ) : card.status === 'indexing' ? (
          !readOnly &&
          onCancelUpload &&
          card.uploadId !== undefined && (
            <button
              type="button"
              className="corpus-panel__cancel"
              onClick={() => onCancelUpload(card.uploadId!)}
              disabled={card.cancelling}
              aria-label={`Cancel indexing ${card.filename}`}
              title="Stop before anything is written to the index"
              data-testid="corpus-cancel-upload"
            >
              Cancel
            </button>
          )
        ) : (
          card.status === 'failed' &&
          card.uploadId !== undefined && (
            <div className="corpus-panel__failed-actions">
              {card.canRetry && onRetryUpload && (
                <button
                  type="button"
                  className="corpus-panel__retry"
                  onClick={() => onRetryUpload(card.uploadId!)}
                  disabled={disabled}
                  aria-label={`Retry ${card.filename}`}
                >
                  Retry
                </button>
              )}
              {onDismissUpload && (
                <button
                  type="button"
                  className="corpus-panel__remove"
                  onClick={() => onDismissUpload(card.uploadId!)}
                  aria-label={`Dismiss ${card.filename}`}
                >
                  <Icon name="close" size={12} />
                </button>
              )}
            </div>
          )
        )}
      </div>
      <div className="corpus-panel__status">
        <span className={`corpus-panel__dot corpus-panel__dot--${card.status}`} aria-hidden="true" />
        {card.status === 'failed' ? (
          <span role="status">{`failed — ${card.detail}`}</span>
        ) : (
          <span>{card.detail}</span>
        )}
        {card.status === 'indexed' && card.sameAs && onDeleteDuplicates && (
          <span className="corpus-panel__duplicates">
            {resolving === null ? (
              <button
                type="button"
                className="corpus-panel__source-refresh"
                onClick={() => setResolving('confirm')}
                disabled={disabled}
                title={`Delete ${card.sameAs.join(', ')} and keep this one`}
                data-testid="corpus-keep-this"
              >
                keep this, delete the others
              </button>
            ) : (
              <ConfirmInline
                prompt={`Delete ${card.sameAs.join(', ')}?`}
                confirmLabel="Delete"
                busy={resolving === 'busy'}
                disabled={disabled}
                onCancel={() => setResolving(null)}
                onConfirm={() => {
                  const others = card.sameAs ?? [];
                  setResolving('busy');
                  void onDeleteDuplicates(others).finally(() => setResolving(null));
                }}
                returnTo="corpus-keep-this"
                confirmTestId="corpus-keep-this-confirm"
              />
            )}
          </span>
        )}
        {card.status === 'indexed' && card.sourceUrl && (
          <span className="corpus-panel__source">
            {'from '}
            <a
              // Only a web address is a link: a restored backup's or import's metadata
              // could carry any scheme (javascript: ran on a click).
              href={/^https?:\/\//i.test(card.sourceUrl) ? card.sourceUrl : undefined}
              target="_blank"
              rel="noopener noreferrer"
              title={card.sourceUrl}
              data-testid="corpus-source-link"
            >
              {hostOf(card.sourceUrl)}
            </a>
            {onRefreshFromUrl && (
              <button
                type="button"
                className="corpus-panel__source-refresh"
                onClick={() => onRefreshFromUrl(card.filename)}
                disabled={disabled}
                aria-label={`Fetch ${card.filename} again from its source`}
                title="Fetch again from the URL (skipped when unchanged)"
                data-testid="corpus-refresh-url"
              >
                refresh
              </button>
            )}
            {onSetRefreshInterval && (
              <select
                className="corpus-panel__refresh-every"
                value={String(card.urlRefresh?.refresh_minutes ?? '')}
                onChange={(event) =>
                  onSetRefreshInterval(
                    card.filename,
                    event.target.value === '' ? null : Number(event.target.value),
                  )
                }
                disabled={disabled}
                aria-label={`How often ${card.filename} is checked at its source`}
                data-testid="corpus-refresh-every"
              >
                {refreshOptions(card.urlRefresh?.refresh_minutes).map((choice) => (
                  <option key={choice.label} value={choice.minutes === null ? '' : String(choice.minutes)}>
                    {choice.label}
                  </option>
                ))}
              </select>
            )}
            {card.urlRefresh && refreshSummary(card.urlRefresh) && (
              <span className="corpus-panel__refresh-state" data-testid="corpus-refresh-state">
                {refreshSummary(card.urlRefresh)}
              </span>
            )}
          </span>
        )}
      </div>
      {card.status === 'indexing' && (
        <div
          className="corpus-panel__bar"
          role="progressbar"
          aria-label={`Indexing ${card.filename}`}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={card.pct}
        >
          <div
            // Nothing measured yet (queued, parsing, waiting for room): a moving shimmer,
            // not a bar stuck at zero.
            className={`corpus-panel__bar-fill${card.pct <= 0 ? ' corpus-panel__bar-fill--waiting' : ''}`}
            style={card.pct > 0 ? { width: `${card.pct}%` } : undefined}
          />
        </div>
      )}
      {renaming && card.status === 'indexed' && onRename && (
        <RenameForm
          filename={card.filename}
          disabled={disabled}
          onRename={onRename}
          onClose={() => setRenaming(false)}
        />
      )}
      {showVersions && card.status === 'indexed' && onRestoreVersion && (
        <VersionHistory
          filename={card.filename}
          workspace={workspace}
          disabled={disabled}
          onRestore={onRestoreVersion}
          onClose={() => setShowVersions(false)}
        />
      )}
      {usage !== null && card.status === 'indexed' && onOpenAnswer && (
        <DocumentUsage
          filename={card.filename}
          answers={usage}
          queryLog={queryLogEnabled}
          onOpenAnswer={onOpenAnswer}
          onClose={() => setUsage(null)}
        />
      )}
      {card.status === 'indexed' && onSetTags && (
        <TagEditor filename={card.filename} tags={card.tags} disabled={disabled} onSave={onSetTags} />
      )}
    </article>
  );
});

export default DocumentCard;
