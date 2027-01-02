import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RESUMABLE_IDLE_MS } from '../../src/api/answerStream';
import { api } from '../../src/api/client';
import { setApiKey, setWorkspace } from '../../src/api/session';

const DONE = { type: 'done', answer: 'Alpha beta', sources: [], timings: null, trace_id: 't1' };
const delta = (text: string) => ({ type: 'delta', text });

interface Connection {
  response: Response;
  send: (text: string) => void;
  close: () => void;
  fail: () => void;
}

/** A response whose body is written by the test. */
function connection(headers: Record<string, string> = { 'X-Resume-Seconds': '30' }): Connection {
  const encoder = new TextEncoder();
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({
    start(given) {
      controller = given;
    },
  });
  return {
    response: new Response(body, { status: 200, headers }),
    send: (text) => controller.enqueue(encoder.encode(text)),
    close: () => controller.close(),
    fail: () => controller.error(new TypeError('network error')),
  };
}

const frame = (number: number, event: object) => `id: ${number}\ndata: ${JSON.stringify(event)}\n\n`;

type Call = { method: string; url: string; headers: Record<string, string>; keepalive?: boolean };

describe('an answer whose connection drops', () => {
  let calls: Call[];
  let replies: ((signal?: AbortSignal | null) => Promise<Response>)[];
  const handlers = { onDelta: vi.fn(), onDone: vi.fn(), onReconnecting: vi.fn(), onStage: vi.fn() };

  beforeEach(() => {
    vi.useFakeTimers();
    calls = [];
    replies = [];
    Object.values(handlers).forEach((handler) => handler.mockReset());
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string, init: RequestInit = {}) => {
        const method = init.method ?? 'GET';
        calls.push({
          method,
          url,
          headers: init.headers as Record<string, string>,
          ...(init.keepalive ? { keepalive: true } : {}),
        });
        if (method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
        const reply = replies.shift();
        return reply ? reply(init.signal) : Promise.reject(new TypeError('Failed to fetch'));
      }),
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    setApiKey('');
    setWorkspace('');
  });

  const ask = (signal?: AbortSignal) => {
    const asked = api.askQuestionStream('hi', undefined, undefined, undefined, undefined, handlers, signal);
    // Looked at later: not an unhandled rejection meanwhile.
    asked.catch(() => undefined);
    return asked;
  };
  const answers = (...given: (Connection | number)[]) => {
    for (const one of given) {
      replies.push(async (signal) => {
        if (typeof one === 'number') return new Response('{"detail":"no"}', { status: one });
        signal?.addEventListener('abort', () => one.fail()); // as a real fetch's body does
        return one.response;
      });
    }
  };
  const text = () => handlers.onDelta.mock.calls.map(([part]) => part as string).join('');
  const pass = (ms = 0) => vi.advanceTimersByTimeAsync(ms);
  const requests = () => calls.map(({ method }) => method);

  it('gets the rest on a new connection, each part once', async () => {
    const first = connection();
    const second = connection();
    answers(first, second);
    const asked = ask();
    await pass();
    first.send('id: 0\n\n');
    first.send(frame(1, delta('Alpha ')));
    first.send('id: 2\ndata: {"type":"delta","te'); // cut in the middle of an event
    await pass();
    first.close();
    await pass();
    expect(handlers.onReconnecting.mock.calls).toEqual([[true]]);
    await pass(300);
    second.send(frame(2, delta('beta')));
    second.send(frame(3, DONE));
    second.close();
    await asked;

    const id = calls[0].headers['X-Stream-Id'];
    expect(calls[1].url).toBe(`/questions/streams/${id}?after=1`);
    expect(text()).toBe('Alpha beta');
    expect(handlers.onDone).toHaveBeenCalledTimes(1);
    expect(handlers.onReconnecting.mock.calls).toEqual([[true], [false]]);
    expect(requests()).toEqual(['POST', 'GET']);
  });

  it('takes a connection that went silent for a dead one', async () => {
    const first = connection();
    const second = connection();
    answers(first, second);
    const asked = ask();
    await pass();
    first.send(frame(1, delta('Alpha ')));
    // Kept alive by the server's pings, however long the model takes.
    for (let minute = 0; minute < 8; minute += 1) {
      await pass(15_000);
      first.send(': ping\n\n');
    }
    await pass();
    expect(requests()).toEqual(['POST']);
    await pass(RESUMABLE_IDLE_MS + 300);
    expect(requests()).toEqual(['POST', 'GET']);
    second.send(frame(2, DONE));
    second.close();
    await asked;
  });

  it('gives up on a try the server never hears, soon enough for more', async () => {
    const first = connection();
    const last = connection();
    answers(first);
    for (let attempt = 0; attempt < 4; attempt += 1) {
      replies.push(
        (signal) =>
          new Promise((_, reject) => {
            signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
          }),
      );
    }
    answers(last);
    const asked = ask();
    await pass();
    first.close();
    await pass(25_000);
    expect(requests()).toEqual(['POST', 'GET', 'GET', 'GET', 'GET', 'GET']);
    last.send(frame(1, DONE));
    last.close();
    await asked;
  });

  it('tries again at once when the browser is back online', async () => {
    const first = connection();
    const second = connection();
    answers(first);
    const asked = ask();
    await pass();
    first.fail();
    await pass(300); // refused: still offline
    expect(requests()).toEqual(['POST', 'GET']);
    answers(second);
    window.dispatchEvent(new Event('online'));
    await pass();
    expect(requests()).toEqual(['POST', 'GET', 'GET']);
    second.send(frame(1, DONE));
    second.close();
    await asked;
  });

  it('says why the connection was lost when the answer can no longer be had', async () => {
    const first = connection();
    answers(first, 404);
    const asked = ask();
    await pass();
    first.fail();
    await pass(300);
    // Not the 404, which a Continue reads as "this can't be continued at all".
    await expect(asked).rejects.toMatchObject({ kind: 'network', statusCode: undefined });
    expect(requests()).toEqual(['POST', 'GET']);
  });

  it('gives up after the time the server allows, waiting out a 502 meanwhile', async () => {
    const first = connection();
    answers(first, 502, 502);
    const asked = ask();
    await pass();
    first.close();
    await pass(29_000);
    expect(handlers.onReconnecting.mock.calls).toEqual([[true]]);
    await pass(5_000);
    await expect(asked).rejects.toThrow('The answer stream ended before the server finished.');
  });

  it('does not go on for ever when something cuts every connection', async () => {
    const first = connection();
    answers(first);
    const asked = ask();
    await pass();
    first.close();
    for (let attempt = 0; attempt < 30; attempt += 1) {
      const next = connection();
      next.send('id: 0\n\n');
      next.close();
      answers(next);
    }
    await pass(60_000);
    await expect(asked).rejects.toThrow('The answer stream ended');
    expect(requests()).toHaveLength(21);
  });

  it('is not picked up when the server cannot, or says the answer failed', async () => {
    const plain = connection({});
    answers(plain);
    const asked = ask();
    await pass();
    plain.close();
    await expect(asked).rejects.toThrow('The answer stream ended');

    const failed = connection();
    answers(failed);
    const second = ask();
    await pass();
    failed.send(frame(1, { type: 'error', detail: 'The model is gone.', status_code: 502 }));
    await expect(second).rejects.toMatchObject({ message: 'The model is gone.', statusCode: 502 });
    expect(requests()).toEqual(['POST', 'POST']);
  });

  it('tells the server to stop, with the key and workspace it was asked with', async () => {
    setApiKey('first');
    setWorkspace('legal');
    const stop = new AbortController();
    answers(connection());
    const asked = ask(stop.signal);
    await pass();
    setApiKey('second');
    setWorkspace('hr');
    stop.abort();
    await expect(asked).rejects.toMatchObject({ kind: 'aborted' });
    expect(calls[1]).toEqual({
      method: 'DELETE',
      url: `/questions/streams/${calls[0].headers['X-Stream-Id']}`,
      headers: { 'X-API-Key': 'first', 'X-Workspace': 'legal' },
      keepalive: true,
    });
  });

  it('stops before the server replied, and while it is reconnecting', async () => {
    const early = new AbortController();
    replies.push(
      (signal) =>
        new Promise((_, reject) => {
          signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
        }),
    );
    const asked = ask(early.signal);
    early.abort();
    await expect(asked).rejects.toMatchObject({ kind: 'aborted' });
    expect(requests()).toEqual(['POST', 'DELETE']);

    const late = new AbortController();
    const first = connection();
    answers(first);
    const second = ask(late.signal);
    await pass();
    first.close();
    await pass(100);
    late.abort();
    await expect(second).rejects.toMatchObject({ kind: 'aborted' });
    expect(requests()).toEqual(['POST', 'DELETE', 'POST', 'DELETE']);
  });

  it('stops when the page goes away, not when it may come back', async () => {
    const first = connection();
    answers(first);
    const asked = ask();
    await pass();
    const leave = (persisted: boolean) =>
      window.dispatchEvent(Object.assign(new Event('pagehide'), { persisted }));
    leave(true);
    expect(requests()).toEqual(['POST']);
    leave(false);
    expect(requests()).toEqual(['POST', 'DELETE']);
    first.send(frame(1, DONE));
    first.close();
    await asked;
    leave(false);
    expect(requests()).toEqual(['POST', 'DELETE']);
  });

  it('stops what follows a finished answer whose connection died', async () => {
    const first = connection();
    answers(first);
    const asked = ask();
    await pass();
    first.send(frame(1, DONE));
    await pass();
    first.fail();
    await asked;
    expect(requests()).toEqual(['POST', 'DELETE']);
  });
});
