import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ApiClientError,
  api,
  apiErrorMessage,
  extractErrorDetail,
  getWorkspace,
  onWorkspaceMissing,
  setWorkspace,
  uploadTimeoutMs,
} from '../../src/api/client';

afterEach(() => {
  vi.unstubAllGlobals();
});

// The request body a fetch mock was called with (calls are untyped tuples).
function sentBody(mock: { mock: { calls: unknown[][] } }, call: number): string {
  return String((mock.mock.calls[call][1] as RequestInit).body);
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

// A complete (done-only) answer stream: the request body is the same for every question,
// so these tests read it from whichever fetch call carried it.
function doneStream(): Response {
  const frame = `data: ${JSON.stringify({ type: 'done', answer: 'x', sources: [], timings: null })}\n\n`;
  return new Response(frame, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

function ask(
  question: string,
  provider?: Parameters<typeof api.askQuestionStream>[1],
  overrides?: Parameters<typeof api.askQuestionStream>[2],
  options?: Parameters<typeof api.askQuestionStream>[7],
) {
  return api.askQuestionStream(question, provider, overrides, undefined, undefined, {}, undefined, options);
}

describe('extractErrorDetail', () => {
  it('returns a plain string detail (this app\'s custom exception handlers)', async () => {
    const response = jsonResponse(409, { detail: 'Re-ingest documents before querying.' });

    expect(await extractErrorDetail(response)).toBe('Re-ingest documents before querying.');
  });

  it('joins a FastAPI validation-error array detail (422)', async () => {
    const response = jsonResponse(422, {
      detail: [
        { loc: ['body', 'question'], msg: 'String should have at least 1 character', type: 'string_too_short' },
      ],
    });

    expect(await extractErrorDetail(response)).toBe('String should have at least 1 character');
  });

  it('falls back to a generic message for a non-JSON body', async () => {
    const response = new Response('not json', { status: 500 });

    expect(await extractErrorDetail(response)).toBe('API returned HTTP 500.');
  });
});

describe('api client', () => {
  it('throws ApiClientError on a network failure', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockRejectedValue(new TypeError('Failed to fetch')),
    );

    await expect(api.health()).rejects.toBeInstanceOf(ApiClientError);
  });

  it('includes llm_provider in the body when a provider is passed', async () => {
    const fetchMock = vi.fn(async () => doneStream());
    vi.stubGlobal('fetch', fetchMock);

    await ask('hi', 'openai');

    const body = JSON.parse(sentBody(fetchMock, 0));
    expect(body).toEqual({ question: 'hi', llm_provider: 'openai' });
  });

  it('sends tags and use_cache=false only when asked to', async () => {
    // A fresh Response per call: a body can only be read once.
    const fetchMock = vi.fn(async () => doneStream());
    vi.stubGlobal('fetch', fetchMock);

    await ask('hi', undefined, undefined, { tags: ['legal'], bypassCache: true });
    await ask('hi', undefined, undefined, { tags: [] });

    expect(JSON.parse(sentBody(fetchMock, 0))).toEqual({
      question: 'hi',
      tags: ['legal'],
      use_cache: false,
    });
    expect(JSON.parse(sentBody(fetchMock, 1))).toEqual({ question: 'hi' });
  });

  it('replaces a document\'s tags with a PATCH', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { filename: 'a b.pdf', tags: ['x'] }));
    vi.stubGlobal('fetch', fetchMock);

    const result = await api.setDocumentTags('a b.pdf', ['x']);

    expect(result.tags).toEqual(['x']);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain('/documents/a%20b.pdf/tags');
    expect(init.method).toBe('PATCH');
    expect(JSON.parse(String(init.body))).toEqual({ tags: ['x'] });
  });

  it('omits llm_provider from the body when no provider is passed', async () => {
    const fetchMock = vi.fn(async () => doneStream());
    vi.stubGlobal('fetch', fetchMock);

    await ask('hi');

    const body = JSON.parse(sentBody(fetchMock, 0));
    expect(body).toEqual({ question: 'hi' });
    expect('llm_provider' in body).toBe(false);
  });

  it('includes only the set override fields in the body', async () => {
    const fetchMock = vi.fn(async () => doneStream());
    vi.stubGlobal('fetch', fetchMock);

    await ask('hi', undefined, {
      rerankTopK: 3,
      maxContextChunks: null,
      llmTemperature: 1.5,
    });

    const body = JSON.parse(sentBody(fetchMock, 0));
    expect(body).toEqual({ question: 'hi', rerank_top_k: 3, llm_temperature: 1.5 });
    expect('max_context_chunks' in body).toBe(false);
  });

  it('omits all override fields when overrides is undefined or all null', async () => {
    const fetchMock = vi.fn(async () => doneStream());
    vi.stubGlobal('fetch', fetchMock);

    await ask('hi', undefined, {
      rerankTopK: null,
      maxContextChunks: null,
      llmTemperature: null,
    });

    const body = JSON.parse(sentBody(fetchMock, 0));
    expect(body).toEqual({ question: 'hi' });
  });

  it('aborts and reports a timeout when a request runs past its budget', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted.', 'AbortError'));
        });
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const promise = api.health();
    const assertion = expect(promise).rejects.toMatchObject({
      name: 'ApiClientError',
      message: 'The server stopped responding.',
    });
    await vi.advanceTimersByTimeAsync(15_000);
    await assertion;

    vi.useRealTimers();
  });

  it('times out a readiness check the server never answers', async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal(
        'fetch',
        vi.fn(
          (_url: string, init?: RequestInit) =>
            new Promise((_resolve, reject) => {
              init?.signal?.addEventListener('abort', () =>
                reject(new DOMException('The operation was aborted.', 'AbortError')),
              );
            }),
        ),
      );
      const assertion = expect(api.readiness()).rejects.toMatchObject({
        message: 'The server stopped responding.',
      });
      await vi.advanceTimersByTimeAsync(15_000);
      await assertion;
    } finally {
      vi.useRealTimers();
    }
  });

  it('times out a response whose body stalls after the headers', async () => {
    // The timeout used to be cleared as soon as the headers arrived.
    vi.useFakeTimers();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => ({
        ok: true,
        status: 200,
        headers: new Headers(),
        json: () =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => {
              reject(new DOMException('The operation was aborted.', 'AbortError'));
            });
          }),
      })),
    );

    const promise = api.health();
    const assertion = expect(promise).rejects.toMatchObject({
      name: 'ApiClientError',
      message: 'The server stopped responding.',
    });
    await vi.advanceTimersByTimeAsync(15_000);
    await assertion;

    vi.useRealTimers();
  });

  it('aborts the underlying fetch when a caller-provided signal is aborted', async () => {
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted.', 'AbortError'));
        });
      });
    });
    vi.stubGlobal('fetch', fetchMock);
    const controller = new AbortController();

    const promise = api.health(controller.signal);
    controller.abort();

    await expect(promise).rejects.toMatchObject({ name: 'ApiClientError' });
  });
});

describe('uploadDocument', () => {
  it('posts multipart form data and returns the accepted job envelope', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse(202, { job_id: 'job-1', filename: 'guide.txt', state: 'queued' }));
    vi.stubGlobal('fetch', fetchMock);
    const file = new File(['content'], 'guide.txt', { type: 'text/plain' });

    const result = await api.uploadDocument(file);

    expect(result).toEqual({ job_id: 'job-1', filename: 'guide.txt', state: 'queued' });
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.method).toBe('POST');
    expect(init.body).toBeInstanceOf(FormData);
  });
});

describe('deleteDocument', () => {
  it('sends a DELETE request to the encoded filename path', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse(200, { filename: 'a b.pdf', points_deleted: 3 }));
    vi.stubGlobal('fetch', fetchMock);

    const result = await api.deleteDocument('a b.pdf');

    expect(result).toEqual({ filename: 'a b.pdf', points_deleted: 3 });
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toBe('/documents/a%20b.pdf');
    expect((init as RequestInit).method).toBe('DELETE');
  });
});

describe('reindexDocument', () => {
  it('POSTs to the encoded per-document reindex route', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse(202, { job_id: 'j1', filename: 'a b.md', state: 'queued' }),
    );
    vi.stubGlobal('fetch', fetchMock);

    const accepted = await api.reindexDocument('a b.md');

    expect(accepted.job_id).toBe('j1');
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/documents\/a%20b\.md\/reindex$/);
    expect(init.method).toBe('POST');
  });
});

describe('reindexStaleDocuments', () => {
  it('POSTs to the bulk reindex route and returns jobs plus deferrals', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse(202, { jobs: [{ job_id: 'j1', filename: 'a.md', state: 'queued' }], deferred: ['b.md'] }),
    );
    vi.stubGlobal('fetch', fetchMock);

    const result = await api.reindexStaleDocuments();

    expect(result.deferred).toEqual(['b.md']);
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/documents\/reindex$/);
    expect(fetchMock.mock.calls[0][1].method).toBe('POST');
  });
});

describe('getDocumentContent', () => {
  it('requests the encoded content path', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse(200, { filename: 'a b.md', chunks: [] }));
    vi.stubGlobal('fetch', fetchMock);

    const result = await api.getDocumentContent('a b.md');

    expect(result).toEqual({ filename: 'a b.md', chunks: [] });
    expect(String(fetchMock.mock.calls[0][0])).toBe('/documents/a%20b.md/content');
  });
});

describe('listTraces', () => {
  it('requests the traces list endpoint', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { traces: [] }));
    vi.stubGlobal('fetch', fetchMock);

    const result = await api.listTraces();

    expect(result).toEqual({ traces: [] });
    expect(String(fetchMock.mock.calls[0][0])).toBe('/traces');
  });
});

describe('pollDocumentJob', () => {
  it('polls until a terminal state and calls onProgress for each poll', async () => {
    vi.useFakeTimers();
    const responses = [
      { job_id: 'j1', filename: 'a.txt', state: 'embedding', chunks_total: 4, chunks_done: 2, error: null, result: null },
      { job_id: 'j1', filename: 'a.txt', state: 'done', chunks_total: 4, chunks_done: 4, error: null, result: { filename: 'a.txt', sections_parsed: 1, chunks_ingested: 4, collection_name: 'c' } },
    ];
    let call = 0;
    const fetchMock = vi.fn(async () => jsonResponse(200, responses[call++]));
    vi.stubGlobal('fetch', fetchMock);
    const onProgress = vi.fn();

    const promise = api.pollDocumentJob('j1', onProgress);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(1000);
    const result = await promise;

    expect(result.state).toBe('done');
    expect(onProgress).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });

  const embedding = { job_id: 'j1', filename: 'a.txt', state: 'embedding', chunks_total: 4, chunks_done: 2, error: null, result: null };
  const done = { ...embedding, state: 'done', chunks_done: 4 };

  it('backs off between polls up to a 5s ceiling', async () => {
    vi.useFakeTimers();
    try {
      const fetchMock = vi.fn(async () => jsonResponse(200, embedding));
      vi.stubGlobal('fetch', fetchMock);
      const controller = new AbortController();
      const promise = api.pollDocumentJob('j1', undefined, controller.signal).catch(() => undefined);

      await vi.advanceTimersByTimeAsync(0);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(1_000); // 1s
      expect(fetchMock).toHaveBeenCalledTimes(2);
      await vi.advanceTimersByTimeAsync(1_499);
      expect(fetchMock).toHaveBeenCalledTimes(2); // second wait is 1.5s
      await vi.advanceTimersByTimeAsync(1);
      expect(fetchMock).toHaveBeenCalledTimes(3);
      await vi.advanceTimersByTimeAsync(60_000);
      // 2.25s, 3.375s, then capped at 5s: one poll per 5s from here on.
      const calls = fetchMock.mock.calls.length;
      await vi.advanceTimersByTimeAsync(50_000);
      expect(fetchMock.mock.calls.length - calls).toBe(10);
      controller.abort();
      await promise;
    } finally {
      vi.useRealTimers();
    }
  });

  it('polls again after 1s whenever the job has moved on', async () => {
    vi.useFakeTimers();
    try {
      const queued = { ...embedding, state: 'queued', chunks_done: 0 };
      const sequence = [queued, queued, queued, embedding, done];
      let call = 0;
      const fetchMock = vi.fn(async () => jsonResponse(200, sequence[call++]));
      vi.stubGlobal('fetch', fetchMock);
      const promise = api.pollDocumentJob('j1');

      await vi.advanceTimersByTimeAsync(0); // queued
      await vi.advanceTimersByTimeAsync(1_000); // queued, unchanged: next wait 1.5s
      await vi.advanceTimersByTimeAsync(1_500); // queued: next wait 2.25s
      await vi.advanceTimersByTimeAsync(2_250); // embedding: moved, so back to 1s
      expect(fetchMock).toHaveBeenCalledTimes(4);
      await vi.advanceTimersByTimeAsync(1_000);
      expect((await promise).state).toBe('done');
      expect(fetchMock).toHaveBeenCalledTimes(5);
    } finally {
      vi.useRealTimers();
    }
  });

  it('rides out a few transient poll failures but not a 4xx', async () => {
    vi.useFakeTimers();
    try {
      const sequence = [
        () => Promise.reject(new TypeError('network down')),
        async () => jsonResponse(503, { detail: 'busy' }),
        async () => jsonResponse(200, done),
      ];
      let call = 0;
      vi.stubGlobal('fetch', vi.fn(() => sequence[call++]()));
      const promise = api.pollDocumentJob('j1');
      await vi.advanceTimersByTimeAsync(10_000);
      await expect(promise).resolves.toMatchObject({ state: 'done' });

      // A restart that loads its models for a minute and a half: the job goes on after it.
      let down = true;
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => {
          if (down) throw new TypeError('connection refused');
          return jsonResponse(200, done);
        }),
      );
      const restarted = api.pollDocumentJob('j1');
      await vi.advanceTimersByTimeAsync(90_000);
      down = false;
      await vi.advanceTimersByTimeAsync(5_000);
      await expect(restarted).resolves.toMatchObject({ state: 'done' });

      vi.stubGlobal('fetch', vi.fn(async () => jsonResponse(404, { detail: 'Unknown job.' })));
      await expect(api.pollDocumentJob('gone')).rejects.toMatchObject({ statusCode: 404 });
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('askQuestionStream', () => {
  function sseResponse(frames: string[]): Response {
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const frame of frames) controller.enqueue(encoder.encode(frame));
        controller.close();
      },
    });
    return new Response(stream, {
      status: 200,
      headers: { 'Content-Type': 'text/event-stream' },
    });
  }

  it('parses sources, delta, and done SSE events in order', async () => {
    const frames = [
      `data: ${JSON.stringify({ type: 'sources', sources: [], trace_id: 'trace-1' })}\n\n`,
      `data: ${JSON.stringify({ type: 'delta', text: 'Hel' })}\n\n`,
      `data: ${JSON.stringify({ type: 'delta', text: 'lo' })}\n\n`,
      `data: ${JSON.stringify({
        type: 'done',
        answer: 'Hello',
        sources: [],
        timings: { embed_ms: 1, search_ms: 1, rerank_ms: 1, generate_ms: 1, total_ms: 4 },
        trace_id: 'trace-1',
      })}\n\n`,
    ];
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(sseResponse(frames)));

    const onSources = vi.fn();
    const onDelta = vi.fn();
    const onDone = vi.fn();

    await api.askQuestionStream('hi', undefined, undefined, undefined, undefined, {
      onSources,
      onDelta,
      onDone,
    });

    expect(onSources).toHaveBeenCalledWith([], 'trace-1');
    expect(onDelta).toHaveBeenNthCalledWith(1, 'Hel');
    expect(onDelta).toHaveBeenNthCalledWith(2, 'lo');
    expect(onDone).toHaveBeenCalledWith(
      'Hello',
      [],
      { embed_ms: 1, search_ms: 1, rerank_ms: 1, generate_ms: 1, total_ms: 4 },
      'trace-1',
      false,
      // An older server sends no grounding fields.
      { answerStatus: undefined, topRerankScore: undefined },
    );
  });

  it('sends a document task to the summary route with only the fields it uses', async () => {
    const frames = [
      `data: ${JSON.stringify({ type: 'stage', stage: 'summarizing', step: 2, steps: 5 })}\n\n`,
      `data: ${JSON.stringify({
        type: 'done',
        answer: 'Summary [1]',
        sources: [],
        timings: null,
        trace_id: null,
        chunks_read: 40,
        chunks_total: 300,
      })}\n\n`,
    ];
    const fetchMock = vi.fn().mockResolvedValue(sseResponse(frames));
    vi.stubGlobal('fetch', fetchMock);
    const onStage = vi.fn();
    const onDone = vi.fn();

    await api.askQuestionStream(
      'Summarize a.pdf',
      'ollama',
      { rerankTopK: 5, maxContextChunks: 4, llmTemperature: 0.3 },
      ['scoped.pdf'],
      [{ role: 'user', content: 'earlier' }],
      { onStage, onDone },
      undefined,
      {
        task: { mode: 'summarize', filenames: ['a.pdf'], instruction: 'risks' },
        tags: ['finance'],
        bypassCache: true,
      },
    );

    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/questions\/summary\/stream$/);
    expect(JSON.parse(sentBody(fetchMock, 0))).toEqual({
      mode: 'summarize',
      filenames: ['a.pdf'],
      instruction: 'risks',
      llm_provider: 'ollama',
      llm_temperature: 0.3,
      use_cache: false,
    });
    expect(onStage).toHaveBeenCalledWith('summarizing', { step: 2, steps: 5 });
    expect(onDone.mock.calls[0][5]).toMatchObject({ coverage: { read: 40, total: 300 } });
  });

  it('reports follow-ups sent after done, keeping only strings', async () => {
    const frames = [
      `data: ${JSON.stringify({ type: 'done', answer: 'a [1]', sources: [], timings: null, trace_id: null })}\n\n`,
      `data: ${JSON.stringify({ type: 'followups', questions: ['Next?', 7, 'More?'] })}\n\n`,
    ];
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(sseResponse(frames)));
    const onFollowups = vi.fn();

    await api.askQuestionStream('q', undefined, undefined, undefined, undefined, { onFollowups });

    expect(onFollowups).toHaveBeenCalledWith(['Next?', 'More?']);
  });

  it('reads frames the way any SSE source may send them', async () => {
    // CRLF endings (a proxy rewrote them), a comment, one event's data split over two
    // lines and split across chunks, no space after the colon, and a last frame with
    // no blank line after it.
    const done = JSON.stringify({
      type: 'done',
      answer: 'Hello',
      sources: [],
      timings: { embed_ms: 1, search_ms: 1, rerank_ms: 1, generate_ms: 1, total_ms: 4 },
      trace_id: null,
    });
    const frames = [
      ': ping\r\n\r\n',
      'data: {"type": "delta",\r\ndata:  "text": "Hel"}\r',
      '\n\r\n',
      'data:{"type": "delta", "text": "lo"}\n\n',
      `data: ${done}`,
    ];
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(sseResponse(frames)));
    const onDelta = vi.fn();
    const onDone = vi.fn();

    await api.askQuestionStream('hi', undefined, undefined, undefined, undefined, { onDelta, onDone });

    expect(onDelta.mock.calls).toEqual([['Hel'], ['lo']]);
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(onDone.mock.calls[0][0]).toBe('Hello');
  });

  it('reports a mid-stream abort as ApiClientError, not a raw DOMException', async () => {
    // The response headers arrive, deltas flow, and only then does the caller abort —
    // so the rejection comes out of reader.read(), not out of fetch(). That path used
    // to escape unwrapped, and every caller saw an unrecognised error rather than a
    // cancellation.
    const encoder = new TextEncoder();
    const controller = new AbortController();
    let streamController!: ReadableStreamDefaultController<Uint8Array>;

    const stream = new ReadableStream<Uint8Array>({
      start(c) {
        streamController = c;
        c.enqueue(
          encoder.encode(`data: ${JSON.stringify({ type: 'delta', text: 'partial' })}\n\n`),
        );
      },
    });
    controller.signal.addEventListener('abort', () => {
      streamController.error(new DOMException('The operation was aborted.', 'AbortError'));
    });

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
      ),
    );

    const onDelta = vi.fn(() => {
      controller.abort();
    });

    await expect(
      api.askQuestionStream(
        'hi',
        undefined,
        undefined,
        undefined,
        undefined,
        { onDelta },
        controller.signal,
      ),
    ).rejects.toMatchObject({
      name: 'ApiClientError',
      message: 'The request was cancelled.',
    });
    expect(onDelta).toHaveBeenCalledWith('partial');
  });

  it('does not re-wrap the ApiClientError a backend error event raises', async () => {
    const frames = [
      `data: ${JSON.stringify({ type: 'error', detail: 'Reranker model failed: boom' })}\n\n`,
    ];
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(sseResponse(frames)));

    await expect(
      api.askQuestionStream('hi', undefined, undefined, undefined, undefined, {}),
    ).rejects.toMatchObject({
      name: 'ApiClientError',
      message: 'Reranker model failed: boom',
    });
  });

  it('sends nothing live for a question whose signal was already aborted', async () => {
    const fetchMock = vi.fn((_url: string, init: RequestInit) =>
      init.signal?.aborted ? Promise.reject(new DOMException('aborted', 'AbortError')) : Promise.resolve(sseResponse([])),
    );
    vi.stubGlobal('fetch', fetchMock);
    const controller = new AbortController();
    controller.abort();

    await expect(
      api.askQuestionStream('hi', undefined, undefined, undefined, undefined, {}, controller.signal),
    ).rejects.toBeInstanceOf(ApiClientError);
    expect(fetchMock.mock.calls[0][1].signal?.aborted).toBe(true);
  });

  it('throws ApiClientError on a non-2xx response before reading the stream', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(jsonResponse(400, { detail: 'Query text is required.' })),
    );

    await expect(
      api.askQuestionStream('', undefined, undefined, undefined, undefined, {}),
    ).rejects.toMatchObject({ name: 'ApiClientError', message: 'Query text is required.' });
  });

  const DONE_FRAME = `data: ${JSON.stringify({
    type: 'done',
    answer: '',
    sources: [],
    timings: null,
    trace_id: null,
  })}\n\n`;

  it('includes filenames in the request body only when non-empty', async () => {
    const fetchMock = vi.fn().mockResolvedValue(sseResponse([DONE_FRAME]));
    vi.stubGlobal('fetch', fetchMock);

    await api.askQuestionStream('hi', undefined, undefined, ['a.txt'], undefined, {});

    const body = JSON.parse(sentBody(fetchMock, 0));
    expect(body).toEqual({ question: 'hi', filenames: ['a.txt'] });
  });

  it('includes history in the request body only when non-empty', async () => {
    const fetchMock = vi.fn(async () => sseResponse([DONE_FRAME]));
    vi.stubGlobal('fetch', fetchMock);

    await api.askQuestionStream('hi', undefined, undefined, undefined, [], {});
    let body = JSON.parse(sentBody(fetchMock, 0));
    expect(body).toEqual({ question: 'hi' });

    await api.askQuestionStream(
      'hi',
      undefined,
      undefined,
      undefined,
      [{ role: 'user', content: 'earlier turn' }],
      {},
    );
    body = JSON.parse(sentBody(fetchMock, 1));
    expect(body).toEqual({
      question: 'hi',
      history: [{ role: 'user', content: 'earlier turn' }],
    });
  });
});

describe('askQuestionStream termination', () => {
  function frames(...events: object[]): Response {
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const event of events)
          controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
        controller.close();
      },
    });
    return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
  }

  it('rejects when the stream closes without a done event', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(frames({ type: 'delta', text: 'half an ans' })),
    );
    const onDelta = vi.fn();

    await expect(
      api.askQuestionStream('hi', undefined, undefined, undefined, undefined, { onDelta }),
    ).rejects.toMatchObject({
      name: 'ApiClientError',
      message: 'The answer stream ended before the server finished.',
    });
    expect(onDelta).toHaveBeenCalledWith('half an ans');
  });

  it('ignores a connection reset that lands after the done event', async () => {
    const encoder = new TextEncoder();
    const done = { type: 'done', answer: 'Full answer.', sources: [], timings: null, trace_id: 't1' };
    const stream = new ReadableStream<Uint8Array>({
      // error() discards queued chunks, so fail on the *next* pull — after the
      // reader has consumed the done frame, as a real reset would.
      start(controller) {
        controller.enqueue(encoder.encode(`data: ${JSON.stringify(done)}\n\n`));
      },
      pull(controller) {
        if (controller.desiredSize !== null && controller.desiredSize > 0) {
          controller.error(new TypeError('network error'));
        }
      },
    });
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
      ),
    );
    const onDone = vi.fn();

    await expect(
      api.askQuestionStream('hi', undefined, undefined, undefined, undefined, { onDone }),
    ).resolves.toBeUndefined();
    expect(onDone).toHaveBeenCalledWith('Full answer.', [], null, 't1', false, {
      answerStatus: undefined,
      topRerankScore: undefined,
    });
  });

  it('still rejects a connection reset before the done event', async () => {
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(`data: ${JSON.stringify({ type: 'delta', text: 'pa' })}\n\n`));
      },
      pull(controller) {
        if (controller.desiredSize !== null && controller.desiredSize > 0) {
          controller.error(new TypeError('network error'));
        }
      },
    });
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
      ),
    );

    await expect(
      api.askQuestionStream('hi', undefined, undefined, undefined, undefined, {}),
    ).rejects.toMatchObject({ name: 'ApiClientError' });
  });

  it('bounds silence, not total duration: steady chunks keep a long stream alive', async () => {
    vi.useFakeTimers();
    try {
      const encoder = new TextEncoder();
      let push!: (text: string) => void;
      let close!: () => void;
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          push = (text) => controller.enqueue(encoder.encode(text));
          close = () => controller.close();
        },
      });
      vi.stubGlobal(
        'fetch',
        vi.fn().mockResolvedValue(
          new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
        ),
      );
      const onDelta = vi.fn();
      const pending = api.askQuestionStream('hi', undefined, undefined, undefined, undefined, {
        onDelta,
      });
      // Four minutes of wall clock, never silent for more than a minute at a time.
      for (let minute = 0; minute < 4; minute += 1) {
        await vi.advanceTimersByTimeAsync(60_000);
        push(`data: ${JSON.stringify({ type: 'delta', text: `m${minute} ` })}\n\n`);
      }
      push(
        `data: ${JSON.stringify({ type: 'done', answer: 'ok', sources: [], timings: null, trace_id: null })}\n\n`,
      );
      close();
      await expect(pending).resolves.toBeUndefined();
      expect(onDelta).toHaveBeenCalledTimes(4);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('getTrace', () => {
  it('fetches the trace detail endpoint by id', async () => {
    const detail = {
      trace_id: 'trace-1',
      created_at: 0,
      question: 'alpha',
      mode: 'sync',
      status: 'ok',
      config: null,
      candidates: [],
      prompt_messages: null,
      answer: 'Alpha [1].',
      cited_source_numbers: [1],
      timings: null,
      error: null,
    };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, detail));
    vi.stubGlobal('fetch', fetchMock);

    const result = await api.getTrace('trace-1');

    expect(result).toEqual(detail);
    expect(String(fetchMock.mock.calls[0][0])).toContain('/traces/trace-1');
  });
});

describe('Retry-After', () => {
  it('carries a 503 Retry-After on the error, so a full queue can be waited out', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ detail: 'Queue full.' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json', 'Retry-After': '15' },
        }),
      ),
    );

    const error = await api.listDocuments().catch((err: unknown) => err);

    expect(error).toBeInstanceOf(ApiClientError);
    expect((error as ApiClientError).statusCode).toBe(503);
    expect((error as ApiClientError).retryAfterSeconds).toBe(15);
  });
});

describe('exportCorpus', () => {
  it('returns the zip and the filename the server suggested', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response('PK', {
          status: 200,
          headers: {
            'Content-Type': 'application/zip',
            'Content-Disposition': 'attachment; filename="docrag-export-20260929.zip"',
          },
        }),
      ),
    );

    const result = await api.exportCorpus();

    expect(result.filename).toBe('docrag-export-20260929.zip');
    expect(await result.blob.text()).toBe('PK');
  });

  it('reports a read-only key refusal', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse(403, { detail: 'This API key is read-only.' })));

    await expect(api.exportCorpus()).rejects.toMatchObject({ statusCode: 403 });
  });

  it("is cancelled by the caller's signal", async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_input: RequestInfo | URL, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
          }),
      ),
    );
    const controller = new AbortController();

    const download = api.exportCorpus(controller.signal);
    controller.abort();

    await expect(download).rejects.toThrow('cancelled');
  });
});

describe('importBackup', () => {
  it('scales its timeout to the size of the zip', async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal(
        'fetch',
        vi.fn(
          (_input: RequestInfo | URL, init?: RequestInit) =>
            new Promise<Response>((_resolve, reject) => {
              init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
            }),
        ),
      );
      const zip = new File(['x'], 'backup.zip');
      Object.defineProperty(zip, 'size', { value: 50 * 1024 * 1024 });

      const restore = api.importBackup(zip);
      const outcome = restore.then(
        () => 'resolved',
        () => 'rejected',
      );
      // Past the fixed two minutes it used to give up at, still going.
      await vi.advanceTimersByTimeAsync(150_000);
      expect(await Promise.race([outcome, Promise.resolve('pending')])).toBe('pending');
      await vi.advanceTimersByTimeAsync(uploadTimeoutMs(zip.size));
      expect(await outcome).toBe('rejected');
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('uploadTimeoutMs', () => {
  it('gives a large file time to reach a slow server, within a cap', () => {
    // The fixed 120 s cut off a 50 MB upload on any link slower than ~3.5 Mbit/s.
    expect(uploadTimeoutMs(0)).toBe(120_000);
    expect(uploadTimeoutMs(50 * 1024 * 1024)).toBe(120_000 + 200_000);
    expect(uploadTimeoutMs(10 * 1024 * 1024 * 1024)).toBe(30 * 60_000);
  });
});

describe('apiErrorMessage', () => {
  it("uses the API's message and falls back for anything else", () => {
    expect(apiErrorMessage(new ApiClientError('Not found.', 404), 'fallback')).toBe('Not found.');
    expect(apiErrorMessage(new TypeError('boom'), 'fallback')).toBe('fallback');
    expect(apiErrorMessage('x', 'fallback')).toBe('fallback');
  });
});

describe('workspace header', () => {
  afterEach(() => setWorkspace(''));

  it('names the chosen workspace on every request, and nothing for the default', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(200, { filenames: [] })));
    vi.stubGlobal('fetch', fetchMock);

    await api.listDocuments();
    setWorkspace('legal');
    await api.listDocuments();

    const headers = (call: number) => (fetchMock.mock.calls[call][1] as RequestInit).headers as Record<string, string>;
    expect(headers(0)['X-Workspace']).toBeUndefined();
    expect(headers(1)['X-Workspace']).toBe('legal');
  });

  it("is held per tab: another tab's choice only seeds the next tab", () => {
    setWorkspace('legal');
    // Another tab switching writes the shared storage key.
    localStorage.setItem('docrag-workspace', 'research');
    expect(getWorkspace()).toBe('legal');
    expect(localStorage.getItem('docrag-workspace')).toBe('research');
  });
});

describe('workspace an operation started in', () => {
  afterEach(() => {
    setWorkspace('');
    onWorkspaceMissing(null);
  });
  const headers = (mock: { mock: { calls: unknown[][] } }, call: number) =>
    (mock.mock.calls[call][1] as RequestInit).headers as Record<string, string>;

  it('is sent instead of the one in use, the default (no header) included', async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      // Also a finished job, for the poll.
      Promise.resolve(jsonResponse(200, { filename: 'a.txt', state: 'done' })),
    );
    vi.stubGlobal('fetch', fetchMock);

    // Started in the default workspace; another is in use by the time it is sent.
    setWorkspace('legal');
    await api.deleteDocument('a.txt', undefined, '');
    await api.setDocumentTags('a.txt', ['x'], undefined, '');
    setWorkspace('');
    await api.reindexDocument('a.txt', undefined, 'legal');
    await api.pollDocumentJob('job-1', undefined, undefined, 'legal');

    expect(headers(fetchMock, 0)['X-Workspace']).toBeUndefined();
    expect(headers(fetchMock, 1)['X-Workspace']).toBeUndefined();
    expect(headers(fetchMock, 2)['X-Workspace']).toBe('legal');
    expect(headers(fetchMock, 3)['X-Workspace']).toBe('legal');
  });

  it('is never sent with /config or /access, which a deleted workspace would 404', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(200, { access: 'full' })));
    vi.stubGlobal('fetch', fetchMock);
    setWorkspace('legal');

    await api.config();
    await api.access();

    expect(headers(fetchMock, 0)['X-Workspace']).toBeUndefined();
    expect(headers(fetchMock, 1)['X-Workspace']).toBeUndefined();
  });

  it('is reported when the server no longer has it, naming the workspace the request went to', async () => {
    const missing = vi.fn();
    onWorkspaceMissing(missing);
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(jsonResponse(404, { detail: "No workspace named 'legal'." })),
      ),
    );
    setWorkspace('');

    await expect(api.listDocuments(undefined, 'legal')).rejects.toMatchObject({ statusCode: 404 });
    expect(missing).toHaveBeenCalledWith('legal');

    // A plain 404 (a document that isn't there) is not that.
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(404, { detail: 'No such document.' }))),
    );
    setWorkspace('legal');
    await expect(api.deleteDocument('a.txt')).rejects.toMatchObject({ statusCode: 404 });
    expect(missing).toHaveBeenCalledTimes(1);
  });
});

describe('uploadFromUrl', () => {
  it('waits longer than the server may take to fetch the document', async () => {
    vi.useFakeTimers();
    let aborted = false;
    vi.stubGlobal(
      'fetch',
      vi.fn((_url: string, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            aborted = true;
            reject(new DOMException('The operation was aborted.', 'AbortError'));
          });
        }),
      ),
    );

    const promise = api.uploadFromUrl('https://example.com/a.pdf');
    promise.catch(() => {});
    // URL_INGEST_TIMEOUT_SECONDS is 30 by default; the old 15 s budget gave up first.
    await vi.advanceTimersByTimeAsync(60_000);
    expect(aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(aborted).toBe(true);
    vi.useRealTimers();
  });
});
