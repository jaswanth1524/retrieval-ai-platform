import { describe, expect, it, vi } from 'vitest';
import { findQuote, MIN_QUOTE_CHARS, MIN_RUN_WORDS } from '../../src/utils/pdfQuote';

/* findQuote as it was, which built the page's hyphen-free text again for every run of
   words it tried: slow, and right. What it finds is what must be found. */
function fold(text: string): string {
  return text.normalize('NFKC').toLowerCase().replace(/[\u00ad\s]+/g, '');
}

function plainly(items: readonly string[], quote: string): number[] | null {
  let text = '';
  const owners: number[] = [];
  items.forEach((item, index) => {
    let folded = fold(item);
    if (folded.endsWith('-') && index < items.length - 1) folded = folded.slice(0, -1);
    text += folded;
    for (let at = 0; at < folded.length; at += 1) owners.push(index);
  });
  const find = (needle: string): number[] | null => {
    const positions: number[] = [];
    let bare = '';
    for (let at = 0; at < text.length; at += 1) {
      if (text[at] === '-') continue;
      bare += text[at];
      positions.push(at);
    }
    const index = bare.indexOf(needle);
    if (index < 0 || !needle) return null;
    return [...new Set(owners.slice(positions[index], positions[index + needle.length - 1] + 1))];
  };
  const whole = fold(quote).replace(/-/g, '');
  if (whole.length < MIN_QUOTE_CHARS) return null;
  const found = find(whole);
  if (found) return found;
  const words = quote.split(/\s+/).filter(Boolean);
  for (let size = words.length - 1; size >= MIN_RUN_WORDS; size -= 1) {
    for (let first = 0; first + size <= words.length; first += 1) {
      const run = find(fold(words.slice(first, first + size).join(' ')).replace(/-/g, ''));
      if (run) return run;
    }
  }
  return null;
}

/** A repeatable random number source. */
function seeded(seed: number) {
  let state = seed;
  return (below: number) => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return Math.floor((state / 2 ** 32) * below);
  };
}

const WORDS = ['a', 'to', 'the', 'ﬁnal', 'office', 'well-known', '-', '--', 'e\u0301te', 'été', 'İstanbul', 'four\u00adteen', '２０２４', '№5', '½', 'x', 'Straße', '😀', '漢字', 'co-op-', '', 'page', 'x x'];

describe('findQuote', () => {
  it('finds what it did before, on random pages', () => {
    let hits = 0;
    let parts = 0;
    for (let seed = 1; seed <= 1500; seed += 1) {
      const random = seeded(seed);
      const word = () => WORDS[random(WORDS.length)];
      const items = Array.from({ length: random(14) }, () =>
        Array.from({ length: random(7) }, word).join(random(5) ? ' ' : '-'),
      );
      const page = items.join(' ').split(' ');
      const from = random(page.length);
      const taken = page.slice(from, from + 1 + random(24));
      // Whole, broken by a word that isn't there, or with something after it.
      if (random(2)) taken.splice(random(taken.length + 1), 0, 'elsewhere');
      if (random(3) === 0) taken.push(word(), 'missing', word());
      const quote = taken.join(random(4) ? ' ' : '\n');
      const expected = plainly(items, quote);
      expect(findQuote(items, quote), JSON.stringify({ items, quote })).toEqual(expected);
      if (expected) hits += 1;
      if (expected && taken.includes('elsewhere')) parts += 1;
    }
    // The pages do test something: whole quotes, and runs of one.
    expect(hits).toBeGreaterThan(300);
    expect(parts).toBeGreaterThan(50);
  });

  it('reads the page once, however many runs of words it tries', () => {
    const page = 'the notice period of this contract is sixty days unless agreed '.repeat(8);
    const quote = Array.from({ length: 60 }, (_, index) => `missing${index}`).join(' ');
    const normalize = vi.spyOn(String.prototype, 'normalize');
    try {
      findQuote([page], quote);
      // Once for the page's one item, and for the quote no more than a few times a word.
      expect(normalize.mock.calls.length).toBeLessThan(60 * 4);
    } finally {
      normalize.mockRestore();
    }
  });
});
