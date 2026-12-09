import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import { cancelledError, networkError } from '../../src/api/errors';
import type { VerifyResponse } from '../../src/api/types';
import VerifyDialog from '../../src/components/VerifyDialog';
import { shortcutKey } from '../../src/hooks/useCommands';
import { dropReasonLabel } from '../../src/utils/dropReasons';

afterEach(() => {
  vi.restoreAllMocks();
});

const verdicts: VerifyResponse = {
  sentences: [
    { sentence: 'Leave is 25 days.', status: 'supported', filename: 'a.md', chunk_id: 'c1', page: 1 },
    { sentence: 'Pets are free.', status: 'unsupported' },
  ],
  more: false,
  empty_scope: false,
} as unknown as VerifyResponse;

describe('pass 36: verify dialog', () => {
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

describe('pass 36: wording and labels', () => {
  it('says plainly why a request got no answer', () => {
    expect(networkError('Failed to fetch').message).toMatch(/^Lost the connection to the server/);
    expect(networkError('Failed to fetch').reason).toBe('Failed to fetch');
    expect(cancelledError(undefined).message).toBe('The server stopped responding.');
    const stopped = new AbortController();
    stopped.abort();
    expect(cancelledError(stopped.signal).message).toBe('The request was cancelled.');
  });

  it('reads a shortcut’s physical key on a non-Latin layout', () => {
    expect(shortcutKey({ key: 'л', code: 'KeyK' })).toBe('K');
    expect(shortcutKey({ key: 'k', code: 'KeyK' })).toBe('K');
    expect(shortcutKey({ key: 'Enter', code: 'Enter' })).toBe('Enter');
  });

  it('names a drop reason in words, a new one too', () => {
    expect(dropReasonLabel('relative_cut')).toBe('far below the best');
    expect(dropReasonLabel('some_new_reason')).toBe('some new reason');
  });
});
