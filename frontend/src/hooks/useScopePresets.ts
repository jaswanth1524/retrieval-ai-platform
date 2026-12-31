import { useCallback, useEffect, useRef, useState } from 'react';
import type { ConversationScope } from './chatPersistence';
import {
  MAX_SCOPE_PRESETS,
  SCOPE_PRESETS_STORAGE_KEY,
  prunePresets,
  readScopePresets,
  withPreset,
  writeScopePresets,
  type ScopePreset,
} from '../utils/scopePresets';
import type { UseToastsResult } from './useToasts';

/** The workspace's saved scopes (the composer's "Save scope as…" and its list). Pruned
 *  against the corpus listing once it has loaded, like a conversation's scope. */
export function useScopePresets(
  workspace: string,
  indexedFilenames: string[],
  listed: boolean,
  setScope: (scope: ConversationScope) => void,
  pushToast: UseToastsResult['push'],
) {
  const workspaceRef = useRef(workspace);
  workspaceRef.current = workspace;
  const [presets, setPresets] = useState<ScopePreset[]>(() => readScopePresets(workspace));
  useEffect(() => setPresets(readScopePresets(workspace)), [workspace]);
  useEffect(() => {
    // Saved or deleted in another tab: this one's older list was written back over it.
    const onStorage = (event: StorageEvent) => {
      if (event.key === SCOPE_PRESETS_STORAGE_KEY || event.key === null) {
        setPresets(readScopePresets(workspace));
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, [workspace]);
  useEffect(() => {
    if (!listed) return;
    setPresets((current) => {
      const pruned = prunePresets(current, new Set(indexedFilenames));
      if (pruned !== current) writeScopePresets(workspace, pruned);
      return pruned;
    });
  }, [indexedFilenames, listed, workspace]);

  const savePreset = useCallback(
    (name: string, scope: ConversationScope) =>
      setPresets((current) => {
        const next = withPreset(current, name, scope);
        if (next !== current) writeScopePresets(workspace, next);
        return next;
      }),
    [workspace],
  );
  const deletePreset = useCallback(
    (name: string) => {
      const before = readScopePresets(workspace);
      const at = before.findIndex((preset) => preset.name === name);
      const next = before.filter((preset) => preset.name !== name);
      writeScopePresets(workspace, next);
      setPresets(next);
      if (at < 0) return;
      pushToast({
        id: `scope-deleted-${workspace}-${name}`,
        tone: 'info',
        title: `Deleted the scope “${name}”`,
        action: {
          label: 'Undo',
          run: () => {
            const now = readScopePresets(workspace);
            // One saved under its name since stays; so does a list filled up since.
            if (now.length >= MAX_SCOPE_PRESETS || now.some((preset) => preset.name === name)) return;
            const back = [...now.slice(0, at), before[at], ...now.slice(at)];
            writeScopePresets(workspace, back);
            if (workspaceRef.current === workspace) setPresets(back);
          },
        },
      });
    },
    [workspace, pushToast],
  );
  const applyPreset = useCallback((preset: ScopePreset) => setScope(preset.scope), [setScope]);

  return { presets, savePreset, deletePreset, applyPreset };
}
