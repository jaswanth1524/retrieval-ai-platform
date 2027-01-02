import { describe, expect, it } from 'vitest';
import { basketPassage } from '../../src/utils/collected';

describe('what the basket keeps of a passage', () => {
  it('its place, and the start of its text on one line', () => {
    const passage = { chunk_id: 'c1', page: 3, page_end: 4, section: 'Setup', text: `Install\n  first. ${'x'.repeat(300)}` };
    const kept = basketPassage('guide.pdf', passage);
    expect(kept).toEqual({
      chunkId: 'c1',
      filename: 'guide.pdf',
      page: 3,
      pageEnd: 4,
      section: 'Setup',
      snippet: `Install first. ${'x'.repeat(185)}`,
    });
    // A cited source may come without its text.
    expect(basketPassage('guide.pdf', { chunk_id: 'c1', page: 3, section: '' })).toMatchObject({
      pageEnd: null,
      snippet: '',
    });
  });
});
