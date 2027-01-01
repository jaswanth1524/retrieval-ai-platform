import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import SummaryDialog from '../../src/components/SummaryDialog';

describe('SummaryDialog', () => {
  it('runs with the focus typed, or a general summary when empty', async () => {
    const onRun = vi.fn();
    const { unmount } = render(
      <SummaryDialog filenames={['a.md']} onRun={onRun} onClose={vi.fn()} />,
    );
    await userEvent.type(screen.getByTestId('summary-focus-input'), 'deadlines{Enter}');
    expect(onRun).toHaveBeenLastCalledWith('deadlines');
    unmount();

    render(<SummaryDialog filenames={['a.md', 'b.md']} onRun={onRun} onClose={vi.fn()} />);
    expect(screen.getByRole('dialog', { name: 'Compare a.md and b.md' })).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('summary-run'));
    expect(onRun).toHaveBeenLastCalledWith(undefined);
  });
});

describe('briefs', () => {
  it('offers a brief for three or more selected documents, up to the server limit', async () => {
    const { default: BulkBar } = await import('../../src/components/corpus/BulkBar');
    const onCompare = vi.fn();
    const props = { reindexable: [], onCompare, onClear: vi.fn(), maxBrief: 3 };
    const { rerender } = render(<BulkBar {...props} selected={['a', 'b', 'c']} />);
    await userEvent.click(screen.getByTestId('corpus-bulk-brief'));
    expect(onCompare).toHaveBeenCalledWith(['a', 'b', 'c']);
    rerender(<BulkBar {...props} selected={['a', 'b', 'c', 'd']} />);
    expect(screen.queryByTestId('corpus-bulk-brief')).toBeNull();
    rerender(<BulkBar {...props} selected={['a', 'b']} />);
    expect(screen.queryByTestId('corpus-bulk-brief')).toBeNull();
    expect(screen.getByTestId('corpus-bulk-compare')).toBeInTheDocument();
  });

  it('keeps a brief task on a saved turn', async () => {
    const { sanitizeTask } = await import('../../src/hooks/chatPersistence');
    expect(sanitizeTask({ mode: 'brief', filenames: ['a', 'b', 'c'] })).toEqual({
      mode: 'brief',
      filenames: ['a', 'b', 'c'],
    });
    expect(sanitizeTask({ mode: 'brief', filenames: ['a'] })).toBeNull();
  });
});

describe('a summary of some pages', () => {
  it('a summary of one document can be limited to a page range', async () => {
    const onRun = vi.fn();
    render(<SummaryDialog filenames={['a.pdf']} onRun={onRun} onClose={vi.fn()} />);
    await userEvent.type(screen.getByTestId('summary-page-min'), '3');
    await userEvent.type(screen.getByTestId('summary-page-max'), '5');
    await userEvent.click(screen.getByTestId('summary-run'));
    expect(onRun).toHaveBeenCalledWith(undefined, { min: 3, max: 5 });
    onRun.mockClear();
    render(<SummaryDialog filenames={['a.pdf', 'b.pdf']} onRun={onRun} onClose={vi.fn()} />);
    expect(screen.getAllByTestId('summary-pages')).toHaveLength(1);
  });
});
