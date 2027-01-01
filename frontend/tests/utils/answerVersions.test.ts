import 'fake-indexeddb/auto';
import { describe, expect, it } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { sanitizeTurn } from '../../src/hooks/chatPersistence';
import {
  findAnswer,
  MAX_ANSWER_VERSIONS,
  mergeRegenerated,
  withVersionRestored,
} from '../../src/utils/answerVersions';

const turn = (id: string, role: ChatTurn['role'], content: string, extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id,
  role,
  content,
  sources: [],
  timestamp: 1_700_000_000_000,
  timings: null,
  traceId: null,
  ...extra,
});

describe('answer versions', () => {
  it('a regenerated saved answer stays saved and remembers what it replaced', () => {
    const turns = [
      turn('q1', 'user', 'What?'),
      turn('a1', 'assistant', 'First.', { saved: true, traceId: 't1', style: { answerFormat: 'table' } }),
      turn('q2', 'user', 'What?'),
      turn('a2', 'assistant', 'Second.', { traceId: 't2' }),
    ];
    const [, merged] = mergeRegenerated(turns, 'a1', 'a2');
    expect(merged.saved).toBe(true);
    expect(merged.previousIds).toEqual(['a1']);
    expect(merged.versions?.[0]).toMatchObject({ traceId: 't1', style: { answerFormat: 'table' } });
    expect(findAnswer([turns[2], merged], 'a1')?.id).toBe('a2');
  });

  it('regenerating an earlier answer replaces it where it is', () => {
    const turns = [
      turn('q1', 'user', 'First question?'),
      turn('a1', 'assistant', 'Old one.'),
      turn('q2', 'user', 'Second question?'),
      turn('a2', 'assistant', 'Two.'),
      turn('q3', 'user', 'First question?'),
      turn('a3', 'assistant', 'New one.'),
    ];
    const merged = mergeRegenerated(turns, 'a1', 'a3');
    expect(merged.map((t) => t.id)).toEqual(['q3', 'a3', 'q2', 'a2']);
    expect(merged[1].versions?.map((v) => v.content)).toEqual(['Old one.']);
  });

  it('a saved style, version trace and previous ids survive storage', () => {
    const saved = sanitizeTurn(
      turn('a', 'assistant', 'x', {
        style: { answerFormat: 'bullets', answerLanguage: 'German' },
        previousIds: ['old', 7 as unknown as string],
        versions: [{ content: 'v', sources: [], timestamp: 1, traceId: 't', style: { answerFormat: 'nope' as never } }],
      }),
    );
    expect(saved?.style).toEqual({ answerFormat: 'bullets', answerLanguage: 'German' });
    expect(saved?.previousIds).toEqual(['old']);
    expect(saved?.versions?.[0]).toEqual({ content: 'v', sources: [], timestamp: 1, traceId: 't' });
  });
});

describe('versions compared and restored', () => {
  it('a word diff marks what was removed and added', async () => {
    const { wordDiff } = await import('../../src/utils/textDiff');
    expect(wordDiff('Leave is ten days.', 'Leave is twelve days.')).toEqual([
      { kind: 'same', text: 'Leave is ' },
      { kind: 'removed', text: 'ten ' },
      { kind: 'added', text: 'twelve ' },
      { kind: 'same', text: 'days.' },
    ]);
    expect(wordDiff('a '.repeat(2000), 'b')).toBeNull();
  });

  it('an earlier version becomes the answer, and the answer a version', async () => {
    const { withVersionRestored } = await import('../../src/utils/answerVersions');
    const answer = turn('a', 'assistant', 'New.', {
      traceId: 't2',
      weakMatch: true,
      feedback: 'up',
      saved: true,
      versions: [{ content: 'Old.', sources: [], timestamp: 5, traceId: 't1', style: { answerFormat: 'table' } }],
    });
    const restored = withVersionRestored(answer, 0);
    expect(restored).toMatchObject({ content: 'Old.', traceId: 't1', style: { answerFormat: 'table' }, saved: true });
    expect(restored.weakMatch).toBeUndefined();
    expect(restored.feedback).toBeUndefined();
    expect(restored.versions?.map((v) => v.content)).toEqual(['New.']);
    expect(withVersionRestored(answer, 3)).toBe(answer);
  });
});

describe('notes and checks on a version', () => {
  function turn(id: string, role: ChatTurn['role'], content: string, extra: Partial<ChatTurn> = {}): ChatTurn {
    return { id, role, content, sources: [], timestamp: 1, timings: null, traceId: null, ...extra };
  }

  it('a regenerated answer keeps the note the reader wrote on it', () => {
    const turns = [
      turn('q1', 'user', 'Why?'),
      turn('a1', 'assistant', 'Because.', { saved: true, note: 'check with HR' }),
      turn('q2', 'user', 'Why?'),
      turn('a2', 'assistant', 'Because, again.'),
    ];
    const merged = mergeRegenerated(turns, 'a1', 'a2');
    expect(merged[1]).toMatchObject({ id: 'a2', saved: true, note: 'check with HR' });
  });

  it("restoring an earlier version drops the replaced answer's checks and notes", () => {
    const answer = turn('a', 'assistant', 'New text', {
      unsupportedClaims: 2,
      unsupportedNumbers: 1,
      promptCut: true,
      searchedAs: 'rewritten',
      cannotContinue: true,
      continueFailed: 'timed out',
      versions: [{ content: 'Old text', sources: [], timestamp: 0 }],
    });
    const restored = withVersionRestored(answer, 0);
    expect(restored.content).toBe('Old text');
    for (const field of [
      'unsupportedClaims',
      'unsupportedNumbers',
      'promptCut',
      'searchedAs',
      'cannotContinue',
      'continueFailed',
    ] as const) {
      expect(restored[field]).toBeUndefined();
    }
  });
});

const source = (n: number, filename = 'a.md'): CitationResponse => ({
  source_number: n,
  filename,
  page: 1,
  section: 'S',
  chunk_id: `c${n}`,
  text: 'the passage',
});

describe('an answer regenerated', () => {
  it('a regenerated answer keeps the one it replaced as an earlier version', () => {
    const turns = [
      turn('q1', 'user', 'What?'),
      turn('a1', 'assistant', 'First.', { sources: [source(1)], model: 'm1' }),
      turn('q2', 'user', 'What?'),
      turn('a2', 'assistant', 'Second.'),
    ];

    const merged = mergeRegenerated(turns, 'a1', 'a2');

    expect(merged.map((t) => t.id)).toEqual(['q2', 'a2']);
    expect(merged[1].versions).toEqual([
      { content: 'First.', sources: [{ ...source(1), text: '' }], timestamp: turns[1].timestamp, model: 'm1' },
    ]);
    // Something in between, or another question: left as it is.
    expect(mergeRegenerated([...turns.slice(0, 2), turn('x', 'user', 'Other?'), turns[3]], 'a1', 'a2')).toHaveLength(4);
    const many = Array.from({ length: 8 }, (_, n) => ({ content: `v${n}`, sources: [], timestamp: n }));
    const capped = mergeRegenerated([turns[0], { ...turns[1], versions: many }, turns[2], turns[3]], 'a1', 'a2');
    expect(capped[1].versions).toHaveLength(MAX_ANSWER_VERSIONS);
    expect(capped[1].versions?.at(-1)?.content).toBe('First.');
  });
});
