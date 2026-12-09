import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import CollectedPanel from '../../src/components/CollectedPanel';
import OriginalPane from '../../src/components/viewer/OriginalPane';
import { ApiClientError, cancelledError, networkError } from '../../src/api/errors';
import { readSseStream } from '../../src/api/sse';
import type { BasketPassage } from '../../src/utils/collected';

const passage: BasketPassage = {
  chunkId: 'a',
  filename: 'guide.pdf',
  page: 3,
  section: 'Setup',
  snippet: 'text of a',
  workspace: '',
  addedAt: 1,
};

function panel(askDisabled: boolean, onAskAbout = vi.fn()) {
  return (
    <CollectedPanel
      quotes={[]}
      basket={[passage]}
      workspace=""
      onOpenPassage={vi.fn()}
      onRemoveQuote={vi.fn()}
      onRemovePassages={vi.fn()}
      onClearBasket={vi.fn()}
      onAskAbout={onAskAbout}
      onScopeTo={vi.fn()}
      askDisabled={askDisabled}
    />
  );
}

describe('pass 33 frontend fixes', () => {
  it('keeps a basket question while an answer is on its way, and sends it after', async () => {
    const onAskAbout = vi.fn();
    const { rerender } = render(panel(true, onAskAbout));
    await userEvent.type(screen.getByTestId('basket-question'), 'What changed?{Enter}');
    expect(onAskAbout).not.toHaveBeenCalled();
    expect(screen.getByTestId('basket-ask')).toBeDisabled();
    expect(screen.getByTestId('basket-question')).toHaveValue('What changed?');
    rerender(panel(false, onAskAbout));
    await userEvent.click(screen.getByTestId('basket-ask'));
    expect(onAskAbout).toHaveBeenCalledWith('What changed?', ['a']);
  });

  it('keeps the PDF preview out of the Tab order', () => {
    render(<OriginalPane filename="guide.pdf" page={2} original={{ url: 'blob:x', error: null }} />);
    expect(screen.getByTestId('viewer-original-frame')).toHaveAttribute('tabindex', '-1');
  });

  it('says whether a request timed out, was cancelled or never reached the server', () => {
    const stopped = new AbortController();
    stopped.abort();
    expect(cancelledError(stopped.signal).kind).toBe('aborted');
    expect(cancelledError(new AbortController().signal).kind).toBe('timeout');
    expect(cancelledError(undefined).kind).toBe('timeout');
    expect(networkError('offline').kind).toBe('network');
    expect(networkError('offline').reason).toBe('offline');
    expect(networkError('offline').message).not.toContain('offline');
    expect(new ApiClientError('Not found', 404).kind).toBeUndefined();
  });

  it('reports a broken stream frame in words, not the JSON parser’s', async () => {
    const body = 'data: {"type":"delta","text":"a"}\n\ndata: {broken\n\n';
    const events: unknown[] = [];
    await expect(readSseStream(new Response(body), (event) => events.push(event))).rejects.toThrow(
      'The server sent a broken part of the answer; ask again.',
    );
    expect(events).toHaveLength(1);
  });
});

describe('pass 33: keys inside the PDF preview', () => {
  it('says when the PDF holds the keys, and gives them back', async () => {
    const { act } = await import('@testing-library/react');
    render(<OriginalPane filename="guide.pdf" page={2} original={{ url: 'blob:x', error: null }} />);
    const frame = screen.getByTestId('viewer-original-frame');
    await act(async () => {
      frame.focus();
      window.dispatchEvent(new Event('blur'));
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    expect(screen.getByTestId('viewer-pdf-keys')).toHaveTextContent('Keys go to the PDF now');
    await userEvent.click(screen.getByRole('button', { name: 'Back to the viewer' }));
    expect(screen.queryByTestId('viewer-pdf-keys')).not.toBeInTheDocument();
  });
});
