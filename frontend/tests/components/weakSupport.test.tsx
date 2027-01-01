import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import ChatThread from '../../src/components/ChatThread';
import type { ChatTurn, FeedbackPayload } from '../../src/components/ChatMessage';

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

const SOURCE = {
  source_number: 1,
  filename: 'a.md',
  page: 1,
  section: 'Intro',
  chunk_id: 'c1',
  text: 'alpha',
};

describe('weakly supported answers', () => {
  it('flags a weakly supported answer and rates one source as not relevant', async () => {
    const onFeedback = vi.fn<(payload: FeedbackPayload) => void>();
    const turns = [
      turn({ id: 'q1', content: 'Leave?' }),
      turn({
        id: 'a1',
        role: 'assistant',
        content: 'Ten days [1].',
        sources: [SOURCE],
        topRerankScore: 0.2,
        traceId: 'tr',
      }),
    ];
    render(
      <ChatThread
        turns={turns}
        pending={false}
        engineerMode={false}
        feedbackEnabled
        onFeedback={onFeedback}
        weakSupportBelow={0.25}
      />,
    );
    expect(screen.getByTestId('chat-message-weak-support')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('citation-not-relevant'));
    expect(onFeedback).toHaveBeenCalledWith(
      expect.objectContaining({
        rating: 'down',
        citationSourceNumber: 1,
        citedFilenames: ['a.md'],
        question: 'Leave?',
      }),
    );
  });

  it('judges weak support against the bar the answer was given under', () => {
    const answer = (rerankMinScore?: number) =>
      turn({
        id: 'a1',
        role: 'assistant',
        content: 'Ten days [1].',
        sources: [SOURCE],
        topRerankScore: 0.45,
        ...(rerankMinScore !== undefined ? { rerankMinScore } : {}),
      });
    // Server bar 0.15 (+0.1 margin): 0.45 is well supported...
    const { unmount } = render(
      <ChatThread turns={[turn({ id: 'q1' }), answer()]} pending={false} engineerMode={false} weakSupportBelow={0.25} />,
    );
    expect(screen.queryByTestId('chat-message-weak-support')).not.toBeInTheDocument();
    unmount();
    // ...but just over this workspace's bar of 0.4.
    render(
      <ChatThread turns={[turn({ id: 'q1' }), answer(0.4)]} pending={false} engineerMode={false} weakSupportBelow={0.25} />,
    );
    expect(screen.getByTestId('chat-message-weak-support')).toBeInTheDocument();
  });

  it('an answer from below-the-bar passages says weak match, not weakly supported', () => {
    const turns = [
      turn({ id: 'q1' }),
      turn({
        id: 'a1',
        role: 'assistant',
        content: 'Foundation models are trained in house [1].',
        sources: [SOURCE],
        topRerankScore: 0.006,
        weakMatch: true,
      }),
    ];
    render(<ChatThread turns={turns} pending={false} engineerMode={false} weakSupportBelow={0.25} />);
    expect(screen.getByTestId('chat-message-weak-match')).toHaveTextContent('weak match');
    expect(screen.queryByTestId('chat-message-weak-support')).toBeNull();
  });

  it('a marked source stays marked and well-supported answers carry no badge', () => {
    const turns = [
      turn({ id: 'q1' }),
      turn({
        id: 'a1',
        role: 'assistant',
        content: 'Ten days [1].',
        sources: [SOURCE],
        topRerankScore: 0.9,
        irrelevantSources: [1],
      }),
    ];
    render(
      <ChatThread
        turns={turns}
        pending={false}
        engineerMode={false}
        feedbackEnabled
        onFeedback={vi.fn()}
        weakSupportBelow={0.25}
      />,
    );
    expect(screen.queryByTestId('chat-message-weak-support')).toBeNull();
    expect(screen.getByTestId('citation-not-relevant')).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByTestId('citation-not-relevant')).toHaveTextContent('not relevant');
  });
});
