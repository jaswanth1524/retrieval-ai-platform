import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import SearchPanel from '../../src/components/SearchPanel';

describe('pass 31: search in the order an answer reads', () => {
  it('asks for order "answer" only while the box is ticked', async () => {
    const search = vi
      .spyOn(api, 'searchPassages')
      .mockResolvedValue({ results: [], timings: {}, weak_matches: false } as never);
    render(
      <SearchPanel
        filenames={[]}
        tags={[]}
        resetKey={0}
        onOpenSource={vi.fn()}
        onAuthFailure={() => false}
      />,
    );
    await userEvent.type(screen.getByTestId('search-input'), 'membership price');
    await userEvent.click(screen.getByTestId('search-submit'));
    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    expect(search.mock.calls[0][0]).not.toHaveProperty('order');
    await userEvent.click(screen.getByTestId('search-answer-order'));
    await userEvent.click(screen.getByTestId('search-submit'));
    await waitFor(() => expect(search).toHaveBeenCalledTimes(2));
    expect(search.mock.calls[1][0]).toMatchObject({ order: 'answer' });
    vi.restoreAllMocks();
  });
});
