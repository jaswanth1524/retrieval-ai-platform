import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import type { BatchJobResponse } from '../../src/api/types';
import BatchDialog from '../../src/components/BatchDialog';
import VerifyDialog from '../../src/components/VerifyDialog';
import ViewerOutline from '../../src/components/ViewerOutline';
import OriginalPane from '../../src/components/viewer/OriginalPane';
import { usePanelList } from '../../src/hooks/usePanelList';
import { useOriginalPreview } from '../../src/hooks/viewer/useOriginalPreview';
import { readingWriter } from '../../src/utils/readingMemory';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const running: BatchJobResponse = {
  batch_id: 'b1',
  state: 'running',
  total: 2,
  done: 1,
  created_at: 1,
  answers: [{ question: 'a?', answer: { answer: 'Alpha.', sources: [] } }],
};

describe('pass 34: reading place', () => {
  it('writes the latest place at most every half second, and not the same one twice', () => {
    vi.useFakeTimers();
    const remember = vi.fn();
    const writer = readingWriter(remember);
    writer.remember('', 'a.pdf', 'c1');
    writer.remember('', 'a.pdf', 'c2');
    expect(remember).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(remember).toHaveBeenCalledTimes(1);
    expect(remember).toHaveBeenLastCalledWith('', 'a.pdf', 'c2');
    writer.remember('', 'a.pdf', 'c2');
    vi.advanceTimersByTime(500);
    expect(remember).toHaveBeenCalledTimes(1);
    writer.remember('team', 'a.pdf', 'c3');
    writer.flush();
    expect(remember).toHaveBeenLastCalledWith('team', 'a.pdf', 'c3');
  });
});

describe('pass 34: the original preview', () => {
  it('can be tried again after a failure, in the document’s workspace', async () => {
    const created = vi.fn(() => 'blob:pdf');
    Object.assign(URL, { createObjectURL: created, revokeObjectURL: vi.fn() });
    const fetchOriginal = vi
      .spyOn(api, 'getDocumentOriginal')
      .mockRejectedValueOnce(new ApiClientError('Server busy', 503))
      .mockResolvedValueOnce(new Blob(['%PDF']));
    const { result } = renderHook(() => useOriginalPreview('a.pdf', true, 'team'));
    await waitFor(() => expect(result.current?.error).toBe('Server busy'));
    expect(fetchOriginal).toHaveBeenCalledWith('a.pdf', expect.any(AbortSignal), 'team');
    act(() => result.current?.retry?.());
    await waitFor(() => expect(result.current?.url).toBe('blob:pdf'));
    expect(fetchOriginal).toHaveBeenCalledTimes(2);
  });

  it('offers no retry for an original that isn’t stored', async () => {
    vi.spyOn(api, 'getDocumentOriginal').mockRejectedValue(new ApiClientError('Not found', 404));
    const { result } = renderHook(() => useOriginalPreview('a.pdf', true));
    await waitFor(() => expect(result.current?.error).toContain('not stored'));
    expect(result.current?.retry).toBeUndefined();
    render(<OriginalPane filename="a.pdf" page={1} original={result.current} />);
    expect(screen.queryByTestId('viewer-original-retry')).not.toBeInTheDocument();
  });
});

describe('pass 34: contents of a document from another workspace', () => {
  it('reads the outline in the viewer’s workspace', async () => {
    const outline = vi.spyOn(api, 'documentOutline').mockResolvedValue({
      filename: 'a.pdf',
      sections: [],
      pages: [{ page: 1, chunk_id: 'c1' }],
      truncated: false,
    } as never);
    render(<ViewerOutline filename="a.pdf" workspace="team" onGoTo={vi.fn()} />);
    await waitFor(() => expect(outline).toHaveBeenCalledWith('a.pdf', expect.any(AbortSignal), 'team'));
  });
});

describe('pass 34: batch dialog', () => {
  it('announces only the progress line, and keeps following after a failed poll', async () => {
    const poll = vi
      .spyOn(api, 'batch')
      .mockRejectedValueOnce(new ApiClientError('Server busy', 503))
      .mockResolvedValue(running);
    render(<BatchDialog onClose={vi.fn()} resumeBatchId="b1" />);
    expect(await screen.findByText('Alpha.', undefined, { timeout: 6000 })).toBeInTheDocument();
    expect(poll.mock.calls.length).toBeGreaterThanOrEqual(2);
    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('1 of 2 answered');
    expect(status).not.toHaveTextContent('Alpha.');
  }, 10_000);

  it('says the batch is gone when it is no longer kept, and starts afresh', async () => {
    vi.spyOn(api, 'batch').mockRejectedValue(new ApiClientError('Not found', 404));
    render(<BatchDialog onClose={vi.fn()} resumeBatchId="gone" />);
    expect(await screen.findByTestId('batch-questions')).toBeInTheDocument();
  });

  it('tells the batch started to whoever opens it again', async () => {
    vi.spyOn(api, 'startBatch').mockResolvedValue({ batch_id: 'b9', total: 1 });
    vi.spyOn(api, 'batch').mockResolvedValue({ ...running, batch_id: 'b9' });
    const started = vi.fn();
    render(<BatchDialog onClose={vi.fn()} onStarted={started} />);
    await userEvent.type(screen.getByTestId('batch-questions'), 'a?');
    await userEvent.click(screen.getByTestId('batch-start'));
    expect(started).toHaveBeenCalledWith('b9', undefined);
  });
});

describe('pass 34: verify dialog', () => {
  it('clears the verdicts once the text is edited', async () => {
    vi.spyOn(api, 'verifyText').mockResolvedValue({
      sentences: [{ sentence: 'Leave is 28 days.', status: 'unsupported' }],
      more: false,
    } as never);
    render(<VerifyDialog initialText="Leave is 28 days." onClose={vi.fn()} onOpenSource={vi.fn()} />);
    await userEvent.click(screen.getByTestId('verify-run'));
    expect(await screen.findByTestId('verify-sentence')).toBeInTheDocument();
    await userEvent.type(screen.getByTestId('verify-text'), ' More.');
    expect(screen.queryByTestId('verify-sentence')).not.toBeInTheDocument();
  });
});

describe('pass 34: rail lists', () => {
  it('keep their rows while a Refresh reads them again', async () => {
    let finish: (items: string[]) => void = () => undefined;
    const fetchItems = vi
      .fn()
      .mockResolvedValueOnce(['one'])
      .mockImplementationOnce(() => new Promise<string[]>((resolve) => (finish = resolve)));
    const { result } = renderHook(() => usePanelList(true, fetchItems, vi.fn(), 'Could not load.'));
    await waitFor(() => expect(result.current.items).toEqual(['one']));
    act(() => result.current.load());
    expect(result.current.items).toEqual(['one']);
    expect(result.current.refreshing).toBe(true);
    await act(async () => finish(['two']));
    expect(result.current.items).toEqual(['two']);
    expect(result.current.refreshing).toBe(false);
  });

  it('drop another workspace’s rows at once', async () => {
    const fetchItems = vi.fn().mockResolvedValueOnce(['a']).mockImplementation(() => new Promise(() => undefined));
    const { result, rerender } = renderHook(
      ({ space }) => usePanelList(true, fetchItems, vi.fn(), 'Could not load.', space),
      { initialProps: { space: 'one' } },
    );
    await waitFor(() => expect(result.current.items).toEqual(['a']));
    rerender({ space: 'two' });
    expect(result.current.items).toBeNull();
  });
});
