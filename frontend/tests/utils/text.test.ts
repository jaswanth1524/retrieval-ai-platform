import { describe, expect, it } from 'vitest';
import { sliceWhole, toJson } from '../../src/utils/text';

describe('sliceWhole', () => {
  it('never ends inside a surrogate pair', () => {
    // '😀' is two code units; a cut after the first left a lone high surrogate.
    expect(sliceWhole('ab😀c', 3)).toBe('ab');
    expect(sliceWhole('ab😀c', 4)).toBe('ab😀');
  });

  it('leaves short text and plain cuts alone', () => {
    expect(sliceWhole('abc', 10)).toBe('abc');
    expect(sliceWhole('abcdef', 3)).toBe('abc');
  });
});

describe('toJson', () => {
  it('sends half an emoji as a replacement character, and all else as it is', () => {
    expect(JSON.parse(toJson({ title: 'cut \ud83d', next: ['\ude00 x'] }))).toEqual({
      title: 'cut \ufffd',
      next: ['\ufffd x'],
    });
    // Whole ones, and the escape written out as text (a regular expression, a path).
    const kept = { a: '😀 é', b: '\\ud83d', c: 'C:\\\\ud83d\\new', d: '\\' };
    expect(JSON.parse(toJson(kept))).toEqual(kept);
  });
});
