import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, setApiKey } from '../../src/api/client';
import { readSseStream, STREAM_ERROR_FALLBACK } from '../../src/api/sse';
import type { QuestionStreamEvent } from '../../src/api/sse';
import type { TraceDetailResponse } from '../../src/api/types';
import { stageLabel } from '../../src/hooks/useChat';
import { usePanelList } from '../../src/hooks/usePanelList';
import { answerStreamHandlers, createDeltaBuffer, GENERATING_LABEL } from '../../src/hooks/streamHandlers';
import { clearTraceCache, useTrace } from '../../src/hooks/useTrace';

afterEach(() => {
  vi.restoreAllMocks();
  clearTraceCache();
});

function streamOf(...frames: string[]): Response {
  return new Response(frames.map((frame) => `data: ${frame}\n\n`).join(''));
}

describe('pass 37: malformed stream frames', () => {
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

describe('pass 37: a stage the client does not know, mid-answer', () => {
  it('keeps the writing label once text has started', () => {
    const stages: string[] = [];
    const buffer = createDeltaBuffer({ current: '' }, () => undefined, () => 1, () => undefined);
    const handlers = answerStreamHandlers(false, buffer, {
      enterStage: (label) => stages.push(label),
      stageLabel,
      updateAnswer: () => undefined,
      setFollowups: () => undefined,
      done: () => undefined,
    });
    handlers.onStage?.('some_future_stage');
    handlers.onDelta?.('Leave is ');
    handlers.onStage?.('some_future_stage');
    handlers.onStage?.('verifying_citations');
    expect(stages[0]).toBe(stageLabel(''));
    expect(stages.at(-2)).toBe(GENERATING_LABEL);
    expect(stages.at(-1)).toBe(stageLabel('verifying_citations'));
  });
});

describe('pass 37: the trace list keeps its rows while a filter re-reads it', () => {
  it('blanks only for another workspace', async () => {
    let calls = 0;
    const fetchItems = vi.fn(async () => [`row-${++calls}`]);
    const { result, rerender } = renderHook(
      ({ filter, workspace }) => usePanelList(true, fetchItems, () => undefined, 'x', `${workspace}/${filter}`, workspace),
      { initialProps: { filter: 'any', workspace: 'hr' } },
    );
    await waitFor(() => expect(result.current.items).toEqual(['row-1']));
    rerender({ filter: 'unanswered', workspace: 'hr' });
    expect(result.current.items).toEqual(['row-1']);
    await waitFor(() => expect(result.current.items).toEqual(['row-2']));
    rerender({ filter: 'unanswered', workspace: 'legal' });
    expect(result.current.items).toBeNull();
  });
});

describe('pass 37: the trace cache', () => {
  it('is read on first render, and forgotten when the key changes', async () => {
    const trace = { trace_id: 't37' } as unknown as TraceDetailResponse;
    const getTrace = vi.spyOn(api, 'getTrace').mockResolvedValue(trace);
    const first = renderHook(() => useTrace('t37', true, 'legal'));
    await waitFor(() => expect(first.result.current.status).toBe('ready'));
    first.unmount();

    // Cached: ready at once, under the workspace it was read in.
    const again = renderHook(() => useTrace('t37', true, 'legal'));
    expect(again.result.current.status).toBe('ready');
    again.unmount();

    act(() => setApiKey('another-key'));
    try {
      const afterKey = renderHook(() => useTrace('t37', true, 'legal'));
      expect(afterKey.result.current.status).toBe('loading');
      await waitFor(() => expect(afterKey.result.current.status).toBe('ready'));
      expect(getTrace).toHaveBeenCalledTimes(2);
    } finally {
      setApiKey('');
    }
  });
});
