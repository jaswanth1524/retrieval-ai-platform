import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { useShares } from '../../src/hooks/useShares';

const turn = (content: string): ChatTurn => ({
  id: 'a1',
  role: 'assistant',
  content,
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: null,
});

describe('pass 25: sharing while an answer streams', () => {
  it('keeps the share handlers the same, so messages are not re-rendered', () => {
    const pushToast = vi.fn();
    const { result, rerender } = renderHook(
      ({ turns }) => useShares({ enabled: true, turns, conversationTitle: 't', pushToast, onAuthFailure: () => false }),
      { initialProps: { turns: [turn('It')] } },
    );
    const first = result.current;
    // A streamed delta: new turns, nothing else.
    rerender({ turns: [turn('It is')] });
    expect(result.current.shareAnswer).toBe(first.shareAnswer);
    expect(result.current.shareConversation).toBe(first.shareConversation);
  });
});
