import { describe, expect, it } from 'vitest';
import { shortcutKey } from '../../src/hooks/useCommands';
import { dropReasonLabel } from '../../src/utils/dropReasons';

describe('pass 36: wording and labels', () => {
  it('reads a shortcut’s physical key on a non-Latin layout', () => {
    expect(shortcutKey({ key: 'л', code: 'KeyK' })).toBe('K');
    expect(shortcutKey({ key: 'k', code: 'KeyK' })).toBe('K');
    expect(shortcutKey({ key: 'Enter', code: 'Enter' })).toBe('Enter');
  });

  it('names a drop reason in words, a new one too', () => {
    expect(dropReasonLabel('relative_cut')).toBe('far below the best');
    expect(dropReasonLabel('some_new_reason')).toBe('some new reason');
  });
});
