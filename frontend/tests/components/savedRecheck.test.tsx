import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { RecheckResponse } from '../../src/api/types';
import type { ChatTurn } from '../../src/components/ChatMessage';
import SavedPanel from '../../src/components/SavedPanel';
import type { SavedAnswer } from '../../src/hooks/useChat';
import {
  checkable,
  noLongerHolds,
  recheckRequest,
  recheckSummary,
  savedCheckRequest,
} from '../../src/utils/savedCheck';

const turn: ChatTurn = {
  id: 'a1',
  role: 'assistant',
  content: 'Staff get 28 days [1].',
  sources: [{ source_number: 1, filename: 'leave.txt', page: 1, section: 'Leave', chunk_id: 'c1', text: 'x' }],
  timestamp: 1,
  timings: null,
  traceId: 't1',
  saved: true,
};
const item = { conversationId: 'c', conversationTitle: 'Leave', workspace: '', turn, question: 'Leave?' };

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('recheck a saved answer', () => {
  it('sends the answer and its cited passages', () => {
    expect(recheckRequest(item)).toEqual({
      answer: 'Staff get 28 days [1].',
      sources: [{ source_number: 1, filename: 'leave.txt', chunk_id: 'c1' }],
    });
  });

  it('says in one line whether it still holds', () => {
    expect(recheckSummary({ sources: [], sentences: [], still_holds: true })).toMatch(/^Still holds/);
    expect(
      recheckSummary({
        sources: [
          { source_number: 1, filename: 'a', chunk_id: 'c1', state: 'changed' },
          { source_number: 2, filename: 'b', chunk_id: 'c2', state: 'deleted' },
        ],
        sentences: [{ sentence: 'x', status: 'numbers_differ' }],
        still_holds: false,
      }),
    ).toBe('Check it: 1 sentence no longer backed, 1 cited passage changed, 1 cited document deleted.');
  });

  it('rechecks one answer from the Saved panel', async () => {
    const recheck = vi
      .spyOn(api, 'recheckAnswer')
      .mockResolvedValue({ sources: [], sentences: [], still_holds: true });
    render(<SavedPanel answers={[item]} onOpen={vi.fn()} onUnsave={vi.fn()} workspace="" />);
    await userEvent.click(screen.getByTestId('saved-recheck'));
    await waitFor(() => expect(screen.getByTestId('saved-recheck-result')).toHaveTextContent('Still holds'));
    expect(recheck).toHaveBeenCalledWith(recheckRequest(item), expect.any(AbortSignal), '');
  });
});

function saved(id: string, content: string) {
  const turn: ChatTurn = {
    id,
    role: 'assistant',
    content,
    sources: [{ source_number: 1, filename: 'leave.txt', page: 1, section: 'Leave', chunk_id: 'c1', text: 'x' }],
    timestamp: 1,
    timings: null,
    traceId: null,
    saved: true,
  };
  return { conversationId: 'c', conversationTitle: `T ${id}`, workspace: '', turn, question: 'Leave?' };
}

describe('rechecks of two saved answers', () => {
  it('each finishes, though the second began before the first returned', async () => {
    const replies: Array<(value: RecheckResponse) => void> = [];
    vi.spyOn(api, 'recheckAnswer').mockImplementation(
      () => new Promise<RecheckResponse>((resolve) => replies.push(resolve)),
    );
    render(
      <SavedPanel
        answers={[saved('a1', 'Staff get 28 days [1].'), saved('a2', 'Staff get 30 days [1].')]}
        onOpen={vi.fn()}
        onUnsave={vi.fn()}
        workspace=""
      />,
    );
    const buttons = screen.getAllByTestId('saved-recheck');
    await userEvent.click(buttons[0]);
    await userEvent.click(buttons[1]);
    act(() => {
      replies[0]({ sources: [], sentences: [], still_holds: true });
      replies[1]({ sources: [], sentences: [], still_holds: true });
    });
    await waitFor(() =>
      expect(screen.getAllByTestId('saved-recheck-result').map((e) => e.textContent)).toEqual([
        expect.stringMatching(/^Still holds/),
        expect.stringMatching(/^Still holds/),
      ]),
    );
  });

  it('says what held when only the first sentences were checked', () => {
    expect(
      recheckSummary({
        sources: [],
        sentences: Array.from({ length: 20 }, () => ({ sentence: 'x', status: 'supported' })),
        still_holds: false,
        more: true,
      }),
    ).toMatch(/^Holds so far: its first 20 sentences/);
  });
});

const LONG: RecheckResponse = {
  sources: [{ source_number: 1, filename: 'a.txt', chunk_id: 'c1', state: 'changed' }],
  sentences: [{ sentence: 'x', status: 'supported' }],
  still_holds: false,
  more: true,
};

describe('saved answers the watch rechecked', () => {
  it('don’t read a long answer that held as far as it was read as failing', () => {
    expect(noLongerHolds(LONG)).toBe(false);
    expect(recheckSummary(LONG)).toMatch(/^Holds so far/);
  });

  it('show what the watch found on the answer it judged, and no other', () => {
    const turn = {
      id: 't',
      role: 'assistant' as const,
      content: 'Staff get 28 days [1].',
      sources: [],
      timestamp: 1,
      timings: null,
      traceId: null,
      saved: true,
    };
    const item = { conversationId: 'c', conversationTitle: 'T', workspace: '', turn, question: 'Q?' };
    const panel = (answer: string) => (
      <SavedPanel
        answers={[item]}
        onOpen={vi.fn()}
        onUnsave={vi.fn()}
        verdicts={{ 'c:t': { answer, text: 'Check it: 1 sentence no longer backed.' } }}
      />
    );
    const { rerender } = render(panel(turn.content));
    expect(screen.getByTestId('saved-watch-result')).toHaveTextContent('no longer backed');
    rerender(panel('An earlier answer.'));
    expect(screen.queryByTestId('saved-watch-result')).toBeNull();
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

describe('saved answers check', () => {
  it('flags a saved answer whose passages no longer rank', async () => {
    const { vi } = await import('vitest');
    const { api } = await import('../../src/api/client');
    const { default: SavedPanel } = await import('../../src/components/SavedPanel');
    const source = (chunk_id: string) => ({
      source_number: 1,
      filename: 'a.md',
      page: 1,
      section: 'S',
      chunk_id,
      text: '',
    });
    const saved = (id: string, chunk: string) => ({
      conversationId: 'c',
      conversationTitle: 'Leave',
      workspace: '',
      question: `Question ${id}`,
      turn: answer(id, { uncited: false, saved: true, sources: [source(chunk)] }),
    });
    const search = vi
      .spyOn(api, 'searchPassages')
      .mockResolvedValueOnce({ results: [{ ...source('k1'), rank: 1 }], timings: {} } as never)
      .mockResolvedValueOnce({ results: [{ ...source('other'), rank: 1 }], timings: {} } as never);
    render(
      <SavedPanel answers={[saved('a1', 'k1'), saved('a2', 'k2')]} onOpen={() => {}} onUnsave={() => {}} />,
    );
    await userEvent.click(screen.getByTestId('saved-check'));
    const results = await screen.findAllByTestId('saved-check-result');
    await screen.findByText(/no longer rank/);
    expect(results[0]).toHaveTextContent('Still found');
    expect(search).toHaveBeenCalledTimes(2);
    vi.restoreAllMocks();
  });
});

describe('saved answer check', () => {
  function answer(id: string, extra: Partial<ChatTurn> = {}): ChatTurn {
    return {
      id,
      role: 'assistant',
      content: 'Alpha [1].',
      sources: [],
      timings: null,
      traceId: null,
      timestamp: 1,
      ...extra,
    } as ChatTurn;
  }

  const cited = { source_number: 1, filename: 'guide.md', page: 1, section: 'S', chunk_id: 'c1', text: '' };
  const saved = (extra: Partial<SavedAnswer> = {}, turn: Partial<ChatTurn> = {}): SavedAnswer => ({
    conversationId: 'c',
    conversationTitle: 'T',
    workspace: '',
    question: 'How long is leave?',
    turn: answer('a', { sources: [cited as never], ...turn }),
    ...extra,
  });

  it('skips summaries and follow-ups, whose question is not what was searched', () => {
    expect(checkable(saved(), '')).toBe(true);
    expect(checkable(saved({ task: true }), '')).toBe(false);
    expect(checkable(saved({}, { followUp: true }), '')).toBe(false);
    expect(checkable(saved(), 'other')).toBe(false);
  });

  it('searches where the question looked', () => {
    expect(savedCheckRequest(saved())).toEqual({ query: 'How long is leave?', rerank_top_k: 8 });
    const narrowed = savedCheckRequest(
      saved({ narrowing: { page_min: 3, chunk_ids: ['x'] } }, { scoped: true }),
    );
    expect(narrowed).toEqual({
      query: 'How long is leave?',
      rerank_top_k: 8,
      page_min: 3,
      filenames: ['guide.md'],
    });
  });
});

it('pass 46: an answer in another language than its passages is said to be uncompared', () => {
  const recheck = (state: string, still_holds: boolean) => ({
    sources: [{ source_number: 1, filename: 'a.md', chunk_id: 'c', state }],
    sentences: [{ sentence: 'Zwei Wochen.', status: 'other_language' }],
    still_holds,
  });
  expect(noLongerHolds(recheck('unchanged', true))).toBe(false);
  expect(recheckSummary(recheck('unchanged', true))).toMatch(/^Its passages haven’t changed\. It is in another/);
  // Its passage changed, and whether the answer still says it can't be told.
  expect(noLongerHolds(recheck('changed', false))).toBe(true);
  expect(recheckSummary(recheck('changed', false))).toBe(
    'Check it: 1 cited passage changed, it is in another language than its passages, so only its figures were compared.',
  );
});
