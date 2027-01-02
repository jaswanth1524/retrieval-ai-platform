import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiClientError, apiErrorMessage } from '../api/client';
import { useStableHandler } from './useStableHandler';

// Polls that may fail in a row (backing off) before it stops and offers Resume.
const MAX_POLL_FAILURES = 5;
const MAX_POLL_DELAY_MS = 30_000;
export const FINISHED_JOB_STATES = new Set(['done', 'cancelled', 'failed']);
const FINISHED = FINISHED_JOB_STATES;

interface FollowedJobOptions<T> {
  /** The job as it is on the server now. */
  read: (id: string) => Promise<T>;
  pollMs: number;
  /** The job last started: followed again when the dialog opens (read once, then). */
  resumeId?: string | null;
  /** The server no longer has the job (finished long ago, or a restart). */
  onGone: () => void;
  /** It ended, with its results on screen. */
  onEnded?: (id: string) => void;
  lostMessage: string;
}

/**
 * A job running on the server (a question batch, an extraction), read until it ends. A
 * failed read is tried again, backing off; after several in a row ``lost`` names the job
 * and ``resume`` follows it on.
 */
export function useFollowedJob<T extends { state: string }>({
  read,
  pollMs,
  resumeId,
  onGone,
  onEnded,
  lostMessage,
}: FollowedJobOptions<T>) {
  const [job, setJob] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Lost track after several failed reads in a row: Resume follows it again.
  const [lost, setLost] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    // Set again on mount: StrictMode (dev) mounts twice, and a flag only ever cleared
    // dropped every response, leaving the panel on its skeleton.
    alive.current = true;
    return () => {
      alive.current = false;
      if (timer.current !== null) clearTimeout(timer.current);
    };
  }, []);
  // Results are on screen: a job gone from the server leaves them there.
  const shownRef = useRef(false);
  shownRef.current = job !== null;

  const follow = useStableHandler((id: string, failures: number = 0, delay: number = pollMs) => {
    // One chain of polls at a time: Resume and Start could each begin one.
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      read(id)
        .then((latest) => {
          if (!alive.current) return;
          setJob(latest);
          setError(null);
          if (FINISHED.has(latest.state)) onEnded?.(id);
          else follow(id);
        })
        .catch((err) => {
          if (!alive.current) return;
          if (err instanceof ApiClientError && err.statusCode === 404) {
            // Not resumed again.
            onGone();
            // Reopened onto it with nothing shown yet: the form. Results on screen stay
            // (and can still be saved), with the error.
            if (!shownRef.current) return;
            setError(apiErrorMessage(err, lostMessage));
            // Not running any more as far as anyone can tell: no Stop that would 404
            // too, and a new one is offered.
            setJob((current) =>
              current && !FINISHED.has(current.state) ? { ...current, state: 'failed' } : current,
            );
            return;
          }
          // One failed poll (a blip, a restart) must not stop the dialog following.
          if (failures + 1 < MAX_POLL_FAILURES) {
            follow(id, failures + 1, Math.min(pollMs * 2 ** (failures + 1), MAX_POLL_DELAY_MS));
            return;
          }
          setError(apiErrorMessage(err, lostMessage));
          setLost(id);
        });
    }, delay);
  });

  // Reopened: the job started last time, as it is now.
  useEffect(() => {
    if (resumeId) follow(resumeId, 0, 0);
    // Once, on open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const clearErrors = useCallback(() => {
    setLost(null);
    setError(null);
  }, []);
  const resume = useCallback(
    (id: string) => {
      clearErrors();
      follow(id, 0, 0);
    },
    [clearErrors, follow],
  );
  /** Back to the form, with nothing left of this job. */
  const reset = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current);
    setJob(null);
    clearErrors();
  }, [clearErrors]);

  return {
    job,
    setJob,
    running: job !== null && !FINISHED.has(job.state),
    error,
    setError,
    lost,
    clearErrors,
    follow,
    resume,
    reset,
    /** False once the dialog is closed: a reply then has nowhere to go. */
    alive,
  };
}
