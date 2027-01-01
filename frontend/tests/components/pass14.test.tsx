import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useDialog } from '../../src/hooks/useDialog';
import { copyText } from '../../src/utils/clipboard';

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

describe('pass 14', () => {
  it('Tab from outside an open dialog goes back into it, not past it', () => {
    render(<Dialog open />);
    (document.activeElement as HTMLElement | null)?.blur();
    expect(document.activeElement).toBe(document.body);

    fireEvent.keyDown(document, { key: 'Tab' });

    expect(screen.getByText('first')).toHaveFocus();
  });

  it('copies on plain HTTP too, where there is no Clipboard API', async () => {
    const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    const exec = vi.fn(() => true);
    Object.defineProperty(document, 'execCommand', { value: exec, configurable: true });
    try {
      await expect(copyText('Ten days [1].')).resolves.toBe(true);
      expect(exec).toHaveBeenCalledWith('copy');
    } finally {
      if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
    }
  });
});
