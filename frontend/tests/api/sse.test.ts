import { describe, expect, it } from 'vitest';
import { readSseStream, STREAM_ERROR_FALLBACK } from '../../src/api/sse';
import type { QuestionStreamEvent } from '../../src/api/sse';

function streamOf(...frames: string[]): Response {
  return new Response(frames.map((frame) => `data: ${frame}\n\n`).join(''));
}

describe('malformed stream frames', () => {
  it('drops frames it cannot apply and words an error that says nothing', async () => {
    const events: QuestionStreamEvent[] = [];
    await readSseStream(
      streamOf('null', '{"type":"delta"}', '[1]', '{"type":"delta","text":"ok"}', '{"type":"error"}'),
      (event) => events.push(event),
    );
    expect(events).toEqual([
      { type: 'delta', text: 'ok' },
      { type: 'error', detail: STREAM_ERROR_FALLBACK },
    ]);
  });
});

describe('a broken stream frame', () => {
  it('reports a broken stream frame in words, not the JSON parser’s', async () => {
    const body = 'data: {"type":"delta","text":"a"}\n\ndata: {broken\n\n';
    const events: unknown[] = [];
    await expect(readSseStream(new Response(body), (event) => events.push(event))).rejects.toThrow(
      'The server sent a broken part of the answer; ask again.',
    );
    expect(events).toHaveLength(1);
  });
});
