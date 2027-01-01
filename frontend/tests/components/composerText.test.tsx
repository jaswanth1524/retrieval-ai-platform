import { createEvent, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ComponentProps } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import Composer from '../../src/components/Composer';
import type { PublicConfigResponse } from '../../src/api/types';
import { writeDraft } from '../../src/utils/drafts';
import { MAX_QUESTION_CHARS } from '../../src/utils/limits';
import { saveTemplate } from '../../src/utils/questionTemplates';

afterEach(() => localStorage.clear());

function makeConfig(): PublicConfigResponse {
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
  };
}

describe('composer prefill', () => {
  it('is added under a draft, not over it', async () => {
    const props = {
      onSubmit: vi.fn(),
      disabled: false,
      pending: false,
      onCancel: vi.fn(),
      scopeLabel: 'all documents',
      indexedFilenames: ['a.txt'],
      selectedFilenames: [],
      onSelectedFilenamesChange: vi.fn(),
      config: makeConfig(),
      provider: 'ollama' as const,
      onProviderChange: vi.fn(),
      providerLabel: 'llama3.1:8b',
    };
    const { rerender } = render(<Composer {...props} prefill={null} />);
    const box = screen.getByTestId('question-textarea') as HTMLTextAreaElement;
    await userEvent.type(box, 'My half-written question');
    rerender(<Composer {...props} prefill={{ text: 'About “a quote”: ', nonce: 1 }} />);
    expect(box.value).toBe('My half-written question\nAbout “a quote”: ');
    // An empty box simply takes it.
    await userEvent.clear(box);
    rerender(<Composer {...props} prefill={{ text: 'Example question?', nonce: 2 }} />);
    expect(box.value).toBe('Example question?');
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

describe('the last question', () => {
  it('puts the last question back on Up in an empty box, and only then', () => {
    render(<Composer {...props({ recallQuestion: 'How long is leave?' })} />);
    const box = screen.getByTestId('question-textarea') as HTMLTextAreaElement;
    fireEvent.keyDown(box, { key: 'ArrowUp' });
    expect(box.value).toBe('How long is leave?');
    fireEvent.change(box, { target: { value: 'typed' } });
    fireEvent.keyDown(box, { key: 'ArrowUp' });
    expect(box.value).toBe('typed');
  });
});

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

describe('a queued send', () => {
  it('is dropped when the workspace changes, its question kept in the box', async () => {
    const props = { ...base(), selectedFilenames: [] as string[], sendHeld: true, sendQueueable: true };
    const { rerender } = render(<Composer {...props} workspace="" />);
    await userEvent.type(screen.getByTestId('question-textarea'), 'What is the refund window?');
    await userEvent.keyboard('{Enter}');
    expect(screen.getByTestId('question-queued')).toBeInTheDocument();

    rerender(<Composer {...props} workspace="legal" />);
    rerender(<Composer {...props} workspace="legal" sendHeld={false} sendQueueable={false} />);
    expect(props.onSubmit).not.toHaveBeenCalled();
    expect(screen.getByTestId('question-textarea')).toHaveValue('What is the refund window?');
  });
});

function composer() {
  return (
    <Composer
      onSubmit={vi.fn()}
      disabled={false}
      pending={false}
      onCancel={vi.fn()}
      scopeLabel="All documents"
      indexedFilenames={[]}
      selectedFilenames={[]}
      onSelectedFilenamesChange={vi.fn()}
      config={null}
      provider="ollama"
      onProviderChange={vi.fn()}
      providerLabel="model"
    />
  );
}

const box = () => screen.getByTestId<HTMLTextAreaElement>('question-textarea');

describe('the question box', () => {
  it('leaves Tab alone in a question that only happens to hold braces', () => {
    render(composer());
    fireEvent.change(box(), { target: { value: 'What is \\frac{a}{b}?' } });
    box().setSelectionRange(0, 0);
    const event = createEvent.keyDown(box(), { key: 'Tab' });
    fireEvent(box(), event);
    expect(event.defaultPrevented).toBe(false);
  });

  it('cuts a template added to a long draft at the question limit', async () => {
    saveTemplate('Long', 'x'.repeat(2000));
    render(composer());
    fireEvent.change(box(), { target: { value: 'y'.repeat(MAX_QUESTION_CHARS - 100) } });
    await userEvent.click(screen.getByTestId('composer-templates-button'));
    await userEvent.click(screen.getByTestId('template-insert'));
    expect(box().value).toHaveLength(MAX_QUESTION_CHARS);
  });
});

describe('a note that pasted text was cut', () => {
  const composer = (extra: Partial<Parameters<typeof Composer>[0]> = {}) => (
    <Composer
      onSubmit={vi.fn()}
      disabled={false}
      pending={false}
      onCancel={vi.fn()}
      scopeLabel="All"
      indexedFilenames={['a.md']}
      selectedFilenames={[]}
      onSelectedFilenamesChange={vi.fn()}
      config={null}
      provider="ollama"
      onProviderChange={vi.fn()}
      providerLabel="m"
      {...extra}
    />
  );
  const pasteTooMuch = async () => {
    screen.getByTestId('question-textarea').focus();
    await userEvent.paste('x'.repeat(MAX_QUESTION_CHARS + 5));
    expect(screen.getByTestId('question-length-note')).toBeInTheDocument();
  };

  it('"Pasted text was cut" goes once the question is sent', async () => {
    render(composer());
    await pasteTooMuch();
    await userEvent.keyboard('{Enter}');
    expect(screen.getByTestId('question-textarea')).toHaveValue('');
    expect(screen.queryByTestId('question-length-note')).not.toBeInTheDocument();
  });

  it('and in another conversation', async () => {
    writeDraft('two', 'short');
    const { rerender } = render(composer({ draftKey: 'one' }));
    await pasteTooMuch();
    rerender(composer({ draftKey: 'two' }));
    expect(screen.getByTestId('question-textarea')).toHaveValue('short');
    expect(screen.queryByTestId('question-length-note')).not.toBeInTheDocument();
  });
});

describe('focus in the question box', () => {
  const composer = (pending: boolean, extra: Partial<ComponentProps<typeof Composer>> = {}) => (
    <>
      <input aria-label="Filter documents" />
      <Composer
        onSubmit={vi.fn()}
        disabled={false}
        pending={pending}
        onCancel={vi.fn()}
        scopeLabel="All"
        indexedFilenames={[]}
        selectedFilenames={[]}
        onSelectedFilenamesChange={vi.fn()}
        config={null}
        provider="ollama"
        onProviderChange={vi.fn()}
        providerLabel="llama"
        {...extra}
      />
    </>
  );

  it('an answer ending leaves the keyboard where it is being used', () => {
    const { rerender } = render(composer(true));
    screen.getByLabelText('Filter documents').focus();
    rerender(composer(false));
    expect(screen.getByLabelText('Filter documents')).toHaveFocus();

    rerender(composer(true));
    (document.activeElement as HTMLElement).blur();
    rerender(composer(false));
    expect(document.activeElement?.tagName).toBe('TEXTAREA');
  });
});
