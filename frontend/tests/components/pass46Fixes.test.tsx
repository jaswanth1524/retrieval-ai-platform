import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import type { TraceDetailResponse, TraceSummaryResponse } from '../../src/api/types';
import TracesPanel from '../../src/components/TracesPanel';
import TraceTab from '../../src/components/inspector/TraceTab';
import Backups from '../../src/components/settings/admin/Backups';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
});

/** Let what is pending answer, ``ms`` later. */
const pass = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

describe('pass 46: "Back up now"', () => {
  const listing = (...names: string[]) =>
    ({ backups: names.map((name) => ({ name, created_at: 1, size: 10, verified: null })), interval_hours: 24, keep: 3 }) as never;
  const OLD = 'docrag-20261101-000000.zip';
  const NEW = 'docrag-20261102-000000.zip';
  const WRITING = 'A backup is being written…';

  async function setup() {
    vi.useFakeTimers();
    const list = vi.spyOn(api, 'listBackups').mockResolvedValue(listing(OLD));
    vi.spyOn(api, 'runBackup').mockResolvedValue(undefined as never);
    render(<Backups />);
    await pass();
    fireEvent.click(screen.getByTestId('backups-run'));
    await pass();
    expect(screen.getByRole('status')).toHaveTextContent(WRITING);
    return list;
  }

  it('is still followed after a failed read of the list', async () => {
    const list = await setup();
    list.mockRejectedValueOnce(new ApiClientError('Bad gateway', 502)).mockResolvedValue(listing(OLD, NEW));
    await pass(5_000);
    expect(screen.getByRole('status')).toHaveTextContent(WRITING);
    await pass(5_000);
    expect(screen.getByRole('status')).toHaveTextContent('The backup is written.');
  });

  it.each([
    ['a slow backup', () => Promise.resolve(listing(OLD))],
    ['a list that can’t be read', () => Promise.reject(new ApiClientError('Bad gateway', 502))],
  ])('says to look again when it gives up: %s', async (_name, reply) => {
    const list = await setup();
    list.mockImplementation(reply);
    await pass(60_000);
    expect(screen.getByRole('status')).toHaveTextContent(
      'The backup isn’t listed yet. Press Refresh to look again.',
    );
    // Refresh, once it is there, doesn't leave that sentence beside it.
    list.mockResolvedValue(listing(OLD, NEW));
    fireEvent.click(screen.getByTestId('backups-refresh'));
    await pass();
    expect(screen.queryByText(/isn’t listed yet/)).not.toBeInTheDocument();
  });
});

describe('pass 46: traces', () => {
  const summary = (id: string): TraceSummaryResponse => ({
    trace_id: id, created_at: 1, question: `Question ${id}`, mode: 'sync', status: 'ok',
    llm_provider: 'ollama', total_ms: 10, candidate_count: 1, kept_count: 1,
  });
  const detail = (id: string): TraceDetailResponse => ({
    trace_id: id, created_at: 1, question: 'q', mode: 'sync', status: 'ok', config: null, candidates: [],
    prompt_messages: null, answer: 'a', cited_source_numbers: [], error: null,
    timings: { embed_ms: 1, search_ms: 1, rerank_ms: 1, generate_ms: 1, total_ms: 4, condense_ms: 0 },
  });

  it('with two picked the button stops comparing, and a third pick starts a new pair', async () => {
    vi.spyOn(api, 'getTrace').mockImplementation(async (id) => detail(id));
    render(<TracesPanel traces={['a', 'b', 'c'].map(summary)} error={null} onSelect={vi.fn()} />);
    const button = screen.getByTestId('traces-compare');
    const rows = screen.getAllByTestId('traces-panel-row');
    await userEvent.click(button);
    expect(button).toHaveTextContent('pick two…');
    await userEvent.click(rows[0]);
    expect(button).toHaveTextContent('pick one more…');
    await userEvent.click(rows[1]);
    expect(button).toHaveTextContent('stop comparing');

    await userEvent.click(rows[2]);
    expect(rows.map((row) => row.getAttribute('aria-pressed'))).toEqual(['false', 'false', 'true']);
    expect(button).toHaveTextContent('pick one more…');
  });

  it('a trace id can be copied over plain HTTP, and "copied" is that trace’s own', async () => {
    const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    const execCommand = document.execCommand;
    const copied: string[] = [];
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = () => {
      copied.push(document.querySelector<HTMLTextAreaElement>('textarea[readonly]')!.value);
      return true;
    };
    try {
      const { rerender } = render(<TraceTab trace={detail('trace-1')} />);
      fireEvent.click(screen.getByTestId('trace-copy-id'));
      await waitFor(() => expect(screen.getByTestId('trace-copy-id')).toHaveTextContent('copied'));
      expect(copied).toEqual(['trace-1']);
      rerender(<TraceTab trace={detail('trace-2')} />);
      expect(screen.getByTestId('trace-copy-id')).toHaveTextContent(/^copy$/);
    } finally {
      if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
      else delete (navigator as { clipboard?: unknown }).clipboard;
      document.execCommand = execCommand;
    }
  });
});
