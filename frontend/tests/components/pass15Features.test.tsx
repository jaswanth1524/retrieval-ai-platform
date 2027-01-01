import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import ToastRow from '../../src/components/ToastRow';

describe('pass 15 features', () => {
  it('a toast offers its action and goes once it is used', async () => {
    const run = vi.fn();
    const onDismiss = vi.fn();
    render(
      <ToastRow
        toasts={[{ id: 't', title: 'Deleted “Plans”', tone: 'info', action: { label: 'Undo', run } }]}
        onDismiss={onDismiss}
      />,
    );
    await userEvent.click(screen.getByTestId('toast-action'));
    expect(run).toHaveBeenCalledOnce();
    expect(onDismiss).toHaveBeenCalledWith('t');
  });
});
