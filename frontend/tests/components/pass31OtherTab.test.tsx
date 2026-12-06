import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import SearchPanel from '../../src/components/SearchPanel';
import { useOtherTabAnswers } from '../../src/hooks/useOtherTabAnswering';

const turn = (id: string, role: 'user' | 'assistant', stopped = false) => ({
  id,
  role,
  content: role === 'user' ? 'Question?' : 'Half an',
  timestamp: 1,
  sources: [],
  timings: null,
  traceId: null,
  stopped,
});

describe('pass 31: the answer another tab is writing, by turn', () => {
  it('flags only the turn that tab is writing; a stopped last answer stays stopped', async () => {
    const { default: ChatThread } = await import('../../src/components/ChatThread');
    const turns = [turn('q1', 'user'), turn('a1', 'assistant', true), turn('q2', 'user'), turn('a2', 'assistant', true)];
    const { rerender } = render(
      <ChatThread
        turns={turns}
        pending={false}
        engineerMode={false}
        answeringElsewhere
        answeringElsewhereTurnIds={new Set(['a-other'])}
      />,
    );
    // The other tab's answer hasn't synced here yet: both stopped answers stay stopped.
    expect(screen.queryByTestId('chat-message-elsewhere')).toBeNull();
    expect(screen.getAllByTestId('chat-message-stopped')).toHaveLength(2);
    rerender(
      <ChatThread
        turns={turns}
        pending={false}
        engineerMode={false}
        answeringElsewhere
        answeringElsewhereTurnIds={new Set(['a1'])}
      />,
    );
    // Its snapshot is a1 (not the last answer): that one, and only it, is flagged.
    expect(screen.getAllByTestId('chat-message-elsewhere')).toHaveLength(1);
    expect(screen.getAllByTestId('chat-message-stopped')).toHaveLength(1);
  });

  it('hears the turn id another tab announces, and an older tab that names none', async () => {
    const { result } = renderHook(() => useOtherTabAnswers('c1', null));
    const channel = new BroadcastChannel('docrag-chat');
    act(() =>
      channel.postMessage({ type: 'answering', from: 'tab-b', conversationId: 'c1', turnId: 't9' }),
    );
    await waitFor(() => expect(result.current.answering).toBe(true));
    expect([...result.current.turnIds]).toEqual(['t9']);
    expect(result.current.unknownTurn).toBe(false);
    act(() => channel.postMessage({ type: 'answering', from: 'tab-c', conversationId: 'c1' }));
    await waitFor(() => expect(result.current.unknownTurn).toBe(true));
    act(() => {
      channel.postMessage({ type: 'answering', from: 'tab-b', conversationId: null });
      channel.postMessage({ type: 'answering', from: 'tab-c', conversationId: 'c2' });
    });
    await waitFor(() => expect(result.current.answering).toBe(false));
    channel.close();
  });

  it('tells the other tabs the turn it is writing', async () => {
    const heard: unknown[] = [];
    const channel = new BroadcastChannel('docrag-chat');
    channel.onmessage = (event) => heard.push(event.data);
    const { unmount } = renderHook(() => useOtherTabAnswers(null, 'c1', 'a7'));
    await waitFor(() =>
      expect(heard).toContainEqual(expect.objectContaining({ conversationId: 'c1', turnId: 'a7' })),
    );
    unmount();
    await waitFor(() =>
      expect(heard).toContainEqual(expect.objectContaining({ conversationId: null })),
    );
    channel.close();
  });
});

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
