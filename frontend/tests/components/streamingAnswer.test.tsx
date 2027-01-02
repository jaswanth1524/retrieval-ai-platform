import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import ChatThread from '../../src/components/ChatThread';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { liveText, withLiveTail } from '../../src/hooks/chat/liveText';

const turn = (overrides: Partial<ChatTurn>): ChatTurn => ({
  id: 'q1',
  role: 'user',
  content: 'Leave?',
  sources: [],
  timestamp: 0,
  timings: null,
  traceId: null,
  ...overrides,
});

afterEach(() => liveText.clear());

describe('an answer being written', () => {
  it('animates only turns added while the conversation is open', () => {
    const shown = [turn({ id: 'q1' }), turn({ id: 'a1', role: 'assistant', content: 'Yes.' })];
    const { rerender } = render(<ChatThread turns={shown} pending={false} engineerMode={false} />);
    for (const message of screen.getAllByTestId('chat-message')) {
      expect(message).not.toHaveClass('chat-message--new');
    }
    rerender(
      <ChatThread turns={[...shown, turn({ id: 'q2', content: 'And sick leave?' })]} pending engineerMode={false} />,
    );
    const messages = screen.getAllByTestId('chat-message');
    expect(messages[2]).toHaveClass('chat-message--new');
    expect(messages[0]).not.toHaveClass('chat-message--new');
  });

  it('marks the answer streaming (its caret) only once text has come', () => {
    const asked = turn({ id: 'q1' });
    const { rerender } = render(
      <ChatThread
        turns={[asked, turn({ id: 'a1', role: 'assistant', content: '' })]}
        pending
        streamingTurnId="a1"
        engineerMode={false}
      />,
    );
    expect(screen.getAllByTestId('chat-message')[1]).not.toHaveClass('chat-message--streaming');
    rerender(
      <ChatThread
        turns={[asked, turn({ id: 'a1', role: 'assistant', content: 'Staff take' })]}
        pending
        streamingTurnId="a1"
        engineerMode={false}
      />,
    );
    expect(screen.getAllByTestId('chat-message')[1]).toHaveClass('chat-message--streaming');
  });
});

const base = { sources: [], timings: null, traceId: null };
const turns: ChatTurn[] = [
  { ...base, id: 'q', role: 'user', content: 'How do I run it?', timestamp: 1 },
  { ...base, id: 'a', role: 'assistant', content: 'Run ', timestamp: 2 },
];

describe('the streaming answer’s live tail', () => {
  it('is shown after the stored text it follows, and only then', () => {
    expect(withLiveTail('a', 'Run ', { turnId: 'a', base: 4, text: 'it.' })).toBe('Run it.');
    // Stored text moved on (the history took the tail): not shown twice.
    expect(withLiveTail('a', 'Run it.', { turnId: 'a', base: 4, text: 'it.' })).toBe('Run it.');
    expect(withLiveTail('b', 'Run ', { turnId: 'a', base: 4, text: 'it.' })).toBe('Run ');
  });

  it('reaches the thread without the history changing', () => {
    render(<ChatThread turns={turns} pending engineerMode={false} streamingTurnId="a" stage="writing" />);
    act(() => liveText.set('a', 4, 'docker compose up.'));
    expect(screen.getByText(/Run docker compose up\./)).toBeInTheDocument();
    act(() => liveText.clear());
    expect(screen.queryByText(/docker compose up/)).not.toBeInTheDocument();
  });
});
