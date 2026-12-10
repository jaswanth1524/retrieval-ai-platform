import type { ReactNode } from 'react';
import { PresenceClosing } from '../hooks/presenceClosing';
import { usePresence } from '../hooks/usePresence';

interface PresenceProps<T> {
  /** Shown while truthy; the last truthy value is passed on while it closes. */
  when: T;
  children: (value: NonNullable<T>) => ReactNode;
}

/** Renders ``children`` while ``when`` holds, and for a moment after: long enough for
 *  the exit animation that ``.presence--closing`` gives its first element (global.css).
 *  While closing it is inert: no clicks or focus land in what is leaving. */
function Presence<T>({ when, children }: PresenceProps<T>) {
  const { mounted, closing, value } = usePresence(when);
  if (!mounted || !value) return null;
  return (
    <div className={closing ? 'presence presence--closing' : 'presence'} inert={closing}>
      <PresenceClosing.Provider value={closing}>{children(value as NonNullable<T>)}</PresenceClosing.Provider>
    </div>
  );
}

export default Presence;
