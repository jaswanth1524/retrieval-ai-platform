import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import { sourceChange } from '../../src/utils/citationFreshness';

const MINUTE = 60_000;

/** A request answered by a server whose clock is ``ahead`` of this one's. */
async function answeredBy(ahead: number | null): Promise<void> {
  const headers: Record<string, string> =
    ahead === null ? {} : { Date: new Date(Date.now() + ahead).toUTCString() };
  vi.stubGlobal('fetch', async () => new Response('{"schedules": []}', { headers }));
  await api.schedules();
}

afterEach(async () => {
  await answeredBy(0);
  vi.unstubAllGlobals();
});

it('dates an answer by the server’s clock before calling its document changed', async () => {
  const answered = Date.now();
  /** Uploaded so long before (or after) the answer, by the server's clock. */
  const change = (ahead: number, after: number) =>
    sourceChange('a.md', answered, { 'a.md': { uploadedAt: (answered + ahead + after) / 1000 } }, true);

  await answeredBy(MINUTE);
  expect(change(MINUTE, -20_000)).toBeNull();
  expect(change(MINUTE, 20_000)).toBe('changed');
  // A server behind: a change in the minute after the answer went unnoticed.
  await answeredBy(-MINUTE);
  expect(change(-MINUTE, 20_000)).toBe('changed');
  // No Date header: what was known stands. A few seconds are the header's own.
  await answeredBy(null);
  expect(change(-MINUTE, 20_000)).toBe('changed');
  await answeredBy(2000);
  expect(change(0, 1)).toBe('changed');
});
