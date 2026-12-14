import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CorpusPanel, { type DocumentMeta } from '../../src/components/CorpusPanel';
import VersionHistory from '../../src/components/corpus/VersionHistory';

function meta(overrides: Partial<DocumentMeta> = {}): DocumentMeta {
  return { chunks: 1, stale: false, reindexable: false, tags: [], ...overrides };
}

// a.md is kept (first of the server's group), b.md and c.md are its copies.
const documents = {
  'a.md': meta({ sameAs: ['b.md', 'c.md'] }),
  'b.md': meta({ sameAs: ['a.md', 'c.md'], copyOf: 'a.md' }),
  'c.md': meta({ sameAs: ['a.md', 'b.md'], copyOf: 'a.md' }),
  'd.md': meta(),
};

describe('pass 42: deleting every duplicate copy at once', () => {
  it('deletes the copies and keeps the first of each set', async () => {
    const onDelete = vi.fn().mockResolvedValue(undefined);
    render(
      <CorpusPanel
        filenames={Object.keys(documents)}
        documents={documents}
        uploads={[]}
        onUpload={vi.fn()}
        onDelete={onDelete}
      />,
    );
    expect(screen.getByTestId('delete-copies-start')).toHaveTextContent('Delete 2 duplicate copies');
    await userEvent.click(screen.getByTestId('delete-copies-start'));
    expect(screen.getByText('Delete b.md, c.md?')).toBeInTheDocument();
    await act(() => userEvent.click(screen.getByTestId('delete-copies-confirm')));
    expect(onDelete.mock.calls.map(([name]) => name)).toEqual(['b.md', 'c.md']);
  });

  it('is not offered to a read-only key, nor without copies', () => {
    const { unmount } = render(
      <CorpusPanel
        filenames={Object.keys(documents)}
        documents={documents}
        uploads={[]}
        onUpload={vi.fn()}
        onDelete={vi.fn()}
        readOnly
      />,
    );
    expect(screen.queryByTestId('delete-copies')).not.toBeInTheDocument();
    unmount();
    render(
      <CorpusPanel
        filenames={['d.md']}
        documents={{ 'd.md': meta() }}
        uploads={[]}
        onUpload={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('delete-copies')).not.toBeInTheDocument();
  });
});

describe('pass 42: comparing an earlier version with the current one', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('shows the changed sections and counts the rest', async () => {
    const answers: Record<string, unknown> = {
      '/documents/a.md/versions': {
        filename: 'a.md',
        versions: [{ version: 'v1', saved_at: Date.now() / 1000 - 60, size: 10 }],
      },
      '/documents/a.md/versions/v1/text': {
        filename: 'a.md',
        version: 'v1',
        sections: [
          { section: 'Leave', page: 1, text: 'Ten days.' },
          { section: 'Travel', page: 1, text: 'Economy.' },
        ],
      },
      '/documents/a.md/versions/current/text': {
        filename: 'a.md',
        version: 'current',
        sections: [
          { section: 'Leave', page: 1, text: 'Twelve days.' },
          { section: 'Travel', page: 1, text: 'Economy.' },
        ],
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const path = new URL(String(input), 'http://x').pathname;
        return new Response(JSON.stringify(answers[path]), {
          status: path in answers ? 200 : 404,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );
    render(<VersionHistory filename="a.md" onRestore={vi.fn()} onClose={vi.fn()} />);
    await userEvent.click(await screen.findByTestId('corpus-version-compare-toggle'));
    const compare = await screen.findByTestId('corpus-version-compare');
    expect(await within(compare).findByText(/1 section changed, 1 the same/)).toBeInTheDocument();
    expect(compare.querySelector('del')).toHaveTextContent('Ten');
    expect(compare.querySelector('ins')).toHaveTextContent('Twelve');
  });
});
