// A small inline icon set: one stroke style, one size, coloured by `currentColor`. The
// rail used Unicode glyphs, drawn by whatever fallback font each OS had — of different
// sizes and baselines, with "Saved" (☆) and "Feedback" (★) told apart only by fill.

export type IconName =
  | 'chat'
  | 'saved'
  | 'collected'
  | 'review'
  | 'corpus'
  | 'search'
  | 'traces'
  | 'feedback'
  | 'unanswered'
  | 'sun'
  | 'moon'
  | 'settings'
  | 'close';

const PATHS: Record<IconName, string[]> = {
  // Two speech lines in a bubble.
  chat: ['M4 5h16v11H9l-5 4z', 'M8 9h8', 'M8 12h5'],
  // A bookmark.
  saved: ['M6 4h12v16l-6-4-6 4z'],
  // An opening quotation mark pair.
  collected: [
    'M10 7H6.5A1.5 1.5 0 0 0 5 8.5V12h4v5H5',
    'M19 7h-3.5A1.5 1.5 0 0 0 14 8.5V12h4v5h-4',
  ],
  // A flag on its pole.
  review: ['M5 21V4', 'M5 4h11l-2 4 2 4H5'],
  // A stack of documents.
  corpus: ['M7 3h8l4 4v11H7z', 'M15 3v4h4', 'M4 7v14h11'],
  // A magnifier.
  search: ['M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 1 0 0-13z', 'M15.5 15.5 20 20'],
  // A pulse line.
  traces: ['M3 12h4l2.5-6 4 12 2.5-6H21'],
  // A thumb up.
  feedback: [
    'M7 11v9H4v-9z',
    'M7 11l4-7a2 2 0 0 1 2 2v4h5.5a2 2 0 0 1 2 2.3l-1.2 6A2 2 0 0 1 17.3 20H7',
  ],
  // A question mark in a circle.
  unanswered: [
    'M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18z',
    'M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6',
    'M12 17h.01',
  ],
  sun: [
    'M12 8a4 4 0 1 0 0 8 4 4 0 1 0 0-8z',
    'M12 2v2',
    'M12 20v2',
    'M4.9 4.9l1.4 1.4',
    'M17.7 17.7l1.4 1.4',
    'M2 12h2',
    'M20 12h2',
    'M4.9 19.1l1.4-1.4',
    'M17.7 6.3l1.4-1.4',
  ],
  moon: ['M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z'],
  // A cog: a ring with eight teeth.
  settings: [
    'M12 9a3 3 0 1 0 0 6 3 3 0 1 0 0-6z',
    'M12 2.5v3',
    'M12 18.5v3',
    'M2.5 12h3',
    'M18.5 12h3',
    'M5.3 5.3l2.1 2.1',
    'M16.6 16.6l2.1 2.1',
    'M5.3 18.7l2.1-2.1',
    'M16.6 7.4l2.1-2.1',
  ],
  close: ['M6 6l12 12', 'M18 6 6 18'],
};

interface IconProps {
  name: IconName;
  /** Pixels; the rail's are 18, inline ones 14. */
  size?: number;
  className?: string;
}

/** Decorative: the button or link around it carries the accessible name. */
function Icon({ name, size = 18, className }: IconProps) {
  return (
    <svg
      className={className ? `icon ${className}` : 'icon'}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      data-icon={name}
    >
      {PATHS[name].map((d) => (
        <path key={d} d={d} />
      ))}
    </svg>
  );
}

export default Icon;
