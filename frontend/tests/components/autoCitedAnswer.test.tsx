import { act, render, renderHook, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { QuestionStreamHandlers } from '../../src/api/client';
import ChatThread from '../../src/components/ChatThread';
import { sanitizeTurn } from '../../src/hooks/chatPersistence';
import { useChat } from '../../src/hooks/useChat';
import type { TimingsResponse } from '../../src/api/types';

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

afterEach(() => {
  askMock.mockReset();
  localStorage.clear();
});

describe('auto-cited answers', () => {
  it('are flagged from the done frame, kept on reload, and explained', async () => {
    askMock.mockImplementation(async (_q, _p, _o, _f, _h, handlers: QuestionStreamHandlers) => {
      handlers.onDone?.('Alpha [1].', [SOURCE], ZERO_TIMINGS, 't', false, {
        answerStatus: 'answered',
        autoCited: true,
      });
    });
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await result.current.ask('alpha?');
    });
    const answer = result.current.turns[1];
    expect(answer.autoCited).toBe(true);
    expect(sanitizeTurn(JSON.parse(JSON.stringify(answer)))?.autoCited).toBe(true);
    render(<ChatThread turns={result.current.turns} pending={false} engineerMode={false} />);
    expect(screen.getByTestId('chat-message-auto-cited')).toBeInTheDocument();
    expect(screen.getByTestId('chat-message-notes')).toHaveTextContent('added by matching');
  });
});
