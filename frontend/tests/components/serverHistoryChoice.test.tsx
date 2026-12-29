import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ServerHistoryChoice from '../../src/components/settings/ServerHistoryChoice';
import type { ServerHistory } from '../../src/hooks/useServerHistory';

const history = (over: Partial<ServerHistory>): ServerHistory => ({
  question: null,
  choice: null,
  shared: false,
  owner: null,
  syncedAt: null,
  problem: null,
  choose: vi.fn(),
  ...over,
});

describe('ServerHistoryChoice', () => {
  it('takes no choice until the server has said whose history it is', () => {
    // A choice made before that was dropped without a word.
    const { rerender } = render(<ServerHistoryChoice history={history({})} />);
    for (const radio of screen.getAllByRole('radio')) expect(radio).toBeDisabled();
    expect(screen.getByText(/Asking the server/)).toBeInTheDocument();
    expect(screen.queryByText(/your key/)).not.toBeInTheDocument();

    const known = history({ shared: true, owner: 'open' });
    rerender(<ServerHistoryChoice history={known} />);
    expect(screen.getByText(/Everyone who uses this server/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('server-history-off'));
    expect(known.choose).toHaveBeenCalledWith('off');
  });
});
