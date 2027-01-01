import { useCallback, useEffect, useRef, useState } from 'react';
import type { Dispatch, RefObject, SetStateAction } from 'react';
import { ApiClientError, api, apiErrorMessage, getWorkspace } from '../../api/client';
import type { HistoryMessage, LlmProvider, QuestionOptions, QuestionOverrides } from '../../api/types';
import type { ChatTurn } from '../../components/ChatMessage';
import { ANSWER_RUN_FIELDS, mergeRegenerated, withoutRegenerateAttempt } from '../../utils/answerVersions';
import { newId } from '../../utils/id';
import { busyStageLabel } from '../../utils/stages';
import { deletedSince, deriveTitle, emptyConversation, nextEdit, settleRun } from '../chatPersistence';
import type { ChatStorageV2, Conversation } from '../chatPersistence';
import { GENERATING_LABEL, answerStreamHandlers, createDeltaBuffer } from '../streamHandlers';
import type { AnswerOutcome } from '../useBackgroundNotice';
import { answeredTurn, makeTurn } from './answeredTurn';
import { withBusyRetry } from './busyRetry';
import { liveText } from './liveText';
import { sanitizeStyle } from './sanitize';
import { DEFAULT_STAGE_LABEL, stageLabel, type StageTiming } from './stageLabels';
import type { TabRun } from './tabMerge';

/** How often streamed answer text is applied (see createDeltaBuffer's use below). */
export const STREAM_FLUSH_MS = 50;
/** How often streamed text is written into the chat history (the thread shows it
 *  every STREAM_FLUSH_MS through ``liveText``). */
export const STREAM_COMMIT_MS = 1000;

interface TrailingStream {
  conversationId: string | null;
  controller: AbortController;
}

/** One question at a time: asking it, its answer streamed into the conversation it was
 *  asked in, and what the UI shows meanwhile (the stage, what is being written). */
export function useAskRun(
  setStorage: Dispatch<SetStateAction<ChatStorageV2>>,
  storageRef: RefObject<ChatStorageV2>,
  activeConversationRef: RefObject<Conversation | undefined>,
) {
  const [pending, setPending] = useState(false);
  const [stage, setStage] = useState<string | null>(null);
  const [stageTiming, setStageTiming] = useState<StageTiming | null>(null);
  // Which conversation the answer in flight is written to (null when none is), and the
  // one asked in last: other conversations can be opened while an answer streams.
  const [streamingConversationId, setStreamingConversationId] = useState<string | null>(null);
  // The answer a Continue is writing into (any answer, not only the last); null while
  // a new answer streams at the end of the thread.
  const [continuingTurnId, setContinuingTurnId] = useState<string | null>(null);
  // The new answer in flight (told to other tabs, so only it reads "answering in
  // another tab" there); a Continue changes nothing stored before it ends.
  const [answeringTurnId, setAnsweringTurnId] = useState<string | null>(null);
  // How the last question (or Continue, or Regenerate) ended, told by the run itself:
  // read off the thread, a failed Continue or a stopped Regenerate (which put the old
  // answer back) looked answered.
  const [lastOutcome, setLastOutcome] = useState<AnswerOutcome | null>(null);
  const [askedConversationId, setAskedConversationId] = useState<string | null>(null);

  // The assistant turn being streamed right now, if any — see the pagehide flush.
  const streamingTurnIdRef = useRef<string | null>(null);
  // The conversation it streams into, and the text not yet applied to it (deltas are
  // applied once per animation frame, and a hidden tab runs no frames).
  const streamingConversationIdRef = useRef<string | null>(null);
  const bufferedDeltaRef = useRef('');
  const regeneratingRef = useRef<string | null>(null);
  // What this tab asked, by conversation: another tab's copy without it is joined with
  // this one's, not taken in its place (chat/tabMerge.ts).
  const runsRef = useRef(new Map<string, TabRun>());

  // Tracks the in-flight question's controller: doubles as a reentrancy guard and lets
  // unmount cancel a hung request.
  const inflightRef = useRef<AbortController | null>(null);
  // Answered streams still open for their suggested follow-ups (see runAsk's finish).
  const trailingRef = useRef(new Set<TrailingStream>());

  useEffect(() => {
    const trailing = trailingRef.current;
    return () => {
      inflightRef.current?.abort();
      trailing.forEach((stream) => stream.controller.abort());
    };
  }, []);

  // Apply a turns-updater to one conversation (null: the active one). `touch` bumps its
  // updatedAt; a streamed delta doesn't, so the conversation list (sorted by it) doesn't
  // re-render on every frame of an answer.
  const setConversationTurns = useCallback((
    conversationId: string | null,
    update: (turns: ChatTurn[]) => ChatTurn[],
    touch = true,
  ) => {
    setStorage((prev) => {
      const targetId =
        conversationId ?? prev.activeConversationId ?? prev.conversations[0]?.id ?? null;
      return {
        ...prev,
        conversations: prev.conversations.map((conversation) => {
          if (conversation.id !== targetId) return conversation;
          // Call the updater exactly once. It used to run a second time for the title,
          // doubling the work on the hottest path in the app (every streamed delta
          // rebuilds the turn list) and quietly requiring every updater to be pure.
          const nextTurns = update(conversation.turns);
          return {
            ...conversation,
            turns: nextTurns,
            title:
              conversation.title === 'New chat' ? deriveTitle(nextTurns) : conversation.title,
            updatedAt: touch ? nextEdit(conversation) : conversation.updatedAt,
          };
        }),
      };
    });
  }, [setStorage]);

  const runAsk = useCallback(async (
    // The conversation asked in. Every update of this answer goes to it by id: written
    // to "the active conversation", a merge from another tab that moved the active id
    // sent the rest of the stream into a different conversation.
    conversation: Conversation | null,
    question: string,
    history: HistoryMessage[],
    provider?: LlmProvider,
    overrides?: QuestionOverrides,
    filenames?: string[],
    options?: QuestionOptions,
  ) => {
    if (inflightRef.current) return;
    const conversationId = conversation?.id ?? null;
    const controller = new AbortController();
    inflightRef.current = controller;
    streamingConversationIdRef.current = conversationId;
    setStreamingConversationId(conversationId);
    setAskedConversationId(conversationId);
    const startedAt = Date.now();
    const run: TabRun = {
      start: conversation ?? emptyConversation(),
      wrote: runsRef.current.get(conversationId ?? '')?.wrote ?? new Set(),
      held: [],
      endedAt: null,
    };
    if (conversationId) runsRef.current.set(conversationId, run);
    // Where the question goes if another tab deletes the conversation meanwhile.
    const keptAs = newId();
    const updateTurns = (update: (turns: ChatTurn[]) => ChatTurn[], touch = true) =>
      setConversationTurns(conversationId, update, touch);
    let trailing: TrailingStream | null = null;

    const task = options?.task;
    // Kept on the question's turns so Retry and Regenerate look in the same passages.
    const narrowing = options?.narrowing && Object.keys(options.narrowing).length > 0 ? options.narrowing : undefined;
    // The first question binds the conversation to the workspace it was asked in
    // (api/client sends that one's header); the default is recorded as no field.
    const workspace = getWorkspace();
    setStorage((prev) => ({
      ...prev,
      conversations: prev.conversations.map((conversation) => {
        if (conversation.id !== conversationId || conversation.turns.length > 0) return conversation;
        const { workspace: _previous, ...rest } = conversation;
        return workspace ? { ...rest, workspace } : rest;
      }),
    }));
    // "Continue": the rest of a cut-off answer is written into that answer itself — no
    // second copy of its question, no fragment at the end of the thread — and whatever
    // goes wrong (stopped, failed, its trace gone) leaves the answer as it was.
    const continued =
      options?.continueFrom && options.replacesAnswer
        ? activeConversationRef.current?.turns.find(
            (turn) => turn.id === options.replacesAnswer && turn.role === 'assistant',
          )
        : undefined;
    const asked = makeTurn('user', question);
    if (!continued) run.wrote.add(asked.id);
    regeneratingRef.current = !continued && options?.replacesAnswer ? question : null;
    if (!continued) updateTurns((prev) => {
      // Asked again after it got no answer (stopped before the first frame, a reload
      // mid-retrieval): it takes the unanswered question's place, not a second copy.
      const last = prev[prev.length - 1];
      const unanswered =
        last?.role === 'user' &&
        last.content === question &&
        JSON.stringify(last.task ?? null) === JSON.stringify(task ?? null);
      return [
        ...(unanswered ? prev.slice(0, -1) : prev),
        { ...asked, ...(task ? { task } : {}), ...(narrowing ? { narrowing } : {}) },
      ];
    });
    setPending(true);
    // Seeded before the first server frame arrives so there is never a gap with a
    // pending request and no label at all.
    setStage(DEFAULT_STAGE_LABEL);
    const askedAt = Date.now();
    setStageTiming({ askedAt, stageStartedAt: askedAt, etaMs: null });
    const enterStage = (label: string, etaMs: number | null = null) => {
      setStage(label);
      setStageTiming({ askedAt, stageStartedAt: Date.now(), etaMs });
    };
    // Searched within some documents or tags: a "not found" is about those, not all.
    const scoped = (filenames?.length ?? 0) > 0 || (options?.tags?.length ?? 0) > 0;

    // The assistant turn is created lazily on the first `sources`/`delta` event so a
    // mid-stream failure before any event arrives renders as a clean error turn.
    const assistantTurnId = continued?.id ?? newId();
    run.wrote.add(assistantTurnId);
    // A Continue changes nothing on the answer before `done` (below): a reload or a
    // discarded tab meanwhile finds the answer as it was, not marked stopped with raw
    // continuation text on it.
    streamingTurnIdRef.current = continued ? null : assistantTurnId;
    setAnsweringTurnId(continued ? null : assistantTurnId);
    if (continued) setContinuingTurnId(assistantTurnId);
    const updateAssistantTurn = (update: (turn: ChatTurn) => ChatTurn, touch = true) => {
      updateTurns((prev) => {
        const existing = prev.find((turn) => turn.id === assistantTurnId);
        // The answer being continued was deleted or cleared meanwhile: nothing to add to.
        if (!existing && continued) return prev;
        if (!existing) {
          const created: ChatTurn = { ...makeTurn('assistant', ''), id: assistantTurnId };
          if (options?.modelLabel) created.model = options.modelLabel;
          const style = sanitizeStyle({
            answerFormat: options?.answerFormat,
            answerLanguage: options?.answerLanguage,
          });
          if (style) created.style = style;
          // Asked with the conversation as history: rated as a follow-up (feedback kind).
          // A summary sends none.
          if (!task && history.length > 0) created.followUp = true;
          if (scoped && !task) created.scoped = true;
          return [...prev, update(created)];
        }
        return prev.map((turn) => (turn.id === assistantTurnId ? update(turn) : turn));
      }, touch);
    };

    // Streamed text is applied every STREAM_FLUSH_MS, not every animation frame.
    // Measured on the production build (400 deltas over ~5 s): main-thread scripting per
    // answer 197 → 67 ms and task time 436 → 186 ms, the view still following the end.
    // Each flush re-renders the answer, re-parses its last markdown block and lays the
    // thread out; 20 a second still reads as continuous text (a model sends ~30-80
    // tokens a second). The first text is shown at once.
    // A Continue's text isn't shown as it streams: the server joins it to the answer
    // (a space or none, a restart dropped) only at `done`, and the raw pieces read
    // "butbusiness" or repeated the answer until then. The answer stays as it was, with
    // "continuing the answer…", and `done` brings the whole text.
    // Pass 33: the history takes the text every STREAM_COMMIT_MS; the thread shows what
    // came since through ``liveText`` every STREAM_FLUSH_MS (only it re-renders then).
    const pendingText = continued ? { current: '' } : bufferedDeltaRef;
    let committed = 0;
    let tailTimer: number | null = null;
    const showTail = () => {
      tailTimer = null;
      if (!continued) liveText.set(assistantTurnId, committed, pendingText.current);
    };
    const commitBuffer = createDeltaBuffer(
      pendingText,
      (text) => {
        if (continued) return;
        committed += text.length;
        updateAssistantTurn((turn) => ({ ...turn, content: turn.content + text }), false);
        showTail();
      },
      (flush) => window.setTimeout(flush, STREAM_COMMIT_MS),
      (id) => window.clearTimeout(id),
      true,
    );
    const deltas = {
      push(text: string) {
        commitBuffer.push(text);
        if (tailTimer === null && pendingText.current) {
          tailTimer = window.setTimeout(showTail, STREAM_FLUSH_MS);
        }
      },
      flush() {
        if (tailTimer !== null) window.clearTimeout(tailTimer);
        tailTimer = null;
        commitBuffer.flush();
        if (liveText.get().turnId === assistantTurnId) liveText.clear();
      },
    };
    const flushDelta = deltas.flush;

    // The answer is finished at `done`, though the stream stays open for the suggested
    // follow-ups the server works out after it: until then the answer read as still
    // streaming (no Regenerate or rating, Stop on screen, no "Answer ready") and the next
    // question waited for suggestions nobody had asked for yet. Run once — at `done`, or
    // when the stream ends without one — so a question asked in between keeps its state.
    let finished = false;
    let outcome: AnswerOutcome = 'answered';
    const finish = () => {
      if (finished) return;
      finished = true;
      setLastOutcome(outcome);
      flushDelta();
      streamingTurnIdRef.current = null;
      streamingConversationIdRef.current = null;
      setStreamingConversationId(null);
      setContinuingTurnId(null);
      setAnsweringTurnId(null);
      if (inflightRef.current === controller) inflightRef.current = null;
      regeneratingRef.current = null;
      run.endedAt = Date.now();
      const { held } = run;
      run.held = [];
      if (conversationId) {
        if (deletedSince(storageRef.current, conversationId, startedAt)) setAskedConversationId(keptAs);
        setStorage((prev) => settleRun(prev, conversationId, run, held, startedAt, keptAs));
      }
      setPending(false);
      setStage(null);
      setStageTiming(null);
    };
    // A newer question makes waiting for suggestions moot: in this conversation only the
    // last answer shows its own, and one still waited for in another conversation held
    // the server's question slot (one on a local model), so this question met a 429
    // countdown. Stopped, freeing the slot.
    trailingRef.current.forEach((trailing) => trailing.controller.abort());

    try {
      // A 429 (every question slot busy, or the rate limit) arrives before any frame:
      // waited out with a countdown and asked again, up to BUSY_RETRY_ATTEMPTS times,
      // instead of an error turn telling the user to do exactly that by hand. Stop
      // cancels the wait.
      await withBusyRetry(
        () =>
          api.askQuestionStream(
            question,
            provider,
            overrides,
            filenames,
            history,
            answerStreamHandlers(Boolean(task), deltas, {
              // A Continue reads "continuing the answer…" while the model writes.
              enterStage: continued
                ? (label, etaMs) =>
                    enterStage(label === GENERATING_LABEL ? stageLabel('continuing') : label, etaMs)
                : enterStage,
              stageLabel,
              // A Continue's sources are the answer's own, and its new trace id is only
              // stored once written (`done`): set before, the Inspector looked it up
              // while the server had no such trace yet and said it was gone.
              updateAnswer: continued ? () => undefined : updateAssistantTurn,
              // Onto this answer by id, and never creating it: by now it may have been
              // cleared or deleted, and other questions may have been asked since.
              setFollowups: (followups) => {
                for (const id of [conversationId, keptAs]) {
                  setConversationTurns(
                    id,
                    (prev) =>
                      prev.some((turn) => turn.id === assistantTurnId)
                        ? prev.map((turn) => (turn.id === assistantTurnId ? { ...turn, followups } : turn))
                        : prev,
                    false,
                  );
                }
              },
              done: (answer, sources, timings, traceId, cached, grounding) => {
                updateAssistantTurn((turn) => {
                  if (!continued) {
                    return answeredTurn(turn, answer, sources, timings, traceId, cached, grounding);
                  }
                  // The whole answer now: what described its first part (how it ended,
                  // its checks and notes, a rating of that text) no longer applies, and
                  // what the continuation cost is added to what that part did.
                  const whole: Partial<ChatTurn> = { ...turn };
                  for (const field of ANSWER_RUN_FIELDS) delete whole[field];
                  // Finished now, however its first part ended.
                  delete whole.stopped;
                  delete whole.incomplete;
                  const done = answeredTurn(
                    { ...(whole as ChatTurn), timings: null },
                    answer,
                    sources,
                    timings,
                    traceId,
                    cached,
                    grounding,
                  );
                  const before = continued.usage;
                  if (!before) return done;
                  // The continuation reported no usage: the first part's still counts.
                  if (!done.usage) return { ...done, usage: before };
                  const cost =
                    before.costUsd === undefined && done.usage.costUsd === undefined
                      ? {}
                      : { costUsd: (before.costUsd ?? 0) + (done.usage.costUsd ?? 0) };
                  return {
                    ...done,
                    usage: {
                      prompt: before.prompt + done.usage.prompt,
                      completion: before.completion + done.usage.completion,
                      ...cost,
                    },
                  };
                });
                // Regenerated: the answer it replaces becomes its earlier version (only
                // now — a regenerate that failed leaves the old answer where it was).
                const replaces = continued ? undefined : options?.replacesAnswer;
                if (replaces) {
                  updateTurns((prev) => mergeRegenerated(prev, replaces, assistantTurnId));
                }
                finish();
                // Still open for follow-ups; aborted on unmount or by a newer question here.
                trailing = { conversationId, controller };
                trailingRef.current.add(trailing);
              },
            }),
            controller.signal,
            // The workspace it was asked in: a retry after a 429 countdown went to
            // whichever one the reader had switched to meanwhile.
            { ...options, workspace },
          ),
        controller.signal,
        (left) => setStage(busyStageLabel(left)),
        () => setStage(DEFAULT_STAGE_LABEL),
      );
    } catch (err) {
      flushDelta();
      if (!finished) outcome = controller.signal.aborted ? 'stopped' : 'failed';
      // A user-initiated Stop aborts `controller`; a timeout aborts askQuestionStream's
      // own private controller instead, leaving this one untouched. So the flag is true
      // only for a deliberate cancel — where whatever streamed so far should simply
      // stand, with no error row claiming the request failed.
      if (continued) {
        // As it was before Continue. A trace the server no longer has (a restart, the
        // buffer moved on) or an older server: it can't be continued at all — said
        // once, the button gone. Anything else may work on another try.
        const status = err instanceof ApiClientError ? err.statusCode : undefined;
        const gone = !controller.signal.aborted && (status === 404 || status === 409);
        const failed = controller.signal.aborted ? undefined : apiErrorMessage(err, 'Something went wrong.');
        // Onto the answer as it is now, not the copy taken when Continue was pressed: a
        // rating, a save, a note or a source marked irrelevant meanwhile stay.
        updateTurns((prev) =>
          prev.map((turn) =>
            turn.id === assistantTurnId
              ? {
                  ...turn,
                  ...(gone ? { cannotContinue: true } : {}),
                  ...(failed && !gone ? { continueFailed: failed } : {}),
                }
              : turn,
          ),
        );
      } else if (controller.signal.aborted && options?.replacesAnswer) {
        // A Regenerate stopped: the answer it was to replace stays the answer, and the
        // second copy of its question (with whatever streamed) goes, rather than ending
        // the thread with the same question asked twice.
        updateTurns((prev) => withoutRegenerateAttempt(prev, assistantTurnId, question));
      } else if (controller.signal.aborted) {
        // Drop a content-less assistant turn: cancelling after `sources` but before the
        // first delta would otherwise leave an empty answer bubble behind. A partial one
        // is kept but marked, so after a reload it doesn't read as a finished answer.
        updateTurns((prev) =>
          prev
            .filter((turn) => turn.id !== assistantTurnId || turn.content !== '')
            .map((turn) => (turn.id === assistantTurnId ? { ...turn, stopped: true } : turn)),
        );
      } else if (options?.replacesAnswer) {
        // A Regenerate failed: the answer it was to replace stays, with why, instead of
        // the same question asked twice and an error row whose Retry no longer
        // replaced anything.
        const message = apiErrorMessage(err, 'Something went wrong.');
        const replaced = options.replacesAnswer;
        updateTurns((prev) =>
          withoutRegenerateAttempt(prev, assistantTurnId, question).map((turn) =>
            turn.id === replaced ? { ...turn, regenerateFailed: message } : turn,
          ),
        );
      } else {
        const failed = makeTurn('error', apiErrorMessage(err, 'Something went wrong.'));
        run.wrote.add(failed.id);
        // Whatever streamed before the failure is a fragment. Left unmarked it read as a
        // finished answer: it offered Regenerate and feedback, and went back to the
        // model as history on the next question.
        // (An assistant turn with no text yet is kept as it was: it carries the trace
        // link to the partial server-side trace.)
        updateTurns((prev) => [
          ...prev.map((turn) =>
            turn.id === assistantTurnId && turn.content !== '' ? { ...turn, incomplete: true } : turn,
          ),
          {
            ...failed,
            question,
            ...(task ? { task } : {}),
            ...(narrowing ? { narrowing } : {}),
          },
        ]);
      }
    } finally {
      if (trailing) trailingRef.current.delete(trailing);
      finish();
    }
    // Only refs and stable setters are closed over — see activeConversationRef above.
  }, [activeConversationRef, setConversationTurns, setStorage, storageRef]);

  return {
    runAsk,
    pending,
    stage,
    stageTiming,
    streamingConversationId,
    continuingTurnId,
    answeringTurnId,
    lastOutcome,
    askedConversationId,
    setPending,
    setStage,
    setStreamingConversationId,
    setAskedConversationId,
    streamingTurnIdRef,
    streamingConversationIdRef,
    bufferedDeltaRef,
    regeneratingRef,
    runsRef,
    inflightRef,
  };
}
