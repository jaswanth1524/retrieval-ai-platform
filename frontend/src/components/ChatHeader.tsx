import { memo, useEffect, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { useWorkspaceBrowse, workspaceOptions } from '../hooks/useWorkspaceBrowse';
import { shortcutLabel } from '../utils/platform';
import ConfirmInline from './ConfirmInline';
import './ChatHeader.css';

export type ChatMode = 'reader' | 'engineer';

interface ChatHeaderProps {
  title: string;
  scopeLabel: string;
  mode: ChatMode;
  onSetMode: (mode: ChatMode) => void;
  /** Export and Clear only show once the conversation has something in it. A boolean,
   *  not the turns: those change on every streamed token, and this header doesn't. */
  hasTurns: boolean;
  onClear: () => void;
  // Markdown export, named after the conversation (App.tsx's exportMarkdown — the same
  // implementation the command palette runs).
  onExport: () => void;
  disabled?: boolean;
  onOpenPalette: () => void;
  inspectorOpen: boolean;
  onToggleInspector: () => void;
  /** Copy a link back to this conversation (it opens in this browser). */
  onCopyLink?: () => void;
  /** What the conversation's answers used, as one label ("4,210 tokens · $0.0123"). */
  usageLabel?: string | null;
  /** With workspaces on: the one in use ("" = default), the others, and a switch. */
  workspace?: string;
  workspaces?: string[];
  onSwitchWorkspace?: (name: string) => void;
  /** Locks the workspace select (while any answer streams, as the workspace bar does);
   *  `disabled` when absent. */
  workspaceDisabled?: boolean;
  /** The key may use the default workspace (a named key may not): offer it. */
  defaultAllowed?: boolean;
}

const NO_SWITCH = () => {};

function ChatHeader({
  title,
  scopeLabel,
  mode,
  onSetMode,
  hasTurns,
  onClear,
  onExport,
  disabled,
  onOpenPalette,
  inspectorOpen,
  onToggleInspector,
  onCopyLink,
  usageLabel = null,
  workspace = '',
  workspaces,
  onSwitchWorkspace,
  workspaceDisabled,
  defaultAllowed = true,
}: ChatHeaderProps) {
  // App keys this component by conversation, so a pending confirm can't carry over to
  // a different conversation.
  const [confirmingClear, setConfirmingClear] = useState(false);
  // Cancel unmounts with the confirm: focus goes back to Clear, not to <body>.
  const clearRef = useRef<HTMLButtonElement>(null);
  const refocusClearRef = useRef(false);
  useEffect(() => {
    if (confirmingClear || !refocusClearRef.current) return;
    refocusClearRef.current = false;
    clearRef.current?.focus();
  }, [confirmingClear]);
  // Arrowing through the closed select switches once the keys stop, not per option
  // (each switch started a new conversation), as the workspace bar does.
  const browse = useWorkspaceBrowse(workspace, onSwitchWorkspace ?? NO_SWITCH);

  // Arrow keys move between the two modes, as in any radio group; only the checked one
  // is in the tab order.
  const handleModeKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    const next: ChatMode = mode === 'reader' ? 'engineer' : 'reader';
    onSetMode(next);
    event.currentTarget.querySelector<HTMLButtonElement>(`[data-mode="${next}"]`)?.focus();
  };

  return (
    <header className="chat-header">
      <h1 className="chat-header__title" dir="auto">{title}</h1>
      {workspaces && onSwitchWorkspace && (
        <label className="chat-header__workspace" title="The workspace this conversation asks in">
          <span className="visually-hidden">Workspace</span>
          <select
            value={browse.value}
            onPointerDown={browse.onPointerDown}
            onKeyDown={browse.onKeyDown}
            onChange={browse.onChange}
            onBlur={browse.onBlur}
            disabled={workspaceDisabled ?? disabled}
            data-testid="chat-header-workspace"
          >
            {(defaultAllowed || workspace === '') && <option value="">default</option>}
            {workspaceOptions(workspace, workspaces).map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
      )}
      <span className="chat-header__scope">{scopeLabel}</span>
      {hasTurns && (
        <div className="chat-header__actions">
          <button
            type="button"
            className="chat-header__action"
            onClick={onExport}
            data-testid="chat-header-export"
          >
            Export
          </button>
          {onCopyLink && (
            <button
              type="button"
              className="chat-header__action chat-header__link"
              onClick={onCopyLink}
              title="A link back to this conversation (opens in this browser)"
              data-testid="chat-header-link"
            >
              Link
            </button>
          )}
          {confirmingClear ? (
            <ConfirmInline
              tone="main"
              className="chat-header__confirm"
              confirmLabel="Confirm"
              onCancel={() => {
                refocusClearRef.current = true;
                setConfirmingClear(false);
              }}
              onConfirm={() => {
                onClear();
                setConfirmingClear(false);
              }}
              // useChat ignores a clear while a question is in flight.
              disabled={disabled}
              confirmTestId="chat-header-clear-confirm"
            />
          ) : (
            <button
              ref={clearRef}
              type="button"
              className="chat-header__action"
              onClick={() => setConfirmingClear(true)}
              disabled={disabled}
              data-testid="chat-header-clear"
            >
              Clear
            </button>
          )}
        </div>
      )}
      {usageLabel && (
        <span
          className="chat-header__usage mono"
          title="What this conversation's answers used (the cost is an estimate)"
          data-testid="chat-header-usage"
        >
          {usageLabel}
        </span>
      )}
      <div className="chat-header__spacer" />
      <div
        className="chat-header__mode"
        role="radiogroup"
        aria-label="Reader or Engineer mode"
        onKeyDown={handleModeKeyDown}
      >
        <button
          type="button"
          role="radio"
          aria-checked={mode === 'reader'}
          tabIndex={mode === 'reader' ? 0 : -1}
          data-mode="reader"
          className={`chat-header__mode-btn${mode === 'reader' ? ' chat-header__mode-btn--active' : ''}`}
          onClick={() => onSetMode('reader')}
          data-testid="mode-reader"
          aria-label="Reader"
        >
          <span className="chat-header__mode-long">Reader</span>
          <span className="chat-header__mode-short" aria-hidden="true">Read</span>
        </button>
        <button
          type="button"
          role="radio"
          aria-checked={mode === 'engineer'}
          tabIndex={mode === 'engineer' ? 0 : -1}
          data-mode="engineer"
          className={`chat-header__mode-btn${mode === 'engineer' ? ' chat-header__mode-btn--active' : ''}`}
          onClick={() => onSetMode('engineer')}
          data-testid="mode-engineer"
          aria-label="Engineer"
        >
          <span className="chat-header__mode-long">Engineer</span>
          <span className="chat-header__mode-short" aria-hidden="true">Eng</span>
        </button>
      </div>
      <button type="button" className="chat-header__palette" onClick={onOpenPalette} data-testid="open-palette">
        <span aria-hidden="true">⌕</span>
        <span className="chat-header__palette-label">Search or run a command</span>
        <kbd className="chat-header__kbd">{shortcutLabel('⌘K')}</kbd>
      </button>
      <button
        type="button"
        className={`chat-header__inspector-toggle${inspectorOpen ? ' chat-header__inspector-toggle--active' : ''}`}
        onClick={onToggleInspector}
        title="Toggle inspector"
        aria-label="Toggle inspector"
        aria-pressed={inspectorOpen}
        data-testid="toggle-inspector"
      >
        <span aria-hidden="true">◧</span>
      </button>
    </header>
  );
}

// Memoized: App re-renders on every streamed token; every prop here is stable then.
export default memo(ChatHeader);
