// What a server job's state reads as. States are extensible strings: one this client
// doesn't know shows a neutral word, never the raw code.
const JOB_STATE_LABELS: Record<string, string> = {
  queued: 'Waiting',
  parsing: 'Reading',
  embedding: 'Indexing',
  done: 'Done',
  failed: 'Failed',
};

const BATCH_STATE_LABELS: Record<string, string> = {
  queued: 'waiting',
  running: 'running',
  done: 'finished',
  cancelled: 'cancelled',
  failed: 'failed',
};

/** An indexing job's state for a person ("Reading", "Indexing"). */
export function jobStateLabel(state: string): string {
  return JOB_STATE_LABELS[state] ?? 'Working';
}

/** A question batch's state for a person ("running", "cancelled"). */
export function batchStateLabel(state: string): string {
  return BATCH_STATE_LABELS[state] ?? 'in progress';
}
