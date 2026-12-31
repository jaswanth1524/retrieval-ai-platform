import { createContext, useContext, useEffect } from 'react';

/** A part of Settings that is saved on the server, with what is typed in it. */
export interface SettingsDraft {
  /** As in "The … isn't saved". */
  name: string;
  /** Edited since it was loaded or last saved. */
  dirty: boolean;
  /** Saves it; the reason when that didn't work, else null. */
  save: () => Promise<string | null>;
}

/** The parts now open, for the dialog's Save and its close buttons. */
export const SettingsDrafts = createContext<Map<string, SettingsDraft> | null>(null);

export function useSettingsDraft(draft: SettingsDraft): void {
  const drafts = useContext(SettingsDrafts);
  const { name } = draft;
  // Every render's: ``save`` reads what is typed now.
  useEffect(() => {
    drafts?.set(name, draft);
  });
  useEffect(
    () => () => {
      drafts?.delete(name);
    },
    [drafts, name],
  );
}
