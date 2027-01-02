import { afterEach, describe, expect, it } from 'vitest';
import {
  MAX_SCOPE_PRESETS,
  SCOPE_PRESETS_STORAGE_KEY,
  prunePresets,
  readScopePresets,
  withPreset,
  writeScopePresets,
} from '../../src/utils/scopePresets';

afterEach(() => localStorage.clear());

describe('scope presets', () => {
  it('are saved per workspace, replaced by name, capped and sanitized', () => {
    let presets = withPreset([], 'Policies', { filenames: ['a.md'], tags: [] });
    presets = withPreset(presets, 'HR', { filenames: [], tags: ['hr'] });
    presets = withPreset(presets, 'Policies', { filenames: ['b.md'], tags: [] });
    expect(presets.map((preset) => preset.name)).toEqual(['Policies', 'HR']);
    expect(presets[0].scope.filenames).toEqual(['b.md']);
    // A scope that narrows nothing isn't saved.
    expect(withPreset(presets, 'Everything', { filenames: [], tags: [] })).toBe(presets);

    writeScopePresets('legal', presets);
    expect(readScopePresets('legal')).toEqual(presets);
    expect(readScopePresets('')).toEqual([]);

    let many = presets;
    for (let n = 0; n < MAX_SCOPE_PRESETS + 5; n += 1) {
      many = withPreset(many, `p${n}`, { filenames: [`${n}.md`], tags: [] });
    }
    expect(many).toHaveLength(MAX_SCOPE_PRESETS);

    localStorage.setItem(
      SCOPE_PRESETS_STORAGE_KEY,
      JSON.stringify({ '': [{ name: 'bad', scope: 'x' }, { name: ' ok ', scope: { filenames: ['a.md'], tags: [] } }] }),
    );
    expect(readScopePresets('')).toEqual([{ name: 'ok', scope: { filenames: ['a.md'], tags: [] } }]);
  });

  it('lose deleted files, and a preset left narrowing nothing goes', () => {
    const presets = [
      { name: 'One', scope: { filenames: ['gone.md'], tags: [], pageMin: 2 } },
      { name: 'Two', scope: { filenames: ['a.md', 'gone.md'], tags: [] } },
      { name: 'Tags', scope: { filenames: ['gone.md'], tags: ['hr'] } },
    ];
    const pruned = prunePresets(presets, new Set(['a.md']));
    expect(pruned).toEqual([
      { name: 'Two', scope: { filenames: ['a.md'], tags: [] } },
      { name: 'Tags', scope: { filenames: [], tags: ['hr'] } },
    ]);
    expect(prunePresets(pruned, new Set(['a.md']))).toBe(pruned);
  });
});
