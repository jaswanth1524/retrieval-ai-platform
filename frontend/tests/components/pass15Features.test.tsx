import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import SummaryDialog from '../../src/components/SummaryDialog';
import ToastRow from '../../src/components/ToastRow';
import DocumentCard from '../../src/components/corpus/DocumentCard';

describe('pass 15 features', () => {
  it('a toast offers its action and goes once it is used', async () => {
    const run = vi.fn();
    const onDismiss = vi.fn();
    render(
      <ToastRow
        toasts={[{ id: 't', title: 'Deleted “Plans”', tone: 'info', action: { label: 'Undo', run } }]}
        onDismiss={onDismiss}
      />,
    );
    await userEvent.click(screen.getByTestId('toast-action'));
    expect(run).toHaveBeenCalledOnce();
    expect(onDismiss).toHaveBeenCalledWith('t');
  });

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

  it('a duplicate document can keep itself and delete the copies', async () => {
    const onDeleteDuplicates = vi.fn().mockResolvedValue(undefined);
    render(
      <DocumentCard
        card={{
          key: 'doc:a.md',
          filename: 'a.md',
          status: 'indexed',
          detail: '1 chunk',
          pct: 100,
          tags: [],
          sameAs: ['copy.md'],
        }}
        readOnly={false}
        confirming={false}
        deleting={false}
        selectable={false}
        selected={false}
        onToggleSelect={vi.fn()}
        onAskDelete={vi.fn()}
        onCancelDelete={vi.fn()}
        onConfirmDelete={vi.fn()}
        onDeleteDuplicates={onDeleteDuplicates}
      />,
    );
    await userEvent.click(screen.getByTestId('corpus-keep-this'));
    await userEvent.click(screen.getByTestId('corpus-keep-this-confirm'));
    expect(onDeleteDuplicates).toHaveBeenCalledWith(['copy.md']);
  });
});
