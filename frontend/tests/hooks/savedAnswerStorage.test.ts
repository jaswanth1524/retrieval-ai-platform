import { describe, expect, it } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import type { ChatTurn } from '../../src/components/ChatMessage';
import {
  capConversations,
  compactForStorage,
  type Conversation,
  conversationsForLocalStorage,
  forChatStore,
  LOCAL_STORAGE_MAX_CONVERSATIONS,
  MAX_CONVERSATIONS,
  sanitizeTurn,
} from '../../src/hooks/chatPersistence';

function source(text: string): CitationResponse {
  return {
    source_number: 1,
    filename: 'a.pdf',
    page: 1,
    section: 'S',
    chunk_id: 'c1',
    excerpt: text.slice(0, 20),
    text,
    rerank_score: 0.5,
  } as CitationResponse;
}

function turn(id: string, role: ChatTurn['role'], extra: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id,
    role,
    content: id,
    sources: role === 'assistant' ? [source(`passage of ${id}`)] : [],
    timestamp: 1,
    timings: null,
    traceId: null,
    ...extra,
  };
}

function conversation(id: string, updatedAt: number, turns: ChatTurn[]): Conversation {
  return { id, title: id, createdAt: updatedAt, updatedAt, turns };
}

describe('saved answers in the stored copies', () => {
  it('keeps a saved answer’s passages however old it is', () => {
    const turns = [
      turn('q1', 'user'),
      turn('a1', 'assistant', { saved: true }),
      turn('q2', 'user'),
      turn('a2', 'assistant'),
    ];
    const compact = compactForStorage(conversation('c', 1, turns), 100, 0);
    expect(compact.turns[1].sources[0].text).toBe('passage of a1');
    expect(compact.turns[3].sources[0].text).toBe('');
    const stored = forChatStore({
      version: 2,
      activeConversationId: null,
      conversations: Array.from({ length: 30 }, (_, index) =>
        conversation(`c${index}`, index, index === 0 ? turns : [turn(`q${index}`, 'user')]),
      ),
    });
    expect(stored.conversations[0].turns[1].sources[0].text).toBe('passage of a1');
  });

  it('keeps conversations holding a saved answer in localStorage’s copy', () => {
    const recent = Array.from({ length: LOCAL_STORAGE_MAX_CONVERSATIONS + 5 }, (_, index) =>
      conversation(`recent${index}`, 1000 + index, [turn(`q${index}`, 'user')]),
    );
    const old = conversation('old-saved', 1, [turn('q', 'user'), turn('a', 'assistant', { saved: true })]);
    const kept = conversationsForLocalStorage({
      version: 2,
      activeConversationId: null,
      conversations: [...recent, old],
    });
    expect(kept).toHaveLength(LOCAL_STORAGE_MAX_CONVERSATIONS);
    expect(kept.map((c) => c.id)).toContain('old-saved');
  });
});

describe('saved answers past the stored turn limit', () => {
  it('keeps a saved answer and its question however far back', () => {
    const turns: ChatTurn[] = [
      turn('q0', 'user'),
      turn('a0', 'assistant', { saved: true }),
      ...Array.from({ length: 10 }, (_, index) =>
        turn(`t${index}`, index % 2 === 0 ? 'user' : 'assistant'),
      ),
    ];
    const compact = compactForStorage(conversation('c', 1, turns), 4);
    expect(compact.turns.map((item) => item.id)).toEqual(['q0', 'a0', 't6', 't7', 't8', 't9']);
    expect(compact.turns[1].sources[0].text).toBe('passage of a0');
  });
});

describe('saved answers in a full history', () => {
  const turn = (id: string, saved?: boolean) => ({
    id,
    role: 'assistant' as const,
    content: 'A',
    sources: [],
    timestamp: 1,
    timings: null,
    traceId: null,
    ...(saved ? { saved } : {}),
  });

  it('keep the flag on an answer only', () => {
    expect(sanitizeTurn(turn('a', true))?.saved).toBe(true);
    expect(sanitizeTurn({ ...turn('b', true), role: 'user' })?.saved).toBeUndefined();
  });

  it('keep their conversation when the history is full', () => {
    const conversation = (index: number, saved = false): Conversation => ({
      id: `c${index}`,
      title: `c${index}`,
      createdAt: index,
      updatedAt: index,
      turns: [turn(`t${index}`, saved)],
    });
    const oldestSaved = conversation(0, true);
    const all = [
      oldestSaved,
      ...Array.from({ length: MAX_CONVERSATIONS + 5 }, (_, i) => conversation(i + 1)),
    ];
    const kept = capConversations(all);
    expect(kept).toHaveLength(MAX_CONVERSATIONS);
    expect(kept.some((c) => c.id === 'c0')).toBe(true);
  });
});
