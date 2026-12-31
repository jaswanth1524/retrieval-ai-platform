import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import { useLastJobs } from '../../src/hooks/useLastJobs';
import type { ToastInput } from '../../src/hooks/useToasts';
import { LAST_JOBS_STORAGE_KEY, keepJob, readLastJobs, type JobKind } from '../../src/utils/lastJobs';

/* The batch and the extraction last started, by workspace: found again after a reload or
   a switch, and said when they end with their dialog closed. */

const job = (state: string, done = 3) => ({ state, done, total: 3, answers: [], rows: [] }) as never;
let batch: ReturnType<typeof vi.spyOn>;
let toasts: ToastInput[];
const show = vi.fn();
const dismiss = vi.fn();
const CLOSED = { batch: false, extraction: false };

beforeEach(() => {
  vi.useFakeTimers();
  toasts = [];
  batch = vi.spyOn(api, 'batch').mockResolvedValue(job('running')) as never;
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  show.mockClear();
  dismiss.mockClear();
  localStorage.clear();
});

const push = (toast: ToastInput) => {
  toasts.push(toast);
  return 'toast';
};
function mount(workspace = '', open: Record<JobKind, boolean> = CLOSED) {
  return renderHook((props) => useLastJobs({ ...props, push, dismiss, show }), {
    initialProps: { workspace, open },
  });
}
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

describe('what is stored', () => {
  it('is only used where it makes sense', () => {
    for (const bad of [
      'not json',
      '{}',
      '[null, 1, "x"]',
      '[{"kind":"other","workspace":"","id":"a"}]',
      '[{"kind":"batch","workspace":"Not A Name","id":"a"}]',
      '[{"kind":"batch","workspace":"","id":"../documents"}]',
      '[{"kind":"batch","workspace":"","id":7}]',
    ]) {
      localStorage.setItem(LAST_JOBS_STORAGE_KEY, bad);
      expect(readLastJobs(), bad).toEqual([]);
    }
    localStorage.setItem(
      LAST_JOBS_STORAGE_KEY,
      '[{"kind":"batch","workspace":"legal","id":"a1"},{"kind":"batch","workspace":"legal","id":"b2"}]',
    );
    expect(readLastJobs()).toEqual([{ kind: 'batch', workspace: 'legal', id: 'a1', told: false }]);
  });
});

describe('the last job', () => {
  it('is found again after a reload, in its own workspace', async () => {
    const first = mount('legal');
    act(() => first.result.current.started('batch', 'b1', 'legal'));
    act(() => first.result.current.started('extraction', 'x1', 'legal'));
    first.unmount();

    const { result, rerender } = mount('legal');
    expect(result.current).toMatchObject({ lastBatch: 'b1', lastExtraction: 'x1' });
    rerender({ workspace: 'finance', open: CLOSED });
    expect(result.current).toMatchObject({ lastBatch: null, lastExtraction: null });
    act(() => result.current.started('batch', 'b2', 'finance'));
    rerender({ workspace: 'legal', open: CLOSED });
    expect(result.current.lastBatch).toBe('b1');
  });

  it('is forgotten once the server no longer has it', async () => {
    keepJob({ kind: 'batch', workspace: '', id: 'b1', told: false });
    batch.mockRejectedValue(new ApiClientError('No such batch.', 404));
    const { result } = mount();
    await wait(1000);
    expect(result.current.lastBatch).toBeNull();
    expect(localStorage.getItem(LAST_JOBS_STORAGE_KEY)).toBeNull();
    expect(toasts).toEqual([]);
  });

  it('started in another tab is known here', () => {
    const { result } = mount();
    keepJob({ kind: 'batch', workspace: '', id: 'b9', told: false });
    act(() => void window.dispatchEvent(new StorageEvent('storage', { key: LAST_JOBS_STORAGE_KEY })));
    expect(result.current.lastBatch).toBe('b9');
  });
});

describe('a job that ends with its dialog closed', () => {
  it('is said once, with a way to its results', async () => {
    const first = mount();
    act(() => first.result.current.started('batch', 'b1', ''));
    await wait(11_000);
    expect(toasts).toEqual([]);
    batch.mockResolvedValue(job('done'));
    await wait(10_000);
    expect(toasts).toHaveLength(1);
    expect(toasts[0]).toMatchObject({ title: 'The batch is done', body: '3 questions answered.', sticky: true });
    toasts[0].action!.run();
    expect(show).toHaveBeenCalledWith('batch');

    const calls = batch.mock.calls.length;
    await wait(60_000);
    expect(batch).toHaveBeenCalledTimes(calls);
    first.unmount();
    const { result } = mount();
    await wait(60_000);
    expect(toasts).toHaveLength(1);
    // Its results are still there to be opened.
    expect(result.current.lastBatch).toBe('b1');
  });

  it('is not said while the dialog is open, nor after its end was seen there', async () => {
    batch.mockResolvedValue(job('done'));
    const { result, rerender } = mount('', { batch: true, extraction: false });
    act(() => result.current.started('batch', 'b1', ''));
    await wait(60_000);
    expect(batch).not.toHaveBeenCalled();
    act(() => result.current.seen('batch', 'b1'));
    rerender({ workspace: '', open: CLOSED });
    await wait(60_000);
    expect(toasts).toEqual([]);
  });

  it('is said of a failed one with the reason, and not of one stopped', async () => {
    batch.mockResolvedValueOnce(job('cancelled'));
    const { result } = mount();
    act(() => result.current.started('batch', 'b1', ''));
    await wait(5_000);
    expect(toasts).toEqual([]);
    batch.mockResolvedValue({ state: 'failed', done: 0, error: 'The model went away.' });
    act(() => result.current.started('batch', 'b2', ''));
    await wait(5_000);
    expect(toasts.at(-1)).toMatchObject({ tone: 'bad', title: 'The batch failed', body: 'The model went away.' });
  });

  it('names the workspace when another is in use, and is read there', async () => {
    vi.spyOn(api, 'extraction').mockResolvedValue(job('done', 1));
    keepJob({ kind: 'extraction', workspace: 'legal', id: 'x1', told: false });
    mount('finance');
    await wait(1000);
    expect(api.extraction).toHaveBeenCalledWith('x1', undefined, 'legal');
    expect(toasts[0]).toMatchObject({
      title: 'The extraction is done in the workspace “legal”',
      body: '1 document read.',
    });
    expect(toasts[0].action).toBeUndefined();
  });

  it('is not said by two tabs', async () => {
    batch.mockResolvedValue(job('done'));
    keepJob({ kind: 'batch', workspace: '', id: 'b1', told: false });
    mount();
    mount();
    await wait(1000);
    expect(toasts).toHaveLength(1);
  });

  it('is followed through failed reads, less and less often', async () => {
    keepJob({ kind: 'batch', workspace: '', id: 'b1', told: false });
    batch.mockRejectedValue(new ApiClientError('Down', 503));
    mount();
    await wait(1000 + 10_000 + 20_000 + 40_000);
    expect(batch).toHaveBeenCalledTimes(4);
    batch.mockResolvedValue(job('done'));
    await wait(80_000);
    expect(toasts).toHaveLength(1);
  });
});
