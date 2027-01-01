import { afterEach, describe, expect, it } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { asVersion } from '../../src/utils/answerVersions';
import { usageTotal } from '../../src/utils/deepLink';
import { setWorkspace } from '../../src/api/client';
import { clearRecentSearches, readRecentSearches, rememberSearch } from '../../src/utils/searchHistory';

afterEach(() => localStorage.clear());

function answer(id: string, extra: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id,
    role: 'assistant',
    content: 'Alpha [1].',
    sources: [],
    timings: null,
    traceId: null,
    timestamp: 1,
    ...extra,
  } as ChatTurn;
}

describe('usage totals', () => {
  it('count the answers Regenerate replaced', () => {
    const old = answer('a1', { usage: { prompt: 100, completion: 20, costUsd: 0.01 } });
    const current = answer('a2', {
      usage: { prompt: 50, completion: 10, costUsd: 0.005 },
      versions: [asVersion(old)],
    });
    expect(asVersion(old).usage).toEqual(old.usage);
    expect(usageTotal([current])).toEqual({ tokens: 180, costUsd: 0.015 });
  });
});

describe('recent searches', () => {
  it('can be cleared and never keep a pasted passage', () => {
    rememberSearch('leave policy');
    expect(rememberSearch('x'.repeat(400))).toEqual(['leave policy']);
    expect(clearRecentSearches()).toEqual([]);
    expect(readRecentSearches()).toEqual([]);
  });

  it('are kept per workspace', () => {
    try {
      rememberSearch('leave policy');
      setWorkspace('legal');
      expect(readRecentSearches()).toEqual([]);
      rememberSearch('contract terms');
      expect(readRecentSearches()).toEqual(['contract terms']);
      setWorkspace('');
      expect(readRecentSearches()).toEqual(['leave policy']);
    } finally {
      setWorkspace('');
    }
  });
});
