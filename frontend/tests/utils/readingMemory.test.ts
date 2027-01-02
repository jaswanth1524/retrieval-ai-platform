import { afterEach, describe, expect, it, vi } from 'vitest';
import { readingWriter, recallReading, rememberReading } from '../../src/utils/readingMemory';
import { readZipOptions, writeZipOptions } from '../../src/utils/zipOptions';

afterEach(() => {
  vi.useRealTimers();
  localStorage.clear();
});

describe('reading place', () => {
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

describe('what is remembered per workspace', () => {
  it('remembers zip options and the reading place per workspace', () => {
    expect(readZipOptions()).toEqual({ keepPaths: false, background: false });
    writeZipOptions({ keepPaths: true, background: true });
    expect(readZipOptions()).toEqual({ keepPaths: true, background: true });
    rememberReading('', 'a.pdf', 'c9');
    expect(recallReading('', 'a.pdf')).toBe('c9');
    expect(recallReading('legal', 'a.pdf')).toBeNull();
  });
});
