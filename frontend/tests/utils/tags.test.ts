import { describe, expect, it } from 'vitest';
import { parseUploadTags } from '../../src/utils/tags';

describe('parseUploadTags', () => {
  it('reads upload tags as the server stores them', () => {
    expect(parseUploadTags(' hr, Policy,  hr ,, a   b ')).toEqual(['hr', 'Policy', 'a b']);
    expect(parseUploadTags(Array.from({ length: 30 }, (_, i) => `t${i}`).join(','))).toHaveLength(20);
  });
});
