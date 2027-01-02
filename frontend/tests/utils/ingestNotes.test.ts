import { afterEach, describe, expect, it } from 'vitest';
import { corpusTotals } from '../../src/components/corpus/cardHelpers';
import { ingestNote } from '../../src/utils/ingestNotes';

afterEach(() => localStorage.clear());

describe('ingest notes', () => {
  it('says what a re-upload changed and names a duplicate', () => {
    const base = { filename: 'a.txt', sections_parsed: 1, chunks_ingested: 10, collection_name: 'c' };
    expect(ingestNote(base)).toBeNull();
    expect(ingestNote({ ...base, unchanged: true, duplicate_of: 'b.txt' })).toBeNull();
    expect(ingestNote({ ...base, chunks_reused: 8, chunks_removed: 1 })).toBe(
      '2 passages new or changed, 8 kept as they were, 1 removed',
    );
    expect(ingestNote({ ...base, duplicate_of: 'b.txt' })).toBe('same bytes as b.txt');
  });
});

describe('ingest warnings', () => {
  it('what indexing left out is said when the document is indexed', async () => {
    const { ingestNote } = await import('../../src/utils/ingestNotes');
    const base = {
      filename: 'scan.pdf',
      sections_parsed: 3,
      chunks_ingested: 4,
      collection_name: 'docs',
    };
    expect(ingestNote({ ...base, warnings: ['OCR failed on 2 scanned page(s): not read.'] })).toBe(
      'OCR failed on 2 scanned page(s): not read.',
    );
    expect(ingestNote({ ...base, warnings: [] })).toBeNull();
  });
});

describe('a fetched document', () => {
  it('says when a fetched document was checked and is next due', async () => {
    const { refreshSummary } = await import('../../src/utils/urlRefresh');
    const now = 1_000_000_000_000;
    const seconds = now / 1000;
    expect(
      refreshSummary(
        { last_checked: seconds - 7200, last_outcome: 'unchanged', next_due: seconds + 3 * 3600 },
        now,
      ),
    ).toBe('unchanged 2h ago · next in 3 h');
    expect(
      refreshSummary({ last_checked: seconds - 60, last_outcome: 'failed', failures: 3, next_due: seconds }, now),
    ).toBe('check failed 3× 1m ago · due now');
    expect(refreshSummary({ refresh_minutes: 0, next_due: null }, now)).toBe('not checked automatically');
  });
});

describe('corpus totals', () => {
  it('adds up what the listing knows', () => {
    expect(corpusTotals([], {})).toBeNull();
    expect(
      corpusTotals(['a.pdf', 'b.md'], {
        'a.pdf': { chunks: 10, pages: 4, bytes: 2048, stale: true, reindexable: true, tags: [] },
        'b.md': { chunks: 1, stale: false, reindexable: false, tags: [] },
      }),
    ).toBe('2 documents · 11 passages · 4 pages · 2 KB · 1 with older chunking');
  });
});
