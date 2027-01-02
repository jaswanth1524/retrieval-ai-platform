import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import Composer from '../../src/components/Composer';
import type { PublicConfigResponse } from '../../src/api/types';

function base() {
  return {
    onSubmit: vi.fn(),
    disabled: false,
    pending: false,
    onCancel: vi.fn(),
    scopeLabel: 'Some documents',
    indexedFilenames: ['a.txt', 'b.txt', 'c.txt'],
    onSelectedFilenamesChange: vi.fn(),
    config: { llm_provider: 'ollama', ollama_available: true } as PublicConfigResponse,
    provider: 'ollama' as const,
    onProviderChange: vi.fn(),
    providerLabel: 'llama3.1:8b',
  };
}

function Scoped({ initial }: { initial: string[] }) {
  const [files, setFiles] = useState(initial);
  return <Composer {...base()} selectedFilenames={files} onSelectedFilenamesChange={setFiles} />;
}

describe('composer scope chips', () => {
  it('moves focus to the next chip, then to the question box, as chips are removed', () => {
    render(<Scoped initial={['a.txt', 'b.txt']} />);
    fireEvent.click(screen.getByRole('button', { name: 'Stop limiting to a.txt' }));
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Stop limiting to b.txt' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop limiting to b.txt' }));
    expect(document.activeElement).toBe(screen.getByTestId('question-textarea'));
  });

  it('counts a long list of tags instead of a chip each, and keeps the document chips', () => {
    const tags = Array.from({ length: 12 }, (_, i) => `tag${i}`);
    render(
      <Composer
        {...base()}
        selectedFilenames={['a.txt']}
        selectedTags={tags}
        onSelectedTagsChange={vi.fn()}
      />,
    );
    const chips = screen.getByTestId('composer-scope-chips');
    expect(chips).toHaveTextContent('12 tags');
    expect(screen.getByRole('button', { name: 'Stop limiting to a.txt' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Stop limiting to the tag tag0' })).toBeNull();
  });
});

function props(overrides: Partial<Parameters<typeof Composer>[0]> = {}) {
  return {
    onSubmit: vi.fn(),
    disabled: false,
    pending: false,
    onCancel: vi.fn(),
    scopeLabel: 'All 2 documents',
    indexedFilenames: ['a.txt', 'reports/b.txt'],
    selectedFilenames: [] as string[],
    onSelectedFilenamesChange: vi.fn(),
    config: { llm_provider: 'ollama', ollama_available: true } as PublicConfigResponse,
    provider: 'ollama' as const,
    onProviderChange: vi.fn(),
    providerLabel: 'llama3.1:8b',
    ...overrides,
  };
}

describe('the scope as chips', () => {
  it('lists the scope as chips that each take one document or tag away', () => {
    const onFiles = vi.fn();
    const onTags = vi.fn();
    render(
      <Composer
        {...props({
          selectedFilenames: ['a.txt', 'reports/b.txt'],
          onSelectedFilenamesChange: onFiles,
          selectedTags: ['hr'],
          onSelectedTagsChange: onTags,
        })}
      />,
    );
    expect(screen.getByTestId('composer-scope-chips')).toHaveTextContent('b.txt');
    fireEvent.click(screen.getByRole('button', { name: 'Stop limiting to reports/b.txt' }));
    expect(onFiles).toHaveBeenCalledWith(['a.txt']);
    fireEvent.click(screen.getByRole('button', { name: 'Stop limiting to the tag hr' }));
    expect(onTags).toHaveBeenCalledWith([]);
  });

  it('shows no chips without a scope', () => {
    render(<Composer {...props()} />);
    expect(screen.queryByTestId('composer-scope-chips')).toBeNull();
  });
});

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

describe('Composer page range', () => {
  it('is offered while exactly one document is scoped', async () => {
    const onPageRangeChange = vi.fn();
    const props = {
      onSubmit: vi.fn(),
      disabled: false,
      pending: false,
      onCancel: vi.fn(),
      scopeLabel: 'a.txt',
      indexedFilenames: ['a.txt', 'b.txt'],
      onSelectedFilenamesChange: vi.fn(),
      config: makeConfig(),
      provider: 'ollama' as const,
      onProviderChange: vi.fn(),
      providerLabel: 'llama3.1:8b',
      pageRange: {},
      onPageRangeChange,
    };
    const { rerender } = render(<Composer {...props} selectedFilenames={['a.txt', 'b.txt']} />);
    await userEvent.click(screen.getByTestId('composer-scope-button'));
    expect(screen.queryByTestId('scope-pages')).not.toBeInTheDocument();

    rerender(<Composer {...props} selectedFilenames={['a.txt']} />);
    fireEvent.change(screen.getByTestId('scope-page-min'), { target: { value: '3' } });
    await waitFor(() => expect(onPageRangeChange).toHaveBeenCalledWith({ min: 3 }));
  });
});

describe('the composer scope', () => {
  it('takes an upload date and reads a page range typed back to front', async () => {
    const onUploadedAfterChange = vi.fn();
    render(
      <Composer
        onSubmit={vi.fn()}
        disabled={false}
        pending={false}
        onCancel={vi.fn()}
        scopeLabel="a.txt"
        indexedFilenames={['a.txt']}
        selectedFilenames={['a.txt']}
        onSelectedFilenamesChange={vi.fn()}
        config={makeConfig()}
        provider="ollama"
        onProviderChange={vi.fn()}
        providerLabel="llama3.1:8b"
        pageRange={{ min: 9, max: 2 }}
        onPageRangeChange={vi.fn()}
        onUploadedAfterChange={onUploadedAfterChange}
      />,
    );
    await userEvent.click(screen.getByTestId('composer-scope-button'));
    expect(screen.getByTestId('scope-pages-order')).toHaveTextContent('pages 2–9');
    fireEvent.change(screen.getByTestId('scope-uploaded-after'), { target: { value: '2026-01-15' } });
    expect(onUploadedAfterChange).toHaveBeenCalledWith(new Date(2026, 0, 15).getTime() / 1000);
  });
});
