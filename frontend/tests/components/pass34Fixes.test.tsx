import { afterEach, describe, expect, it, vi } from 'vitest';
import { readingWriter } from '../../src/utils/readingMemory';

afterEach(() => {
  vi.useRealTimers();
});

describe('pass 34: reading place', () => {
  it('writes the latest place at most every half second, and not the same one twice', () => {
    vi.useFakeTimers();
    const remember = vi.fn();
    const writer = readingWriter(remember);
    writer.remember('', 'a.pdf', 'c1');
    writer.remember('', 'a.pdf', 'c2');
    expect(remember).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(remember).toHaveBeenCalledTimes(1);
    expect(remember).toHaveBeenLastCalledWith('', 'a.pdf', 'c2');
    writer.remember('', 'a.pdf', 'c2');
    vi.advanceTimersByTime(500);
    expect(remember).toHaveBeenCalledTimes(1);
    writer.remember('team', 'a.pdf', 'c3');
    writer.flush();
    expect(remember).toHaveBeenLastCalledWith('team', 'a.pdf', 'c3');
  });
});
