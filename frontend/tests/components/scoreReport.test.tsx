import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import { ScoreReportView } from '../../src/components/TraceTools';

const REPORT = {
  current_min_score: 0.15,
  bin_edges: [0, 1],
  answered: [25],
  unanswered: [25],
  answered_count: 25,
  unanswered_count: 25,
  suggested_min_score: 0.3,
  note: 'from 50 traced questions',
  would_change: 4,
};

afterEach(() => vi.restoreAllMocks());

describe('the suggested bar applied', () => {
  it('is worked out and applied by the server, with the labels shown', async () => {
    vi.spyOn(api, 'scoreReport').mockResolvedValue(REPORT as never);
    const calibrate = vi
      .spyOn(api, 'calibrate')
      .mockResolvedValue({ ...REPORT, suggested_min_score: 0.32, applied: true } as never);
    const put = vi.spyOn(api, 'putWorkspaceSettings');
    render(<ScoreReportView onClose={() => {}} canApply />);
    await userEvent.click(await screen.findByTestId('score-report-apply'));
    expect(calibrate).toHaveBeenCalledWith({ apply: true, labels: 'model' });
    expect(put).not.toHaveBeenCalled();
    expect(await screen.findByTestId('score-report-applied')).toHaveTextContent('now uses 0.32');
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
