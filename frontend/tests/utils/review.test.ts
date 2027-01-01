import 'fake-indexeddb/auto';
import { renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import type { ChatTurn } from '../../src/components/ChatMessage';
import type { ChatStorageV2 } from '../../src/hooks/chatPersistence';
import { useAnswerQueries } from '../../src/hooks/chat/answers';
import { reviewReasons } from '../../src/utils/review';

const source = (n: number, filename = 'a.md'): CitationResponse => ({
  source_number: n,
  filename,
  page: 1,
  section: 'S',
  chunk_id: `c${n}`,
  text: 'the passage',
});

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

describe('reviewReasons', () => {
  it('review reasons name what to check', () => {
    const answer = turn('a', 'assistant', 'Yes [1].', {
      weakMatch: true,
      truncated: true,
      sources: [source(1, 'gone.md'), source(2, 'new.md')],
    });
    expect(
      reviewReasons(answer, (filename) => (filename === 'gone.md' ? 'deleted' : 'changed')),
    ).toEqual(['weak match', 'cut off', 'a source changed since', 'a source was deleted']);
    expect(reviewReasons(turn('a', 'assistant', 'Fine [1].'))).toEqual([]);
    expect(reviewReasons(turn('q', 'user', 'not found'))).toEqual([]);
  });
});

describe('Needs review', () => {
  function turn(id: string, role: ChatTurn['role'], content: string, extra: Partial<ChatTurn> = {}): ChatTurn {
    return { id, role, content, sources: [], timestamp: 1, timings: null, traceId: null, ...extra };
  }

  it("lists a summary as a task and a narrowed question with its narrowing, so Ask again keeps them", () => {
    const storage = {
      version: 2,
      activeConversationId: 'c1',
      conversations: [
        {
          id: 'c1',
          title: 'T',
          createdAt: 1,
          updatedAt: 1,
          turns: [
            turn('q1', 'user', 'Summarize a.pdf', { task: { kind: 'summarize', filenames: ['a.pdf'] } } as unknown as Partial<ChatTurn>),
            turn('a1', 'assistant', 'A summary.'),
            turn('q2', 'user', 'Leave?', { narrowing: { section: 'Leave' } } as Partial<ChatTurn>),
            turn('a2', 'assistant', '28 days.', { timestamp: 2 }),
          ],
        },
      ],
    } as unknown as ChatStorageV2;
    const { result } = renderHook(() => useAnswerQueries(storage.conversations, { current: storage }));
    const [narrowed, summary] = result.current.answersIn('');
    expect(summary).toMatchObject({ question: 'Summarize a.pdf', task: true });
    expect(narrowed).toMatchObject({ question: 'Leave?', narrowing: { section: 'Leave' } });
  });
});
