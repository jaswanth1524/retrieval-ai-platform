import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { useLiveTail, withLiveTail } from '../hooks/chat/liveText';
import type { CitationResponse } from '../api/types';
import type { StageTiming } from '../hooks/useChat';
import type { SourceChange } from '../utils/citationFreshness';
import { findAnswer } from '../utils/answerVersions';
import { BUSY_STAGE_PREFIX, STREAMING_STAGE_LABELS } from '../utils/stages';
import type { ComponentProps } from 'react';
import ChatMessage, { type AskAgain, type ChatTurn, type FeedbackPayload } from './ChatMessage';
import StreamingSkeleton from './StreamingSkeleton';
import { usePresence } from '../hooks/usePresence';
import './ChatThread.css';

type SourceChangeOf = (filename: string, answeredAtMs: number) => SourceChange | null;

// A turn's sources' changes as a key (ChatMessage's ``sourceChanges``); the same
// sources AnswerSources asks about (another workspace's are never checked).
function sourceChangesOf(turn: ChatTurn, sourceChangeOf: SourceChangeOf): string {
  let key = '';
  for (const source of turn.sources) {
    if (typeof source.workspace === 'string') continue;
    key += `${sourceChangeOf(source.filename, turn.timestamp) ?? ''}|`;
  }
  return key;
}

const NO_SUGGESTIONS: string[] = [];

interface ChatThreadProps {
  turns: ChatTurn[];
  /** An answer is being written into this conversation. */
  pending: boolean;
  /** The answer a Continue is writing into (any answer); unset: the last one. */
  streamingTurnId?: string | null;
  /** An answer is being written anywhere (here or in another conversation): retry,
   *  regenerate and edit wait for it. Defaults to `pending`. */
  busy?: boolean;
  // Live label for the stage the in-flight question is on, from the server's `stage`
  // SSE frames (see useChat). Optional so a caller that doesn't track it keeps the old
  // hardcoded labels rather than rendering nothing.
  stage?: string | null;
  /** When the question in flight was asked, and the server's reading estimate. */
  stageTiming?: StageTiming | null;
  /** Another tab of this browser is answering in this conversation: its last answer,
   *  saved mid-stream as "stopped", is still being written. */
  answeringElsewhere?: boolean;
  /** The answers those tabs are writing, by turn id: only these read "answering in
   *  another tab" (a genuinely stopped answer stays stopped). Unset: the last answer. */
  answeringElsewhereTurnIds?: ReadonlySet<string>;
  engineerMode: boolean;
  currentModelLabel?: string;
  onRetry?: AskAgain;
  // Regenerate (skips the answer cache); falls back to onRetry when absent.
  onRegenerate?: AskAgain;
  onEditQuestion?: (turnId: string, question: string) => void;
  // Ask one of the latest answer's suggested follow-ups.
  onAskFollowup?: (question: string) => void;
  /** See ChatMessage's weakSupportBelow. */
  weakSupportBelow?: number;
  feedbackEnabled?: boolean;
  onFeedback?: (payload: FeedbackPayload) => void;
  onOpenSource?: (
    filename: string,
    chunkId: string,
    highlights?: string[],
    workspace?: string | null,
  ) => void;
  onCitationHover?: (citation: CitationResponse) => void;
  onCitationLeave?: () => void;
  /** Indexed documents available to ask about. The empty state told users to upload
   *  one even when the corpus already had some. Optional (0) for older callers. */
  documentCount?: number;
  /** The corpus listing hasn't come back yet, so documentCount 0 means "unknown". */
  documentsLoading?: boolean;
  /** Example questions an empty conversation offers (onSuggest puts one in the box). */
  suggestions?: string[];
  onSuggest?: (question: string) => void;
  /** Opens the file picker; absent for the read-only key. */
  onUpload?: () => void;
  /** A turn to bring into view (a conversation search hit); a new object each time. */
  focusTurn?: { turnId: string } | null;
  /** A "not found" answer's next steps (see ChatMessage). */
  onAskEverywhere?: (question: string) => void;
  onSearchPassages?: (question: string) => void;
  onAddAnswer?: (question: string, answer: string) => Promise<string>;
  /** Save or unsave an answer. */
  onToggleSaved?: (turnId: string, saved: boolean) => void;
  /** Copy a link back to one answer (it opens in this browser). */
  onCopyLink?: (turnId: string) => void;
  /** Share this answer by link (SHARES_ENABLED). */
  onShareLink?: (turnId: string) => void;
  onSchedule?: (question: string) => void;
  onAskWithin?: (sources: CitationResponse[]) => void;
  /** Other models an answer can be asked again of (ChatMessage's otherProviders). */
  otherProviders?: ComponentProps<typeof ChatMessage>['otherProviders'];
  /** Continue a cut-off answer (ChatMessage's onContinue). */
  onContinue?: ComponentProps<typeof ChatMessage>['onContinue'];
  /** Reformat an answer (ChatMessage's onReformat). */
  onReformat?: ComponentProps<typeof ChatMessage>['onReformat'];
  /** Make an answer's earlier version the answer again. */
  onUseVersion?: (turnId: string, index: number) => void;
  /** Whether a cited document was deleted or uploaded again after an answer. */
  sourceChangeOf?: (filename: string, answeredAtMs: number) => SourceChange | null;
}

// How close to the bottom still counts as "following along". Wide enough to survive
// sub-pixel rounding and the last line's leading, narrow enough that a user who
// scrolled up to re-read is not yanked back down.
const PIN_THRESHOLD_PX = 48;
// Turns mounted when a conversation opens, and how many more each time the top of the
// thread nears the view: opening a 100-turn conversation parsed the Markdown of all 50
// answers before anything showed.
const TURN_BATCH = 20;

/** What the screen-reader status line says about the question in flight. */
// The 429 countdown's label changes every second: announced once, as this, not read
// aloud on each tick.
const BUSY_ANNOUNCEMENT = 'Server busy, asking again shortly.';

function progressAnnouncement(
  pending: boolean,
  lastTurn: ChatTurn | undefined,
  stage: string | null | undefined,
  justFinished: boolean,
): string {
  if (pending) {
    // A Continue waiting out a 429 has text already: still said once.
    if (stage?.startsWith(BUSY_STAGE_PREFIX)) return BUSY_ANNOUNCEMENT;
    // Once text streams, only a stage after it (checking citations) is news.
    if (lastTurn?.role === 'assistant' && lastTurn.content) {
      return stage && !STREAMING_STAGE_LABELS.has(stage) ? stage : 'Answer streaming.';
    }
    return stage ?? 'retrieving…';
  }
  // A stopped or cut-off answer is not "ready", and a failure is announced by its own
  // alert.
  if (
    justFinished &&
    lastTurn?.role === 'assistant' &&
    lastTurn.content &&
    !lastTurn.stopped &&
    !lastTurn.incomplete
  ) {
    return 'Answer ready.';
  }
  return '';
}

// The question a "Regenerate" click on an assistant turn should re-ask. Read from the
// nearest preceding user turn by array position rather than stored on the assistant
// turn itself — turns are strictly alternating in the normal flow, but searching
// backward is also correct if an error turn ever lands in between, and it avoids
// growing the persisted localStorage v2 chat-history schema for a value that's always
// reconstructible from position.
// One pass over the thread: searching backward from every assistant turn made each
// render quadratic in conversation length.
function precedingUserTurns(turns: ChatTurn[]): (ChatTurn | undefined)[] {
  let lastQuestion: ChatTurn | undefined;
  return turns.map((turn) => {
    const preceding = lastQuestion;
    if (turn.role === 'user') lastQuestion = turn;
    return preceding;
  });
}

function ChatThread({
  turns: storedTurns,
  pending,
  streamingTurnId = null,
  busy = pending,
  stage,
  stageTiming = null,
  answeringElsewhere = false,
  answeringElsewhereTurnIds,
  engineerMode,
  currentModelLabel,
  onRetry,
  onRegenerate,
  onAskFollowup,
  weakSupportBelow,
  onEditQuestion,
  feedbackEnabled,
  onFeedback,
  onOpenSource,
  onCitationHover,
  onCitationLeave,
  documentCount = 0,
  documentsLoading = false,
  suggestions = NO_SUGGESTIONS,
  onSuggest,
  onUpload,
  focusTurn = null,
  onAskEverywhere,
  onSearchPassages,
  onAddAnswer,
  onToggleSaved,
  onCopyLink,
  onShareLink,
  onSchedule,
  onAskWithin,
  onReformat,
  onContinue,
  otherProviders,
  onUseVersion,
  sourceChangeOf,
}: ChatThreadProps) {
  // One function for every turn, so a document listing that changed (each finished
  // upload) re-renders only the turns whose sources' state changed (sourceChanges),
  // not every message of the conversation.
  const sourceChangeOfRef = useRef(sourceChangeOf);
  sourceChangeOfRef.current = sourceChangeOf;
  const stableSourceChangeOf = useCallback<SourceChangeOf>(
    (filename, answeredAtMs) => sourceChangeOfRef.current?.(filename, answeredAtMs) ?? null,
    [],
  );
  // The streaming answer's text that the history hasn't taken yet (liveText): read here,
  // so a 50 ms flush re-renders the thread and that answer, not the whole app.
  const tail = useLiveTail();
  const turns = useMemo(
    () =>
      tail.turnId === null
        ? storedTurns
        : storedTurns.map((turn) =>
            turn.id === tail.turnId
              ? { ...turn, content: withLiveTail(turn.id, turn.content, tail) }
              : turn,
          ),
    [storedTurns, tail],
  );
  const containerRef = useRef<HTMLDivElement>(null);
  const railRef = useRef<HTMLDivElement>(null);
  // Whether the view should keep tracking the bottom. A ref, not state, so a scroll
  // event never costs a render.
  const pinnedRef = useRef(true);
  const turnCountRef = useRef(turns.length);
  // Where the effect below last parked the scroll, so its own scroll event can be told
  // apart from the user's. Without this the component unpins itself: the effect scrolls
  // against the height it can see, the next delta grows the content, and the queued
  // scroll event then measures a gap against the *new* height and concludes the user
  // scrolled away — observed in a browser as scrollTop frozen while scrollHeight climbed.
  // Position, not a timer: deltas can arrive several times per animation frame, so a
  // frame-based guard would swallow genuine user scrolls during a fast stream.
  const autoScrollTopRef = useRef(-1);
  // The thread's own height as last measured (at mount, on a resize, by a scroll event);
  // -1 until then.
  const threadHeightRef = useRef(-1);

  // The oldest mounted turn, by id (null: all are). The thread is keyed per
  // conversation, so each opens with only its latest TURN_BATCH. An id, not a count: a
  // count outlived a Clear (the same conversation, its turns gone) and hid every turn
  // asked after it. A turn no longer there (cleared, deleted) mounts everything.
  // Without IntersectionObserver nothing would mount them later, so all are mounted.
  const [firstShownId, setFirstShownId] = useState<string | null>(() =>
    typeof IntersectionObserver === 'undefined' || turns.length <= TURN_BATCH
      ? null
      : turns[turns.length - TURN_BATCH].id,
  );
  const hidden = useMemo(() => {
    if (firstShownId === null) return 0;
    return Math.max(0, turns.findIndex((turn) => turn.id === firstShownId));
  }, [firstShownId, turns]);
  const turnsRef = useRef(turns);
  turnsRef.current = turns;
  const hiddenRef = useRef(hidden);
  hiddenRef.current = hidden;
  /** Mount down to (and including) the turn at ``index``. */
  const mountFrom = useCallback((index: number) => {
    setFirstShownId(index <= 0 ? null : (turnsRef.current[index]?.id ?? null));
  }, []);
  const topRef = useRef<HTMLDivElement>(null);
  // The scroll position before older turns were mounted above it, to keep the same
  // turns in view after they push the content down.
  const beforeMountRef = useRef<{ top: number; height: number } | null>(null);
  // Set by the "Show earlier" button: the turn it was above, so focus can move to the
  // turn just before it once mounted (the button itself is gone then).
  const focusAboveRef = useRef<string | null>(null);
  const mountOlder = useCallback(
    (count: number) => {
      const element = containerRef.current;
      if (element) beforeMountRef.current = { top: element.scrollTop, height: element.scrollHeight };
      mountFrom(hiddenRef.current - count);
    },
    [mountFrom],
  );
  const showAllEarlier = useCallback(() => {
    focusAboveRef.current = turnsRef.current[hiddenRef.current]?.id ?? null;
    mountOlder(hiddenRef.current);
  }, [mountOlder]);
  useEffect(() => {
    const sentinel = topRef.current;
    const root = containerRef.current;
    if (hidden === 0 || !sentinel || !root) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) mountOlder(TURN_BATCH);
      },
      { root, rootMargin: '800px 0px 0px 0px' },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hidden, mountOlder]);
  // Printing (the palette's command or the browser's own menu) and the page's find
  // see only what is mounted: mount the whole conversation before the print.
  useEffect(() => {
    if (hidden === 0) return;
    const mountAll = () => flushSync(() => setFirstShownId(null));
    window.addEventListener('beforeprint', mountAll);
    return () => window.removeEventListener('beforeprint', mountAll);
  }, [hidden]);
  useLayoutEffect(() => {
    const before = beforeMountRef.current;
    const element = containerRef.current;
    if (!before || !element) return;
    beforeMountRef.current = null;
    element.scrollTop = before.top + (element.scrollHeight - before.height);
    autoScrollTopRef.current = element.scrollTop;
    const above = focusAboveRef.current;
    focusAboveRef.current = null;
    if (above === null) return;
    const index = turns.findIndex((turn) => turn.id === above);
    const previous = index > 0 ? turns[index - 1] : undefined;
    if (!previous) return;
    const target = element.querySelector<HTMLElement>(`[data-turn-id="${CSS.escape(previous.id)}"]`);
    (target?.closest<HTMLElement>('[tabindex]') ?? target)?.focus?.({ preventScroll: true });
  }, [hidden, turns]);
  // Scrolled up away from the bottom: offer the way back (state only flips on change,
  // so scrolling costs no render).
  const [showJump, setShowJump] = useState(false);
  // A short notice from one message (a copy), said on the status line, then cleared.
  const [notice, setNotice] = useState('');
  const noticeTimerRef = useRef<ReturnType<typeof setTimeout>>(undefined);
  const announce = useCallback((message: string) => {
    clearTimeout(noticeTimerRef.current);
    setNotice(message);
    noticeTimerRef.current = setTimeout(() => setNotice(''), 3000);
  }, []);
  useEffect(() => () => clearTimeout(noticeTimerRef.current), []);
  // Set when a question this thread watched finishes, so "Answer ready." is said once
  // for a new answer — never for history shown on a reload or conversation switch.
  const [justFinished, setJustFinished] = useState(false);
  const wasPendingRef = useRef(pending);
  useEffect(() => {
    if (pending) setJustFinished(false);
    else if (wasPendingRef.current) setJustFinished(true);
    wasPendingRef.current = pending;
  }, [pending]);
  const firstTurnId = turns[0]?.id;
  useEffect(() => {
    setJustFinished(false);
  }, [firstTurnId]);

  const handleScroll = () => {
    const element = containerRef.current;
    if (!element) return;
    // The thread itself changed height (a toast appeared below it, the composer grew)
    // while the content settled: the browser's clamp of the position fires a scroll
    // event measured against the new height, which read as the reader scrolling up and
    // left a restored conversation on a phone ~100 px above its end. Layout, not the
    // reader: stay at the bottom.
    const resized = threadHeightRef.current >= 0 && element.clientHeight !== threadHeightRef.current;
    threadHeightRef.current = element.clientHeight;
    if (resized && pinnedRef.current) {
      scrollToBottom();
      return;
    }
    // The thread's own scroll, not the reader's — unless "Latest" shows: then the reader
    // came back to that very spot by hand, and the button stayed there at the bottom.
    if (
      (pinnedRef.current || !showJump) &&
      Math.abs(element.scrollTop - autoScrollTopRef.current) <= 1
    )
      return;
    pinnedRef.current =
      element.scrollHeight - element.scrollTop - element.clientHeight <= PIN_THRESHOLD_PX;
    setShowJump(!pinnedRef.current);
  };

  const jumpToLatest = () => {
    pinnedRef.current = true;
    setShowJump(false);
    scrollToBottom();
  };

  const scrollToBottom = () => {
    const element = containerRef.current;
    if (!element) return;
    // Jump rather than animate: a smooth scroll per delta queues dozens of competing
    // animations and visibly stutters.
    element.scrollTop = element.scrollHeight;
    // Read back rather than reusing scrollHeight: the browser clamps the assignment to
    // scrollHeight - clientHeight, and the comparison in handleScroll needs the value
    // the element actually holds.
    autoScrollTopRef.current = element.scrollTop;
  };

  // Depends on `turns` itself, not `turns.length`: useChat rebuilds the turn array on
  // every streamed delta, so this runs as the answer grows. The previous
  // [turns.length, pending] deps changed only when a turn was added or the request
  // settled — neither happens mid-stream — so a long answer grew straight past the
  // bottom of the viewport with no autoscroll until the next question.
  // A layout effect, so the scroll lands in the same frame as the text that grew: one
  // frame late, each delta briefly drew below the fold first.
  useLayoutEffect(() => {
    const isNewTurn = turns.length !== turnCountRef.current;
    turnCountRef.current = turns.length;
    // Asking something new always pulls the view back down; mid-answer growth only
    // does so while the user is still at the bottom following along.
    if (isNewTurn) {
      pinnedRef.current = true;
      setShowJump(false);
    }
    if (pinnedRef.current) scrollToBottom();
  }, [turns, pending]);

  // Content also grows without a turn changing: the markdown renderer arriving turns a
  // restored chat's raw text into formatted answers of another height, and a lazily
  // rendered block or an image settles later. Following the rail's size keeps a pinned
  // view at the bottom through all of it; the effect above alone left a reloaded chat
  // parked partway up.
  // Scrolls to a search hit once its conversation has rendered (switching is a
  // transition, so the turn may arrive a render later), then stops following the bottom
  // so the next frame doesn't pull the view away from it.
  const focusedRef = useRef<{ turnId: string } | null>(null);
  useLayoutEffect(() => {
    if (!focusTurn || focusedRef.current === focusTurn) return;
    // A link to an answer since regenerated finds the answer that replaced it.
    const turnId = findAnswer(turns, focusTurn.turnId)?.id ?? focusTurn.turnId;
    const index = turns.findIndex((turn) => turn.id === turnId);
    if (index !== -1 && index < hidden) {
      // Not mounted yet: mount down to it (and the question before it), then find it.
      mountFrom(index - 1);
      return;
    }
    const target = Array.from(
      containerRef.current?.querySelectorAll<HTMLElement>('[data-turn-id]') ?? [],
    ).find((element) => element.dataset.turnId === turnId);
    if (!target) return;
    focusedRef.current = focusTurn;
    pinnedRef.current = false;
    target.scrollIntoView?.({ block: 'center' });
    // Focus goes with the view (a drawer that opened it has closed; keyboard and screen
    // reader users land on the turn, not on <body>).
    const focusable = target.closest<HTMLElement>('[tabindex]') ?? target;
    focusable.focus?.({ preventScroll: true });
    const element = containerRef.current;
    if (element) autoScrollTopRef.current = element.scrollTop;
  }, [focusTurn, turns, hidden, mountFrom]);

  // An earlier answer regenerated or reformatted takes its old place once it is done
  // (it streamed at the bottom): the view follows it there, rather than leaving the
  // reader at the later turns. Answers already replaced when the thread was shown don't
  // move it.
  const placedRef = useRef<Set<string> | null>(null);
  useLayoutEffect(() => {
    const replaced = turns.filter((turn) => turn.previousIds?.length);
    const placed = placedRef.current;
    placedRef.current = new Set(replaced.map((turn) => `${turn.id}:${turn.previousIds?.length}`));
    if (placed === null) return;
    const moved = replaced.find(
      (turn) =>
        !placed.has(`${turn.id}:${turn.previousIds?.length}`) && turn.id !== turns[turns.length - 1]?.id,
    );
    if (!moved) return;
    const target = containerRef.current?.querySelector<HTMLElement>(
      `[data-turn-id="${CSS.escape(moved.id)}"]`,
    );
    if (!target) return;
    pinnedRef.current = false;
    target.scrollIntoView?.({ block: 'center' });
    const element = containerRef.current;
    if (element) autoScrollTopRef.current = element.scrollTop;
  }, [turns]);

  const showsRail = turns.length > 0 || pending;
  useEffect(() => {
    const rail = railRef.current;
    if (!rail || typeof ResizeObserver === 'undefined') return;
    if (containerRef.current) threadHeightRef.current = containerRef.current.clientHeight;
    const observer = new ResizeObserver(() => {
      if (pinnedRef.current) scrollToBottom();
      if (containerRef.current) threadHeightRef.current = containerRef.current.clientHeight;
    });
    observer.observe(rail);
    // The thread itself shrinks too (a toast appears below it, the composer grows): a
    // view pinned to the bottom stays there instead of losing those pixels.
    if (containerRef.current) observer.observe(containerRef.current);
    return () => observer.disconnect();
  }, [showsRail]);

  // The turns there when this conversation was shown (the thread is keyed per
  // conversation): they appear at once. Only turns added since animate in.
  const [shownIds] = useState(() => new Set(turns.map((turn) => turn.id)));

  // "Jump to latest" fades out when the view gets back to the bottom.
  const { mounted: jumpShown, closing: jumpLeaving } = usePresence(showJump);

  const lastTurn = turns[turns.length - 1];
  // The answer being written: the last turn, or the earlier one a Continue writes into.
  const writingId = streamingTurnId ?? lastTurn?.id;
  // One polite status line for the whole thread, always mounted so the first change is
  // announced too. The answer text itself is not a live region: it changes on every
  // streamed token, and a polite region over it re-reads the whole answer each time.
  // One per message used to leave dozens of regions in a long conversation.
  const statusRegion = (
    <span className="chat-thread__status visually-hidden" role="status" data-testid="chat-status">
      {notice || progressAnnouncement(pending, lastTurn, stage, justFinished)}
    </span>
  );

  if (turns.length === 0 && !pending) {
    return (
      <div className="chat-thread chat-thread--empty">
        {statusRegion}
        <div className="chat-thread__empty">
          <p>
            {documentCount > 0
              ? `Ask a question about your ${documentCount === 1 ? 'document' : `${documentCount} documents`}.`
              : documentsLoading
                ? 'Loading your documents…'
                : 'Upload a document, then ask a question about it.'}
          </p>
          {documentCount > 0 && onSuggest && suggestions.length > 0 && (
            <ul className="chat-thread__suggestions" aria-label="Example questions">
              {suggestions.map((suggestion) => (
                <li key={suggestion}>
                  <button
                    type="button"
                    className="chat-thread__suggestion"
                    onClick={() => onSuggest(suggestion)}
                    data-testid="chat-suggestion"
                  >
                    {suggestion}
                  </button>
                </li>
              ))}
            </ul>
          )}
          {documentCount === 0 && !documentsLoading && onUpload && (
            <button
              type="button"
              className="chat-thread__upload"
              onClick={onUpload}
              data-testid="chat-empty-upload"
            >
              Upload documents
            </button>
          )}
        </div>
      </div>
    );
  }

  // The assistant turn is created lazily on the first `sources`/`delta` event (see
  // useChat), so while pending is true but the last turn is still the user's question,
  // there's no ChatTurn yet to attach a skeleton to — render a placeholder in its slot.
  // (Continue writes into an earlier answer: its text is already on its way.)
  const awaitingFirstEvent = pending && streamingTurnId === null && lastTurn?.role !== 'assistant';
  const questions = precedingUserTurns(turns);
  let answers = 0;
  const answerNumbers = turns.map((turn) => (turn.role === 'assistant' ? (answers += 1) : 0));

  return (
    <div
      className="chat-thread"
      ref={containerRef}
      onScroll={handleScroll}
      data-testid="chat-thread"
    >
      {statusRegion}
      <div className="chat-thread__rail" ref={railRef}>
        {hidden > 0 && (
          <div ref={topRef} className="chat-thread__older">
            <button type="button" className="chat-thread__older-button" onClick={showAllEarlier}>
              Show {hidden} earlier {hidden === 1 ? 'message' : 'messages'}
            </button>
          </div>
        )}
        {(hidden > 0 ? turns.slice(hidden) : turns).map((turn, shownIndex) => {
          const index = shownIndex + hidden;
          return (
            <ChatMessage
              key={turn.id}
              turn={turn}
              engineerMode={engineerMode}
              entering={!shownIds.has(turn.id)}
              currentModelLabel={currentModelLabel}
              streamStage={
                pending && turn.id === writingId && turn.role === 'assistant'
                  ? (stage ?? 'generating answer…')
                  : undefined
              }
              streamStartedAt={
                pending && turn.id === writingId && turn.role === 'assistant'
                  ? stageTiming?.askedAt
                  : undefined
              }
              streamEtaMs={
                pending && turn.id === writingId && turn.role === 'assistant'
                  ? stageTiming?.etaMs
                  : undefined
              }
              answeringElsewhere={
                answeringElsewhere &&
                !pending &&
                turn.role === 'assistant' &&
                (answeringElsewhereTurnIds
                  ? answeringElsewhereTurnIds.has(turn.id)
                  : index === turns.length - 1)
              }
              onAskEverywhere={onAskEverywhere}
              onSearchPassages={onSearchPassages}
              onAddAnswer={onAddAnswer}
              onAnnounce={announce}
              onRetry={onRetry}
              onRegenerate={onRegenerate}
              onEditQuestion={onEditQuestion}
              regenerateQuestion={turn.role === 'assistant' ? questions[index]?.content : undefined}
              regenerateTask={turn.role === 'assistant' ? questions[index]?.task : undefined}
              regenerateNarrowing={turn.role === 'assistant' ? questions[index]?.narrowing : undefined}
              busy={busy}
              onAskFollowup={turn.id === lastTurn?.id ? onAskFollowup : undefined}
              weakSupportBelow={weakSupportBelow}
              unanswered={
                turn.id === lastTurn?.id && turn.role === 'user' && !pending && !awaitingFirstEvent
              }
              feedbackEnabled={feedbackEnabled}
              onFeedback={onFeedback}
              onOpenSource={onOpenSource}
              onCitationHover={onCitationHover}
              onCitationLeave={onCitationLeave}
              onToggleSaved={onToggleSaved}
              onCopyLink={onCopyLink}
              onShareLink={onShareLink}
              onSchedule={onSchedule}
              onAskWithin={onAskWithin}
              onReformat={onReformat}
              onContinue={onContinue}
              otherProviders={otherProviders}
              onUseVersion={onUseVersion}
              sourceChangeOf={sourceChangeOf ? stableSourceChangeOf : undefined}
              sourceChanges={sourceChangeOf ? sourceChangesOf(turn, sourceChangeOf) : undefined}
              answerNumber={answerNumbers[index] || undefined}
            />
          );
        })}
        {awaitingFirstEvent && (
          <div className="chat-message chat-message--new" data-testid="chat-pending">
            <div className="chat-message__row">
              <span className="chat-message__gutter chat-message__gutter--answer" aria-hidden="true">
                A
              </span>
              <div className="chat-message__answer">
                <StreamingSkeleton
                  stage={stage ?? 'retrieving…'}
                  startedAt={stageTiming?.askedAt}
                  etaMs={stageTiming?.etaMs}
                />
              </div>
            </div>
          </div>
        )}
      </div>
      {jumpShown && (
        <button
          type="button"
          className={`chat-thread__jump${jumpLeaving ? ' chat-thread__jump--leaving' : ''}`}
          onClick={jumpToLatest}
          tabIndex={jumpLeaving ? -1 : undefined}
          data-testid={jumpLeaving ? undefined : 'chat-jump-latest'}
        >
          {pending ? '↓ Follow the answer' : '↓ Latest'}
        </button>
      )}
    </div>
  );
}

// Memoized: App re-renders for state the thread doesn't read (panels, the composer's
// scope, toasts); with stable props those leave it alone.
export default memo(ChatThread);
