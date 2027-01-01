import { describe, expect, it } from 'vitest';
import { batchStateLabel, jobStateLabel } from '../../src/utils/stateLabels';

describe('pass 38: server states', () => {
  it('read as words, and a state this client does not know as a neutral one', () => {
    expect(jobStateLabel('parsing')).toBe('Reading');
    expect(jobStateLabel('some_new_state')).toBe('Working');
    expect(batchStateLabel('running')).toBe('running');
    expect(batchStateLabel('paused_for_quota')).toBe('in progress');
  });
});
