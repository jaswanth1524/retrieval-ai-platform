import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import { answeredTurn } from '../../src/hooks/useChat';
import { sanitizeTurn } from '../../src/hooks/chat/sanitize';

const cutOff = (extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id: 'a1',
  role: 'assistant',
  content: 'Staff take annual leave of 28 days [1] after',
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: 't2',
  truncated: true,
  ...extra,
});

describe('pass 26: a Continue that added nothing', () => {
  it('is marked from the done frame, and a later Continue that adds text clears it', () => {
    const stalled = answeredTurn(cutOff(), 'same text', [], null, 't3', false, {
      truncated: true,
      nothingAdded: true,
    });
    expect(stalled.continueAddedNothing).toBe(true);
    const plain = answeredTurn(cutOff(), 'more text', [], null, 't4', false, { truncated: true });
    expect(plain.continueAddedNothing).toBeUndefined();
  });

  it('is not offered Continue again, and says why', () => {
    const onContinue = vi.fn();
    const { rerender } = render(
      <ChatMessage
        turn={cutOff()}
        engineerMode={false}
        regenerateQuestion="Leave?"
        onRetry={vi.fn()}
        onContinue={onContinue}
      />,
    );
    expect(screen.getByTestId('chat-message-continue')).toBeInTheDocument();
    rerender(
      <ChatMessage
        turn={cutOff({ continueAddedNothing: true })}
        engineerMode={false}
        regenerateQuestion="Leave?"
        onRetry={vi.fn()}
        onContinue={onContinue}
      />,
    );
    expect(screen.queryByTestId('chat-message-continue')).not.toBeInTheDocument();
    expect(screen.getByText(/Continuing added nothing/)).toBeInTheDocument();
  });

  it('is kept across a reload', () => {
    expect(sanitizeTurn(cutOff({ continueAddedNothing: true }))?.continueAddedNothing).toBe(true);
  });
});
