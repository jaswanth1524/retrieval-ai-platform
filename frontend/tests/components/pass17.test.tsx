import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

describe('stored turns and scopes', () => {
  it('fills a missing timing stage with 0 and bounds what a turn holds', async () => {
    const { sanitizeTurn, sanitizeScope } = await import('../../src/hooks/chat/sanitize');
    const turn = sanitizeTurn({
      id: 't',
      role: 'assistant',
      content: 'x'.repeat(300_000),
      sources: [],
      timestamp: 1,
      timings: { total_ms: 10 },
      traceId: 'y'.repeat(500),
      model: 'm'.repeat(1000),
    });
    expect(turn?.timings?.embed_ms).toBe(0);
    expect(turn?.timings?.total_ms).toBe(10);
    expect(turn?.content.length).toBe(200_000);
    expect(turn?.traceId).toBeNull();
    expect(turn?.model?.length).toBe(200);
    const scope = sanitizeScope({
      filenames: [...Array.from({ length: 600 }, (_, i) => `f${i}.md`), 'f1.md'],
      tags: ['a', 'a', ...Array.from({ length: 30 }, (_, i) => `t${i}`)],
    });
    expect(scope?.filenames).toHaveLength(500);
    expect(scope?.tags).toHaveLength(20);
    expect(new Set(scope?.tags).size).toBe(20);
  });
});

describe('score report from ratings', () => {
  it('asks for the ratings-based report when the box is ticked', async () => {
    const { vi } = await import('vitest');
    const { ScoreReportView } = await import('../../src/components/TraceTools');
    const report = {
      current_min_score: 0.15,
      bin_edges: [0, 0.5, 1],
      answered: [0, 1],
      unanswered: [1, 0],
      answered_count: 1,
      unanswered_count: 1,
      note: 'n',
    };
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(
      async () => new Response(JSON.stringify(report), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    render(<ScoreReportView onClose={() => {}} ratingsAvailable />);
    await screen.findByText(/1 answered/);
    await userEvent.click(screen.getByTestId('score-report-by-ratings'));
    await screen.findByText(/1 answered/);
    const urls = fetchMock.mock.calls.map((call) => String(call[0]));
    expect(urls.some((url) => url.includes('labels=feedback'))).toBe(true);
    fetchMock.mockRestore();
  });
});

describe('viewer contents', () => {
  it('lists sections and goes to the page asked for', async () => {
    const { vi } = await import('vitest');
    const { api } = await import('../../src/api/client');
    const { default: ViewerOutline } = await import('../../src/components/ViewerOutline');
    vi.spyOn(api, 'documentOutline').mockResolvedValue({
      filename: 'h.pdf',
      total_chunks: 9,
      sections: [
        { section: 'Leave', page: 1, chunk_id: 'c1' },
        { section: 'Travel', page: 4, chunk_id: 'c5' },
      ],
      pages: [
        { section: 'Leave', page: 1, chunk_id: 'c1' },
        { section: 'Leave', page: 2, chunk_id: 'c3' },
        { section: 'Travel', page: 4, chunk_id: 'c5' },
      ],
    });
    const onGoTo = vi.fn();
    render(<ViewerOutline filename="h.pdf" onGoTo={onGoTo} />);
    await userEvent.click(await screen.findByText('Travel'));
    expect(onGoTo).toHaveBeenLastCalledWith('c5');
    // Page 3 has no passage of its own: the one running onto it (page 2's).
    await userEvent.type(screen.getByTestId('viewer-goto-page'), '3');
    await userEvent.click(screen.getByTestId('viewer-goto-submit'));
    expect(onGoTo).toHaveBeenLastCalledWith('c3');
    vi.restoreAllMocks();
  });
});

describe('selection actions', () => {
  it('offers ask, search and copy for text selected in a passage', async () => {
    const { vi } = await import('vitest');
    const { act } = await import('@testing-library/react');
    const { default: SelectionActions } = await import('../../src/components/SelectionActions');
    const onAsk = vi.fn();
    const onSearch = vi.fn();
    const passage = document.createElement('div');
    passage.setAttribute('data-quote-source', 'policy.pdf, p. 3');
    passage.textContent = 'Employees accrue twenty days of leave.';
    document.body.appendChild(passage);
    Range.prototype.getBoundingClientRect = () =>
      ({ top: 100, left: 20, width: 50, height: 10, bottom: 110, right: 70 }) as DOMRect;
    render(<SelectionActions onAsk={onAsk} onSearch={onSearch} />);
    await act(async () => {
      const range = document.createRange();
      range.selectNodeContents(passage);
      const selection = document.getSelection()!;
      selection.removeAllRanges();
      selection.addRange(range);
      document.dispatchEvent(new Event('selectionchange'));
      await new Promise((resolve) => requestAnimationFrame(() => resolve(null)));
    });
    await userEvent.click(await screen.findByTestId('selection-search'));
    expect(onSearch).toHaveBeenCalledWith('Employees accrue twenty days of leave.');
    passage.remove();
  });
});
