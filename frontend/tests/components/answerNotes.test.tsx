import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import { loadMarkdown } from '../../src/components/markdownLoader';
import { coverageWorthShowing } from '../../src/hooks/chatPersistence';
import { sanitizeTurn } from '../../src/hooks/chat/sanitize';

beforeAll(async () => {
  await loadMarkdown();
});

afterEach(() => localStorage.clear());

const source: CitationResponse = {
  source_number: 1,
  filename: 'leave.pdf',
  page: 2,
  section: 'Vacation',
  chunk_id: 'c1',
  text: 'Staff receive twenty-eight vacation days.',
} as CitationResponse;

function answer(overrides: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id: 'a1',
    role: 'assistant',
    content: 'Staff get 30 days [1].',
    sources: [source],
    timestamp: 1_700_000_000_000,
    timings: null,
    traceId: 't1',
    ...overrides,
  };
}

describe('what an answer says about itself', () => {
  it('says what a follow-up was searched as and flags a number its sources lack', () => {
    render(
      <ChatMessage
        turn={answer({ searchedAs: 'How many vacation days do staff get?', unsupportedNumbers: 1 })}
        engineerMode={false}
      />,
    );
    expect(screen.getByTestId('chat-message-searched-as')).toHaveTextContent(
      'Searched as: How many vacation days do staff get?',
    );
    expect(screen.getByTestId('chat-message-notes')).toHaveTextContent(
      'One sentence states a number that the passages it cites don’t contain',
    );
  });

  it('offers to ask within the answer’s sources, and keeps notes and flags through storage', async () => {
    const onAskWithin = vi.fn();
    render(<ChatMessage turn={answer()} engineerMode={false} onAskWithin={onAskWithin} />);
    await userEvent.click(screen.getByTestId('chat-message-ask-within'));
    expect(onAskWithin).toHaveBeenCalledWith([source]);
    const kept = sanitizeTurn({
      ...answer(),
      note: '  check with HR  ',
      unsupportedClaims: 2,
      unsupportedNumbers: -1,
      searchedAs: 'x'.repeat(3000),
    });
    expect(kept?.note).toBe('  check with HR  ');
    expect(kept?.unsupportedClaims).toBe(2);
    expect(kept?.unsupportedNumbers).toBeUndefined();
    expect(kept?.searchedAs).toHaveLength(2000);
  });
});

const errorTurn = (id: string): ChatTurn => ({
  id,
  role: 'error',
  content: 'The model did not answer.',
  sources: [],
  timestamp: Date.now(),
  timings: null,
  traceId: null,
});

describe('picked passages left out', () => {
  it('says how many picked passages an answer went without', () => {
    render(
      <ChatMessage
        turn={{ ...errorTurn('a-1'), role: 'assistant', content: 'Alpha [1].', passagesLeftOut: 2 }}
        engineerMode={false}
      />,
    );
    expect(screen.getByText(/2 of the passages you picked weren't read/)).toBeInTheDocument();
  });
});

describe('parts a summary left out', () => {
  it('a summary that left a part out says so, even when it read every passage', () => {
    expect(coverageWorthShowing({ read: 8, total: 8 })).toBe(false);
    expect(coverageWorthShowing({ read: 8, total: 8, skipped: 1 })).toBe(true);
    expect(coverageWorthShowing({ read: 8, total: 8, cutOff: 2 })).toBe(true);
    render(
      <ChatMessage
        turn={{
          id: 'a1',
          role: 'assistant',
          content: 'Summary [1].',
          sources: [],
          timestamp: Date.now(),
          timings: null,
          traceId: null,
          coverage: { read: 8, total: 8, skipped: 1, cutOff: 2 },
        }}
        engineerMode={false}
      />,
    );
    expect(screen.getByTestId('chat-message-parts-skipped')).toHaveTextContent('1 part left out');
    expect(screen.getByTestId('chat-message-notes-cut')).toHaveTextContent('notes cut off on 2 parts');
    expect(screen.queryByTestId('chat-message-coverage')).toBeNull();
  });
});
