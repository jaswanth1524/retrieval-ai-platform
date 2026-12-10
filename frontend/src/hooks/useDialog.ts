import { useContext, useEffect, useRef } from 'react';
import { PresenceClosing } from './presenceClosing';
import type { RefObject } from 'react';

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, iframe, [tabindex]';

/** What Tab can actually reach inside ``container``, in order.
 *
 * ``summary`` (a <details> disclosure) is reachable but wasn't listed, so the trap
 * wrapped before it; and a button taken out of the tab order (an inactive tab,
 * tabindex=-1) was listed, so it could be the "last" item the trap waited for. An
 * iframe (the viewer's PDF) takes focus too; controls inside a hidden or inert part
 * (the viewer's passages while it shows the PDF) can't, and as the "last" item they
 * let Tab leave the dialog. */
function tabbable(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
    (element) =>
      element.getAttribute('tabindex') !== '-1' &&
      !element.closest('[hidden], [inert]') &&
      !inClosedDetails(element),
  );
}

/** Whether ``element`` is folded away in a closed <details> (anything but its own
 *  <summary>): Recently deleted's Restore buttons, collapsed, were the drawer's "last"
 *  item, so Tab from its summary left the drawer. */
function inClosedDetails(element: HTMLElement): boolean {
  let inner: Element = element;
  let details = element.parentElement?.closest('details') ?? null;
  while (details) {
    if (!details.open) {
      const summary = details.querySelector(':scope > summary');
      if (!summary || !summary.contains(inner)) return true;
    }
    inner = details;
    details = details.parentElement?.closest('details') ?? null;
  }
  return false;
}

// Kept reachable behind a modal: the toasts (an Undo stays clickable), any dialog still
// open under this one (the viewer opened from the inspector drawer) and a drawer's
// backdrop (a click there closes it); behind a drawer, the rail too (its button closes
// the drawer it opened, or opens another).
const KEEP_REACHABLE = '.toast-row, [aria-modal="true"], .drawer-backdrop';
const KEEP_BEHIND_DRAWER = '.icon-rail';

/** Everything on the page outside ``container`` (and what ``KEEP_REACHABLE`` names)
 *  made ``inert``: aria-modal alone left the rail, panels and composer reachable to a
 *  screen reader's browse mode. A branch holding something kept is walked into, not
 *  frozen whole. Returns what to undo (only elements this call made inert). */
function inertBehind(container: HTMLElement): () => void {
  const kept = container.hasAttribute('data-drawer')
    ? `${KEEP_REACHABLE}, ${KEEP_BEHIND_DRAWER}`
    : KEEP_REACHABLE;
  const keep = [container, ...document.querySelectorAll<HTMLElement>(kept)];
  const frozen: HTMLElement[] = [];
  const walk = (parent: Element) => {
    for (const child of Array.from(parent.children)) {
      if (!(child instanceof HTMLElement) || child.tagName === 'SCRIPT') continue;
      if (keep.some((kept) => kept === child)) continue;
      if (keep.some((kept) => child.contains(kept))) {
        walk(child);
      } else if (!child.inert) {
        child.inert = true;
        frozen.push(child);
      }
    }
  };
  walk(document.body);
  return () => frozen.forEach((element) => (element.inert = false));
}

// The modal dialogs whose page is frozen, innermost last; only the innermost's freeze
// is in place at any time.
const freezes: { id: symbol; container: HTMLElement; thaw: () => void }[] = [];

function freezeFor(id: symbol, container: HTMLElement): void {
  freezes.at(-1)?.thaw();
  freezes.push({ id, container, thaw: inertBehind(container) });
}

function unfreezeFor(id: symbol): void {
  const index = freezes.findIndex((freeze) => freeze.id === id);
  if (index < 0) return;
  const innermost = index === freezes.length - 1;
  if (innermost) freezes[index].thaw();
  freezes.splice(index, 1);
  const top = freezes.at(-1);
  if (innermost && top && document.contains(top.container)) {
    top.thaw = inertBehind(top.container);
  }
}

// Open dialogs, innermost last. Several can be open at once (the document viewer opened
// from the inspector drawer), and only the innermost may react to Escape or trap Tab —
// otherwise one Escape closed both, and the outer trap pulled focus out of the inner.
const openDialogs: symbol[] = [];

/** Modal behaviour shared by the command palette, the settings modal, the document
 *  viewer and the narrow-screen drawers.
 *
 * Three things, all of which are the difference between a dialog and a div that looks
 * like one: focus moves into it on open, Tab cannot escape it while it is open, and
 * focus returns to whatever opened it on close. Without the last one a keyboard user
 * lands back at the top of the document every time they close a dialog.
 *
 * Returns a ref to put on the dialog container.
 */
export function useDialog<T extends HTMLElement = HTMLDivElement>(
  open: boolean,
  onClose: () => void,
): RefObject<T | null> {
  const containerRef = useRef<T>(null);
  // Captured at open time, because by close time the opener may no longer be focused.
  const openerRef = useRef<HTMLElement | null>(null);
  // Read through a ref so the effect depends on `live` alone. Callers pass inline
  // arrows; with onClose in the deps every parent re-render (upload polling, streaming,
  // toasts) ran the cleanup — refocusing the opener — then refocused the first control,
  // yanking focus out of whatever field the user was typing in.
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  // Closed the moment its Presence starts the exit, not when the fade ends.
  const leaving = useContext(PresenceClosing);
  const live = open && !leaving;

  useEffect(() => {
    if (!live) return;
    const id = Symbol('dialog');
    openDialogs.push(id);
    openerRef.current = document.activeElement as HTMLElement | null;

    const container = containerRef.current;
    if (container) tabbable(container)[0]?.focus();
    // Only a modal one (the docked viewer is a dialog that isn't), and only the
    // innermost: a dialog opened over another (the viewer from the inspector drawer)
    // may sit in a branch the outer one froze.
    const modal = container?.closest('[aria-modal="true"]') ?? null;
    if (modal instanceof HTMLElement) freezeFor(id, modal);

    const handleKey = (event: KeyboardEvent) => {
      if (openDialogs[openDialogs.length - 1] !== id) return;
      // Closed and fading out (Presence): its keys are no longer its own.
      if (containerRef.current?.closest('.presence--closing')) return;
      if (event.key === 'Escape') {
        // Escape while composing (Japanese, Chinese, …) cancels the candidate, not the
        // dialog and the text typed into it.
        if (event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== 'Tab' || !containerRef.current) return;

      // Re-query on each Tab: the palette's result list changes as the user filters,
      // so a list captured at open time goes stale immediately.
      const items = tabbable(containerRef.current);
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;

      // Focus outside the dialog (a click on its blank space leaves it on <body>) is
      // brought back in either way: Tab to the first item, Shift+Tab to the last.
      const outside = !containerRef.current.contains(active);
      if (event.shiftKey && (active === first || outside)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (active === last || outside)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKey);
    return () => {
      unfreezeFor(id);
      document.removeEventListener('keydown', handleKey);
      openDialogs.splice(openDialogs.indexOf(id), 1);
      // Only restore if the opener is still in the document — it may have been
      // unmounted by whatever the dialog just did.
      const opener = openerRef.current;
      if (opener && document.contains(opener)) opener.focus();
    };
  }, [live]);

  return containerRef;
}
