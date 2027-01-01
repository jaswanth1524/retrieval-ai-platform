import { act, render, renderHook, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { QuestionStreamHandlers } from '../../src/api/client';
import ChatThread from '../../src/components/ChatThread';
import type { ChatTurn } from '../../src/components/ChatMessage';
import StreamingSkeleton from '../../src/components/StreamingSkeleton';
import { useChat } from '../../src/hooks/useChat';
import type { TimingsResponse } from '../../src/api/types';
import { formatElapsed } from '../../src/utils/elapsed';

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return {
    ...actual,
    api: { ...actual.api, askQuestionStream: vi.fn(), searchPassages: vi.fn() },
  };
});

const askMock = vi.mocked(api.askQuestionStream);

const ZERO_TIMINGS: TimingsResponse = {
  embed_ms: 0,
  search_ms: 0,
  rerank_ms: 0,
  generate_ms: 0,
  total_ms: 0,
  condense_ms: 0,
};

const SOURCE = {
  source_number: 1,
  filename: 'a.md',
  page: 1,
  section: 'Intro',
  chunk_id: 'c1',
  text: 'alpha',
};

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

afterEach(() => {
  askMock.mockReset();
  localStorage.clear();
  vi.useRealTimers();
});

describe('waiting for a local model', () => {
  it('shows how long the question has waited, and the reading estimate', () => {
    vi.useFakeTimers();
    const now = Date.now();
    render(<StreamingSkeleton stage="reading the passages…" startedAt={now - 42_000} etaMs={65_000} />);
    expect(screen.getByTestId('streaming-elapsed')).toHaveTextContent('0:42 · reading takes about 1:05');
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByTestId('streaming-elapsed')).toHaveTextContent('0:45');
    expect(formatElapsed(125_000)).toBe('2:05');
  });

  it('tracks the stage timing and the reading estimate through a stream', async () => {
    let release!: () => void;
    askMock.mockImplementation((_q, _p, _o, _f, _h, handlers: QuestionStreamHandlers) => {
      handlers.onStage?.('searching');
      handlers.onSources?.([SOURCE], 't');
      handlers.onStage?.('reading', undefined, { promptTokens: 4000, etaMs: 50_000 });
      return new Promise<void>((resolve) => {
        release = () => {
          handlers.onDelta?.('Alpha [1].');
          handlers.onDone?.('Alpha [1].', [SOURCE], ZERO_TIMINGS, 't', false, { answerStatus: 'answered' });
          resolve();
        };
      });
    });
    const { result } = renderHook(() => useChat());
    let asked!: Promise<void>;
    act(() => {
      asked = result.current.ask('alpha?');
    });
    expect(result.current.stage).toBe('reading the passages…');
    expect(result.current.stageTiming?.etaMs).toBe(50_000);
    expect(result.current.stageTiming?.askedAt).toBeLessThanOrEqual(Date.now());
    await act(async () => {
      release();
      await asked;
    });
    expect(result.current.stageTiming).toBeNull();
  });

  it('says what happens after the text has started (checking citations)', () => {
    const turns = [turn({ id: 'q1' }), turn({ id: 'a1', role: 'assistant', content: 'Alpha.' })];
    const { rerender } = render(
      <ChatThread turns={turns} pending stage="checking citations…" engineerMode={false} />,
    );
    expect(screen.getByTestId('chat-message-stage')).toHaveTextContent('checking citations…');
    expect(screen.getByTestId('chat-status')).toHaveTextContent('checking citations…');
    rerender(<ChatThread turns={turns} pending stage="generating answer…" engineerMode={false} />);
    expect(screen.queryByTestId('chat-message-stage')).toBeNull();
    expect(screen.getByTestId('chat-status')).toHaveTextContent('Answer streaming.');
  });
});
