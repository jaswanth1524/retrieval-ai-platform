import { useEffect, useMemo, useRef, useState } from 'react';
import { useDialog } from '../hooks/useDialog';
import { shortcutLabel } from '../utils/platform';
import './CommandPalette.css';
import { isImeComposing } from '../utils/keyboard';

export interface Command {
  id: string;
  label: string;
  glyph: string;
  shortcut?: string;
  run: () => void;
  /** Commands that cannot act right now are listed but not runnable. */
  disabled?: boolean;
  /** Why it is disabled, shown beside it (a greyed row with no reason left people guessing). */
  disabledReason?: string;
}

interface CommandPaletteProps {
  commands: Command[];
  onClose: () => void;
}

function CommandPalette({ commands, onClose }: CommandPaletteProps) {
  const dialogRef = useDialog(true, onClose);
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState('');
  const [highlighted, setHighlighted] = useState(0);

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return commands;
    return commands.filter((command) => command.label.toLowerCase().includes(needle));
  }, [commands, query]);

  // The next command from `from` in direction `step` that can run: arrowing onto a
  // disabled one used to leave Enter doing nothing, with no reason given.
  const nextEnabled = (from: number, step: 1 | -1): number => {
    for (let offset = 1; offset <= matches.length; offset += 1) {
      const index = (from + step * offset + matches.length * offset) % matches.length;
      if (!matches[index].disabled) return index;
    }
    return from;
  };

  // Typing shrinks the list, so an index from the previous query can point past its end.
  useEffect(() => {
    const first = matches.findIndex((command) => !command.disabled);
    setHighlighted(first === -1 ? 0 : first);
    // The list follows the query; recomputed matches alone mustn't move the highlight.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query]);

  // The commands themselves change too (one disabled while an answer streams, one gone):
  // a highlight past the end or on a disabled row left Enter doing nothing.
  useEffect(() => {
    setHighlighted((current) => {
      if (matches[current] && !matches[current].disabled) return current;
      const first = matches.findIndex((command) => !command.disabled);
      return first === -1 ? 0 : first;
    });
  }, [matches]);

  // The search input owns focus, not the first result — useDialog focuses the first
  // focusable element, which is this input, and typing must go straight to it.
  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  // Arrow keys move the highlight past the list's visible height; keep it in view.
  const highlightedId = matches[highlighted]?.id;
  useEffect(() => {
    if (highlightedId === undefined) return;
    document.getElementById(`palette-cmd-${highlightedId}`)?.scrollIntoView?.({ block: 'nearest' });
  }, [highlightedId]);

  const run = (command: Command | undefined) => {
    if (!command || command.disabled) return;
    // Close first: several commands move focus themselves (opening settings, switching
    // panels), and useDialog's focus restore would otherwise fight them.
    onClose();
    command.run();
  };

  const handleKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setHighlighted((prev) => (matches.length === 0 ? 0 : nextEnabled(prev, 1)));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setHighlighted((prev) => (matches.length === 0 ? 0 : nextEnabled(prev, -1)));
    } else if (event.key === 'Enter' && !isImeComposing(event)) {
      event.preventDefault();
      run(matches[highlighted]);
    }
  };

  return (
    <div
      className="palette__backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
      data-testid="palette-backdrop"
    >
      <div
        className="palette"
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        ref={dialogRef}
        onKeyDown={handleKeyDown}
        data-testid="command-palette"
      >
        <div className="palette__search">
          <span className="palette__search-glyph" aria-hidden="true">
            ⌕
          </span>
          <input
            ref={inputRef}
            className="palette__input"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search or run a command"
            aria-label="Search commands"
            // The listbox is rendered below; announce the active option to screen readers.
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-results"
            // Never a disabled option (every match disabled: none is active).
            aria-activedescendant={
              matches[highlighted] && !matches[highlighted].disabled
                ? `palette-cmd-${matches[highlighted].id}`
                : undefined
            }
            data-testid="palette-input"
          />
          <span className="palette__esc mono">esc</span>
        </div>

        <p className="visually-hidden" role="status">
          {query.trim() ? `${matches.length} command${matches.length === 1 ? '' : 's'}` : ''}
        </p>
        <ul className="palette__results" id="palette-results" role="listbox" aria-label="Commands">
          {matches.length === 0 && (
            <li className="palette__empty" role="none" data-testid="palette-empty">
              No matching command.
            </li>
          )}
          {matches.map((command, index) => (
            <li key={command.id} role="none">
              <button
                type="button"
                id={`palette-cmd-${command.id}`}
                role="option"
                aria-selected={index === highlighted}
                className={`palette__row${index === highlighted ? ' palette__row--active' : ''}`}
                disabled={command.disabled}
                // Rows are clicked, not tabbed to: focus stays in the input (the
                // combobox pattern) and the arrow keys move the highlight. As Tab stops,
                // Enter on a focused row ran the highlighted command instead.
                tabIndex={-1}
                // A disabled row isn't highlighted: Enter would then run nothing.
                onMouseEnter={() => {
                  if (!command.disabled) setHighlighted(index);
                }}
                onClick={() => run(command)}
                data-testid="palette-row"
              >
                <span className="palette__glyph" aria-hidden="true">
                  {command.glyph}
                </span>
                <span className="palette__label">{command.label}</span>
                {command.disabled && command.disabledReason && (
                  <span className="palette__reason" data-testid="palette-reason">
                    {command.disabledReason}
                  </span>
                )}
                {command.shortcut && (
                  <span className="palette__shortcut mono">{shortcutLabel(command.shortcut)}</span>
                )}
              </button>
            </li>
          ))}
        </ul>

        <div className="palette__footer mono">
          <span>↑↓ navigate</span>
          <span>⏎ run</span>
          <span>{shortcutLabel('⌘K')} toggle</span>
        </div>
      </div>
    </div>
  );
}

export default CommandPalette;
