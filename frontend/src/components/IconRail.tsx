import { memo } from 'react';
import Icon, { type IconName } from './Icon';
import './IconRail.css';

export type RailPanel =
  | 'chat'
  | 'saved'
  | 'collected'
  | 'review'
  | 'corpus'
  | 'search'
  | 'traces'
  | 'feedback'
  | 'unanswered';

interface RailItem {
  key: RailPanel & IconName;
  label: string;
}

const RAIL_ITEMS: RailItem[] = [
  { key: 'chat', label: 'Conversations' },
  { key: 'saved', label: 'Saved answers' },
  { key: 'collected', label: 'Quotes & passages' },
  { key: 'review', label: 'Needs review' },
  { key: 'corpus', label: 'Corpus' },
  { key: 'search', label: 'Search passages' },
  { key: 'traces', label: 'Traces' },
  { key: 'feedback', label: 'Feedback' },
  { key: 'unanswered', label: 'Asked questions' },
];

interface IconRailProps {
  active: RailPanel;
  onSelect: (panel: RailPanel) => void;
  theme: 'dark' | 'light';
  onToggleTheme: () => void;
  onOpenSettings: () => void;
  /** False until the server's config has loaded: Settings has nothing to show yet. */
  settingsAvailable?: boolean;
  /** Rail entries to leave out (the feedback panel when feedback is off or read-only). */
  hidden?: RailPanel[];
  /** A count shown on an entry (answers still to review). */
  badges?: Partial<Record<RailPanel, number>>;
  /** Narrow screens: the panel is a drawer, open or not. A button then says whether it
   *  opened it (aria-expanded), not "pressed" while nothing is shown. */
  drawer?: boolean;
  drawerOpen?: boolean;
}

function IconRail({
  active,
  onSelect,
  theme,
  onToggleTheme,
  onOpenSettings,
  settingsAvailable = true,
  hidden = [],
  badges = {},
  drawer = false,
  drawerOpen = false,
}: IconRailProps) {
  return (
    <nav className="icon-rail" aria-label="Primary">
      <div className="icon-rail__logo-slot">
        <span className="icon-rail__logo" role="img" aria-label="DocRAG">
          DR
        </span>
      </div>
      {RAIL_ITEMS.filter((item) => !hidden.includes(item.key)).map((item) => (
        <button
          key={item.key}
          type="button"
          title={item.label}
          aria-label={badges[item.key] ? `${item.label} (${badges[item.key]})` : item.label}
          {...(drawer
            ? { 'aria-expanded': drawerOpen && active === item.key, 'aria-controls': 'context-panel' }
            : { 'aria-pressed': active === item.key })}
          className={`icon-rail__button${active === item.key ? ' icon-rail__button--active' : ''}`}
          onClick={() => onSelect(item.key)}
          data-testid={`rail-${item.key}`}
        >
          <Icon name={item.key} />
          {badges[item.key] ? (
            <span className="icon-rail__badge" aria-hidden="true" data-testid={`rail-badge-${item.key}`}>
              {Math.min(badges[item.key] ?? 0, 99)}
            </span>
          ) : null}
        </button>
      ))}
      <div className="icon-rail__spacer" />
      <button
        type="button"
        title="Toggle theme"
        aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
        className="icon-rail__button"
        onClick={onToggleTheme}
        data-testid="theme-toggle"
      >
        <Icon name={theme === 'dark' ? 'moon' : 'sun'} />
      </button>
      <button
        type="button"
        title={settingsAvailable ? 'Settings' : 'Settings — available once the server answers'}
        aria-label="Settings"
        className="icon-rail__button"
        onClick={onOpenSettings}
        disabled={!settingsAvailable}
        data-testid="open-settings"
      >
        <Icon name="settings" />
      </button>
    </nav>
  );
}

// Memoized: App re-renders on every streamed frame, and none of this depends on it.
export default memo(IconRail);
