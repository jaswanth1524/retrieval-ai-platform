import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import ViewerOutline from '../../src/components/ViewerOutline';

afterEach(() => vi.restoreAllMocks());

describe('viewer contents', () => {
  it('lists sections and goes to the page asked for', async () => {
    const { vi } = await import('vitest');
    const { api } = await import('../../src/api/client');
    const { default: ViewerOutline } = await import('../../src/components/ViewerOutline');
    vi.spyOn(api, 'documentOutline').mockResolvedValue({
      filename: 'h.pdf',
      total_chunks: 9,
      sections: [
        { section: 'Leave', page: 1, chunk_id: 'c1' },
        { section: 'Travel', page: 4, chunk_id: 'c5' },
      ],
      pages: [
        { section: 'Leave', page: 1, chunk_id: 'c1' },
        { section: 'Leave', page: 2, chunk_id: 'c3' },
        { section: 'Travel', page: 4, chunk_id: 'c5' },
      ],
    });
    const onGoTo = vi.fn();
    render(<ViewerOutline filename="h.pdf" onGoTo={onGoTo} />);
    await userEvent.click(await screen.findByText('Travel'));
    expect(onGoTo).toHaveBeenLastCalledWith('c5');
    // Page 3 has no passage of its own: the one running onto it (page 2's).
    await userEvent.type(screen.getByTestId('viewer-goto-page'), '3');
    await userEvent.click(screen.getByTestId('viewer-goto-submit'));
    expect(onGoTo).toHaveBeenLastCalledWith('c3');
    vi.restoreAllMocks();
  });
});

describe('contents of a document from another workspace', () => {
  it('reads the outline in the viewer’s workspace', async () => {
    const outline = vi.spyOn(api, 'documentOutline').mockResolvedValue({
      filename: 'a.pdf',
      sections: [],
      pages: [{ page: 1, chunk_id: 'c1' }],
      truncated: false,
    } as never);
    render(<ViewerOutline filename="a.pdf" workspace="team" onGoTo={vi.fn()} />);
    await waitFor(() => expect(outline).toHaveBeenCalledWith('a.pdf', expect.any(AbortSignal), 'team'));
  });
});
