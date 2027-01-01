import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import type { TraceDetailResponse } from '../../src/api/types';
import DocumentViewer from '../../src/components/DocumentViewer';
import ServerNotices from '../../src/components/ServerNotices';
import ServerActivity from '../../src/components/corpus/ServerActivity';
import TraceTab from '../../src/components/inspector/TraceTab';

afterEach(() => {
  vi.restoreAllMocks();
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

describe('server activity', () => {
  it('shows skipped files, cancels a job from elsewhere and lists recent failures', async () => {
    vi.spyOn(api, 'listActiveJobs').mockResolvedValue({
      jobs: [
        {
          job_id: 'j1',
          filename: 'watched.md',
          state: 'embedding',
          chunks_total: 4,
          chunks_done: 1,
          error: null,
          result: null,
        } as never,
      ],
    });
    vi.spyOn(api, 'watchStatus').mockResolvedValue({
      folder: '/inbox',
      last_scan_at: null,
      files: 3,
      problems: ['/inbox/link.pdf: not a regular file'],
      deferred: ['big.pdf'],
      retrying: [],
      gave_up: [],
      held_deletions: ['kept.pdf'],
      held_reason: 'share is empty',
    });
    const cancel = vi
      .spyOn(api, 'cancelDocumentJob')
      .mockRejectedValue(new ApiClientError('It has started writing; it has to finish.', 409));
    vi.spyOn(api, 'listFinishedJobs').mockResolvedValue({
      jobs: [{ job_id: 'j0', filename: 'broken.pdf', state: 'failed', error: 'Unreadable PDF.' } as never],
    });
    render(
      <ServerActivity workspace="" followed={new Set()} watchEnabled canScan onJobsFinished={vi.fn()} />,
    );
    expect(await screen.findByTestId('watch-problem')).toHaveTextContent('link.pdf');
    expect(screen.getByTestId('watch-deferred')).toHaveTextContent('big.pdf');
    expect(screen.getByTestId('watch-held')).toHaveTextContent('(share is empty): kept.pdf');
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel indexing watched.md' }));
    expect(cancel).toHaveBeenCalledWith('j1', undefined, '');
    expect(await screen.findByTestId('active-job-cancel-error')).toHaveTextContent('has to finish');
    const details = screen.getByText('Recent failures').closest('details')!;
    // Closed, nothing is read.
    expect(api.listFinishedJobs).not.toHaveBeenCalled();
    await act(async () => {
      details.open = true;
      fireEvent(details, new Event('toggle'));
    });
    expect(await screen.findByTestId('failed-job')).toHaveTextContent('broken.pdf: Unreadable PDF.');
    const reads = vi.mocked(api.listFinishedJobs).mock.calls.length;
    // Read again each time it is opened.
    await act(async () => {
      details.open = false;
      fireEvent(details, new Event('toggle'));
      details.open = true;
      fireEvent(details, new Event('toggle'));
    });
    await screen.findByTestId('failed-job');
    expect(vi.mocked(api.listFinishedJobs).mock.calls.length).toBeGreaterThan(reads);
  });
});

describe('the document viewer', () => {
  it('asks a question about one passage', async () => {
    vi.spyOn(api, 'getDocumentContent').mockResolvedValue({
      filename: 'guide.md',
      chunks: [{ chunk_id: 'c1', page: 1, section: 'Intro', text: 'First chunk.', chunk_ordinal: 1 }],
      total_chunks: 1,
    });
    const onAsk = vi.fn();
    render(
      <DocumentViewer filename="guide.md" chunkId={null} onClose={vi.fn()} onAskAboutPassage={onAsk} />,
    );
    await userEvent.click(await screen.findByTestId('viewer-ask'));
    await userEvent.type(screen.getByTestId('viewer-ask-input'), 'What comes first?');
    await userEvent.click(screen.getByTestId('viewer-ask-submit'));
    expect(onAsk).toHaveBeenCalledWith('What comes first?', 'c1');
    await waitFor(() => expect(screen.queryByTestId('viewer-ask-input')).toBeNull());
  });
});

describe('the trace tab', () => {
  it('shows the answer status and history left out of the prompt', () => {
    const trace: TraceDetailResponse = {
      trace_id: 't1',
      created_at: 1,
      question: 'q',
      mode: 'sync',
      status: 'ok',
      config: null,
      candidates: [],
      prompt_messages: null,
      answer: 'a',
      cited_source_numbers: [],
      timings: { embed_ms: 1, search_ms: 1, rerank_ms: 1, generate_ms: 1, total_ms: 4, condense_ms: 0 },
      error: null,
      answer_status: 'uncited',
      truncated: true,
      dropped_history_messages: 2,
    };
    render(<TraceTab trace={trace} />);
    expect(screen.getByTestId('trace-answer-status')).toHaveTextContent(
      'answer uncited · cut off at the token limit',
    );
    expect(screen.getByTestId('trace-dropped-history')).toHaveTextContent('2 of the earliest');
  });
});
