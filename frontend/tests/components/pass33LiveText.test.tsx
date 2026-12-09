import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import ChatThread from '../../src/components/ChatThread';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { liveText, withLiveTail } from '../../src/hooks/chat/liveText';

afterEach(() => liveText.clear());

const base = { sources: [], timings: null, traceId: null };
const turns: ChatTurn[] = [
  { ...base, id: 'q', role: 'user', content: 'How do I run it?', timestamp: 1 },
  { ...base, id: 'a', role: 'assistant', content: 'Run ', timestamp: 2 },
];

describe('pass 33: the streaming answer’s live tail', () => {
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
