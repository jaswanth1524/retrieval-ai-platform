import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useDialog } from '../../src/hooks/useDialog';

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

// jsdom has no inert of its own: an element never frozen reads undefined.
const frozen = (element: HTMLElement) => (element as HTMLElement & { inert?: boolean }).inert === true;

describe('pass 33: the page behind a modal is inert', () => {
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
