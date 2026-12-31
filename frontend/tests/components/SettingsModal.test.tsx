import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SettingsModal from '../../src/components/SettingsModal';
import type { PublicConfigResponse, QuestionOverrides } from '../../src/api/types';

function makeConfig(overrides: Partial<PublicConfigResponse> = {}): PublicConfigResponse {
  return {
    qdrant_collection: 'docrag_documents',
    dense_embedding_model: 'BAAI/bge-small-en-v1.5',
    sparse_embedding_model: 'Qdrant/BM25',
    reranker_model: 'jinaai/jina-reranker-v2-base-multilingual',
    embedding_model_tag: 'fastembed:BAAI/bge-small-en-v1.5',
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

const EMPTY: QuestionOverrides = {
  rerankTopK: null,
  maxContextChunks: null,
  llmTemperature: null,
  answerFormat: null,
  answerLanguage: null,
};

function setup(props: Partial<Parameters<typeof SettingsModal>[0]> = {}) {
  const merged = {
    config: makeConfig(),
    overrides: EMPTY,
    onOverridesChange: vi.fn(),
    onClose: vi.fn(),
    onSaved: vi.fn(),
    ...props,
  };
  render(<SettingsModal {...merged} />);
  return merged;
}

describe('SettingsModal', () => {
  beforeEach(() => localStorage.clear());

  it('tests a key before it is saved, and saves the single-key switch', async () => {
    const { api, ApiClientError } = await import('../../src/api/client');
    const access = vi
      .spyOn(api, 'accessWithKey')
      .mockRejectedValueOnce(new ApiClientError('Invalid API key.', 401))
      .mockResolvedValueOnce({ access: 'read' });
    setup();
    await userEvent.type(screen.getByTestId('settings-api-key'), 'wrong');
    await userEvent.click(screen.getByTestId('settings-test-key'));
    expect(await screen.findByTestId('settings-key-test')).toHaveTextContent('refused');
    await userEvent.click(screen.getByTestId('settings-test-key'));
    expect(await screen.findByText(/read-only access/)).toBeInTheDocument();
    expect(access).toHaveBeenCalledWith('wrong');

    await userEvent.click(screen.getByTestId('settings-single-keys'));
    await userEvent.click(screen.getByTestId('settings-save'));
    expect(localStorage.getItem('docrag-single-key-shortcuts')).toBe('off');
    access.mockRestore();
  });

  it('takes slider bounds from the server, never hardcoded values', () => {
    // A slider that can reach a value the backend rejects is a 400 waiting to happen,
    // and rerank_top_k_limit is capped by the live fused_top_n.
    setup({ config: makeConfig({ rerank_top_k_limit: 5, max_context_chunks_limit: 9, llm_temperature_max: 1.0 }) });

    expect(screen.getByTestId('settings-rerank-top-k')).toHaveAttribute('max', '5');
    expect(screen.getByTestId('settings-max-context-chunks')).toHaveAttribute('max', '9');
    expect(screen.getByTestId('settings-temperature')).toHaveAttribute('max', '1');
  });

  it('falls back to the server defaults when no override is set', () => {
    setup({ config: makeConfig({ rerank_top_k: 8, max_context_chunks: 6 }) });

    expect(screen.getByTestId('settings-rerank-top-k')).toHaveValue('8');
    expect(screen.getByTestId('settings-max-context-chunks')).toHaveValue('6');
  });

  it('stages slider changes as a draft and only commits them on Save', async () => {
    const props = setup();

    // Range inputs are dragged, not typed, so drive the change event directly.
    fireEvent.change(screen.getByTestId('settings-max-context-chunks'), { target: { value: '11' } });

    // The whole point of staging: a drag must not write through immediately.
    expect(props.onOverridesChange).not.toHaveBeenCalled();
    expect(screen.getByTestId('settings-max-context-chunks')).toHaveValue('11');

    await userEvent.click(screen.getByTestId('settings-save'));

    expect(props.onOverridesChange).toHaveBeenCalledWith({ ...EMPTY, maxContextChunks: 11 });
  });

  it('never stages more context chunks than reranked ones, which the server refuses', async () => {
    const props = setup({ overrides: { ...EMPTY, maxContextChunks: 7 } });

    fireEvent.change(screen.getByTestId('settings-rerank-top-k'), { target: { value: '4' } });

    // The context slider follows rerank down and cannot go above it.
    expect(screen.getByTestId('settings-max-context-chunks')).toHaveAttribute('max', '4');
    expect(screen.getByTestId('settings-max-context-chunks')).toHaveValue('4');
    await userEvent.click(screen.getByTestId('settings-save'));
    expect(props.onOverridesChange).toHaveBeenCalledWith({
      ...EMPTY,
      rerankTopK: 4,
      maxContextChunks: 4,
    });
  });

  it('rounds temperature to one decimal to survive repeated drags', async () => {
    // Binary float drift (0.1 + 0.2 !== 0.3) otherwise accumulates into a value the
    // server's own ge/le bounds would still accept but that renders as 0.7000000001.
    const props = setup();

    fireEvent.change(screen.getByTestId('settings-temperature'), { target: { value: '0.7000000001' } });
    await userEvent.click(screen.getByTestId('settings-save'));

    expect(props.onOverridesChange).toHaveBeenCalledWith({ ...EMPTY, llmTemperature: 0.7 });
  });

  it('discards staged slider changes on Cancel', () => {
    // Regression guard: only the API key used to be draft-then-commit — sliders wrote
    // through on every tick and Cancel reverted nothing. A drag followed by Cancel
    // (unmount, since the modal is only ever conditionally rendered) must never reach
    // onOverridesChange at all.
    const props = setup();

    fireEvent.change(screen.getByTestId('settings-max-context-chunks'), { target: { value: '11' } });
    fireEvent.click(screen.getByText('Cancel'));

    expect(props.onClose).toHaveBeenCalled();
    expect(props.onOverridesChange).not.toHaveBeenCalled();
  });

  it('keeps the Access section with the API key field', () => {
    // Deliberately not in the design: a deployment with API_KEY set is unusable from
    // the browser without it, and every /documents call 401s until it is filled in.
    setup();

    expect(screen.getByText('Access')).toBeInTheDocument();
    expect(screen.getByTestId('settings-api-key')).toHaveAttribute('type', 'password');
  });

  it('persists the API key only on save', async () => {
    const props = setup();

    await userEvent.type(screen.getByTestId('settings-api-key'), 'secret-key');
    // Typing alone must not commit it — Cancel has to actually cancel.
    expect(localStorage.getItem('docrag-api-key')).toBeNull();

    await userEvent.click(screen.getByTestId('settings-save'));

    expect(localStorage.getItem('docrag-api-key')).toBe('secret-key');
    expect(props.onSaved).toHaveBeenCalled();
    expect(props.onClose).toHaveBeenCalled();
  });

  it('resets overrides back to the server defaults', async () => {
    // Reset now stages like every other field — it must not commit until Save, or
    // Cancel after a Reset click couldn't undo it.
    const props = setup({
      config: makeConfig({ rerank_top_k: 8, max_context_chunks: 6 }),
      overrides: { rerankTopK: 20, maxContextChunks: 3, llmTemperature: 1.4 },
    });

    await userEvent.click(screen.getByTestId('settings-reset'));

    expect(props.onOverridesChange).not.toHaveBeenCalled();
    expect(screen.getByTestId('settings-rerank-top-k')).toHaveValue('8');
    expect(screen.getByTestId('settings-max-context-chunks')).toHaveValue('6');

    await userEvent.click(screen.getByTestId('settings-save'));

    expect(props.onOverridesChange).toHaveBeenCalledWith(EMPTY);
  });

  it('marks an unreachable provider', () => {
    setup({ config: makeConfig({ ollama_available: false, openai_available: true }) });

    expect(screen.getByText('unreachable')).toBeInTheDocument();
    expect(screen.getByText('key configured')).toBeInTheDocument();
  });

  it('is a modal dialog that closes on Escape and on backdrop click', async () => {
    const props = setup();

    const dialog = screen.getByTestId('settings-modal');
    expect(dialog).toHaveAttribute('role', 'dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');

    await userEvent.keyboard('{Escape}');
    expect(props.onClose).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByTestId('settings-backdrop'));
    expect(props.onClose).toHaveBeenCalledTimes(2);
  });

  it('moves focus into the dialog on open', () => {
    setup();

    expect(screen.getByTestId('settings-modal').contains(document.activeElement)).toBe(true);
  });

  it('shows a key set in another tab, and does not put the old one back on Save', async () => {
    const { setApiKey, getApiKey } = await import('../../src/api/client');
    setApiKey('old');
    setup();
    localStorage.setItem('docrag-api-key', 'new');
    fireEvent(window, new StorageEvent('storage', { key: 'docrag-api-key', newValue: 'new' }));
    expect(screen.getByTestId('settings-api-key')).toHaveValue('new');
    await userEvent.click(screen.getByTestId('settings-save'));
    expect(getApiKey()).toBe('new');
    setApiKey('');
  });
});
