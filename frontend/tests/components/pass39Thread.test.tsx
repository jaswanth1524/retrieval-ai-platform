import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import ChatThread from '../../src/components/ChatThread';
import type { ChatTurn } from '../../src/components/ChatMessage';

const turn = (id: string, role: 'user' | 'assistant'): ChatTurn => ({
  id,
  role,
  content: role === 'user' ? 'Question?' : 'Answer.',
  sources: [],
  timestamp: 0,
  timings: null,
  traceId: null,
});

function setGeometry(element: HTMLElement, scrollHeight: number, clientHeight: number) {
  Object.defineProperty(element, 'scrollHeight', { value: scrollHeight, configurable: true });
  Object.defineProperty(element, 'clientHeight', { value: clientHeight, configurable: true });
}

describe('pass 39: a thread that changes height', () => {
  it('stays at the bottom when a toast shrinks it while the content settles', () => {
    // On a phone, the history reminder toast appeared below a restored conversation as
    // its answers settled: the browser's clamp fired a scroll event measured against the
    // shorter thread, which read as the reader scrolling up — it stopped ~100 px short.
    render(<ChatThread turns={[turn('q', 'user'), turn('a', 'assistant')]} pending={false} engineerMode={false} />);
    const thread = screen.getByTestId('chat-thread');
    setGeometry(thread, 2000, 653);
    thread.scrollTop = 2000 - 653;
    fireEvent.scroll(thread); // at the bottom: the thread's height is now known

    setGeometry(thread, 2000, 517);
    thread.scrollTop = 1406; // 77 px from the new bottom
    fireEvent.scroll(thread);

    expect(thread.scrollTop).toBe(2000);
    expect(screen.queryByRole('button', { name: /latest/i })).not.toBeInTheDocument();
  });

  it('still lets the reader scroll up when the height has not changed', () => {
    render(<ChatThread turns={[turn('q', 'user'), turn('a', 'assistant')]} pending={false} engineerMode={false} />);
    const thread = screen.getByTestId('chat-thread');
    setGeometry(thread, 2000, 517);
    thread.scrollTop = 2000 - 517;
    fireEvent.scroll(thread);

    thread.scrollTop = 900;
    fireEvent.scroll(thread);

    expect(thread.scrollTop).toBe(900);
    expect(screen.getByRole('button', { name: /latest/i })).toBeInTheDocument();
  });
});
