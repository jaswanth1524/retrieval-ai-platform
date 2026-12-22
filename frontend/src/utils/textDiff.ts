/** A word-level difference between two texts, for showing what Regenerate or Reformat
 *  changed in an answer, and what changed between two versions of a document. */

export interface DiffPart {
  kind: 'same' | 'added' | 'removed';
  text: string;
}

/** Past this many differing words a side, no diff is made (the table is words × words). */
export const MAX_DIFF_WORDS = 1500;

/** The words of ``before`` and ``after`` matched up (longest common subsequence), as
 *  runs of unchanged, removed and added text, whitespace kept with the word before it;
 *  null when more than ``MAX_DIFF_WORDS`` of either lie between the words the texts
 *  start with and those they end with (one word changed in a long section is a diff). */
export function wordDiff(before: string, after: string): DiffPart[] | null {
  const allBefore = tokens(before);
  const allAfter = tokens(after);
  const shorter = Math.min(allBefore.length, allAfter.length);
  let head = 0;
  while (head < shorter && word(allBefore[head]) === word(allAfter[head])) head += 1;
  let tail = 0;
  while (
    tail < shorter - head &&
    word(allBefore[allBefore.length - 1 - tail]) === word(allAfter[allAfter.length - 1 - tail])
  ) {
    tail += 1;
  }
  const a = allBefore.slice(head, allBefore.length - tail);
  const b = allAfter.slice(head, allAfter.length - tail);
  if (a.length > MAX_DIFF_WORDS || b.length > MAX_DIFF_WORDS) return null;
  // lengths[i][j]: the longest common run of a[i:] and b[j:], one row at a time.
  const width = b.length + 1;
  const lengths = new Uint16Array((a.length + 1) * width);
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      lengths[i * width + j] =
        word(a[i]) === word(b[j])
          ? lengths[(i + 1) * width + j + 1] + 1
          : Math.max(lengths[(i + 1) * width + j], lengths[i * width + j + 1]);
    }
  }
  const parts: DiffPart[] = [];
  const push = (kind: DiffPart['kind'], text: string) => {
    const last = parts[parts.length - 1];
    if (last && last.kind === kind) last.text += text;
    else if (text) parts.push({ kind, text });
  };
  push('same', allAfter.slice(0, head).join(''));
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (word(a[i]) === word(b[j])) {
      push('same', b[j]);
      i += 1;
      j += 1;
    } else if (lengths[(i + 1) * width + j] >= lengths[i * width + j + 1]) {
      push('removed', a[i]);
      i += 1;
    } else {
      push('added', b[j]);
      j += 1;
    }
  }
  for (; i < a.length; i += 1) push('removed', a[i]);
  for (; j < b.length; j += 1) push('added', b[j]);
  push('same', allAfter.slice(allAfter.length - tail).join(''));
  return parts;
}

/** Each word with the whitespace after it. */
function tokens(text: string): string[] {
  return text.match(/\S+\s*|\s+/g) ?? [];
}

function word(token: string): string {
  return token.trimEnd();
}

export interface TextSection {
  section: string;
  text: string;
}

/** One section of a document compared across two versions: ``parts`` is null when the
 *  section is too long to compare word by word (it is then shown as replaced). */
export interface SectionDiff {
  section: string;
  status: 'same' | 'changed' | 'added' | 'removed';
  parts: DiffPart[] | null;
}

/** ``before``'s and ``after``'s sections matched by heading (the nth section of a
 *  heading with the nth of the same heading), in ``after``'s order with the removed
 *  ones last, each compared word by word. */
export function sectionDiff(before: TextSection[], after: TextSection[]): SectionDiff[] {
  const key = (sections: TextSection[]) => {
    const seen = new Map<string, number>();
    return sections.map((item) => {
      const count = seen.get(item.section) ?? 0;
      seen.set(item.section, count + 1);
      return `${item.section}\u0000${count}`;
    });
  };
  const beforeKeys = key(before);
  const earlier = new Map(beforeKeys.map((name, index) => [name, before[index]]));
  const matched = new Set<string>();
  const result: SectionDiff[] = key(after).map((name, index) => {
    const now = after[index];
    const then = earlier.get(name);
    if (then === undefined) {
      return { section: now.section, status: 'added', parts: [{ kind: 'added', text: now.text }] };
    }
    matched.add(name);
    if (then.text === now.text) return { section: now.section, status: 'same', parts: null };
    return { section: now.section, status: 'changed', parts: wordDiff(then.text, now.text) };
  });
  beforeKeys.forEach((name, index) => {
    if (matched.has(name)) return;
    const then = before[index];
    result.push({
      section: then.section,
      status: 'removed',
      parts: [{ kind: 'removed', text: then.text }],
    });
  });
  return result;
}
