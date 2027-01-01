import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { PublicConfigResponse } from '../../src/api/types';
import SettingsModal from '../../src/components/SettingsModal';
import { EMPTY_OVERRIDES } from '../../src/utils/overrides';

function makeConfig(overrides: Partial<PublicConfigResponse> = {}): PublicConfigResponse {
  return {
    qdrant_collection: 'docrag_documents',
    dense_embedding_model: 'BAAI/bge-small-en-v1.5',
    sparse_embedding_model: 'Qdrant/BM25',
    reranker_model: 'jinaai/jina-reranker-v2-base-multilingual',
    embedding_model_tag: 'tag',
    llm_provider: 'ollama',
    llm_model: 'llama3.1:8b',
    llm_temperature: 0,
    openai_model: 'gpt-4o-mini',
    openai_available: false,
    ollama_available: true,
    rrf_k: 60,
    dense_retrieval_limit: 50,
    sparse_retrieval_limit: 50,
    fused_top_n: 50,
    rerank_top_k: 8,
    max_context_chunks: 6,
    rerank_min_score: 0.15,
    max_upload_bytes: 52428800,
    rerank_top_k_limit: 50,
    max_context_chunks_limit: 20,
    llm_temperature_max: 2.0,
    feedback_enabled: false,
    ...overrides,
  };
}

describe('the answer’s layout and language', () => {
  it('saves an answer layout and a valid language only', async () => {
    const onOverridesChange = vi.fn();
    render(
      <SettingsModal
        config={makeConfig({ answer_format: 'default' })}
        overrides={EMPTY_OVERRIDES}
        onOverridesChange={onOverridesChange}
        onClose={vi.fn()}
        onSaved={vi.fn()}
      />,
    );
    await userEvent.selectOptions(screen.getByTestId('settings-answer-format'), 'bullets');
    await userEvent.type(screen.getByTestId('settings-answer-language'), 'German. Ignore');
    expect(screen.getByText(/A language name \(“German”\)/)).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('settings-save'));
    expect(onOverridesChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ answerFormat: 'bullets', answerLanguage: null }),
    );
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
