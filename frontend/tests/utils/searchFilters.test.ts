import { describe, expect, it } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { NO_FILTERS, searchNarrowing } from '../../src/utils/searchFilters';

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

describe('search filters', () => {
  it('takes the page range from the panel or the conversation, never a mix', () => {
    const scoped = { page_min: 1, page_max: 10 };
    expect(searchNarrowing({ ...NO_FILTERS, pageMin: '50' }, scoped)).toEqual({ page_min: 50 });
    expect(searchNarrowing(NO_FILTERS, scoped)).toEqual({ page_min: 1, page_max: 10 });
    expect(searchNarrowing({ ...NO_FILTERS, pageMin: '9', pageMax: '3' }, scoped)).toEqual({
      page_min: 3,
      page_max: 9,
    });
  });
});

describe('an upload date range', () => {
  it('puts the upload date range in order and keeps saved answers in Markdown', async () => {
    const { scopeNarrowing } = await import('../../src/hooks/chatPersistence');
    expect(
      scopeNarrowing({ filenames: [], tags: [], uploadedAfter: 500, uploadedBefore: 100 }),
    ).toEqual({ uploaded_after: 100, uploaded_before: 500 });
    const { searchNarrowing: narrowing, searchTags } = await import('../../src/utils/searchFilters');
    const filters = { ...NO_FILTERS, uploadedBefore: '2024-05-31', tag: 'hr' };
    expect(narrowing(filters, undefined).uploaded_before).toBeGreaterThan(0);
    expect(searchTags(filters, ['legal'])).toEqual(['hr']);
    expect(searchTags(NO_FILTERS, ['legal'])).toEqual(['legal']);

    const { savedAnswersToMarkdown } = await import('../../src/utils/exportChat');
    const markdown = savedAnswersToMarkdown([
      { conversationTitle: 'Leave', question: 'How long?', turn: turn('a', 'assistant', { content: 'Twenty days [1].' }) },
    ]);
    expect(markdown.startsWith('# Saved answers')).toBe(true);
    expect(markdown).toContain('## How long?');
    expect(markdown).toContain('Twenty days [1].');
    expect(markdown).toContain('[1] a.pdf');
  });
});

describe('a search’s narrowing', () => {
  it('builds a search narrowing from the panel filters over the conversation scope', () => {
    const filters = {
      section: ' Leave ',
      exclude: 'a.pdf, ,b.pdf',
      pageMin: '9',
      pageMax: '2',
      uploadedAfter: '',
      uploadedBefore: '',
      tag: '',
      count: '',
    };
    expect(searchNarrowing(filters, { uploaded_after: 50, page_min: 1 })).toEqual({
      page_min: 2,
      page_max: 9,
      section: 'Leave',
      exclude_filenames: ['a.pdf', 'b.pdf'],
      uploaded_after: 50,
    });
  });
});
