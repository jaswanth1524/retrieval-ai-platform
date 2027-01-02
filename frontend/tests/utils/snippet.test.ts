import { describe, expect, it } from 'vitest';
import { snippetAround } from '../../src/utils/snippet';

describe('snippetAround', () => {
  it('cuts a long search result around its match', () => {
    const text = `${'filler '.repeat(60)}the parking passes are issued by reception${' tail'.repeat(60)}`;
    const snippet = snippetAround(text, ['parking passes are issued'], 120);
    expect(snippet.text).toContain('parking passes are issued');
    expect(snippet.quotes).toEqual(['parking passes are issued']);
    expect(snippet.text.startsWith('…')).toBe(true);
    expect(snippet.text.length).toBeLessThanOrEqual(122);
    expect(snippetAround('short', ['x'], 120)).toEqual({ text: 'short', quotes: ['x'] });
  });

  it('still marks part of a matched sentence longer than the snippet', () => {
    const sentence = `Parking ${'passes are issued daily '.repeat(12)}at reception.`;
    const text = `${'filler '.repeat(40)}${sentence}${' tail'.repeat(40)}`;
    const snippet = snippetAround(text, [sentence], 120);
    expect(snippet.quotes).toHaveLength(1);
    expect(snippet.quotes[0].startsWith('Parking passes')).toBe(true);
    expect(snippet.text).toContain(snippet.quotes[0]);
  });

  it('never cuts an emoji in half', () => {
    const text = `${'😀'.repeat(100)}`;
    const snippet = snippetAround(text, [], 51);
    expect(snippet.text.replace('…', '')).toMatch(/^(?:😀)+$/u);
  });
});
