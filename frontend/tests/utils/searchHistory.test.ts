import { afterEach, describe, expect, it } from 'vitest';
import { setWorkspace } from '../../src/api/client';
import { clearRecentSearches, readRecentSearches, rememberSearch } from '../../src/utils/searchHistory';

afterEach(() => localStorage.clear());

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
