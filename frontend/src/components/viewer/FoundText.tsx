import type { ReactNode } from 'react';
import { matchRanges } from '../../utils/find';

/** A passage with every match of the find query marked (``ranges``: those matches,
 *  when already found). */
export default function FoundText({
  text,
  query = '',
  ranges,
  current = null,
}: {
  text: string;
  query?: string;
  ranges?: Array<[number, number]>;
  current?: number | null;
}) {
  const parts: ReactNode[] = [];
  let position = 0;
  for (const [start, end] of ranges ?? matchRanges(text, query)) {
    parts.push(text.slice(position, start));
    const here = start === current;
    parts.push(
      <mark
        key={start}
        className={`document-viewer__found${here ? ' document-viewer__found--current' : ''}`}
        data-testid="viewer-found"
        {...(here ? { 'aria-current': true as const, 'data-current': 'true' } : {})}
      >
        {text.slice(start, end)}
      </mark>,
    );
    position = end;
  }
  parts.push(text.slice(position));
  return <>{parts}</>;
}
