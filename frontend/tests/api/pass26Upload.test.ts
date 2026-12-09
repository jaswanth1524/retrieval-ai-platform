import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, ApiClientError, UPLOAD_PROGRESS_MIN_BYTES } from '../../src/api/client';

class FakeXhr {
  static last: FakeXhr;
  upload: { onprogress?: (event: { loaded: number; total: number; lengthComputable: boolean }) => void } = {};
  headers: Record<string, string> = {};
  status = 202;
  responseText = '{"job_id":"j1","filename":"big.txt","state":"queued"}';
  timeout = 0;
  method = '';
  url = '';
  aborted = false;
  onload?: () => void;
  onerror?: () => void;
  ontimeout?: () => void;
  onabort?: () => void;
  constructor() {
    FakeXhr.last = this;
  }
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  getResponseHeader(name: string) {
    return name === 'Retry-After' && this.status === 503 ? '7' : null;
  }
  send() {}
  abort() {
    this.aborted = true;
    this.onabort?.();
  }
}

const big = () => new File([new Uint8Array(UPLOAD_PROGRESS_MIN_BYTES)], 'big.txt');

afterEach(() => vi.unstubAllGlobals());

describe('pass 26: upload progress', () => {
  it('reports the bytes sent of a large file, and answers as an upload does', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr);
    const sent = vi.fn();
    const result = api.uploadDocument(big(), undefined, 'legal', ['hr'], sent);
    const xhr = FakeXhr.last;
    expect([xhr.method, xhr.url]).toEqual(['POST', '/documents']);
    expect(xhr.headers['X-Workspace']).toBe('legal');
    xhr.upload.onprogress?.({ loaded: 5, total: 10, lengthComputable: true });
    expect(sent).toHaveBeenCalledWith(5, 10);
    xhr.onload?.();
    await expect(result).resolves.toMatchObject({ job_id: 'j1' });
  });

  it('turns a refusal into the same error, with its Retry-After', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr);
    const result = api.uploadDocument(big(), undefined, undefined, undefined, vi.fn());
    FakeXhr.last.status = 503;
    FakeXhr.last.responseText = '{"detail":"The queue is full."}';
    FakeXhr.last.onload?.();
    const error = await result.catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ApiClientError);
    expect(error).toMatchObject({ statusCode: 503, message: 'The queue is full.', retryAfterSeconds: 7 });
  });

  it('stops when cancelled', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr);
    const controller = new AbortController();
    const result = api.uploadDocument(big(), controller.signal, undefined, undefined, vi.fn());
    controller.abort();
    await expect(result).rejects.toThrow('cancelled');
    expect(FakeXhr.last.aborted).toBe(true);
  });
});

describe('pass 33: uploads and job polls', () => {
  it('settles an upload the server answered with no content', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr);
    const result = api.uploadDocument(big(), undefined, undefined, undefined, vi.fn());
    FakeXhr.last.status = 204;
    FakeXhr.last.responseText = '';
    FakeXhr.last.onload?.();
    await expect(result).resolves.toBeUndefined();
  });

  it('stops a job poll cancelled while its status was being read, without waiting', async () => {
    const controller = new AbortController();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        controller.abort();
        return new Response(JSON.stringify({ job_id: 'j1', state: 'queued', chunks_done: 0 }), {
          status: 200,
        });
      }),
    );
    const started = Date.now();
    const error = await api.pollDocumentJob('j1', undefined, controller.signal).catch((err) => err);
    expect(error).toBeInstanceOf(ApiClientError);
    expect((error as ApiClientError).kind).toBe('aborted');
    expect(Date.now() - started).toBeLessThan(500);
  });
});
