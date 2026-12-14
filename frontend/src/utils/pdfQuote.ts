/** Finding a cited quote in a PDF page's text items (pdf.js's text layer), so the
 *  original page can mark it. The quote comes from the indexed text, which the parser
 *  normalised (whitespace collapsed, line-end hyphens joined, ligatures expanded): both
 *  sides are compared with all of that folded away, and without whitespace at all, so
 *  a quote that runs across lines, columns' item breaks or a hyphenated word still
 *  matches. */

/** A quote shorter than this (folded) is too likely to match somewhere it wasn't. */
export const MIN_QUOTE_CHARS = 8;
/** The shortest run of the quote's words a partial match may be. */
export const MIN_RUN_WORDS = 8;

/** ``text`` as compared: NFKC (ligatures, full-width forms), lower case, no soft
 *  hyphens and no whitespace. */
function fold(text: string): string {
  return text.normalize('NFKC').toLowerCase().replace(/[­\s]+/g, '');
}

interface FoldedPage {
  text: string;
  /** The item each character of ``text`` came from. */
  owners: number[];
}

/** The page's items folded and joined, with a hyphen that ends an item (a word broken
 *  over a line) dropped. */
function foldPage(items: readonly string[]): FoldedPage {
  let text = '';
  const owners: number[] = [];
  items.forEach((item, index) => {
    let folded = fold(item);
    if (folded.endsWith('-') && index < items.length - 1) folded = folded.slice(0, -1);
    text += folded;
    for (let at = 0; at < folded.length; at += 1) owners.push(index);
  });
  return { text, owners };
}

function itemsOf(page: FoldedPage, start: number, length: number): number[] {
  return [...new Set(page.owners.slice(start, start + length))];
}

/** The indexes of the items ``quote`` covers on a page with these text items: the
 *  whole quote, or else the longest run of at least ``MIN_RUN_WORDS`` of its words
 *  that is there (a quote crossing onto the next page, or a table the index wrote as
 *  rows); null when neither is. */
export function findQuote(items: readonly string[], quote: string): number[] | null {
  const page = foldPage(items);
  const whole = fold(quote).replace(/-/g, '');
  const { text } = page;
  if (whole.length < MIN_QUOTE_CHARS) return null;
  const at = indexIgnoringHyphens(text, whole);
  if (at !== null) return itemsOf(page, at.start, at.length);
  const words = quote.split(/\s+/).filter(Boolean);
  for (let size = words.length - 1; size >= MIN_RUN_WORDS; size -= 1) {
    for (let first = 0; first + size <= words.length; first += 1) {
      const run = fold(words.slice(first, first + size).join(' ')).replace(/-/g, '');
      const found = indexIgnoringHyphens(text, run);
      if (found !== null) return itemsOf(page, found.start, found.length);
    }
  }
  return null;
}

/** Where ``needle`` (hyphens removed) is in ``haystack`` when its hyphens are skipped,
 *  as a span of ``haystack`` itself; null when it isn't. */
function indexIgnoringHyphens(
  haystack: string,
  needle: string,
): { start: number; length: number } | null {
  const positions: number[] = [];
  let bare = '';
  for (let at = 0; at < haystack.length; at += 1) {
    if (haystack[at] === '-') continue;
    bare += haystack[at];
    positions.push(at);
  }
  const index = bare.indexOf(needle);
  if (index < 0 || !needle) return null;
  const start = positions[index];
  const end = positions[index + needle.length - 1] + 1;
  return { start, length: end - start };
}
