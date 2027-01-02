import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { PresenceClosing } from '../../src/hooks/presenceClosing';
import { useDialog } from '../../src/hooks/useDialog';

function Dialog({ name, open, onClose }: { name: string; open: boolean; onClose: () => void }) {
  const ref = useDialog(open, onClose);
  if (!open) return null;
  return (
    <div ref={ref} data-testid={name}>
      <button type="button">{name} first</button>
      <button type="button">{name} last</button>
    </div>
  );
}

describe('useDialog', () => {
  it('lets only the innermost of two open dialogs handle Escape and Tab', async () => {
    const closeOuter = vi.fn();
    const closeInner = vi.fn();
    const { rerender } = render(
      <>
        <Dialog name="outer" open onClose={closeOuter} />
        <Dialog name="inner" open={false} onClose={closeInner} />
      </>,
    );
    // Opening the inner dialog after the outer mirrors the document viewer opened
    // from the inspector drawer.
    rerender(
      <>
        <Dialog name="outer" open onClose={closeOuter} />
        <Dialog name="inner" open onClose={closeInner} />
      </>,
    );
    expect(screen.getByText('inner first')).toHaveFocus();

    // Tab wraps inside the inner dialog instead of being pulled into the outer one.
    await userEvent.tab();
    expect(screen.getByText('inner last')).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByText('inner first')).toHaveFocus();

    await userEvent.keyboard('{Escape}');
    expect(closeInner).toHaveBeenCalledTimes(1);
    expect(closeOuter).not.toHaveBeenCalled();

    // Once the inner one is gone, the outer handles keys again.
    rerender(
      <>
        <Dialog name="outer" open onClose={closeOuter} />
        <Dialog name="inner" open={false} onClose={closeInner} />
      </>,
    );
    await userEvent.keyboard('{Escape}');
    expect(closeOuter).toHaveBeenCalledTimes(1);
  });

  it('never wraps to a button taken out of the tab order', async () => {
    // An inactive tab (tabindex=-1) counted as the dialog's last item, so Shift+Tab
    // from the first item sent focus to it. (summary is in the list too; jsdom can't
    // focus one, so that half is checked in the browser.)
    function WithTabs() {
      const ref = useDialog(true, () => {});
      return (
        <div ref={ref}>
          <button type="button">close</button>
          <a href="#prompt">prompt sent</a>
          <button type="button" tabIndex={-1}>
            inactive tab
          </button>
        </div>
      );
    }
    render(<WithTabs />);

    expect(screen.getByText('close')).toHaveFocus();
    await userEvent.tab({ shift: true });
    expect(screen.getByText('prompt sent')).toHaveFocus();
  });

  it('wraps past controls in a hidden part of the dialog', async () => {
    // The viewer hides its passages (and their Load more buttons) while it shows the
    // PDF; counted as the last item, a hidden button let Shift+Tab focus nothing.
    function WithHiddenPart() {
      const ref = useDialog(true, () => {});
      return (
        <div ref={ref}>
          <button type="button">close</button>
          <iframe title="pdf" />
          <div hidden>
            <button type="button">load more</button>
          </div>
        </div>
      );
    }
    render(<WithHiddenPart />);

    expect(screen.getByText('close')).toHaveFocus();
    await userEvent.tab({ shift: true });
    expect(screen.getByTitle('pdf')).toHaveFocus();
  });
});

// jsdom has no inert of its own: an element never frozen reads undefined.
const frozen = (element: HTMLElement) => (element as HTMLElement & { inert?: boolean }).inert === true;

describe('the page behind a modal is inert', () => {
  function Dialog({ label, drawer = false }: { label: string; drawer?: boolean }) {
    const ref = useDialog(true, () => {});
    return (
      <div ref={ref} role="dialog" aria-modal="true" aria-label={label} {...(drawer ? { 'data-drawer': '' } : {})}>
        <button type="button">{label} button</button>
      </div>
    );
  }

  function Page({ open, inner = false, drawer = false }: { open: boolean; inner?: boolean; drawer?: boolean }) {
    return (
      <div className="app-shell">
        <nav className="icon-rail" data-testid="rail">
          <button type="button">Rail</button>
        </nav>
        <main data-testid="main">
          <p data-testid="thread">Answer</p>
          <div className="toast-row" data-testid="toasts">
            <button type="button">Undo</button>
          </div>
        </main>
        {drawer && <div className="drawer-backdrop" data-testid="backdrop" />}
        {open && <Dialog label="Outer" drawer={drawer} />}
        {inner && <Dialog label="Inner" />}
      </div>
    );
  }

  it('freezes the page but not the toasts, and thaws it on close', () => {
    const { rerender } = render(<Page open={false} />);
    rerender(<Page open />);
    expect(frozen(screen.getByTestId('rail'))).toBe(true);
    expect(frozen(screen.getByTestId('thread'))).toBe(true);
    expect(frozen(screen.getByTestId('main'))).toBe(false);
    expect(frozen(screen.getByTestId('toasts'))).toBe(false);
    expect(frozen(screen.getByRole('dialog', { name: 'Outer' }))).toBe(false);
    rerender(<Page open={false} />);
    expect(frozen(screen.getByTestId('rail'))).toBe(false);
    expect(frozen(screen.getByTestId('thread'))).toBe(false);
  });

  it('keeps a dialog opened over another reachable, and the outer one after it closes', () => {
    const { rerender } = render(<Page open />);
    rerender(<Page open inner />);
    expect(frozen(screen.getByRole('dialog', { name: 'Inner' }))).toBe(false);
    expect(frozen(screen.getByTestId('rail'))).toBe(true);
    rerender(<Page open />);
    expect(frozen(screen.getByRole('dialog', { name: 'Outer' }))).toBe(false);
    expect(frozen(screen.getByTestId('rail'))).toBe(true);
    rerender(<Page open={false} />);
    expect(frozen(screen.getByTestId('rail'))).toBe(false);
  });

  it('leaves a drawer’s backdrop and the rail reachable', () => {
    const { rerender } = render(<Page open={false} drawer />);
    rerender(<Page open drawer />);
    expect(frozen(screen.getByTestId('rail'))).toBe(false);
    expect(frozen(screen.getByTestId('backdrop'))).toBe(false);
    expect(frozen(screen.getByTestId('thread'))).toBe(true);
  });
});

describe('a closing dialog', () => {
  function Dialog({ onClose }: { onClose: () => void }) {
    const ref = useDialog<HTMLDivElement>(true, onClose);
    return (
      <div ref={ref} role="dialog" aria-modal="true">
        <button type="button">Inside</button>
      </div>
    );
  }

  it('gives focus back as its exit starts, not when the fade ends', () => {
    // Presence provides this while it plays the exit (no exit runs under test).
    const page = (closing: boolean) => (
      <>
        <button type="button">Opener</button>
        <PresenceClosing.Provider value={closing}>
          <Dialog onClose={() => undefined} />
        </PresenceClosing.Provider>
      </>
    );
    const { rerender } = render(<button type="button">Opener</button>);
    screen.getByText('Opener').focus();
    rerender(page(false));
    expect(document.activeElement).toBe(screen.getByText('Inside'));
    rerender(page(true));
    // Still mounted for its fade, but already let go.
    expect(screen.getByText('Inside')).toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByText('Opener'));
  });
});

describe('Tab from outside a dialog', () => {
  function Dialog({ open }: { open: boolean }) {
    const ref = useDialog(open, () => {});
    if (!open) return null;
    return (
      <div ref={ref}>
        <button type="button">first</button>
        <button type="button">last</button>
      </div>
    );
  }

  it('Tab from outside an open dialog goes back into it, not past it', () => {
    render(<Dialog open />);
    (document.activeElement as HTMLElement | null)?.blur();
    expect(document.activeElement).toBe(document.body);

    fireEvent.keyDown(document, { key: 'Tab' });

    expect(screen.getByText('first')).toHaveFocus();
  });
});
