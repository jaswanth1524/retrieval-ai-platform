import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import CorpusPanel, { type DocumentMeta } from '../../src/components/CorpusPanel';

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
