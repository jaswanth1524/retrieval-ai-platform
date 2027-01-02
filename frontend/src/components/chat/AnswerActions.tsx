import { useEffect, useRef, useState } from 'react';
import type { FeedbackRating } from '../../api/types';
import { copyText } from '../../utils/clipboard';
import { withCitationFootnotes } from '../../utils/exportChat';
import { spansWorkspaces } from '../../utils/savedCheck';
import type { ChatMessageProps } from '../ChatMessage';
import { askAgain } from './askAgain';
import ReformatMenu from './ReformatMenu';

/** The browser offers a share sheet (phones, Safari): a Share button is worth showing. */
function canShare(): boolean {
  return typeof navigator !== 'undefined' && typeof navigator.share === 'function';
}

type AnswerActionsProps = Pick<
  ChatMessageProps,
  | 'turn'
  | 'streamStage'
  | 'busy'
  | 'onAnnounce'
  | 'onCopyLink'
  | 'onShareLink'
  | 'onAskWithin'
  | 'onSchedule'
  | 'onToggleSaved'
  | 'regenerateQuestion'
  | 'regenerateTask'
  | 'regenerateNarrowing'
  | 'onRetry'
  | 'onRegenerate'
  | 'onContinue'
  | 'onReformat'
  | 'otherProviders'
  | 'feedbackEnabled'
  | 'onFeedback'
>;

/** An answer's actions under its text: copy, share, link, ask within, save,
 *  regenerate, continue, reformat and the rating (moved out of ChatMessage, pass 33). */
export default function AnswerActions({
  turn,
  streamStage,
  busy = false,
  onAnnounce,
  onCopyLink,
  onShareLink,
  onAskWithin,
  onSchedule,
  onToggleSaved,
  regenerateQuestion,
  regenerateTask,
  regenerateNarrowing,
  onRetry,
  onRegenerate,
  onContinue,
  onReformat,
  otherProviders,
  feedbackEnabled,
  onFeedback,
}: AnswerActionsProps) {
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  // Sticky once set: a rating is a one-shot action, not a toggle — clicking again
  // would just resubmit the same signal, so the buttons disable after the first pick.
  // Seeded from the turn so a remount (reload, conversation switch) can't re-enable them.
  const [feedbackGiven, setFeedbackGiven] = useState<FeedbackRating | null>(turn.feedback ?? null);
  // An answer drawn from several workspaces ("Also search"): not continued or rated.
  const fromSeveralWorkspaces = spansWorkspaces(turn.sources);
  // Follows the turn when a rating that failed to send is taken back.
  useEffect(() => setFeedbackGiven(turn.feedback ?? null), [turn.feedback]);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(copyTimerRef.current), []);

  const submitFeedback = (rating: FeedbackRating) => {
    if (!regenerateQuestion || !onFeedback) return;
    setFeedbackGiven(rating);
    onFeedback({
      turnId: turn.id,
      rating,
      question: regenerateQuestion,
      answerExcerpt: turn.content,
      citedFilenames: [...new Set(turn.sources.map((source) => source.filename))],
      traceId: turn.traceId,
      // A summary's question is a label for the task; it was asked without history.
      kind: regenerateTask ? 'summary' : turn.followUp ? 'follow_up' : 'question',
    });
  };

  const settle = (ok: boolean) => {
    clearTimeout(copyTimerRef.current);
    // The label change alone wasn't announced: it is the only sign the copy worked.
    onAnnounce?.(ok ? 'Answer copied.' : 'Copy failed.');
    if (ok) {
      setCopied(true);
      copyTimerRef.current = setTimeout(() => setCopied(false), 1500);
    } else {
      setCopyFailed(true);
      copyTimerRef.current = setTimeout(() => setCopyFailed(false), 1500);
    }
  };
  const handleCopy = () => {
    // The answer's [n] markers would dangle without their sources, so the copy carries
    // them as footnotes — the same lines the Markdown export writes.
    void copyText(withCitationFootnotes(turn.content, turn.sources, turn.registerNote)).then(settle);
  };

  return (
    <>
      {turn.content && (
        <button
          type="button"
          className="chat-message__copy"
          onClick={handleCopy}
          data-testid="chat-message-copy"
        >
          {copied ? 'Copied' : copyFailed ? 'Copy failed' : 'Copy'}
        </button>
      )}
      {turn.content && !streamStage && canShare() && (
        <button
          type="button"
          className="chat-message__copy"
          onClick={() =>
            void navigator
              .share({ text: withCitationFootnotes(turn.content, turn.sources, turn.registerNote) })
              .catch(() => undefined)
          }
          title="Share this answer with its sources (the system share sheet)"
          data-testid="chat-message-share"
        >
          Share
        </button>
      )}
      {turn.content && onCopyLink && !streamStage && (
        <button
          type="button"
          className="chat-message__copy"
          onClick={() => onCopyLink(turn.id)}
          title="A link back to this answer (opens in this browser)"
          data-testid="chat-message-link"
        >
          Link
        </button>
      )}
      {turn.content && onShareLink && !streamStage && (
        <button
          type="button"
          className="chat-message__copy"
          onClick={() => onShareLink(turn.id)}
          title="A link others with a key for this workspace can open: a copy of this answer and its sources"
          data-testid="chat-message-share-link"
        >
          Share link
        </button>
      )}
      {/* Not for an answer across workspaces: the basket asks in the one in use. */}
      {onAskWithin && !streamStage && turn.sources.length > 0 && !fromSeveralWorkspaces && (
        <button
          type="button"
          className="chat-message__copy"
          onClick={() => onAskWithin(turn.sources)}
          title="Put this answer’s cited passages in the basket and ask about only them"
          data-testid="chat-message-ask-within"
        >
          Ask within these sources
        </button>
      )}
      {/* Not a summary (a schedule asks questions), nor one over picked passages or
          several workspaces: a schedule is asked in one, of documents and tags. */}
      {onSchedule &&
        turn.content &&
        regenerateQuestion &&
        !regenerateTask &&
        !regenerateNarrowing?.chunk_ids?.length &&
        !fromSeveralWorkspaces &&
        !streamStage && (
          <button
            type="button"
            className="chat-message__copy"
            // A follow-up as it was searched: on its own, "and for contractors?" asks nothing.
            onClick={() => onSchedule(turn.searchedAs ?? regenerateQuestion)}
            title="Have the server ask this again and say when the answer changes"
            data-testid="chat-message-schedule"
          >
            Ask this on a schedule
          </button>
        )}
      {turn.content && onToggleSaved && !streamStage && !turn.incomplete && (
        <button
          type="button"
          className="chat-message__copy"
          aria-pressed={turn.saved ? 'true' : 'false'}
          onClick={() => {
            onToggleSaved(turn.id, !turn.saved);
            onAnnounce?.(turn.saved ? 'Answer unsaved.' : 'Answer saved.');
          }}
          title={turn.saved ? 'Saved — listed under Saved in the conversations' : 'Save this answer'}
          data-testid="chat-message-save"
        >
          {turn.saved ? '★ Saved' : '☆ Save'}
        </button>
      )}
      {turn.content && regenerateQuestion && onRetry && !streamStage && !turn.incomplete && (
        <button
          type="button"
          className="chat-message__regenerate"
          aria-disabled={busy || undefined}
          onClick={() =>
            !busy &&
            askAgain(
              onRegenerate ?? onRetry,
              regenerateQuestion,
              regenerateTask,
              regenerateNarrowing,
              onRegenerate ? turn.id : undefined,
            )
          }
          data-testid="chat-message-regenerate"
        >
          Regenerate
        </button>
      )}
      {/* Cut off at the token limit, stopped, or broken off: the rest, from the
          same prompt (its trace; a server that can't refuses, and the button goes). */}
      {turn.content &&
        (turn.truncated || turn.stopped || turn.incomplete) &&
        !turn.cannotContinue &&
        !fromSeveralWorkspaces &&
        !turn.continueAddedNothing &&
        turn.traceId &&
        regenerateQuestion &&
        onContinue &&
        !regenerateTask &&
        !streamStage && (
          <button
            type="button"
            className="chat-message__regenerate"
            aria-disabled={busy || undefined}
            onClick={() =>
              !busy &&
              turn.traceId &&
              onContinue(regenerateQuestion, regenerateNarrowing, turn.traceId, turn.id)
            }
            title="Ask the model for the rest of this answer"
            data-testid="chat-message-continue"
          >
            Continue
          </button>
        )}
      {turn.content &&
        regenerateQuestion &&
        onReformat &&
        !regenerateTask &&
        !streamStage &&
        !turn.incomplete && (
          <ReformatMenu
            disabled={busy}
            providers={otherProviders}
            onReformat={(style) =>
              onReformat(regenerateQuestion, regenerateNarrowing, style, turn.id)
            }
          />
        )}
      {/* Not on a stopped answer: rating a fragment sent a misleading row. */}
      {/* Nor on one from several workspaces: its text would be kept in one. */}
      {turn.content &&
        feedbackEnabled &&
        !fromSeveralWorkspaces &&
        regenerateQuestion &&
        onFeedback &&
        !streamStage &&
        !turn.incomplete &&
        !turn.stopped && (
        <div className="chat-message__feedback" role="group" aria-label="Rate this answer">
          <button
            type="button"
            className="chat-message__feedback-btn"
            aria-pressed={feedbackGiven === 'up'}
            aria-label="Helpful"
            title="Helpful"
            aria-disabled={feedbackGiven !== null || undefined}
            onClick={() => feedbackGiven === null && submitFeedback('up')}
            data-testid="chat-message-feedback-up"
          >
            <span aria-hidden="true">{feedbackGiven === 'up' ? '▲' : '△'}</span>
          </button>
          <button
            type="button"
            className="chat-message__feedback-btn"
            aria-pressed={feedbackGiven === 'down'}
            aria-label="Not helpful"
            title="Not helpful"
            aria-disabled={feedbackGiven !== null || undefined}
            onClick={() => feedbackGiven === null && submitFeedback('down')}
            data-testid="chat-message-feedback-down"
          >
            <span aria-hidden="true">{feedbackGiven === 'down' ? '▼' : '▽'}</span>
          </button>
        </div>
      )}
    </>
  );
}
