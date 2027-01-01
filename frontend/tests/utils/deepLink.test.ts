import 'fake-indexeddb/auto';
import { describe, expect, it } from 'vitest';
import { deepLinkHash, deepLinkUrl, parseDeepLink, parsePassageLink, passageLinkUrl } from '../../src/utils/deepLink';

describe('links to an answer', () => {
  it('deep links round-trip and refuse odd ids', () => {
    const hash = deepLinkHash({ conversationId: 'abc-1', turnId: 't_2' });
    expect(parseDeepLink(hash)).toEqual({ conversationId: 'abc-1', turnId: 't_2' });
    expect(parseDeepLink('#c=abc')).toEqual({ conversationId: 'abc' });
    expect(parseDeepLink('#c=<script>')).toBeNull();
    expect(parseDeepLink('')).toBeNull();
    expect(deepLinkUrl({ conversationId: 'x' }, { origin: 'http://h', pathname: '/' })).toBe('http://h/#c=x');
  });
});

describe('passage links', () => {
  it('round-trip, and refuse names and ids that could be anything', async () => {
    const { parsePassageLink, passageLinkUrl } = await import('../../src/utils/deepLink');
    const url = passageLinkUrl(
      { filename: 'leave policy.pdf', chunkId: 'abc123', workspace: 'legal' },
      { origin: 'https://docs.example', pathname: '/' },
    );
    expect(url).toBe('https://docs.example/#d=leave+policy.pdf&k=abc123&w=legal');
    expect(parsePassageLink(new URL(url).hash)).toEqual({
      filename: 'leave policy.pdf',
      chunkId: 'abc123',
      workspace: 'legal',
    });
    expect(parsePassageLink('#d=a.txt&k=<x>&w=Bad Name')).toEqual({ filename: 'a.txt' });
    expect(parsePassageLink('#d=../etc/passwd')).toBeNull();
    expect(parsePassageLink('#c=conv1')).toBeNull();
  });
});

describe('passage links to documents in folders', () => {
  it('open, and names that climb or hide are still refused', () => {
    const url = passageLinkUrl(
      { filename: 'reports/2024/q1.pdf', chunkId: 'abc' },
      { origin: 'https://docs.example', pathname: '/' },
    );
    expect(parsePassageLink(new URL(url).hash)).toEqual({ filename: 'reports/2024/q1.pdf', chunkId: 'abc' });
    for (const bad of ['reports/../x.pdf', '/x.pdf', 'a//b.pdf', 'a/./b.pdf', 'a\\b.pdf', 'a/']) {
      expect(parsePassageLink(`#d=${encodeURIComponent(bad)}`)).toBeNull();
    }
  });
});
