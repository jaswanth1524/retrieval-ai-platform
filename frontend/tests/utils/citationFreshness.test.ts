import { afterEach, describe, expect, it } from 'vitest';
import { sourceChange } from '../../src/utils/citationFreshness';

afterEach(() => localStorage.clear());

describe('citation freshness', () => {
  const answeredAt = Date.UTC(2026, 0, 2);
  it('flags a deleted or re-uploaded document, never before the listing loaded', () => {
    const documents = { 'guide.md': { uploadedAt: answeredAt / 1000 - 60 } };
    expect(sourceChange('guide.md', answeredAt, documents, true)).toBeNull();
    expect(sourceChange('gone.md', answeredAt, documents, true)).toBe('deleted');
    expect(sourceChange('gone.md', answeredAt, documents, false)).toBeNull();
    // Seconds in the listing, milliseconds on the turn.
    expect(
      sourceChange('guide.md', answeredAt, { 'guide.md': { uploadedAt: answeredAt / 1000 + 5 } }, true),
    ).toBe('changed');
    expect(sourceChange('guide.md', answeredAt, { 'guide.md': {} }, true)).toBeNull();
  });
});
