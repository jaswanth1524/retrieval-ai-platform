import { useEffect, useMemo, useState } from 'react';
import { announceAnswering, onOtherTabAnswering } from '../utils/chatChannel';

// While answering, a tab says so this often; another tab's word older than the grace
// below no longer counts (its answer ended unannounced). Long, since a hidden tab's
// timers run about once a minute (Chrome's throttling): 12 s let the notice lapse while
// that tab was still answering, and both tabs wrote into one conversation. A tab that
// closes says so on `pagehide`.
export const ANSWERING_HEARTBEAT_MS = 5000;
const ANSWERING_GRACE_MS = 90_000;

type Word = { conversationId: string; turnId: string | null; at: number };

export interface OtherTabAnswers {
  /** Another tab is answering in the conversation asked about. */
  answering: boolean;
  /** The answers those tabs are writing there, by turn id; a tab that didn't say
   *  (an older build) adds none, and then ``unknownTurn`` is set. */
  turnIds: ReadonlySet<string>;
  unknownTurn: boolean;
}

/** Whether another tab is answering in ``conversationId`` now — and this tab's own
 *  answering told to the others. Two tabs on one conversation each asked and each
 *  wrote an answer onto it; the second now sees the first is on it. */
export function useOtherTabAnswering(
  conversationId: string | null,
  answeringHere: string | null,
): boolean {
  return useOtherTabAnswers(conversationId, answeringHere).answering;
}

/** ``useOtherTabAnswering`` with which answers the other tabs are writing, so only
 *  that answer reads "answering in another tab" (a stopped one beside it stays
 *  stopped). ``answeringTurnHere``: the answer this tab writes, told to the others. */
export function useOtherTabAnswers(
  conversationId: string | null,
  answeringHere: string | null,
  answeringTurnHere: string | null = null,
): OtherTabAnswers {
  const [others, setOthers] = useState<ReadonlyMap<string, Word>>(() => new Map());

  useEffect(
    () =>
      onOtherTabAnswering((tab, answering, turnId) =>
        setOthers((prev) => {
          const next = new Map(prev);
          if (answering === null) next.delete(tab);
          else next.set(tab, { conversationId: answering, turnId, at: Date.now() });
          return next;
        }),
      ),
    [],
  );

  // Old words expire.
  useEffect(() => {
    if (others.size === 0) return;
    const timer = window.setInterval(() => {
      const now = Date.now();
      setOthers((prev) => {
        const kept = [...prev].filter(([, word]) => now - word.at < ANSWERING_GRACE_MS);
        return kept.length === prev.size ? prev : new Map(kept);
      });
    }, ANSWERING_HEARTBEAT_MS);
    return () => window.clearInterval(timer);
  }, [others.size]);

  useEffect(() => {
    if (answeringHere === null) return;
    const turn = answeringTurnHere;
    announceAnswering(answeringHere, turn);
    const announce = () => announceAnswering(answeringHere, turn);
    const timer = window.setInterval(announce, ANSWERING_HEARTBEAT_MS);
    // Hidden or shown again: said at once, not after a throttled timer's next run.
    const onVisibility = () => announce();
    const onPageHide = () => announceAnswering(null);
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('pagehide', onPageHide);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('pagehide', onPageHide);
      announceAnswering(null);
    };
  }, [answeringHere, answeringTurnHere]);

  return useMemo(() => {
    const here =
      conversationId === null
        ? []
        : [...others.values()].filter((word) => word.conversationId === conversationId);
    return {
      answering: here.length > 0,
      turnIds: new Set(here.flatMap((word) => (word.turnId === null ? [] : [word.turnId]))),
      unknownTurn: here.some((word) => word.turnId === null),
    };
  }, [conversationId, others]);
}
