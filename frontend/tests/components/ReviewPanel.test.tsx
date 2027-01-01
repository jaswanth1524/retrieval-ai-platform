import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import ReviewPanel from '../../src/components/ReviewPanel';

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

function Harness() {
  const [turns, setTurns] = useState([answer('a1'), answer('a2')]);
  return (
    <ReviewPanel
      answers={turns.map((turn) => ({
        conversationId: 'c1',
        conversationTitle: 'Leave',
        workspace: '',
        question: `Question ${turn.id}`,
        turn,
      }))}
      onOpen={() => {}}
      onMarkReviewed={(_c, turnId, reviewed) =>
        setTurns((prev) =>
          prev.map((t) => (t.id === turnId ? { ...t, reviewedAt: reviewed ? 1 : undefined } : t)),
        )
      }
    />
  );
}

describe('marking answers reviewed', () => {
  it('moves focus to the next row when "Mark reviewed" removes one, then to the message', async () => {
    render(<Harness />);
    await userEvent.click(screen.getAllByTestId('review-mark')[0]);
    expect(screen.getAllByTestId('review-row')).toHaveLength(1);
    expect(document.activeElement).toBe(screen.getByTestId('review-open'));
    await userEvent.click(screen.getByTestId('review-mark'));
    expect(document.activeElement).toBe(screen.getByTestId('review-empty'));
  });
});

describe('ReviewPanel', () => {
  const answer = (extra: Partial<ChatTurn> = {}): ChatTurn => ({
    id: 'a1',
    role: 'assistant',
    content: 'Ten days [1].',
    sources: [{ source_number: 1, filename: 'a.md', page: 1, section: 'S', chunk_id: 'c1', text: '' }],
    timestamp: Date.now(),
    timings: null,
    traceId: null,
    ...extra,
  });

  it('the review panel lists answers worth a second look', async () => {
    const onOpen = vi.fn();
    render(
      <ReviewPanel
        answers={[
          {
            conversationId: 'c1',
            conversationTitle: 'Leave',
            workspace: '',
            question: 'How long?',
            turn: answer({ uncited: true }),
          },
          { conversationId: 'c1', conversationTitle: 'Leave', workspace: '', question: 'Fine?', turn: answer({ id: 'a2' }) },
        ]}
        onOpen={onOpen}
      />,
    );
    expect(screen.getAllByTestId('review-row')).toHaveLength(1);
    expect(screen.getByTestId('review-reasons')).toHaveTextContent('no sources cited');
    await userEvent.click(screen.getByTestId('review-open'));
    expect(onOpen).toHaveBeenCalledWith('c1', 'a1');
  });
});
