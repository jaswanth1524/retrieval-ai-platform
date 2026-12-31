import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import BatchDialog from '../../src/components/BatchDialog';
import SummaryDialog from '../../src/components/SummaryDialog';
import VerifyDialog from '../../src/components/VerifyDialog';
import ExtractionDialog from '../../src/components/corpus/ExtractionDialog';

/* What was typed in a dialog is there when it is opened again. */

afterEach(() => vi.restoreAllMocks());

const type = (testId: string, value: string) => fireEvent.change(screen.getByTestId(testId), { target: { value } });

/** Opens ``dialog``, types in it, closes it by ``close`` and opens it again. */
async function reopened(dialog: (onClose: () => void) => ReactElement, fill: () => void, close: () => unknown) {
  const onClose = vi.fn();
  const first = render(dialog(onClose));
  fill();
  await close();
  expect(onClose).toHaveBeenCalledTimes(1);
  first.unmount();
  render(dialog(onClose));
}
const escape = () => userEvent.keyboard('{Escape}');
const outside = () => fireEvent.mouseDown(document.querySelector('.summary-dialog__backdrop')!);

describe.each([
  ['Escape', escape],
  ['a click outside', outside],
])('closed by %s', (way, close) => {
  it('a batch keeps its questions', async () => {
    const workspace = `batch ${way}`;
    await reopened(
      (onClose) => <BatchDialog onClose={onClose} workspace={workspace} />,
      () => type('batch-questions', 'One?\nTwo?'),
      close,
    );
    expect(screen.getByTestId('batch-questions')).toHaveValue('One?\nTwo?');
  });

  it('an extraction keeps its fields', async () => {
    const workspace = `extraction ${way}`;
    await reopened(
      (onClose) => <ExtractionDialog filenames={['a.pdf']} onClose={onClose} workspace={workspace} />,
      () => type('extraction-fields', 'value: the contract value'),
      close,
    );
    expect(screen.getByTestId('extraction-fields')).toHaveValue('value: the contract value');
  });

  it('a check keeps its text', async () => {
    const workspace = `verify ${way}`;
    await reopened(
      (onClose) => <VerifyDialog initialText="" onClose={onClose} onOpenSource={vi.fn()} workspace={workspace} />,
      () => type('verify-text', 'Leave is 25 days.'),
      close,
    );
    expect(screen.getByTestId('verify-text')).toHaveValue('Leave is 25 days.');
  });

  it('a summary keeps its focus and pages', async () => {
    const filenames = [`${way}.pdf`];
    await reopened(
      (onClose) => <SummaryDialog filenames={filenames} onRun={vi.fn()} onClose={onClose} />,
      () => {
        type('summary-focus-input', 'deadlines');
        type('summary-page-min', '3');
        type('summary-page-max', '9');
      },
      close,
    );
    expect(screen.getByTestId('summary-focus-input')).toHaveValue('deadlines');
    expect(screen.getByTestId('summary-page-min')).toHaveValue(3);
    expect(screen.getByTestId('summary-page-max')).toHaveValue(9);
  });
});

describe('what was kept', () => {
  it('stays in its workspace', () => {
    const first = render(<BatchDialog onClose={vi.fn()} workspace="legal" />);
    type('batch-questions', 'Which contracts end?');
    first.unmount();
    render(<BatchDialog onClose={vi.fn()} workspace="finance" />);
    expect(screen.getByTestId('batch-questions')).toHaveValue('');
  });

  it('gives way to the text a check is opened with, and comes back after', () => {
    const dialog = (text: string) => (
      <VerifyDialog initialText={text} onClose={vi.fn()} onOpenSource={vi.fn()} workspace="w" />
    );
    const typed = render(dialog(''));
    type('verify-text', 'My draft.');
    typed.unmount();
    const selected = render(dialog('A selected sentence.'));
    expect(screen.getByTestId('verify-text')).toHaveValue('A selected sentence.');
    selected.unmount();
    render(dialog(''));
    expect(screen.getByTestId('verify-text')).toHaveValue('My draft.');
  });

  it('is for the same documents, and gone once the summary runs or is cancelled', async () => {
    const onRun = vi.fn();
    const dialog = (filename: string) => <SummaryDialog filenames={[filename]} onRun={onRun} onClose={vi.fn()} />;
    const first = render(dialog('kept.pdf'));
    type('summary-focus-input', 'deadlines');
    first.unmount();
    const other = render(dialog('other.pdf'));
    expect(screen.getByTestId('summary-focus-input')).toHaveValue('');
    other.unmount();

    const second = render(dialog('kept.pdf'));
    await userEvent.click(screen.getByTestId('summary-run'));
    expect(onRun).toHaveBeenCalledWith('deadlines');
    second.unmount();
    const third = render(dialog('kept.pdf'));
    expect(screen.getByTestId('summary-focus-input')).toHaveValue('');

    type('summary-focus-input', 'penalties');
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    third.unmount();
    render(dialog('kept.pdf'));
    expect(screen.getByTestId('summary-focus-input')).toHaveValue('');
  });

  it('is there when a batch could not be started, and gone with New batch', async () => {
    vi.spyOn(api, 'startBatch').mockRejectedValueOnce(new Error('down'));
    const first = render(<BatchDialog onClose={vi.fn()} workspace="start" />);
    type('batch-questions', 'One?');
    fireEvent.click(screen.getByTestId('batch-start'));
    await screen.findByRole('alert');
    first.unmount();
    vi.spyOn(api, 'batch').mockResolvedValue({
      batch_id: 'b',
      state: 'done',
      total: 1,
      done: 1,
      answers: [],
      created_at: 1,
    } as never);
    const second = render(<BatchDialog onClose={vi.fn()} workspace="start" />);
    expect(screen.getByTestId('batch-questions')).toHaveValue('One?');
    second.unmount();
    const third = render(<BatchDialog onClose={vi.fn()} workspace="start" resumeBatchId="b" />);
    await waitFor(() => fireEvent.click(screen.getByTestId('batch-new')));
    third.unmount();
    render(<BatchDialog onClose={vi.fn()} workspace="start" />);
    expect(screen.getByTestId('batch-questions')).toHaveValue('');
  });
});
