import { createContext } from 'react';

/** True inside a ``Presence`` that is playing its exit: what it holds has closed. A
 *  dialog in it (``useDialog``) lets the page go and gives focus back then, not when
 *  the fade ends — for those 180 ms the page stayed inert and focus sat on <body>. */
export const PresenceClosing = createContext(false);
