import { render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import ServerNotices from '../../src/components/ServerNotices';
import { useServerHealth } from '../../src/hooks/useServerHealth';

afterEach(() => vi.restoreAllMocks());

describe('server health', () => {
  it('reports an index built for another setup, and a version change', async () => {
    vi.spyOn(api, 'readiness').mockResolvedValue({
      status: 'ok',
      qdrant: true,
      generation_provider: true,
      llm_provider: 'ollama',
      index_compatible: false,
      index_detail: 'tag differs',
      originals_kept: false,
    });
    vi.spyOn(api, 'health').mockResolvedValue({ status: 'ok', version: '0.1.0' });
    const { result } = renderHook(() => useServerHealth(true));
    await waitFor(() => expect(result.current.indexProblem).not.toBeNull());
    expect(result.current.indexProblem).toEqual({ detail: 'tag differs', originalsKept: false });
    expect(result.current.version).toBe('0.1.0');
    expect(result.current.updatedTo).toBeNull();
  });

  it('names only the way out that works with this server', () => {
    const { rerender } = render(
      <ServerNotices
        indexProblem={{ detail: 'tag differs', originalsKept: false }}
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('index-mismatch')).toHaveTextContent('tag differs');
    // The server's detail names the way out; a backup can't help without originals.
    expect(screen.getByTestId('index-mismatch')).not.toHaveTextContent('backup');
    rerender(
      <ServerNotices
        indexProblem={{ detail: 'tag differs', originalsKept: true }}
        updatedTo="0.2.0"
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('index-mismatch')).toHaveTextContent('Restore documents from a backup');
    expect(screen.getByTestId('server-updated')).toHaveTextContent('0.2.0');
  });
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

describe('server notices', () => {
  it('say which service the server can no longer reach', () => {
    render(
      <ServerNotices
        indexProblem={null}
        servicesDown={['qdrant', 'llm']}
        llmProvider="ollama"
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('qdrant-down')).toHaveTextContent('vector store');
    expect(screen.getByTestId('llm-down')).toHaveTextContent('(ollama)');
  });

  it('say which model Ollama has yet to download, and how', () => {
    render(
      <ServerNotices
        indexProblem={null}
        missingModel="llama3.1:8b"
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('llm-missing')).toHaveTextContent('Ollama has no llama3.1:8b');
    expect(screen.getByTestId('llm-missing')).toHaveTextContent('ollama pull llama3.1:8b');
  });
});

describe('ServerNotices', () => {
  it('names the models the server could not load', () => {
    render(
      <ServerNotices indexProblem={null} failedModels={['reranker']} updatedTo={null} onReload={vi.fn()} />,
    );
    expect(screen.getByTestId('models-failed')).toHaveTextContent('couldn’t load its reranker');
  });
});
