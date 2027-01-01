import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import FeedbackPanel from '../../src/components/FeedbackPanel';

describe('FeedbackPanel', () => {
  it('filters feedback by what was rated', async () => {
    const row = (id: string, kind: 'question' | 'summary', citation: number | null) => ({
      id,
      trace_id: null,
      question: `Q${id}`,
      answer_excerpt: '',
      cited_filenames: [],
      rating: 'down' as const,
      citation_source_number: citation,
      created_at: 1,
      kind,
    });
    render(
      <FeedbackPanel
        feedback={[row('1', 'question', null), row('2', 'summary', null), row('3', 'question', 2)]}
        error={null}
        onSelectTrace={vi.fn()}
      />,
    );
    await userEvent.selectOptions(screen.getByTestId('feedback-kind-filter'), 'citation');
    expect(screen.getByText('Q3')).toBeInTheDocument();
    expect(screen.queryByText('Q1')).toBeNull();
    await userEvent.selectOptions(screen.getByTestId('feedback-kind-filter'), 'summary');
    expect(screen.getByText('Q2')).toBeInTheDocument();
    expect(screen.queryByText('Q3')).toBeNull();
  });
});

describe('a list that could not be read', () => {
  it('feedback has a retry too', async () => {
    const retry = vi.fn();
    render(<FeedbackPanel feedback={null} error="Could not load feedback." onSelectTrace={() => undefined} onRetry={retry} />);
    await userEvent.click(screen.getByTestId('panel-retry'));
    expect(retry).toHaveBeenCalledTimes(1);
  });
});
