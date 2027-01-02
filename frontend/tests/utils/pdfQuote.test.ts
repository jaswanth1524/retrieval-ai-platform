import { describe, expect, it } from 'vitest';
import { findQuote } from '../../src/utils/pdfQuote';

const ITEMS = [
  'Travel Policy',
  'Flights must be booked at least four-',
  'teen days ahead of the trip. Business',
  'class is allowed on flights over six hours.',
  'Meals are reimbursed up to the daily allowance.',
];

describe('findQuote', () => {
  it('finds a quote across items, line breaks and a hyphenated word', () => {
    expect(findQuote(ITEMS, 'booked at least fourteen days ahead of the trip')).toEqual([1, 2]);
    expect(findQuote(ITEMS, 'Business class is allowed on flights over six hours.')).toEqual([2, 3]);
  });

  it('folds ligatures and case', () => {
    expect(findQuote(['The ﬁnal OFFICE rules apply.'], 'the final office rules')).toEqual([0]);
  });

  it('falls back to the longest run of eight or more words that is on the page', () => {
    const quote =
      'Meals are reimbursed up to the daily allowance. Receipts go to finance within a week.';
    expect(findQuote(ITEMS, quote)).toEqual([4]);
  });

  it('finds nothing for a short or absent quote', () => {
    expect(findQuote(ITEMS, 'Travel')).toBeNull();
    expect(findQuote(ITEMS, 'Parking permits cost forty dollars every single month here')).toBeNull();
  });
});
