/** The labels shown while answer text streams in: a stage line under text that is still
 *  arriving would say nothing new. Any other label after the first token (checking
 *  citations) is shown under the text, which otherwise sits still for that long. */
export const STREAMING_STAGE_LABELS: ReadonlySet<string> = new Set([
  'generating answer…',
  'writing the summary…',
]);

/** The 429 countdown's label starts with this; it changes every second, so the thread's
 *  status region announces it once (``busyStageLabel`` makes it). */
export const BUSY_STAGE_PREFIX = 'server busy';

export const busyStageLabel = (secondsLeft: number) =>
  `${BUSY_STAGE_PREFIX} — asking again in ${secondsLeft}s…`;
