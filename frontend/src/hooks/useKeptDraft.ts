import { useCallback, useState } from 'react';

// What was typed in the dialogs, by dialog (and workspace, or documents), until the page
// is reloaded.
const kept = new Map<string, string>();

/** Text typed in a dialog, still there when it is opened again: a stray Escape or a
 *  click beside it threw away forty pasted questions. ``initial`` (text it was opened
 *  with) comes before what was kept. */
export function useKeptDraft(key: string, initial = '') {
  const [name] = useState(key);
  const [text, setText] = useState(() => initial || (kept.get(name) ?? ''));
  const change = useCallback(
    (value: string) => {
      if (value) kept.set(name, value);
      else kept.delete(name);
      setText(value);
    },
    [name],
  );
  return [text, change] as const;
}
