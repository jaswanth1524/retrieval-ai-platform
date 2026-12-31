import { useEffect, useRef } from 'react';
import type { KeyboardEvent } from 'react';
import './ConfirmInline.css';

interface ConfirmInlineProps {
  /** Shown before the buttons ("Delete?"); left out where the button it replaced said enough. */
  prompt?: string;
  confirmLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
  /** The confirmed action is running: Confirm shows "…" and can't be pressed twice. */
  busy?: boolean;
  /** Confirm is unavailable for now (a question is in flight); Cancel always works. */
  disabled?: boolean;
  /** Colours for the side panel ('rail') or the main column ('main'). */
  tone?: 'rail' | 'main';
  /** Layout from the caller (the box it fills); colours and buttons come from here. */
  className?: string;
  confirmTestId?: string;
  /** The button this stood in for (its data-testid, beside it on the page): Cancel gives
   *  it the focus back, which fell to <body> with this. */
  returnTo?: string;
  /** Where the focus goes once confirmed, when what was confirmed takes that button
   *  away: 'row' (this list item is being deleted) to the next one, 'heading' to the
   *  section's heading. */
  leaves?: 'row' | 'heading';
}

/** The heading of the part of the page ``element`` is in: the nearest one around it. */
function headingAround(element: Element): HTMLElement | null {
  for (let around = element.parentElement; around; around = around.parentElement) {
    const heading = around.querySelector<HTMLElement>(
      ':scope > :is(h2, h3, h4, h5, summary), :scope > header :is(h2, h3, h4, h5)',
    );
    if (heading) return heading;
  }
  return null;
}

/** Call ``gone`` once ``row`` has left the page, unless the focus went elsewhere first. */
function whenGone(row: Element, gone: () => void): void {
  const observer = new MutationObserver(() => {
    const active = document.activeElement;
    const movedOn = active !== null && active !== document.body && !row.contains(active);
    if (row.isConnected && !movedOn) return;
    observer.disconnect();
    if (!row.isConnected) gone();
  });
  observer.observe(document.body, { childList: true, subtree: true });
}

/** Focus ``element``, a row or heading that Tab doesn't stop at. */
function focusOn(element: HTMLElement): void {
  if (element.tabIndex < 0) element.tabIndex = -1;
  element.focus();
}

/** An "are you sure?" that takes the place of a destructive button.
 *
 *  Focus lands on Cancel, the safe choice: the button that opened this has just
 *  unmounted, which dropped focus to <body>. Escape backs out of the confirm only — not
 *  the drawer or dialog it may sit in. */
function ConfirmInline({
  prompt,
  confirmLabel,
  onConfirm,
  onCancel,
  busy = false,
  disabled = false,
  tone = 'rail',
  className,
  confirmTestId,
  returnTo,
  leaves,
}: ConfirmInlineProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  // Set by Confirm: puts the focus somewhere once this is gone, which left it on <body>
  // (the next Tab began at the top of the page).
  const afterRef = useRef<(() => void) | null>(null);
  useEffect(
    () => () => {
      if (afterRef.current) requestAnimationFrame(afterRef.current);
    },
    [],
  );
  const confirm = () => {
    const root = rootRef.current;
    if (root) {
      const beside = root.parentElement;
      const row = leaves === 'row' ? root.closest('li') : null;
      const rows = [row?.nextElementSibling, row?.previousElementSibling];
      const heading = headingAround(row ?? root);
      afterRef.current = () => {
        const active = document.activeElement;
        if (active && active !== document.body) return; // the caller placed it
        const button =
          returnTo && leaves !== 'heading'
            ? beside?.querySelector<HTMLElement>(`[data-testid="${returnTo}"]:not(:disabled)`)
            : null;
        const target = [button, row, ...rows, heading].find((each) => each?.isConnected);
        if (target instanceof HTMLElement) focusOn(target);
        // Its delete is still running: the focus moves on when the row goes, and stays
        // on it when the server refuses.
        if (row?.isConnected && afterRef.current) whenGone(row, afterRef.current);
      };
    }
    onConfirm();
  };
  const cancel = () => {
    const beside = rootRef.current?.parentElement;
    onCancel();
    if (!returnTo || !beside) return;
    requestAnimationFrame(() => {
      const active = document.activeElement;
      if (active && active !== document.body) return; // the caller placed it
      beside.querySelector<HTMLElement>(`[data-testid="${returnTo}"]`)?.focus();
    });
  };
  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'Escape') return;
    event.stopPropagation();
    cancel();
  };

  return (
    <div
      ref={rootRef}
      className={`confirm-inline confirm-inline--${tone}${className ? ` ${className}` : ''}`}
      onKeyDown={handleKeyDown}
    >
      {prompt && <span className="confirm-inline__prompt">{prompt}</span>}
      <span className="confirm-inline__actions">
        <button type="button" className="confirm-inline__no" autoFocus onClick={cancel}>
          Cancel
        </button>
        <button
          type="button"
          className="confirm-inline__yes"
          onClick={confirm}
          disabled={busy || disabled}
          data-testid={confirmTestId}
        >
          {busy ? '…' : confirmLabel}
        </button>
      </span>
    </div>
  );
}

export default ConfirmInline;
