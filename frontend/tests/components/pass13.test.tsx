import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { PublicConfigResponse, TraceSummaryResponse } from '../../src/api/types';
import SettingsModal from '../../src/components/SettingsModal';
import TracesPanel from '../../src/components/TracesPanel';
import { EMPTY_OVERRIDES } from '../../src/utils/overrides';

describe('trace list', () => {
  const trace = (id: string, answerStatus: string): TraceSummaryResponse => ({
    trace_id: id,
    created_at: 1,
    question: `question ${id}`,
    mode: 'stream',
    status: 'ok',
    llm_provider: 'ollama',
    total_ms: 1000,
    candidate_count: 1,
    kept_count: 1,
    answer_status: answerStatus,
    top_rerank_score: 0.42,
  });

  it('asks for traces answered one way, and marks uncited ones', async () => {
    const onAnswerFilter = vi.fn();
    render(
      <TracesPanel
        traces={[trace('a', 'answered'), trace('u', 'uncited')]}
        error={null}
        onSelect={vi.fn()}
        onAnswerFilter={onAnswerFilter}
      />,
    );
    expect(screen.getAllByTestId('traces-panel-status')).toHaveLength(1);
    expect(screen.getAllByText('0.42')).toHaveLength(2);
    await userEvent.selectOptions(screen.getByTestId('traces-answer-filter'), 'unanswered');
    expect(onAnswerFilter).toHaveBeenCalledWith('unanswered');
  });
});

describe('stricter answers in Settings', () => {
  it('saves the two switches with the other overrides', async () => {
    const onOverridesChange = vi.fn();
    render(
      <SettingsModal
        config={
          {
            llm_provider: 'ollama',
            llm_model: 'llama3.1:8b',
            rerank_top_k: 8,
            max_context_chunks: 6,
            rerank_top_k_limit: 50,
            max_context_chunks_limit: 20,
            llm_temperature: 0,
            llm_temperature_max: 2,
            answer_format: 'default',
          } as PublicConfigResponse
        }
        overrides={EMPTY_OVERRIDES}
        onOverridesChange={onOverridesChange}
        onClose={vi.fn()}
        onSaved={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByTestId('settings-passages-only'));
    await userEvent.click(screen.getByTestId('settings-strong-only'));
    await userEvent.click(screen.getByTestId('settings-save'));
    expect(onOverridesChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ passagesOnly: true, strongMatchesOnly: true }),
    );
  });
});
