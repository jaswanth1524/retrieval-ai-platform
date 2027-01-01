import { describe, expect, it } from 'vitest';
import { csvCell } from '../../src/utils/csv';

describe('a CSV cell', () => {
  it('writes CSV cells quoted, and never as a spreadsheet formula', async () => {
    const { csvCell, toCsv } = await import('../../src/utils/csv');
    expect(csvCell('plain')).toBe('plain');
    expect(csvCell('a, "b"')).toBe('"a, ""b"""');
    expect(csvCell('=HYPERLINK("x")')).toBe(`"'=HYPERLINK(""x"")"`);
    expect(csvCell('-2+3')).toBe("'-2+3");
    expect(csvCell(null)).toBe('');
    expect(toCsv(['q', 'n'], [['line\nbreak', 2]])).toBe('q,n\r\n"line\nbreak",2\r\n');
  });
});

describe('a number in a CSV', () => {
  it('stays a number when it is negative, and a formula stays text', () => {
    expect(['-5', '-1,200.50', '-5.5%', -7].map(csvCell)).toEqual(['-5', '"-1,200.50"', '-5.5%', '-7']);
    expect(['=1+1', '-1+2', '@SUM(A1)', '+44 20 7946', '-'].map(csvCell)).toEqual([
      "'=1+1",
      "'-1+2",
      "'@SUM(A1)",
      "'+44 20 7946",
      "'-",
    ]);
  });
});
