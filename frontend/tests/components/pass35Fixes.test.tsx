import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import BatchDialog from '../../src/components/BatchDialog';
import CommandPalette from '../../src/components/CommandPalette';
import type { Command } from '../../src/components/CommandPalette';
import { useWorkspaces } from '../../src/hooks/useWorkspaces';
import { createLimiter } from '../../src/utils/pool';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('pass 35: upload limiter', () => {
  it('never runs more than its limit, even when a run starts as a slot is handed on', async () => {
    const limiter = createLimiter(1);
    let running = 0;
    let most = 0;
    const releases: Array<() => void> = [];
    const task = () =>
      new Promise<void>((resolve) => {
        running += 1;
        most = Math.max(most, running);
        releases.push(() => {
          running -= 1;
          resolve();
        });
      });
    const first = limiter.run(task);
    const second = limiter.run(task);
    await Promise.resolve();
    releases.shift()?.();
    // Started in the same tick the first one's slot went to the second.
    const third = limiter.run(task);
    await waitFor(() => expect(releases).toHaveLength(1));
    releases.shift()?.();
    await waitFor(() => expect(releases).toHaveLength(1));
    releases.shift()?.();
    await Promise.all([first, second, third]);
    expect(most).toBe(1);
  });
});

describe('pass 35: batch dialog', () => {
  it('starts, reads and stops the batch in the workspace it was opened in', async () => {
    const start = vi.spyOn(api, 'startBatch').mockResolvedValue({ batch_id: 'b2', total: 1 });
    const poll = vi.spyOn(api, 'batch').mockResolvedValue({
      batch_id: 'b2',
      state: 'running',
      total: 1,
      done: 0,
      created_at: 1,
      answers: [],
    });
    render(<BatchDialog onClose={vi.fn()} workspace="team" />);
    await userEvent.type(screen.getByTestId('batch-questions'), 'a?');
    await userEvent.click(screen.getByTestId('batch-start'));
    expect(start).toHaveBeenCalledWith(['a?'], undefined, 'team');
    await waitFor(() => expect(poll).toHaveBeenCalledWith('b2', undefined, 'team'), {
      timeout: 4000,
    });
  });
});

describe('pass 35: command palette', () => {
  it('moves the highlight off a command that becomes disabled', async () => {
    const commands: Command[] = [
      { id: 'a', glyph: '·', label: 'Alpha', run: vi.fn() },
      { id: 'b', glyph: '·', label: 'Beta', run: vi.fn() },
    ];
    const { rerender } = render(<CommandPalette commands={commands} onClose={vi.fn()} />);
    const changed = [{ ...commands[0], disabled: true }, commands[1]];
    rerender(<CommandPalette commands={changed} onClose={vi.fn()} />);
    await userEvent.keyboard('{Enter}');
    expect(commands[1].run).toHaveBeenCalled();
    expect(commands[0].run).not.toHaveBeenCalled();
  });

  it('says how many commands match the search', async () => {
    render(
      <CommandPalette
        commands={[{ id: 'a', glyph: '·', label: 'Alpha', run: vi.fn() }]}
        onClose={vi.fn()}
      />,
    );
    await userEvent.type(screen.getByTestId('palette-input'), 'alp');
    expect(screen.getByText('1 command')).toBeInTheDocument();
  });
});

describe('pass 35: workspace list', () => {
  it('reads the list again after a failed first read', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const list = vi
      .spyOn(api, 'listWorkspaces')
      .mockRejectedValueOnce(new Error('blip'))
      .mockResolvedValue({ enabled: true, workspaces: ['team'] } as never);
    const { result } = renderHook(() =>
      useWorkspaces({
        enabled: true,
        apiStatus: 'ok',
        conversationWorkspace: undefined,
        activeConversationId: null,
        newConversation: vi.fn(),
        relistCorpus: vi.fn(),
        noteAuthFailure: vi.fn(() => false),
        pushToast: vi.fn(),
        onSwitched: vi.fn(),
      } as never),
    );
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    await waitFor(() => expect(result.current.workspaces).toEqual(['team']));
  });
});
