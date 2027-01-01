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

describe('a thread that changes height', () => {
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

const answer = (extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id: 'a',
  role: 'assistant',
  content: 'Ten days.',
  sources: [],
  timestamp: 0,
  timings: null,
  traceId: null,
  ...extra,
});

describe('the "Latest" button', () => {
  it('goes once the reader is back at the very bottom', () => {
    const turns = [answer({ id: 'q', role: 'user', content: 'Q?' }), answer()];
    const { rerender } = render(<ChatThread turns={turns} pending={false} engineerMode={false} />);
    const thread = screen.getByTestId('chat-thread');
    // Laid out and clamped as a browser does: 2000 px of answers in a 500 px thread.
    let top = 0;
    Object.defineProperties(thread, {
      scrollHeight: { value: 2000 },
      clientHeight: { value: 500 },
      scrollTop: { get: () => top, set: (value: number) => {
          top = Math.min(value, 1500);
        } },
    });
    const scrollTo = (value: number) => {
      thread.scrollTop = value;
      fireEvent.scroll(thread);
    };
    const latest = () => screen.queryByRole('button', { name: /latest/i });
    rerender(<ChatThread turns={[...turns]} pending={false} engineerMode={false} />);
    expect(top).toBe(1500); // the thread put itself there

    scrollTo(1500);
    scrollTo(600);
    expect(latest()).toBeInTheDocument();
    scrollTo(1500);
    expect(latest()).not.toBeInTheDocument();
  });
});

describe('a thread scrolled up', () => {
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

  it('shows a way back to the latest turn once scrolled up', () => {
    const turns = [turn({ id: 'q1' }), turn({ id: 'a1', role: 'assistant', content: 'x' })];
    render(<ChatThread turns={turns} pending={false} engineerMode={false} />);
    const thread = screen.getByTestId('chat-thread');
    Object.defineProperty(thread, 'scrollHeight', { configurable: true, value: 2000 });
    Object.defineProperty(thread, 'clientHeight', { configurable: true, value: 500 });
    thread.scrollTop = 100;
    fireEvent.scroll(thread);
    fireEvent.click(screen.getByTestId('chat-jump-latest'));
    expect(screen.queryByTestId('chat-jump-latest')).toBeNull();
  });
});
