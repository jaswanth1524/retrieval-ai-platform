// How far this computer's clock is from the server's. Answers are dated by the browser and
// documents by the server: with the browser a minute behind, an answer about a document
// just uploaded said "document changed since".

// The Date header counts whole seconds, and a response takes a while to arrive.
const TOLERANCE_MS = 5000;

let aheadMs = 0;

/** Read a response's Date header; one without (a proxy may drop it) says nothing. */
export function noteServerTime(response: Pick<Response, 'headers'>): void {
  const at = Date.parse(response.headers?.get('Date') ?? '');
  if (Number.isNaN(at)) return;
  const difference = at - Date.now();
  aheadMs = Math.abs(difference) > TOLERANCE_MS ? difference : 0;
}

/** A moment of this computer's clock (milliseconds), by the server's. */
export function onServerClock(ms: number): number {
  return ms + aheadMs;
}
