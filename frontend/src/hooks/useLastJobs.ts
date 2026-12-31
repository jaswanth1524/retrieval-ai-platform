import { useEffect, useMemo, useState } from 'react';
import { ApiClientError, api } from '../api/client';
import {
  LAST_JOBS_STORAGE_KEY,
  forgetJob,
  keepJob,
  markTold,
  readLastJobs,
  type JobKind,
  type LastJob,
} from '../utils/lastJobs';
import { FINISHED_JOB_STATES } from './useFollowedJob';
import { useApiKeyVersion } from './useApiKeyVersion';
import { useStableHandler } from './useStableHandler';
import type { ToastInput, UseToastsResult } from './useToasts';

const FIRST_READ_MS = 1000;
const READ_MS = 10_000;
const MAX_READ_MS = 5 * 60_000;

interface JobEnd {
  state: string;
  done: number;
  error?: string | null;
}

const READERS: Record<JobKind, (id: string, workspace: string) => Promise<JobEnd>> = {
  batch: (id, workspace) => api.batch(id, undefined, workspace),
  extraction: (id, workspace) => api.extraction(id, undefined, workspace),
};

const toastId = (kind: JobKind, id: string) => `job-${kind}-${id}`;

/** What is said of a job that ended with its dialog closed. */
function endToast(job: LastJob, end: JobEnd): ToastInput {
  const what = job.kind === 'batch' ? 'batch' : 'extraction';
  const failed = end.state === 'failed';
  const unit = job.kind === 'batch' ? 'question' : 'document';
  return {
    id: toastId(job.kind, job.id),
    tone: failed ? 'bad' : 'good',
    title: failed ? `The ${what} failed` : `The ${what} is done`,
    body: failed
      ? (end.error ?? undefined)
      : `${end.done} ${unit}${end.done === 1 ? '' : 's'} ${job.kind === 'batch' ? 'answered' : 'read'}.`,
    // It may have run for minutes: said to somebody who has looked away.
    sticky: true,
  };
}

/** The batch and the extraction last started, by workspace: kept across a reload and a
 *  switch, and followed while their dialog is closed, to say when they end. */
export function useLastJobs({
  workspace,
  open,
  push,
  dismiss,
  show,
}: {
  workspace: string;
  /** Whose dialog is open now (it follows the job itself). */
  open: Record<JobKind, boolean>;
  push: UseToastsResult['push'];
  dismiss: UseToastsResult['dismiss'];
  show: (kind: JobKind) => void;
}) {
  const [jobs, setJobs] = useState(readLastJobs);
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === LAST_JOBS_STORAGE_KEY || event.key === null) setJobs(readLastJobs());
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);
  const last = (kind: JobKind) =>
    jobs.find((job) => job.kind === kind && job.workspace === workspace)?.id ?? null;

  const tell = useStableHandler((job: LastJob, end: JobEnd) => {
    // Another tab may have said it since.
    const known = readLastJobs().find((each) => each.kind === job.kind && each.id === job.id);
    setJobs(markTold(job.kind, job.id));
    if (!known || known.told || end.state === 'cancelled') return;
    const here = job.workspace === workspace;
    const toast = endToast(job, end);
    push(
      here
        ? { ...toast, action: { label: 'Show', run: () => show(job.kind) } }
        : { ...toast, title: `${toast.title} in the workspace “${job.workspace || 'default'}”` },
    );
  });

  const followed = JSON.stringify(
    jobs.filter((job) => !job.told && !(open[job.kind] && job.workspace === workspace)),
  );
  const keyVersion = useApiKeyVersion();
  useEffect(() => {
    let closed = false;
    const timers = new Set<number>();
    const follow = (job: LastJob, delay: number, next = READ_MS) => {
      const timer = window.setTimeout(() => {
        timers.delete(timer);
        READERS[job.kind](job.id, job.workspace)
          .then((end) => {
            if (closed) return;
            if (FINISHED_JOB_STATES.has(end.state)) tell(job, end);
            else follow(job, READ_MS);
          })
          .catch((err) => {
            if (closed) return;
            if (err instanceof ApiClientError && err.statusCode === 404) setJobs(forgetJob(job.kind, job.id));
            else follow(job, next, Math.min(next * 2, MAX_READ_MS));
          });
      }, delay);
      timers.add(timer);
    };
    for (const job of JSON.parse(followed) as LastJob[]) follow(job, FIRST_READ_MS);
    return () => {
      closed = true;
      timers.forEach((timer) => window.clearTimeout(timer));
    };
  }, [followed, keyVersion, tell]);

  const started = useStableHandler((kind: JobKind, id: string, where: string) =>
    setJobs(keepJob({ kind, id, workspace: where, told: false })),
  );
  /** Ended, and seen in its dialog. */
  const seen = useStableHandler((kind: JobKind, id: string) => setJobs(markTold(kind, id)));
  /** "New batch", or the server no longer has it. */
  const forget = useStableHandler((kind: JobKind, id: string) => setJobs(forgetJob(kind, id)));

  // Reopened some other way: nothing left to offer.
  const shown = useMemo(
    () => jobs.filter((job) => open[job.kind] && job.workspace === workspace).map((job) => toastId(job.kind, job.id)),
    [jobs, open, workspace],
  );
  useEffect(() => shown.forEach(dismiss), [shown, dismiss]);

  return { lastBatch: last('batch'), lastExtraction: last('extraction'), started, seen, forget };
}
