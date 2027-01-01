import { afterEach, describe, expect, it } from 'vitest';
import { recallReading, rememberReading } from '../../src/utils/readingMemory';
import { readZipOptions, writeZipOptions } from '../../src/utils/zipOptions';

afterEach(() => {
  localStorage.clear();
});

describe('settings and options', () => {
  it('remembers zip options and the reading place per workspace', () => {
    expect(readZipOptions()).toEqual({ keepPaths: false, background: false });
    writeZipOptions({ keepPaths: true, background: true });
    expect(readZipOptions()).toEqual({ keepPaths: true, background: true });
    rememberReading('', 'a.pdf', 'c9');
    expect(recallReading('', 'a.pdf')).toBe('c9');
    expect(recallReading('legal', 'a.pdf')).toBeNull();
  });
});
