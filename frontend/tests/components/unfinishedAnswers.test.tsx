import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import ChatThread from '../../src/components/ChatThread';
import { answeredTurn } from '../../src/hooks/useChat';
import { sanitizeTurn } from '../../src/hooks/chat/sanitize';

const cutOff = (extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id: 'a1',
  role: 'assistant',
  content: 'Staff take annual leave of 28 days [1] after',
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: 't2',
  truncated: true,
  ...extra,
});

describe('a Continue that added nothing', () => {
  it('is marked from the done frame, and a later Continue that adds text clears it', () => {
    const stalled = answeredTurn(cutOff(), 'same text', [], null, 't3', false, {
      truncated: true,
      nothingAdded: true,
    });
    expect(stalled.continueAddedNothing).toBe(true);
    const plain = answeredTurn(cutOff(), 'more text', [], null, 't4', false, { truncated: true });
    expect(plain.continueAddedNothing).toBeUndefined();
  });

  it('is not offered Continue again, and says why', () => {
    const onContinue = vi.fn();
    const { rerender } = render(
      <ChatMessage
        turn={cutOff()}
        engineerMode={false}
        regenerateQuestion="Leave?"
        onRetry={vi.fn()}
        onContinue={onContinue}
      />,
    );
    expect(screen.getByTestId('chat-message-continue')).toBeInTheDocument();
    rerender(
      <ChatMessage
        turn={cutOff({ continueAddedNothing: true })}
        engineerMode={false}
        regenerateQuestion="Leave?"
        onRetry={vi.fn()}
        onContinue={onContinue}
      />,
    );
    expect(screen.queryByTestId('chat-message-continue')).not.toBeInTheDocument();
    expect(screen.getByText(/Continuing added nothing/)).toBeInTheDocument();
  });

  it('is kept across a reload', () => {
    expect(sanitizeTurn(cutOff({ continueAddedNothing: true }))?.continueAddedNothing).toBe(true);
  });
});

const answer = (id: string, extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id,
  role: 'assistant',
  content: 'Ten days.',
  sources: [],
  timestamp: Date.now(),
  timings: null,
  traceId: null,
  uncited: true,
  ...extra,
});

describe('cut-off answers', () => {
  it('offers Continue on a cut-off answer with a trace, and notes a cut prompt', async () => {
    const { default: ChatMessage } = await import('../../src/components/ChatMessage');
    const { vi } = await import('vitest');
    const onContinue = vi.fn();
    const { rerender } = render(
      <ChatMessage
        turn={answer('a1', { uncited: false, content: 'Alpha is', traceId: 't1', truncated: true, promptCut: true })}
        engineerMode={false}
        regenerateQuestion="What is alpha?"
        onRetry={vi.fn()}
        onContinue={onContinue}
      />,
    );
    await userEvent.click(screen.getByTestId('chat-message-continue'));
    expect(onContinue).toHaveBeenCalledWith('What is alpha?', undefined, 't1', 'a1');
    expect(screen.getByText(/read only part of what it was sent/)).toBeInTheDocument();

    rerender(
      <ChatMessage
        turn={answer('a1', { uncited: false, content: 'Alpha is', traceId: 't1' })}
        engineerMode={false}
        regenerateQuestion="What is alpha?"
        onRetry={vi.fn()}
        onContinue={onContinue}
      />,
    );
    expect(screen.queryByTestId('chat-message-continue')).not.toBeInTheDocument();
  });

  it('asks /questions/continue with the trace id when continuing', async () => {
    const { vi } = await import('vitest');
    const { api } = await import('../../src/api/client');
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('data: {"type":"done","answer":"Alpha is beta.","sources":[],"timings":{"embed_ms":0,"search_ms":0,"rerank_ms":0,"generate_ms":1,"total_ms":1,"condense_ms":0},"trace_id":"t2"}\n\n', {
        status: 200,
        headers: { 'content-type': 'text/event-stream' },
      }),
    );
    const done = vi.fn();
    await api.askQuestionStream('What is alpha?', undefined, undefined, undefined, undefined, { onSources: () => {}, onDelta: () => {}, onDone: done } as never, undefined, { continueFrom: 't1' });
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain('/questions/continue');
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ trace_id: 't1' });
    fetchMock.mockRestore();
  });
});

describe('continuing a stopped answer', () => {
  it('offers Continue on a stopped or broken-off answer with a trace', async () => {
    const { default: ChatMessage } = await import('../../src/components/ChatMessage');
    const onContinue = vi.fn();
    for (const flag of [{ stopped: true }, { incomplete: true }]) {
      const { unmount } = render(
        <ChatMessage
          turn={{
            id: 'a1',
            role: 'assistant',
            content: 'Alpha is',
            sources: [],
            timestamp: 1,
            timings: null,
            traceId: 't1',
            ...flag,
          }}
          engineerMode={false}
          regenerateQuestion="What is alpha?"
          onRetry={vi.fn()}
          onContinue={onContinue}
        />,
      );
      fireEvent.click(screen.getByTestId('chat-message-continue'));
      unmount();
    }
    expect(onContinue).toHaveBeenCalledTimes(2);
  });
});

function turn(overrides: Partial<ChatTurn>): ChatTurn {
  return {
    id: 't',
    role: 'user',
    content: 'q',
    sources: [],
    timestamp: 0,
    timings: null,
    traceId: null,
    ...overrides,
  };
}

describe('a question with no answer', () => {
  it('offers Ask again on a trailing question with no answer', async () => {
    const onRetry = vi.fn();
    render(
      <ChatThread
        turns={[turn({ id: 'q1', content: 'How long is leave?' })]}
        pending={false}
        engineerMode={false}
        onRetry={onRetry}
      />,
    );
    await userEvent.click(screen.getByTestId('chat-message-ask-again'));
    expect(onRetry).toHaveBeenCalledWith('How long is leave?');
  });

  it('does not offer it while the answer is still coming, or once answered', () => {
    const { rerender } = render(
      <ChatThread turns={[turn({ id: 'q1' })]} pending engineerMode={false} onRetry={vi.fn()} />,
    );
    expect(screen.queryByTestId('chat-message-ask-again')).toBeNull();
    rerender(
      <ChatThread
        turns={[turn({ id: 'q1' }), turn({ id: 'a1', role: 'assistant', content: 'Ten days.' })]}
        pending={false}
        engineerMode={false}
        onRetry={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('chat-message-ask-again')).toBeNull();
  });
});

describe('an answer being continued', () => {
  const turn = (id: string, role: 'user' | 'assistant', content: string): ChatTurn => ({
    id,
    role,
    content,
    sources: [],
    timestamp: 1,
    timings: null,
    traceId: null,
  });

  it('Continue shows no second answer on its way', () => {
    const turns = [turn('u1', 'user', 'Q'), turn('a1', 'assistant', 'Half an'), turn('u2', 'user', 'Next')];
    const thread = (streamingTurnId: string | null) => (
      <ChatThread turns={turns} pending engineerMode={false} streamingTurnId={streamingTurnId} />
    );
    const { rerender } = render(thread('a1'));
    expect(screen.queryByTestId('chat-pending')).toBeNull();
    rerender(thread(null));
    expect(screen.getByTestId('chat-pending')).toBeInTheDocument();
  });
});
