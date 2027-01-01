import { describe, expect, it } from 'vitest';
import { dropReasonLabel } from '../../src/utils/dropReasons';

describe('pass 36: wording and labels', () => {
  it('names a drop reason in words, a new one too', () => {
    expect(dropReasonLabel('relative_cut')).toBe('far below the best');
    expect(dropReasonLabel('some_new_reason')).toBe('some new reason');
  });
});
