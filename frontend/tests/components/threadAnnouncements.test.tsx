import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import ChatThread from '../../src/components/ChatThread';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import { busyStageLabel } from '../../src/utils/stages';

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

describe('a busy server', () => {
  it('announces the server-busy countdown once, not every second', () => {
    const asked = [turn({ id: 'q1' })];
    const { rerender } = render(
      <ChatThread turns={asked} pending stage={busyStageLabel(12)} engineerMode={false} />,
    );
    const said = screen.getByTestId('chat-status').textContent;
    expect(said).toBe('Server busy, asking again shortly.');
    rerender(<ChatThread turns={asked} pending stage={busyStageLabel(11)} engineerMode={false} />);
    expect(screen.getByTestId('chat-status').textContent).toBe(said);
  });

  it('says it once for a Continue too, whose answer already has text', () => {
    const cut = [turn({ id: 'q1' }), turn({ id: 'a1', role: 'assistant', content: 'Staff take' })];
    const { rerender } = render(
      <ChatThread turns={cut} pending streamingTurnId="a1" stage={busyStageLabel(9)} engineerMode={false} />,
    );
    expect(screen.getByTestId('chat-status').textContent).toBe('Server busy, asking again shortly.');
    rerender(
      <ChatThread turns={cut} pending streamingTurnId="a1" stage={busyStageLabel(8)} engineerMode={false} />,
    );
    expect(screen.getByTestId('chat-status').textContent).toBe('Server busy, asking again shortly.');
  });
});

describe('copy is announced', () => {
  it('says on the thread status line that the answer was copied', async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    try {
      render(
        <ChatThread
          turns={[
            { id: 'q', role: 'user', content: 'Q?', sources: [], timestamp: 1, timings: null, traceId: null },
            { id: 'a', role: 'assistant', content: 'Answer.', sources: [], timestamp: 2, timings: null, traceId: null },
          ]}
          pending={false}
          engineerMode={false}
        />,
      );
      await act(async () => {
        await userEvent.click(screen.getByTestId('chat-message-copy'));
      });
      expect(writeText).toHaveBeenCalled();
      expect(screen.getByTestId('chat-status')).toHaveTextContent('Answer copied.');
      expect(document.querySelectorAll('[aria-live], [role="status"]')).toHaveLength(1);
    } finally {
      vi.unstubAllGlobals();
    }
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

describe('an error', () => {
  it('an error is announced when it happens, not again when its conversation is reopened', () => {
    const turn = errorTurn('err-1');
    const first = render(<ChatMessage turn={turn} engineerMode={false} />);
    expect(screen.getByRole('alert')).toHaveTextContent('The model did not answer.');
    first.unmount();

    // The thread remounts when the conversation is opened again.
    render(<ChatMessage turn={turn} engineerMode={false} />);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('The model did not answer.')).toBeInTheDocument();
  });
});
