import { render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import ServerNotices from '../../src/components/ServerNotices';
import { useServerHealth } from '../../src/hooks/useServerHealth';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('models still loading (WARMUP_IN_BACKGROUND)', () => {
  it('lists the models still warming, apart from the failed ones', async () => {
    vi.spyOn(api, 'readiness').mockResolvedValue({
      status: 'warming',
      qdrant: true,
      generation_provider: true,
      llm_provider: 'ollama',
      models: {
        reranker: 'warming',
        embedding: 'ok',
        tokenizer: 'warming',
        llm: 'warming',
      },
    });
    vi.spyOn(api, 'health').mockResolvedValue({
      status: 'ok',
      version: '0.2.0',
    });
    const { result } = renderHook(() => useServerHealth(true));
    await waitFor(() => expect(result.current.warmingModels).not.toEqual([]));
    expect(result.current.warmingModels).toEqual([
      'llm',
      'reranker',
      'tokenizer',
    ]);
    expect(result.current.failedModels).toEqual([]);
  });

  it('says a question waits, naming every model but the tokenizer', () => {
    const { rerender } = render(
      <ServerNotices
        indexProblem={null}
        warmingModels={['reranker', 'tokenizer']}
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('models-warming')).toHaveTextContent(
      'still loading its reranker: a question asked now waits for it.',
    );
    rerender(
      <ServerNotices
        indexProblem={null}
        warmingModels={['embedding', 'llm']}
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('models-warming')).toHaveTextContent(
      'embedding models and language model: a question asked now waits for them.',
    );
    rerender(
      <ServerNotices
        indexProblem={null}
        warmingModels={['tokenizer']}
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('models-warming')).toBeNull();
  });
});
