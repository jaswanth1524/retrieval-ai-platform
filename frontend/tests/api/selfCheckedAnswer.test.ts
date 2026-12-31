import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import { groundingNotes } from '../../src/components/chat/groundingNotes';
import type { ChatTurn } from '../../src/components/chat/types';

afterEach(() => vi.unstubAllGlobals());

/** What the client makes of a finished answer whose one wrong figure was counted. */
async function grounding(sent: Record<string, unknown>): Promise<Record<string, unknown>> {
  const done = {
    type: 'done', answer: 'Hello [1].', sources: [], timings: null, trace_id: null,
    unsupported_numbers: 1, ...sent,
  };
  const body = new TextEncoder().encode(`data: ${JSON.stringify(done)}\n\n`);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
    new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
  ));
  const onDone = vi.fn();
  await api.askQuestionStream('hi', undefined, undefined, undefined, undefined, {
    onSources: vi.fn(), onDelta: vi.fn(), onDone,
  });
  return onDone.mock.calls[0]![5];
}

const notes = (from: Record<string, unknown>) =>
  groundingNotes({ role: 'assistant', content: 'Hello [1].', ...from } as unknown as ChatTurn).join(' ');

describe('the note on figures and the self-check', () => {
  it('goes when every sentence was checked', async () => {
    const found = await grounding({ verification: [], verification_more: false });
    expect(notes(found)).not.toContain('states a number');
  });

  it('stays when some were not', async () => {
    const found = await grounding({ verification: [], verification_more: true });
    expect(notes(found)).toContain('One sentence states a number');
  });
});
