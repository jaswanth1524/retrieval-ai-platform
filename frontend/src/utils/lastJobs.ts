/** The question batch and the extraction last started in each workspace, kept in this
 *  browser: both run on the server, and their results are read by the job's id. */
import { WORKSPACE_NAME_PATTERN } from './limits';
import { readStoredJson, writeStored } from './safeStorage';

export const LAST_JOBS_STORAGE_KEY = 'docrag-last-jobs';

export type JobKind = 'batch' | 'extraction';
export const JOB_KINDS: readonly JobKind[] = ['batch', 'extraction'];

export interface LastJob {
  kind: JobKind;
  /** '' is the default one. */
  workspace: string;
  id: string;
  /** Its end has been seen or said: not to be said again after a reload. */
  told: boolean;
}

const JOB_ID = /^[\w-]{1,64}$/;

/** As stored: whatever else is in there is left out. */
export function readLastJobs(): LastJob[] {
  const stored = readStoredJson<unknown>(LAST_JOBS_STORAGE_KEY);
  if (!Array.isArray(stored)) return [];
  const jobs: LastJob[] = [];
  for (const raw of stored as Partial<LastJob>[]) {
    if (!raw || typeof raw !== 'object') continue;
    const { kind, workspace, id } = raw;
    if (!kind || !JOB_KINDS.includes(kind) || typeof id !== 'string' || !JOB_ID.test(id)) continue;
    if (typeof workspace !== 'string' || (workspace && !WORKSPACE_NAME_PATTERN.test(workspace))) continue;
    if (jobs.some((job) => job.kind === kind && job.workspace === workspace)) continue;
    jobs.push({ kind, workspace, id, told: raw.told === true });
  }
  return jobs;
}

/** ``job`` in place of the last one of its kind there (another tab may have started
 *  others meanwhile: read again, not written from memory). */
export function keepJob(job: LastJob): LastJob[] {
  const others = readLastJobs().filter((each) => each.kind !== job.kind || each.workspace !== job.workspace);
  return write([job, ...others]);
}

/** Without the job called ``id``: done with, or gone from the server. */
export function forgetJob(kind: JobKind, id: string): LastJob[] {
  return write(readLastJobs().filter((each) => each.kind !== kind || each.id !== id));
}

/** The end of ``id`` is known here now. */
export function markTold(kind: JobKind, id: string): LastJob[] {
  return write(readLastJobs().map((each) => (each.kind === kind && each.id === id ? { ...each, told: true } : each)));
}

function write(jobs: LastJob[]): LastJob[] {
  writeStored(LAST_JOBS_STORAGE_KEY, jobs.length > 0 ? JSON.stringify(jobs) : null);
  return jobs;
}
