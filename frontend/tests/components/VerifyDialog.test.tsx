import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { VerifyResponse } from '../../src/api/types';
import VerifyDialog from '../../src/components/VerifyDialog';

afterEach(() => vi.restoreAllMocks());

describe('check text against the documents', () => {
  it('shows each sentence with the passage to read, and opens it', async () => {
    vi.spyOn(api, 'verifyText').mockResolvedValue({
      sentences: [
        {
          sentence: 'Staff get 28 days.',
          status: 'supported',
          filename: 'leave.md',
          page: 1,
          chunk_id: 'c1',
          quote: 'twenty-eight days',
        },
        { sentence: 'Staff work from the moon.', status: 'unsupported' },
      ],
    });
    const open = vi.fn();
    render(<VerifyDialog initialText="Staff get 28 days. Staff work from the moon." onClose={() => undefined} onOpenSource={open} />);
    await userEvent.click(screen.getByTestId('verify-run'));
    const rows = await screen.findAllByTestId('verify-sentence');
    expect(rows[0]).toHaveTextContent('Supported');
    expect(rows[1]).toHaveTextContent('Not found');
    await userEvent.click(screen.getByTestId('verify-source'));
    expect(open).toHaveBeenCalledWith('leave.md', 'c1', ['twenty-eight days']);
  });
});

describe('verdicts on edited text', () => {
  it('clears the verdicts once the text is edited', async () => {
    vi.spyOn(api, 'verifyText').mockResolvedValue({
      sentences: [{ sentence: 'Leave is 28 days.', status: 'unsupported' }],
      more: false,
    } as never);
    render(<VerifyDialog initialText="Leave is 28 days." onClose={vi.fn()} onOpenSource={vi.fn()} />);
    await userEvent.click(screen.getByTestId('verify-run'));
    expect(await screen.findByTestId('verify-sentence')).toBeInTheDocument();
    await userEvent.type(screen.getByTestId('verify-text'), ' More.');
    expect(screen.queryByTestId('verify-sentence')).not.toBeInTheDocument();
  });
});

const verdicts: VerifyResponse = {
  sentences: [
    { sentence: 'Leave is 25 days.', status: 'supported', filename: 'a.md', chunk_id: 'c1', page: 1 },
    { sentence: 'Pets are free.', status: 'unsupported' },
  ],
  more: false,
  empty_scope: false,
} as unknown as VerifyResponse;

describe('verify dialog', () => {
  it('drops the verdicts of a check still running when the text is edited', async () => {
    let finish: (value: VerifyResponse) => void = () => {};
    vi.spyOn(api, 'verifyText').mockImplementation(
      (_text, _files, signal) =>
        new Promise((resolve, reject) => {
          finish = resolve;
          signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
        }),
    );
    render(<VerifyDialog initialText="Leave is 25 days." onClose={vi.fn()} onOpenSource={vi.fn()} />);
    await userEvent.click(screen.getByRole('button', { name: /check/i }));
    await userEvent.type(screen.getByTestId('verify-text'), ' More.');
    finish(verdicts);
    await Promise.resolve();
    expect(screen.queryByTestId('verify-results')).not.toBeInTheDocument();
  });

  it('announces a summary, not every sentence', async () => {
    vi.spyOn(api, 'verifyText').mockResolvedValue(verdicts);
    render(<VerifyDialog initialText="Leave is 25 days. Pets are free." onClose={vi.fn()} onOpenSource={vi.fn()} />);
    await userEvent.click(screen.getByRole('button', { name: /check/i }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('2 sentences checked, 1 not found.'));
    expect(screen.getByRole('status')).not.toHaveTextContent('Pets are free');
  });

  it('keeps the dialog open on an Escape that ends an input method’s composition', () => {
    const onClose = vi.fn();
    render(<VerifyDialog initialText="" onClose={onClose} onOpenSource={vi.fn()} />);
    fireEvent.keyDown(document, { key: 'Escape', isComposing: true });
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalled();
  });
});

describe('the summary it announces', () => {
  it('"Check text" announces numbers that differ', async () => {
    vi.spyOn(api, 'verifyText').mockResolvedValue({
      sentences: [
        { sentence: 'Staff get 30 days.', status: 'numbers_differ' },
        { sentence: 'Lunch is free.', status: 'unsupported' },
      ],
    } as never);
    render(<VerifyDialog initialText="Staff get 30 days." onClose={vi.fn()} onOpenSource={vi.fn()} />);
    await userEvent.click(screen.getByTestId('verify-run'));
    expect(
      await screen.findByText('2 sentences checked, 1 not found, 1 with numbers that differ.'),
    ).toBeInTheDocument();
  });
});
