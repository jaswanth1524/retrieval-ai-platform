import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import CitationCard from '../../src/components/CitationCard';
import { loadMarkdown } from '../../src/components/markdownLoader';

beforeAll(async () => {
  await loadMarkdown();
});

describe('CitationCard', () => {
  it('renders the source number, filename, and location as an inline chip', () => {
    render(<CitationCard sourceNumber={1} filename="guide.md" page={3} section="Setup" />);

    const chip = screen.getByTestId('citation-card');
    expect(chip).toHaveTextContent('1');
    expect(chip).toHaveTextContent('guide.md');
    expect(chip).toHaveTextContent('p.3');
    expect(chip).toHaveTextContent('Setup');
    expect(chip).toHaveAccessibleName(/^Open guide.md at source 1\b.*3.*Setup/);
  });

  it('fires onOpen when clicked', async () => {
    const onOpen = vi.fn();
    render(<CitationCard sourceNumber={1} filename="guide.md" page={3} section="Setup" onOpen={onOpen} />);

    await userEvent.click(screen.getByTestId('citation-card'));
    expect(onOpen).toHaveBeenCalledOnce();
  });

  it('fires onHoverStart/onHoverEnd on mouse enter/leave', async () => {
    const onHoverStart = vi.fn();
    const onHoverEnd = vi.fn();
    render(
      <CitationCard
        sourceNumber={1}
        filename="guide.md"
        page={3}
        section="Setup"
        onHoverStart={onHoverStart}
        onHoverEnd={onHoverEnd}
      />,
    );

    await userEvent.hover(screen.getByTestId('citation-card'));
    expect(onHoverStart).toHaveBeenCalledOnce();

    await userEvent.unhover(screen.getByTestId('citation-card'));
    expect(onHoverEnd).toHaveBeenCalledOnce();
  });

  it('does not reopen the preview when focus comes back after opening the source', () => {
    const onHoverStart = vi.fn();
    render(
      <CitationCard sourceNumber={1} filename="guide.md" page={3} section="Setup" onOpen={vi.fn()} onHoverStart={onHoverStart} />,
    );
    const chip = screen.getByTestId('citation-card');

    fireEvent.click(chip);
    fireEvent.focus(chip); // the viewer closed and handed focus back
    expect(onHoverStart).not.toHaveBeenCalled();

    fireEvent.blur(chip);
    fireEvent.focus(chip); // a later keyboard visit still previews
    expect(onHoverStart).toHaveBeenCalledOnce();
  });

  it('does not open the hover preview from a tap', () => {
    const onHoverStart = vi.fn();
    render(<CitationCard sourceNumber={1} filename="guide.md" page={3} section="Setup" onHoverStart={onHoverStart} />);
    const chip = screen.getByTestId('citation-card');

    fireEvent.touchStart(chip);
    fireEvent.mouseEnter(chip);

    expect(onHoverStart).not.toHaveBeenCalled();
  });
});

function answer(overrides: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id: 'a1',
    role: 'assistant',
    content: 'Twenty days [1].',
    sources: [
      {
        source_number: 1,
        filename: 'leave.pdf',
        page: 2,
        section: 'Leave',
        chunk_id: 'c9',
        text: 'Twenty days',
        rerank_score: 0.82,
      },
    ],
    timestamp: Date.now(),
    timings: null,
    traceId: null,
    ...overrides,
  };
}

describe('citations', () => {
  it('show their score and ask the question again without the passage', async () => {
    const onRegenerate = vi.fn();
    render(
      <ChatMessage
        turn={answer()}
        engineerMode={false}
        regenerateQuestion="How many leave days?"
        regenerateNarrowing={{ page_min: 1, exclude_chunk_ids: ['c1'] }}
        onRetry={vi.fn()}
        onRegenerate={onRegenerate}
      />,
    );
    expect(screen.getByTestId('citation-score')).toHaveTextContent('0.82');
    await userEvent.click(screen.getByRole('button', { name: 'Ask again without source 1' }));
    expect(onRegenerate).toHaveBeenCalledWith('How many leave days?', undefined, {
      page_min: 1,
      exclude_chunk_ids: ['c1', 'c9'],
    });
  });

  it('wait while an answer is being written', async () => {
    const onAskWithout = vi.fn();
    render(
      <CitationCard
        sourceNumber={2}
        filename="a.pdf"
        page={1}
        section="S"
        onAskWithout={onAskWithout}
        askDisabled
      />,
    );
    await userEvent.click(screen.getByTestId('citation-ask-without'));
    expect(onAskWithout).not.toHaveBeenCalled();
    expect(screen.queryByTestId('citation-score')).toBeNull();
  });
});

describe('the card for a screen reader and the keyboard', () => {
  it('the citation card tells a screen reader its score and that the document changed', () => {
    render(
      <CitationCard
        sourceNumber={2}
        filename="policy.pdf"
        page={4}
        section="Leave"
        score={0.734}
        change="changed"
      />,
    );
    const label = screen.getByTestId('citation-card').getAttribute('aria-label') ?? '';
    expect(label).toContain('Open policy.pdf at source 2');
    expect(label).toContain('match 0.73');
    expect(label).toMatch(/changed/);
  });

  it('a source marked not relevant keeps focus on its button', async () => {
    const onNotRelevant = vi.fn();
    const { rerender } = render(
      <CitationCard sourceNumber={1} filename="a.md" page={1} section="" onNotRelevant={onNotRelevant} />,
    );
    const button = screen.getByTestId('citation-not-relevant');
    button.focus();
    await userEvent.keyboard('{Enter}');
    expect(onNotRelevant).toHaveBeenCalledTimes(1);

    rerender(<CitationCard sourceNumber={1} filename="a.md" page={1} section="" markedNotRelevant />);
    expect(screen.getByTestId('citation-not-relevant')).toHaveFocus();
    await userEvent.keyboard('{Enter}');
    expect(onNotRelevant).toHaveBeenCalledTimes(1);
  });
});

describe('its label', () => {
  it('a citation card names its page and section', () => {
    render(<CitationCard sourceNumber={2} filename="hr.pdf" page={4} section="Leave" onOpen={vi.fn()} />);
    const label = screen.getByTestId('citation-card').getAttribute('aria-label') ?? '';
    expect(label).toContain('4');
    expect(label).toContain('Leave');
  });
});
