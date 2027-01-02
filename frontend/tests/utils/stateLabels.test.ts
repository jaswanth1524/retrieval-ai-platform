import { describe, expect, it } from 'vitest';
import { dropReasonLabel } from '../../src/utils/dropReasons';
import { batchStateLabel, jobStateLabel } from '../../src/utils/stateLabels';

describe('server states', () => {
  it('read as words, and a state this client does not know as a neutral one', () => {
    expect(jobStateLabel('parsing')).toBe('Reading');
    expect(jobStateLabel('some_new_state')).toBe('Working');
    expect(batchStateLabel('running')).toBe('running');
    expect(batchStateLabel('paused_for_quota')).toBe('in progress');
  });
});

describe('drop reasons', () => {
  it('names a drop reason in words, a new one too', () => {
    expect(dropReasonLabel('relative_cut')).toBe('far below the best');
    expect(dropReasonLabel('some_new_reason')).toBe('some new reason');
  });
});
