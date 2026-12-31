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
  const bare = withoutHyphens(page.text);
  const words = quote.split(/\s+/).filter(Boolean);
  // The words folded one by one and joined read as the whole quote folded: a space
  // between them keeps them apart. So a run of them is a slice. A long quote that isn't
  // on the page tries tens of thousands of runs, and each used to fold its words and
  // take the page's hyphens out again.
  const starts = [0];
  let whole = '';
  for (const word of words) {
    whole += fold(word).replace(/-/g, '');
    starts.push(whole.length);
  }
  if (whole.length < MIN_QUOTE_CHARS) return null;
  for (let size = words.length; size >= Math.min(MIN_RUN_WORDS, words.length); size -= 1) {
    for (let first = 0; first + size <= words.length; first += 1) {
      const run = whole.slice(starts[first], starts[first + size]);
      const index = run ? bare.text.indexOf(run) : -1;
      if (index < 0) continue;
      const start = bare.positions[index];
      const end = bare.positions[index + run.length - 1] + 1;
      return itemsOf(page, start, end - start);
    }
  }
  return null;
}

/** ``text`` with its hyphens left out, and where each character left was in it. */
function withoutHyphens(text: string): { text: string; positions: number[] } {
  const positions: number[] = [];
  let bare = '';
  for (let at = 0; at < text.length; at += 1) {
    if (text[at] === '-') continue;
    bare += text[at];
    positions.push(at);
  }
  return { text: bare, positions };
}
