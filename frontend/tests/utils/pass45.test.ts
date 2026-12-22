import { describe, expect, it } from 'vitest';
import type { ExtractionResponse } from '../../src/api/types';
import { extractionCsv, parseFields } from '../../src/utils/extraction';
import { MAX_DIFF_WORDS, wordDiff } from '../../src/utils/textDiff';

const words = (count: number, letter = 'w') => Array.from({ length: count }, (_, n) => `${letter}${n}`);

describe('pass 45: a long text with a small change', () => {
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

describe('pass 45: extraction fields and notes', () => {
  it('takes names the server reads as one only once', () => {
    expect(parseFields('start_date\nStart date\nstart-date: again\nend').map((field) => field.name)).toEqual([
      'start_date',
      'end',
    ]);
  });

  it('says in the CSV when the model read only part of a prompt', () => {
    const job: ExtractionResponse = {
      extraction_id: 'x',
      state: 'done',
      fields: ['value'],
      total: 1,
      done: 1,
      rows: [{ filename: 'a.md', values: [], prompt_cut: true }],
      created_at: 0,
    };
    expect(extractionCsv(job)).toContain('read only part of the prompt');
  });
});
