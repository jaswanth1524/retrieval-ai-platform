import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, setApiKey } from '../../src/api/client';
import type { TraceDetailResponse } from '../../src/api/types';
import { clearTraceCache, useTrace } from '../../src/hooks/useTrace';

afterEach(() => {
  vi.restoreAllMocks();
  clearTraceCache();
});

describe('the trace cache', () => {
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

describe('a trace read under the last key', () => {
  it('is not cached once the key changed meanwhile', async () => {
    const trace = { trace_id: 't38' } as unknown as TraceDetailResponse;
    let resolve: (value: TraceDetailResponse) => void = () => undefined;
    const getTrace = vi
      .spyOn(api, 'getTrace')
      .mockImplementationOnce(() => new Promise((done) => (resolve = done)))
      .mockResolvedValue(trace);
    // The inspector closed while the read was out, then the key was changed.
    renderHook(() => useTrace('t38', true)).unmount();
    act(() => setApiKey('another-key'));
    try {
      await act(async () => resolve(trace));
      const again = renderHook(() => useTrace('t38', true));
      // Read again under the new key, not served from what the old one read.
      expect(again.result.current.status).toBe('loading');
      await waitFor(() => expect(again.result.current.status).toBe('ready'));
      expect(getTrace).toHaveBeenCalledTimes(2);
    } finally {
      setApiKey('');
    }
  });
});

describe('a trace is read from the workspace it was recorded in', () => {
  it('asks that workspace, and again when it changes', async () => {
    const trace = { trace_id: 't1' } as unknown as TraceDetailResponse;
    const getTrace = vi.spyOn(api, 'getTrace').mockImplementation((_id, _signal, workspace) =>
      workspace === 'legal'
        ? Promise.resolve(trace)
        : Promise.reject(Object.assign(new Error('gone'), { statusCode: 404 })),
    );
    const { result, rerender } = renderHook(({ workspace }) => useTrace('t-pass37', true, workspace), {
      initialProps: { workspace: 'hr' },
    });
    await waitFor(() => expect(result.current.status).not.toBe('loading'));
    rerender({ workspace: 'legal' });
    await waitFor(() => expect(result.current.status).toBe('ready'));
    expect(getTrace).toHaveBeenLastCalledWith('t-pass37', expect.anything(), 'legal');
  });
});
