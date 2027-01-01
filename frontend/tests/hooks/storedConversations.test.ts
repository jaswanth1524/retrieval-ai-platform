import { describe, expect, it } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { emptyStorage, withConversationRestored, withoutConversation } from '../../src/hooks/chatPersistence';
import { sanitizeConversation, sanitizeTask, sanitizeTurn } from '../../src/hooks/chatPersistence';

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

describe('what is stored of a conversation', () => {
  it('stored conversations keep their labels, versions and a summary page range', () => {
    const raw = {
      id: 'c1',
      title: 'T',
      createdAt: 1,
      updatedAt: 2,
      labels: ['hr', 'HR', 3],
      turns: [
        turn('a', 'assistant', 'Now.', {
          versions: [{ content: 'Before.', sources: [source(1)], timestamp: 5 }, { bogus: true }] as never,
        }),
      ],
    };
    const conversation = sanitizeConversation(raw);
    expect(conversation?.labels).toEqual(['hr']);
    expect(conversation?.turns[0].versions).toHaveLength(1);
    expect(sanitizeTurn(turn('q', 'user', 'x', { versions: [] }))?.versions).toBeUndefined();
    expect(sanitizeTask({ mode: 'summarize', filenames: ['a.pdf'], pageMin: 2, pageMax: 0 })).toEqual({
      mode: 'summarize',
      filenames: ['a.pdf'],
      pageMin: 2,
    });
    expect(sanitizeTask({ mode: 'compare', filenames: ['a', 'b'], pageMin: 2 })).toEqual({
      mode: 'compare',
      filenames: ['a', 'b'],
    });
  });

  it('a deleted conversation comes back with its tombstone gone', () => {
    const conversation = {
      id: 'c1',
      title: 'T',
      createdAt: 1,
      updatedAt: 2,
      turns: [turn('q', 'user', 'x')],
    };
    const deleted = withoutConversation({ ...emptyStorage(), conversations: [conversation] }, 'c1', 10);
    expect(deleted.deleted?.map((entry) => entry.id)).toEqual(['c1']);
    const back = withConversationRestored(deleted, conversation);
    expect(back.deleted).toEqual([]);
    expect(back.conversations.map((c) => c.id)).toContain('c1');
    expect(back.activeConversationId).toBe('c1');
  });
});

describe('stored turns and scopes', () => {
  it('fills a missing timing stage with 0 and bounds what a turn holds', async () => {
    const { sanitizeTurn, sanitizeScope } = await import('../../src/hooks/chat/sanitize');
    const turn = sanitizeTurn({
      id: 't',
      role: 'assistant',
      content: 'x'.repeat(300_000),
      sources: [],
      timestamp: 1,
      timings: { total_ms: 10 },
      traceId: 'y'.repeat(500),
      model: 'm'.repeat(1000),
    });
    expect(turn?.timings?.embed_ms).toBe(0);
    expect(turn?.timings?.total_ms).toBe(10);
    expect(turn?.content.length).toBe(200_000);
    expect(turn?.traceId).toBeNull();
    expect(turn?.model?.length).toBe(200);
    const scope = sanitizeScope({
      filenames: [...Array.from({ length: 600 }, (_, i) => `f${i}.md`), 'f1.md'],
      tags: ['a', 'a', ...Array.from({ length: 30 }, (_, i) => `t${i}`)],
    });
    expect(scope?.filenames).toHaveLength(500);
    expect(scope?.tags).toHaveLength(20);
    expect(new Set(scope?.tags).size).toBe(20);
  });
});

describe('labels set in another tab', () => {
  it('labels set in another tab during an answer are kept', async () => {
    const { mergeConversations } = await import('../../src/hooks/chatPersistence');
    const mine = {
      id: 'c',
      title: 'Plans',
      createdAt: 1,
      updatedAt: 5,
      editedAt: 5,
      turns: [turn('q', 'user', 'Hi?'), turn('a', 'assistant', 'streaming…')],
    };
    const theirs = { ...mine, editedAt: 9, updatedAt: 9, labels: ['hr'], turns: [mine.turns[0]] };
    const merged = mergeConversations(
      { version: 2, activeConversationId: 'c', conversations: [mine] },
      [theirs],
      false,
      undefined,
      10,
      'c',
    );
    const [kept] = merged.conversations;
    expect(kept.labels).toEqual(['hr']);
    // The streaming answer is not replaced by the other tab's copy.
    expect(kept.turns).toHaveLength(2);
  });
});
