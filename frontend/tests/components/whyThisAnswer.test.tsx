import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import WhyThisAnswer from '../../src/components/chat/WhyThisAnswer';

const answer = (id: string, extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id,
  role: 'assistant',
  content: 'Ten days.',
  sources: [],
  timestamp: Date.now(),
  timings: null,
  traceId: null,
  ...extra,
});

describe('why this answer', () => {
  it('says what was searched, how well it matched and what it cites', () => {
    render(
      <WhyThisAnswer
        turn={answer('a1', {
          searchedAs: 'How many days of annual leave?',
          topRerankScore: 0.2,
          rerankMinScore: 0.15,
          scoped: true,
          model: 'qwen2.5',
          sources: [
            { source_number: 1, filename: 'leave.md', page: 2, section: 'Annual', chunk_id: 'k1', text: '', rerank_score: 0.2 },
          ],
        })}
      />,
    );
    const why = screen.getByTestId('chat-message-why');
    expect(why).toHaveTextContent('searched as “How many days of annual leave?”');
    expect(why).toHaveTextContent('only in the documents selected');
    expect(screen.getByTestId('chat-message-why-score')).toHaveTextContent(
      'scored 0.20 out of 1 (passages under 0.15 aren’t used) — only just over the bar.',
    );
    expect(why).toHaveTextContent('It cites 1 passage from 1 document');
    expect(why).toHaveTextContent('[1] leave.md, p.2 · Annual · scored 0.20');
    expect(why).toHaveTextContent('Written by qwen2.5.');
  });

  it('a not-found answer says what was read', () => {
    render(
      <WhyThisAnswer
        turn={answer('a1', {
          notFound: true,
          contextSources: [
            { source_number: 1, filename: 'a.md', page: 1, section: 'S', chunk_id: 'k1', text: '' },
            { source_number: 2, filename: 'b.md', page: 1, section: 'S', chunk_id: 'k2', text: '' },
          ],
        })}
        weakSupportBelow={0.25}
      />,
    );
    expect(screen.getByTestId('chat-message-why')).toHaveTextContent(
      'The model read 2 passages and found no answer in them.',
    );
  });
});

describe('where "Why this answer?" says it looked', () => {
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

  const shown = (props: Partial<Parameters<typeof ChatMessage>[0]>) => {
    render(<ChatMessage turn={answer()} engineerMode={false} onRetry={vi.fn()} regenerateQuestion="Q?" {...props} />);
    return screen.getByTestId('chat-message-why');
  };

  it('says a summary read the documents it was asked to', () => {
    const why = shown({ regenerateTask: { mode: 'summarize', filenames: ['a.pdf'] } });
    expect(why).toHaveTextContent('It read the documents it was asked to summarize.');
    expect(why).not.toHaveTextContent('all your documents');
  });

  it('says an answer from picked passages read only those', () => {
    const why = shown({ regenerateNarrowing: { chunk_ids: ['c1'] }, turn: answer({ scoped: true }) });
    expect(why).toHaveTextContent('It read only the passages you picked.');
    expect(why).not.toHaveTextContent('documents selected');
  });

  it('still says where an ordinary question looked', () => {
    // Leaving a passage out isn't picking some.
    expect(shown({ regenerateNarrowing: { exclude_chunk_ids: ['c1'] } })).toHaveTextContent(
      'It looked in all your documents.',
    );
  });
});
