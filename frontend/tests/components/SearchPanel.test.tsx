import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import SearchPanel from '../../src/components/SearchPanel';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

const RESULT = {
  rank: 1,
  filename: 'policy.pdf',
  page: 3,
  section: 'Leave',
  chunk_id: 'c1',
  chunk_ordinal: 4,
  text: 'Employees accrue twenty days of leave.',
  retrieval_score: 0.03,
  rerank_score: 0.91,
};

// The real client over a stubbed fetch, so the request the panel sends is checked too.
function stubSearch(status: number, body: unknown): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(async () =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function setup(props: Partial<Parameters<typeof SearchPanel>[0]> = {}) {
  const handlers = { onOpenSource: vi.fn(), onAuthFailure: vi.fn(() => false) };
  const view = render(
    <SearchPanel filenames={[]} tags={[]} resetKey={0} {...handlers} {...props} />,
  );
  return { ...handlers, ...view };
}

async function search(text: string) {
  await userEvent.type(screen.getByTestId('search-input'), text);
  await userEvent.click(screen.getByTestId('search-submit'));
}

describe('SearchPanel', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('lists ranked passages with their score and opens one in the viewer', async () => {
    stubSearch(200, { results: [RESULT], timings: {} });
    const { onOpenSource } = setup();

    await search('leave');

    expect(await screen.findByText('policy.pdf')).toBeInTheDocument();
    expect(screen.getByText('0.91')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('search-result'));
    expect(onOpenSource).toHaveBeenCalledWith('policy.pdf', 'c1', undefined);
  });

  it('asks where an expected document was lost and shows each result\'s leg ranks', async () => {
    const fetchMock = stubSearch(200, {
      results: [{ ...RESULT, dense_rank: 2, sparse_rank: null }],
      timings: {},
      explanation: {
        target: 'any passage of handbook.pdf',
        outcome: 'below_min_score',
        detail: 'The cross-encoder scored it 0.050, under the bar of 0.15 (RERANK_MIN_SCORE).',
      },
    });
    setup();
    await userEvent.type(screen.getByTestId('search-expect'), 'handbook.pdf');
    await search('leave');

    expect(await screen.findByTestId('search-explanation')).toHaveTextContent('under the bar');
    expect(screen.getByText(/dense #2 · BM25 #–/)).toBeInTheDocument();
    const body = JSON.parse(String((fetchMock.mock.calls[0] as unknown[])[1] && ((fetchMock.mock.calls[0] as unknown[])[1] as RequestInit).body));
    expect(body).toMatchObject({ explain: true, expect_filename: 'handbook.pdf' });
  });

  it('shows no leg ranks when the server read none (null without Explain)', async () => {
    stubSearch(200, { results: [{ ...RESULT, dense_rank: null, sparse_rank: null }], timings: {} });
    setup();
    await search('leave');
    expect(await screen.findByText('policy.pdf')).toBeInTheDocument();
    expect(screen.queryByText(/dense #/)).not.toBeInTheDocument();
  });

  it('groups results by document, remembers the search, and moves with j and k', async () => {
    localStorage.clear();
    const results = [
      { ...RESULT, chunk_id: 'a1', filename: 'a.pdf', rank: 1 },
      { ...RESULT, chunk_id: 'b1', filename: 'b.pdf', rank: 2 },
      { ...RESULT, chunk_id: 'a2', filename: 'a.pdf', rank: 3 },
    ];
    stubSearch(200, { results, timings: {} });
    setup();
    await search('leave');
    await screen.findAllByTestId('search-result');
    await userEvent.click(screen.getByTestId('search-group'));
    expect(screen.getAllByTestId('search-group-head').map((h) => h.textContent)).toEqual(['a.pdf', 'b.pdf']);
    expect(JSON.parse(localStorage.getItem('docrag-recent-searches') ?? '[]')).toEqual(['leave']);

    const buttons = screen.getAllByTestId('search-result');
    buttons[0].focus();
    await userEvent.keyboard('j');
    expect(document.activeElement).toBe(buttons[1]);
    await userEvent.keyboard('k');
    expect(document.activeElement).toBe(buttons[0]);
  });

  it('notes when the passages are only the closest ones', async () => {
    const weak = { results: [{ ...RESULT, rerank_score: 0.11 }], timings: {}, weak_matches: true };
    stubSearch(200, weak);
    setup();

    await search('laptop');

    expect(await screen.findByTestId('search-weak')).toHaveTextContent('No strong matches');
    expect(screen.getByTestId('search-status')).toHaveTextContent(
      'No strong matches; 1 closest passage shown.',
    );
    expect(screen.getByTestId('search-result')).toBeInTheDocument();

    stubSearch(200, { results: [RESULT], timings: {}, weak_matches: false });
    await search(' leave');
    await screen.findByText('0.91');
    expect(screen.queryByTestId('search-weak')).not.toBeInTheDocument();
    expect(screen.getByTestId('search-status')).toHaveTextContent('1 passage found.');
  });

  it('searches only the conversation scope', async () => {
    const fetchMock = stubSearch(200, { results: [], timings: {} });
    setup({ filenames: ['policy.pdf'], tags: ['hr'] });

    await search('leave');

    expect(await screen.findByText('No passages matched.')).toBeInTheDocument();
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/search$/);
    expect(JSON.parse(String(init.body))).toEqual({
      query: 'leave',
      filenames: ['policy.pdf'],
      tags: ['hr'],
    });
  });

  it('says the server is busy on a 429', async () => {
    stubSearch(429, { detail: 'Too many questions.' });
    setup();

    await search('leave');

    expect((await screen.findByTestId('search-error')).textContent).toContain(
      'busy answering questions',
    );
  });

  it("passes on the rate limit's own message, which says when to try again", async () => {
    stubSearch(429, { detail: 'Too many requests; try again in 12 s.' });
    setup();

    await search('leave');

    expect((await screen.findByTestId('search-error')).textContent).toBe(
      'Too many requests; try again in 12 s.',
    );
  });

  it('clears when the panel action bumps resetKey', async () => {
    stubSearch(200, { results: [RESULT], timings: {} });
    const { rerender, onOpenSource, onAuthFailure } = setup();
    await search('leave');
    await screen.findByTestId('search-result');

    rerender(
      <SearchPanel
        filenames={[]}
        tags={[]}
        resetKey={1}
        onOpenSource={onOpenSource}
        onAuthFailure={onAuthFailure}
      />,
    );

    expect(screen.queryByTestId('search-result')).not.toBeInTheDocument();
    expect(screen.getByTestId('search-input')).toHaveValue('');
  });

  it('reads out how many passages a search found', async () => {
    stubSearch(200, { results: [RESULT, { ...RESULT, chunk_id: 'c2', rank: 2 }] });
    setup();
    expect(screen.getByRole('status')).toHaveTextContent('');

    await search('leave');

    expect(await screen.findByRole('status')).toHaveTextContent('2 passages found.');
  });
});

function jsonFetch(body: unknown, status = 200): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(
    async () =>
      new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('SearchPanel passage picking', () => {
  it('asks the search question over only the ticked passages', async () => {
    jsonFetch({
      results: [1, 2].map((rank) => ({
        rank,
        filename: 'policy.pdf',
        page: rank,
        section: 'Leave',
        chunk_id: `c${rank}`,
        chunk_ordinal: rank,
        text: `passage ${rank}`,
        retrieval_score: 0.03,
        rerank_score: 0.9,
      })),
      timings: {},
    });
    const onAskAboutPassages = vi.fn();
    render(
      <SearchPanel
        filenames={[]}
        tags={[]}
        resetKey={0}
        onOpenSource={vi.fn()}
        onAuthFailure={() => false}
        onAskAboutPassages={onAskAboutPassages}
      />,
    );
    await userEvent.type(screen.getByTestId('search-input'), 'leave days');
    await userEvent.click(screen.getByTestId('search-submit'));
    const picks = await screen.findAllByTestId('search-pick');
    expect(screen.queryByTestId('search-ask-bar')).not.toBeInTheDocument();
    await userEvent.click(picks[1]);

    await userEvent.click(screen.getByTestId('search-ask-picked'));
    expect(onAskAboutPassages).toHaveBeenCalledWith('leave days', ['c2']);
  });
});

describe('a search’s filters', () => {
  it('sends its filters and marks the matching sentence', async () => {
    const search = vi.spyOn(api, 'searchPassages').mockResolvedValue({
      timings: { embed_ms: 1, search_ms: 1, rerank_ms: 1 },
      results: [
        {
          rank: 1,
          filename: 'office.txt',
          page: 1,
          section: 'Intro',
          chunk_id: 'c1',
          chunk_ordinal: 1,
          text: 'The office opens at nine. Parking passes are issued by reception.',
          retrieval_score: 0.03,
          rerank_score: 0.9,
          spans: [{ start: 26, end: 66, quote: 'Parking passes are issued by reception.' }],
        },
      ],
    });
    const onOpenSource = vi.fn();
    render(
      <SearchPanel
        filenames={['office.txt']}
        tags={[]}
        narrowing={{ page_min: 1, page_max: 4 }}
        resetKey={0}
        onOpenSource={onOpenSource}
        onAuthFailure={() => false}
      />,
    );
    expect(screen.getByTestId('search-scope')).toHaveTextContent('p.1–4');
    await userEvent.click(screen.getByText('Filters'));
    await userEvent.type(screen.getByTestId('search-filter-section'), 'Intro');
    await userEvent.type(screen.getByTestId('search-filter-count'), '3');
    await userEvent.type(screen.getByTestId('search-input'), 'parking');
    await userEvent.click(screen.getByTestId('search-submit'));

    expect(await screen.findByTestId('search-match')).toHaveTextContent(
      'Parking passes are issued by reception.',
    );
    expect(search).toHaveBeenCalledWith(
      {
        query: 'parking',
        filenames: ['office.txt'],
        page_min: 1,
        page_max: 4,
        section: 'Intro',
        rerank_top_k: 3,
      },
      expect.anything(),
    );
    await userEvent.click(screen.getByTestId('search-result'));
    expect(onOpenSource).toHaveBeenCalledWith('office.txt', 'c1', [
      'Parking passes are issued by reception.',
    ]);
  });
});

describe('similar passages', () => {
  it('searches from a result, without a query, and names what it is like', async () => {
    const search = vi.spyOn(api, 'searchPassages').mockResolvedValue({
      results: [
        {
          rank: 1,
          filename: 'a.pdf',
          page: 3,
          section: 'Leave',
          chunk_id: 'c1',
          chunk_ordinal: 1,
          text: 'Annual leave is twenty days.',
          retrieval_score: 0.03,
          rerank_score: 0.9,
        },
      ],
      timings: { embed_ms: 0, search_ms: 0, rerank_ms: 0 },
    } as never);
    render(
      <SearchPanel filenames={[]} tags={[]} resetKey={0} onOpenSource={vi.fn()} onAuthFailure={() => false} />,
    );
    await userEvent.type(screen.getByTestId('search-input'), 'leave');
    await userEvent.click(screen.getByTestId('search-submit'));
    await userEvent.click(await screen.findByTestId('search-similar'));

    expect(search).toHaveBeenLastCalledWith(
      expect.objectContaining({ query: '', like_chunk_id: 'c1' }),
      expect.anything(),
    );
    expect(await screen.findByTestId('search-like')).toHaveTextContent('Passages like a.pdf p.3');
  });
});

describe('search in the order an answer reads', () => {
  it('asks for order "answer" only while the box is ticked', async () => {
    const search = vi
      .spyOn(api, 'searchPassages')
      .mockResolvedValue({ results: [], timings: {}, weak_matches: false } as never);
    render(
      <SearchPanel
        filenames={[]}
        tags={[]}
        resetKey={0}
        onOpenSource={vi.fn()}
        onAuthFailure={() => false}
      />,
    );
    await userEvent.type(screen.getByTestId('search-input'), 'membership price');
    await userEvent.click(screen.getByTestId('search-submit'));
    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    expect(search.mock.calls[0][0]).not.toHaveProperty('order');
    await userEvent.click(screen.getByTestId('search-answer-order'));
    await userEvent.click(screen.getByTestId('search-submit'));
    await waitFor(() => expect(search).toHaveBeenCalledTimes(2));
    expect(search.mock.calls[1][0]).toMatchObject({ order: 'answer' });
    vi.restoreAllMocks();
  });
});

describe('a passage search that fails', () => {
  it('drops the last one’s picks, weak note and explanation with its results', async () => {
    vi.spyOn(api, 'searchPassages')
      .mockResolvedValueOnce({
        results: [
          { rank: 1, filename: 'a.md', page: 1, section: 'S', chunk_id: 'c1', chunk_ordinal: 0, text: 'T', retrieval_score: 0.1, rerank_score: 0.1 },
        ],
        weak_matches: true,
        explanation: { target: 'any passage of a.md', outcome: 'kept', message: 'It was found.' },
        timings: {},
      } as never)
      .mockRejectedValueOnce(new ApiClientError('Search failed on the server.', 500));
    render(
      <SearchPanel
        filenames={[]}
        tags={[]}
        resetKey={0}
        onOpenSource={vi.fn()}
        onAuthFailure={() => false}
        onAskAboutPassages={vi.fn()}
        onCollect={vi.fn()}
      />,
    );
    await userEvent.type(screen.getByTestId('search-input'), 'leave');
    await userEvent.click(screen.getByTestId('search-submit'));
    await userEvent.click(await screen.findByTestId('search-pick'));
    expect(screen.getByText('1 passage picked')).toBeInTheDocument();
    expect(document.body.textContent).toContain('any passage of a.md');

    await userEvent.click(screen.getByTestId('search-submit'));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.queryByText('1 passage picked')).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('any passage of a.md');
  });
});
