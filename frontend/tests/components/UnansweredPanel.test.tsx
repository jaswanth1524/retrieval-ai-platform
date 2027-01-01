import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import UnansweredPanel from '../../src/components/UnansweredPanel';

describe('UnansweredPanel', () => {
  it('lists what the documents did not answer, with ways to follow each up', async () => {
    const handlers = { onAsk: vi.fn(), onSearch: vi.fn(), onSelectTrace: vi.fn() };
    render(
      <UnansweredPanel
        questions={[
          {
            created_at: Date.now() / 1000,
            question: 'Who approves travel?',
            status: 'insufficient_context',
            top_score: 0.04,
            mode: 'stream',
            trace_id: 't1',
          },
          { created_at: Date.now() / 1000, question: 'Summarize x', status: 'insufficient_context', top_score: null, mode: 'summary', trace_id: null },
        ]}
        error={null}
        {...handlers}
      />,
    );
    expect(screen.getAllByTestId('unanswered-row')).toHaveLength(2);
    expect(screen.getByText('best match 0.04')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Ask “Who approves travel?” again' }));
    await userEvent.click(
      screen.getByRole('button', { name: 'Search the passages for “Who approves travel?”' }),
    );
    await userEvent.click(screen.getByRole('button', { name: 'Open the trace of “Who approves travel?”' }));
    expect(handlers.onAsk).toHaveBeenCalledWith('Who approves travel?');
    expect(handlers.onSearch).toHaveBeenCalledWith('Who approves travel?');
    expect(handlers.onSelectTrace).toHaveBeenCalledWith('t1');
  });

  it('groups repeats, filters, and shows every question or the most asked', async () => {
    const now = Date.now() / 1000;
    const entry = (question: string, status: string, offset = 0) => ({
      created_at: now - offset,
      question,
      status,
      top_score: 0.5,
      mode: 'stream' as const,
      trace_id: null,
    });
    render(
      <UnansweredPanel
        questions={[
          entry('Who approves travel?', 'insufficient_context'),
          entry('who approves  TRAVEL?', 'insufficient_context', 10),
          entry('How many leave days?', 'ok', 20),
          entry('How many leave days?', 'ok', 30),
          entry('How many leave days?', 'ok', 40),
        ]}
        error={null}
        onAsk={vi.fn()}
        onSearch={vi.fn()}
        onSelectTrace={vi.fn()}
      />,
    );
    expect(screen.getByTestId('questions-summary')).toHaveTextContent('5 asked · 60% answered');
    // Unanswered by default, repeats as one row.
    expect(screen.getAllByTestId('unanswered-row')).toHaveLength(1);
    expect(screen.getByTestId('questions-count')).toHaveTextContent('×2');

    await userEvent.click(screen.getByTestId('questions-view-repeated'));
    const rows = screen.getAllByTestId('unanswered-row');
    expect(rows[0]).toHaveTextContent('How many leave days?');
    expect(rows[0]).toHaveTextContent('×3');

    await userEvent.click(screen.getByTestId('questions-view-all'));
    await userEvent.type(screen.getByTestId('questions-filter'), 'leave');
    expect(screen.getAllByTestId('unanswered-row')).toHaveLength(1);
  });

  it('says so when everything was answered, and shows an error', () => {
    const { rerender } = render(
      <UnansweredPanel questions={[]} error={null} onAsk={vi.fn()} onSearch={vi.fn()} onSelectTrace={vi.fn()} />,
    );
    expect(screen.getByText(/every logged question was answered/)).toBeInTheDocument();
    rerender(
      <UnansweredPanel questions={null} error="Forbidden" onAsk={vi.fn()} onSearch={vi.fn()} onSelectTrace={vi.fn()} />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Forbidden');
  });
});
