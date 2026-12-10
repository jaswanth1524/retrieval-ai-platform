import { useEffect, useRef, useState } from 'react';
import type { ChangeEvent, KeyboardEvent } from 'react';

/** How long a workspace select waits, after the last key that moved it, before switching. */
export const WORKSPACE_BROWSE_COMMIT_MS = 600;

// Keys that move a closed <select>'s value one option at a time: Windows and Linux
// browsers fire `change` on each, so arrowing past two workspaces switched twice
// (re-listing the corpus and possibly opening a new chat each time). Letters too: they
// jump to the matching option.
const BROWSE_KEYS = new Set([
  'ArrowUp',
  'ArrowDown',
  'ArrowLeft',
  'ArrowRight',
  'Home',
  'End',
  'PageUp',
  'PageDown',
]);

/** The workspaces a select offers besides the default: the one in use always among
 *  them — missing from the list (created while the list couldn't be read, or deleted
 *  elsewhere), the select showed "Default" while requests went to it. */
export function workspaceOptions(current: string, workspaces: readonly string[]): string[] {
  return current && !workspaces.includes(current) ? [...workspaces, current] : [...workspaces];
}

/** A workspace <select>'s value and handlers: a pointer pick switches at once; one
 *  moved with the keyboard is shown but switched to on Enter, on blur, or once the keys
 *  stop. ``onChange`` runs on every change, before any switch. */
export function useWorkspaceBrowse(
  current: string,
  onSwitch: (name: string) => void,
  onChange?: () => void,
) {
  // Shown in the select (it is controlled — without this React snapped it back to
  // `current` and the arrows could never get past the next option).
  const [pending, setPending] = useState<string | null>(null);
  const browsingRef = useRef(false);
  const browseTimerRef = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(browseTimerRef.current), []);

  const commit = (value: string) => {
    window.clearTimeout(browseTimerRef.current);
    browseTimerRef.current = undefined;
    setPending(null);
    if (value !== current) onSwitch(value);
  };

  return {
    value: pending ?? current,
    onPointerDown: () => {
      browsingRef.current = false;
    },
    onKeyDown: (event: KeyboardEvent<HTMLSelectElement>) => {
      if (event.key === 'Enter' && pending !== null) {
        commit(pending);
        return;
      }
      const typeahead = event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey;
      if (BROWSE_KEYS.has(event.key) || typeahead) browsingRef.current = true;
    },
    onChange: (event: ChangeEvent<HTMLSelectElement>) => {
      onChange?.();
      const value = event.target.value;
      if (!browsingRef.current) {
        commit(value);
        return;
      }
      setPending(value);
      window.clearTimeout(browseTimerRef.current);
      browseTimerRef.current = window.setTimeout(() => commit(value), WORKSPACE_BROWSE_COMMIT_MS);
    },
    onBlur: () => {
      browsingRef.current = false;
      if (pending !== null) commit(pending);
    },
  };
}
