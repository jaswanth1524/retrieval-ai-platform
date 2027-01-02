import { describe, expect, it } from 'vitest';
import { matchRanges } from '../../src/utils/find';

describe('matchRanges', () => {
  it('find matches every occurrence regardless of case', () => {
    expect(matchRanges('Leave and LEAVE and leaves', 'leave')).toEqual([
      [0, 5],
      [10, 15],
      [20, 25],
    ]);
    expect(matchRanges('anything', '  ')).toEqual([]);
  });
});
