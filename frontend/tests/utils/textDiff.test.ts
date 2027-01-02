import { describe, expect, it } from 'vitest';
import { MAX_DIFF_WORDS, sectionDiff, wordDiff } from '../../src/utils/textDiff';

describe('sectionDiff', () => {
  it('matches sections by heading and marks what changed, came and went', () => {
    const before = [
      { section: 'Leave', text: 'Ten days a year.' },
      { section: 'Travel', text: 'Economy only.' },
      { section: 'Old', text: 'Gone now.' },
    ];
    const after = [
      { section: 'Leave', text: 'Twelve days a year.' },
      { section: 'Travel', text: 'Economy only.' },
      { section: 'New', text: 'Fresh.' },
    ];
    const diff = sectionDiff(before, after);
    expect(diff.map((item) => [item.section, item.status])).toEqual([
      ['Leave', 'changed'],
      ['Travel', 'same'],
      ['New', 'added'],
      ['Old', 'removed'],
    ]);
    expect(diff[0].parts).toEqual([
      { kind: 'removed', text: 'Ten ' },
      { kind: 'added', text: 'Twelve ' },
      { kind: 'same', text: 'days a year.' },
    ]);
  });

  it('pairs repeated headings in order, and gives up word by word on a huge section', () => {
    const words = (letter: string) => Array.from({ length: 1600 }, (_, n) => `${letter}${n}`).join(' ');
    const diff = sectionDiff(
      [
        { section: 'Page', text: 'one' },
        { section: 'Page', text: words('w') },
      ],
      [
        { section: 'Page', text: 'one' },
        { section: 'Page', text: words('v') },
      ],
    );
    expect(diff.map((item) => item.status)).toEqual(['same', 'changed']);
    expect(diff[1].parts).toBeNull();
  });
});

const words = (count: number, letter = 'w') => Array.from({ length: count }, (_, n) => `${letter}${n}`);

describe('a long text with a small change', () => {
  it('shows the one word that changed', () => {
    const before = words(1600);
    const after = [...before];
    after[800] = 'CHANGED';
    const parts = wordDiff(before.join(' '), after.join(' '));
    expect(parts?.filter((part) => part.kind !== 'same')).toEqual([
      { kind: 'removed', text: 'w800 ' },
      { kind: 'added', text: 'CHANGED ' },
    ]);
    expect(parts?.filter((part) => part.kind !== 'removed').map((part) => part.text).join('')).toBe(
      after.join(' '),
    );
  });

  it('shows words added at the end or the start, and equal texts as one run', () => {
    const long = words(1600).join(' ');
    expect(wordDiff(long, `${long} more`)?.at(-1)).toEqual({ kind: 'added', text: 'more' });
    expect(wordDiff(long, `First ${long}`)?.[0]).toEqual({ kind: 'added', text: 'First ' });
    expect(wordDiff('a b', 'a b')).toEqual([{ kind: 'same', text: 'a b' }]);
    expect(wordDiff('', '')).toEqual([]);
  });

  it('still gives up when more than the limit differs', () => {
    const many = MAX_DIFF_WORDS + 1;
    expect(wordDiff(words(many).join(' '), words(many, 'v').join(' '))).toBeNull();
  });
});
