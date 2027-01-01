import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useScopePresets } from '../../src/hooks/useScopePresets';
import { SCOPE_PRESETS_STORAGE_KEY, readScopePresets, writeScopePresets } from '../../src/utils/scopePresets';

describe('scopes saved in two tabs', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  const scope = (name: string) => ({ filenames: [name], tags: [] });

  it('keeps a scope saved in another tab', () => {
    const files = ['a.md', 'b.md'];
    const { result } = renderHook(() => useScopePresets('', files, true, vi.fn(), vi.fn()));

    writeScopePresets('', [{ name: 'Theirs', scope: scope('a.md') }]);
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: SCOPE_PRESETS_STORAGE_KEY }));
    });
    act(() => result.current.savePreset('Mine', scope('b.md')));

    expect(readScopePresets('').map((preset) => preset.name)).toEqual(['Mine', 'Theirs']);
    expect(result.current.presets).toHaveLength(2);
  });
});
