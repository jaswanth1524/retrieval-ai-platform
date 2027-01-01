import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import ToastRow from '../../src/components/ToastRow';
import type { Toast } from '../../src/hooks/useToasts';

function toast(id: string, tone: Toast['tone'], title: string): Toast {
  return { id, tone, title };
}

describe('ToastRow', () => {
  it('keeps both live regions mounted while empty', () => {
    render(<ToastRow toasts={[]} onDismiss={() => {}} />);
    expect(document.querySelector('[aria-live="assertive"]')).toBeEmptyDOMElement();
    expect(document.querySelector('[aria-live="polite"]')).toBeEmptyDOMElement();
    // No empty alert sitting in the accessibility tree.
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('interrupts for failures and queues confirmations, never one region inside another', () => {
    render(
      <ToastRow
        toasts={[toast('a', 'good', 'Saved'), toast('b', 'bad', 'Upload failed')]}
        onDismiss={() => {}}
      />,
    );
    const assertive = document.querySelector<HTMLElement>('[aria-live="assertive"]')!;
    const polite = document.querySelector<HTMLElement>('[aria-live="polite"]')!;

    expect(within(assertive).getByText('Upload failed')).toBeInTheDocument();
    expect(within(polite).getByText('Saved')).toBeInTheDocument();
    expect(assertive.parentElement?.closest('[aria-live]')).toBeNull();
    expect(polite.querySelector('[aria-live], [role="alert"]')).toBeNull();
  });
});

describe('toasts with two answers', () => {
  it('run the one pressed and go away', async () => {
    const make = vi.fn();
    const only = vi.fn();
    const dismiss = vi.fn();
    render(
      <ToastRow
        toasts={[
          {
            id: 't1',
            tone: 'warn',
            title: '5 conversations, room for 2',
            action: { label: 'Make room', run: make },
            secondary: { label: 'Import only 2', run: only },
          },
        ]}
        onDismiss={dismiss}
      />,
    );
    await userEvent.click(screen.getByTestId('toast-secondary'));
    expect(only).toHaveBeenCalledTimes(1);
    expect(make).not.toHaveBeenCalled();
    expect(dismiss).toHaveBeenCalledWith('t1');
  });
});

describe('a toast’s action', () => {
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
