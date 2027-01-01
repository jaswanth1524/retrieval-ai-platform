import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { TraceDetailResponse } from '../../src/api/types';
import { useTrace } from '../../src/hooks/useTrace';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('pass 37: a trace is read from the workspace it was recorded in', () => {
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
