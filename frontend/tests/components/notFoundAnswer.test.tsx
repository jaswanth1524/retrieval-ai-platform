import { act, render, renderHook, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { QuestionStreamHandlers } from '../../src/api/client';
import ChatThread from '../../src/components/ChatThread';
import type { ChatTurn } from '../../src/components/ChatMessage';
import SearchPanel from '../../src/components/SearchPanel';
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
const searchMock = vi.mocked(api.searchPassages);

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
  searchMock.mockReset();
  localStorage.clear();
});

describe('a "not found" answer', () => {
  it('keeps the passages it read and records the scope it was asked in', async () => {
    askMock.mockImplementation(async (_q, _p, _o, _f, _h, handlers: QuestionStreamHandlers) => {
      handlers.onSources?.([SOURCE], 't');
      handlers.onDone?.(
        'The provided documents do not contain enough information.',
        [],
        ZERO_TIMINGS,
        't',
        false,
        { answerStatus: 'insufficient_context' },
      );
    });
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await result.current.ask('gym?', undefined, undefined, ['a.md']);
    });
    const answer = result.current.turns[1];
    expect(answer.notFound).toBe(true);
    expect(answer.scoped).toBe(true);
    expect(answer.contextSources).toEqual([{ ...SOURCE, text: '' }]);
    const saved = sanitizeTurn(JSON.parse(JSON.stringify(answer)));
    expect(saved?.contextSources).toHaveLength(1);
    expect(saved?.scoped).toBe(true);
  });

  it('explains itself and offers to ask everywhere or search the passages', async () => {
    const onAskEverywhere = vi.fn();
    const onSearchPassages = vi.fn();
    const onOpenSource = vi.fn();
    const turns = [
      turn({ id: 'q1', content: 'Can I expense a gym?' }),
      turn({
        id: 'a1',
        role: 'assistant',
        content: 'The provided documents do not contain enough information.',
        notFound: true,
        scoped: true,
        contextSources: [{ ...SOURCE, text: '' }],
      }),
    ];
    render(
      <ChatThread
        turns={turns}
        pending={false}
        engineerMode={false}
        onRetry={vi.fn()}
        onAskEverywhere={onAskEverywhere}
        onSearchPassages={onSearchPassages}
        onOpenSource={onOpenSource}
      />,
    );
    expect(screen.getByTestId('chat-message-not-found')).toHaveTextContent('not in the selected documents');
    expect(screen.getByTestId('chat-message-notes')).toHaveTextContent(
      'Nothing in the selected documents answers this.',
    );
    await userEvent.click(screen.getByTestId('chat-message-ask-everywhere'));
    expect(onAskEverywhere).toHaveBeenCalledWith('Can I expense a gym?');
    await userEvent.click(screen.getByTestId('chat-message-search-passages'));
    expect(onSearchPassages).toHaveBeenCalledWith('Can I expense a gym?');
    expect(screen.getByTestId('chat-message-closest')).toHaveTextContent('Passages it read (1)');
  });

  it('asked over everything, it offers no "ask across all documents"', () => {
    const turns = [
      turn({ id: 'q1', content: 'Gym?' }),
      turn({ id: 'a1', role: 'assistant', content: 'Not covered.', notFound: true }),
    ];
    render(
      <ChatThread
        turns={turns}
        pending={false}
        engineerMode={false}
        onRetry={vi.fn()}
        onAskEverywhere={vi.fn()}
        onSearchPassages={vi.fn()}
      />,
    );
    expect(screen.getByTestId('chat-message-not-found')).toHaveTextContent('not in your documents');
    expect(screen.queryByTestId('chat-message-ask-everywhere')).toBeNull();
    expect(screen.getByTestId('chat-message-search-passages')).toBeInTheDocument();
  });
});

describe('the inspector on a "not found" answer', () => {
  it('says why there are no sources', async () => {
    const { notFoundSourcesMessage } = await import('../../src/appHelpers');
    expect(notFoundSourcesMessage(turn({ role: 'assistant' }))).toBeUndefined();
    expect(
      notFoundSourcesMessage(
        turn({ role: 'assistant', notFound: true, contextSources: [SOURCE, { ...SOURCE, source_number: 2 }] }),
      ),
    ).toMatch(/read 2 passages and none answered/);
    expect(notFoundSourcesMessage(turn({ role: 'assistant', notFound: true, scoped: true }))).toMatch(
      /selected documents/,
    );
  });
});

describe('the passage search it offers', () => {
  it('runs a search asked for from elsewhere', async () => {
    searchMock.mockResolvedValue({ results: [], timings: { embed_ms: 0, search_ms: 0, rerank_ms: 0 } });
    const props = { filenames: [], tags: [], resetKey: 0, onOpenSource: vi.fn(), onAuthFailure: () => false };
    const { rerender } = render(<SearchPanel {...props} />);
    rerender(<SearchPanel {...props} request={{ query: 'gym membership', id: 1 }} />);
    expect(screen.getByTestId('search-input')).toHaveValue('gym membership');
    await vi.waitFor(() => expect(searchMock).toHaveBeenCalledTimes(1));
    expect(searchMock.mock.calls[0][0]).toEqual({ query: 'gym membership' });
  });
});
