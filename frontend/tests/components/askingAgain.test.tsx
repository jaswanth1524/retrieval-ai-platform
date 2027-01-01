import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import { api } from '../../src/api/client';
import type { QuestionStreamHandlers } from '../../src/api/client';
import { withCurrentScope } from '../../src/hooks/useAskActions';
import { useChat } from '../../src/hooks/useChat';

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return { ...actual, api: { ...actual.api, askQuestionStream: vi.fn() } };
});

// jsdom has no IntersectionObserver, so the lazy mounts fell back to mounting everything
// and no test ran them: a stub whose observers the test triggers by hand.
const observers: { callback: IntersectionObserverCallback; options?: IntersectionObserverInit }[] = [];
class StubObserver {
  private entry: { callback: IntersectionObserverCallback; options?: IntersectionObserverInit };
  constructor(callback: IntersectionObserverCallback, options?: IntersectionObserverInit) {
    this.entry = { callback, options };
  }
  observe() {
    observers.push(this.entry);
  }
  disconnect() {
    const index = observers.indexOf(this.entry);
    if (index !== -1) observers.splice(index, 1);
  }
  unobserve() {}
  takeRecords() {
    return [];
  }
}

beforeEach(() => {
  observers.length = 0;
  vi.stubGlobal('IntersectionObserver', StubObserver);
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('an edited question asked without a passage', () => {
  it('searches the scope as it is now, not the page range it was asked with', async () => {
    const stream = vi.mocked(api.askQuestionStream);
    stream.mockImplementation(async (_q, _p, _o, _f, _h, handlers: QuestionStreamHandlers) => {
      handlers.onSources?.([], null);
      handlers.onDone?.('Answer.', [], null as never, null, false);
    });
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await result.current.ask('Q', undefined, undefined, undefined, {
        narrowing: { exclude_chunk_ids: ['c1'], page_min: 1, page_max: 5 },
      });
    });
    await act(async () => {
      await result.current.editAndResend(result.current.turns[0].id, 'Q, edited', undefined, undefined, undefined, {
        narrowing: { page_min: 10, page_max: 20 },
      });
    });
    expect(stream.mock.calls[1]?.[7]?.narrowing).toEqual({
      exclude_chunk_ids: ['c1'],
      page_min: 10,
      page_max: 20,
    });
  });
});

const question = (content: string): ChatTurn => ({
  id: 'q1',
  role: 'user',
  content,
  sources: [],
  timestamp: Date.now(),
  timings: null,
  traceId: null,
});

describe('a question edited or asked again', () => {
  it('a question asked again takes the current scope page range, keeping its own narrowing', () => {
    const own = { page_min: 3, page_max: 5, exclude_chunk_ids: ['c1'], section: 'Leave' };
    expect(withCurrentScope(own, undefined)).toEqual({ exclude_chunk_ids: ['c1'], section: 'Leave' });
    expect(withCurrentScope(own, { page_min: 9 })).toEqual({
      exclude_chunk_ids: ['c1'],
      section: 'Leave',
      page_min: 9,
    });
    expect(withCurrentScope({ page_min: 3 }, undefined)).toBeUndefined();
    expect(withCurrentScope(undefined, { page_max: 2 })).toEqual({ page_max: 2 });
  });

  it('Enter in the edit box while an answer streams keeps the edit', async () => {
    const onEditQuestion = vi.fn();
    const turn = question('Old?');
    const { rerender } = render(
      <ChatMessage turn={turn} engineerMode={false} onEditQuestion={onEditQuestion} />,
    );
    fireEvent.click(screen.getByTestId('chat-message-edit'));
    // An answer starts (a follow-up chip, say) while the editor is open.
    rerender(<ChatMessage turn={turn} engineerMode={false} busy onEditQuestion={onEditQuestion} />);
    await userEvent.type(screen.getByTestId('chat-message-edit-input'), ' and new');
    await userEvent.keyboard('{Enter}');

    expect(onEditQuestion).not.toHaveBeenCalled();
    expect(screen.getByTestId('chat-message-edit-input')).toHaveValue('Old? and new');
    expect(screen.getByTestId('chat-message-edit-busy')).toBeInTheDocument();
  });
});
