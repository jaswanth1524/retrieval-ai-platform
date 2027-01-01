import { waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createLimiter } from '../../src/utils/pool';

describe('pass 35: upload limiter', () => {
  it('never runs more than its limit, even when a run starts as a slot is handed on', async () => {
    const limiter = createLimiter(1);
    let running = 0;
    let most = 0;
    const releases: Array<() => void> = [];
    const task = () =>
      new Promise<void>((resolve) => {
        running += 1;
        most = Math.max(most, running);
        releases.push(() => {
          running -= 1;
          resolve();
        });
      });
    const first = limiter.run(task);
    const second = limiter.run(task);
    await Promise.resolve();
    releases.shift()?.();
    // Started in the same tick the first one's slot went to the second.
    const third = limiter.run(task);
    await waitFor(() => expect(releases).toHaveLength(1));
    releases.shift()?.();
    await waitFor(() => expect(releases).toHaveLength(1));
    releases.shift()?.();
    await Promise.all([first, second, third]);
    expect(most).toBe(1);
  });
});
