import { useState } from 'react';
import { readStored, writeStored } from '../utils/safeStorage';
import { useStableHandler } from './useStableHandler';

// The document viewer docked beside the conversation ("true"), kept per browser.
const VIEWER_DOCK_STORAGE_KEY = 'docrag-viewer-docked';

/** Whether the reader prefers the document viewer docked beside the conversation (wide
 *  windows, by choice; kept), and a stable toggle for it. */
export function useViewerDock(): { dockPreferred: boolean; toggleDock: () => void } {
  const [dockPreferred, setDockPreferred] = useState(() => readStored(VIEWER_DOCK_STORAGE_KEY) === 'true');
  const toggleDock = useStableHandler(() => {
    setDockPreferred((docked) => {
      writeStored(VIEWER_DOCK_STORAGE_KEY, docked ? null : 'true');
      return !docked;
    });
  });
  return { dockPreferred, toggleDock };
}
