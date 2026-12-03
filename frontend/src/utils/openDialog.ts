/** An open modal dialog, not counting one fading out (Presence keeps a closed dialog
 *  mounted, inert, for its exit animation: keys and focus are no longer its). */
export const OPEN_MODAL_SELECTOR = '[aria-modal="true"]:not(.presence--closing *)';

export function modalDialogOpen(): boolean {
  return document.querySelector(OPEN_MODAL_SELECTOR) !== null;
}
