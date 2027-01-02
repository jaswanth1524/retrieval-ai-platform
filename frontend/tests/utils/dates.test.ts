import { afterEach, describe, expect, it, vi } from 'vitest';
import { endOfDayFromDateInput, fromDateInput, toDateInput } from '../../src/utils/dates';

describe('a date field', () => {
  it('round-trips a date input as a local day', () => {
    const seconds = fromDateInput('2026-05-31')!;
    expect(toDateInput(seconds)).toBe('2026-05-31');
    expect(fromDateInput('')).toBeUndefined();
    expect(fromDateInput('31/05/2026')).toBeUndefined();
    expect(toDateInput(undefined)).toBe('');
  });
});

describe('the last day of a date filter', () => {
  afterEach(() => vi.unstubAllEnvs());

  it('ends at midnight on a day of 23, 24 or 25 hours', () => {
    vi.stubEnv('TZ', 'America/New_York');
    for (const [day, next] of [
      ['2026-11-01', '2026-11-02'],
      ['2026-03-08', '2026-03-09'],
      ['2026-06-30', '2026-07-01'],
    ]) {
      expect(endOfDayFromDateInput(day)).toBe((fromDateInput(next) ?? 0) - 1);
    }
  });
});
