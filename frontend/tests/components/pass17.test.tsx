import { describe, expect, it } from 'vitest';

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
