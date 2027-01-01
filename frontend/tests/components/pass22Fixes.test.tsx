import { act, renderHook } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import type { SourceView } from '../../src/hooks/useLinks';
import { useViewerTrail } from '../../src/hooks/useViewerTrail';

describe('pass 22: viewer trail', () => {
  it('two Backs in a row land two places back', () => {
    const { result } = renderHook(() => {
      const [view, setView] = useState<SourceView | null>(null);
      return { view, setView, trail: useViewerTrail(view, setView) };
    });
    const place = (chunkId: string): SourceView => ({ filename: 'a.txt', chunkId });
    act(() => result.current.setView(place('c1')));
    act(() => result.current.setView(place('c2')));
    act(() => result.current.setView(place('c3')));
    act(() => {
      result.current.trail.back?.();
      result.current.trail.back?.();
    });
    expect(result.current.view?.chunkId).toBe('c1');
    act(() => result.current.trail.forward?.());
    expect(result.current.view?.chunkId).toBe('c2');
    act(() => result.current.trail.forward?.());
    expect(result.current.view?.chunkId).toBe('c3');
  });
});
