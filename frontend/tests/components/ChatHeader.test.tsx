import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ChatHeader from '../../src/components/ChatHeader';
import { WORKSPACE_BROWSE_COMMIT_MS } from '../../src/hooks/useWorkspaceBrowse';

afterEach(() => vi.useRealTimers());

function baseProps(overrides: Partial<Parameters<typeof ChatHeader>[0]> = {}) {
  return {
    title: 'Contract liability caps',
    scopeLabel: 'All 4 documents',
    mode: 'reader' as const,
    onSetMode: vi.fn(),
    hasTurns: false,
    onClear: vi.fn(),
    onExport: vi.fn(),
    onOpenPalette: vi.fn(),
    inspectorOpen: false,
    onToggleInspector: vi.fn(),
    ...overrides,
  };
}

describe('ChatHeader', () => {
  it('renders the title and scope label', () => {
    render(<ChatHeader {...baseProps()} />);
    expect(screen.getByText('Contract liability caps')).toBeInTheDocument();
    expect(screen.getByText('All 4 documents')).toBeInTheDocument();
  });

  it('hides Clear/Export when there are no turns', () => {
    render(<ChatHeader {...baseProps({ hasTurns: false })} />);
    expect(screen.queryByTestId('chat-header-clear')).not.toBeInTheDocument();
    expect(screen.queryByTestId('chat-header-export')).not.toBeInTheDocument();
  });

  it('shows Clear/Export once there are turns', () => {
    render(<ChatHeader {...baseProps({ hasTurns: true })} />);
    expect(screen.getByTestId('chat-header-clear')).toBeInTheDocument();
    expect(screen.getByTestId('chat-header-export')).toBeInTheDocument();
  });

  it('requires confirmation before firing onClear', async () => {
    const props = baseProps({ hasTurns: true });
    render(<ChatHeader {...props} />);

    await userEvent.click(screen.getByTestId('chat-header-clear'));
    expect(props.onClear).not.toHaveBeenCalled();

    await userEvent.click(screen.getByTestId('chat-header-clear-confirm'));
    expect(props.onClear).toHaveBeenCalledOnce();
  });

  it('marks the active mode with aria-checked and switches on click', async () => {
    const props = baseProps();
    render(<ChatHeader {...props} />);

    expect(screen.getByTestId('mode-reader')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('mode-engineer')).toHaveAttribute('aria-checked', 'false');

    await userEvent.click(screen.getByTestId('mode-engineer'));
    expect(props.onSetMode).toHaveBeenCalledWith('engineer');
  });

  it('fires onOpenPalette and onToggleInspector', async () => {
    const props = baseProps();
    render(<ChatHeader {...props} />);

    await userEvent.click(screen.getByTestId('open-palette'));
    expect(props.onOpenPalette).toHaveBeenCalledOnce();

    await userEvent.click(screen.getByTestId('toggle-inspector'));
    expect(props.onToggleInspector).toHaveBeenCalledOnce();
  });

  it('focuses Cancel on the clear confirm, and Escape backs out of it', async () => {
    const props = baseProps({ hasTurns: true });
    render(<ChatHeader {...props} />);

    await userEvent.click(screen.getByTestId('chat-header-clear'));
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await userEvent.keyboard('{Escape}');

    expect(screen.queryByTestId('chat-header-clear-confirm')).not.toBeInTheDocument();
    expect(props.onClear).not.toHaveBeenCalled();
  });

  it('disables the clear confirm while a question is in flight', async () => {
    const props = baseProps({ hasTurns: true });
    const { rerender } = render(<ChatHeader {...props} />);
    await userEvent.click(screen.getByTestId('chat-header-clear'));

    rerender(<ChatHeader {...props} disabled />);

    expect(screen.getByTestId('chat-header-clear-confirm')).toBeDisabled();
  });

  it('exports through the onExport handler', async () => {
    const props = baseProps({ hasTurns: true });
    render(<ChatHeader {...props} />);

    await userEvent.click(screen.getByTestId('chat-header-export'));

    expect(props.onExport).toHaveBeenCalledOnce();
  });

  it('moves between modes with arrow keys, keeping only the checked one tabbable', async () => {
    const props = baseProps();
    render(<ChatHeader {...props} />);
    const reader = screen.getByTestId('mode-reader');
    expect(reader).toHaveAttribute('tabindex', '0');
    expect(screen.getByTestId('mode-engineer')).toHaveAttribute('tabindex', '-1');

    reader.focus();
    await userEvent.keyboard('{ArrowRight}');

    expect(props.onSetMode).toHaveBeenCalledWith('engineer');
  });
});

function header(overrides: Partial<Parameters<typeof ChatHeader>[0]> = {}) {
  const onSwitchWorkspace = vi.fn();
  render(
    <ChatHeader
      title="Chat"
      scopeLabel="All documents"
      mode="reader"
      onSetMode={vi.fn()}
      hasTurns={false}
      onClear={vi.fn()}
      onExport={vi.fn()}
      onOpenPalette={vi.fn()}
      inspectorOpen={false}
      onToggleInspector={vi.fn()}
      workspace="hr"
      workspaces={['hr', 'legal', 'research']}
      onSwitchWorkspace={onSwitchWorkspace}
      {...overrides}
    />,
  );
  return { onSwitchWorkspace, select: screen.getByTestId<HTMLSelectElement>('chat-header-workspace') };
}

describe('the chat header’s workspace select', () => {
  it('switches once after arrowing through it, not on every option', () => {
    vi.useFakeTimers();
    const { onSwitchWorkspace, select } = header();
    fireEvent.keyDown(select, { key: 'ArrowDown' });
    fireEvent.change(select, { target: { value: 'legal' } });
    fireEvent.keyDown(select, { key: 'ArrowDown' });
    fireEvent.change(select, { target: { value: 'research' } });
    expect(onSwitchWorkspace).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(WORKSPACE_BROWSE_COMMIT_MS));
    expect(onSwitchWorkspace).toHaveBeenCalledTimes(1);
    expect(onSwitchWorkspace).toHaveBeenCalledWith('research');
  });

  it('offers the default only to a key that may use it, and always the one in use', () => {
    const { select } = header({ defaultAllowed: false, workspace: 'archive' });
    const values = [...select.options].map((option) => option.value);
    expect(values).toEqual(['hr', 'legal', 'research', 'archive']);
    expect(select.value).toBe('archive');
  });

  it('is locked by workspaceDisabled, as the workspace bar is while any answer streams', () => {
    const { select } = header({ disabled: false, workspaceDisabled: true });
    expect(select).toBeDisabled();
  });
});

describe('the workspace select', () => {
  it('switches workspace from the chat header', async () => {
    const onSwitch = vi.fn();
    render(
      <ChatHeader
        title="Chat"
        scopeLabel="All documents"
        mode="reader"
        onSetMode={vi.fn()}
        hasTurns={false}
        onClear={vi.fn()}
        onExport={vi.fn()}
        onOpenPalette={vi.fn()}
        inspectorOpen={false}
        onToggleInspector={vi.fn()}
        workspace=""
        workspaces={['legal']}
        onSwitchWorkspace={onSwitch}
      />,
    );
    await userEvent.selectOptions(screen.getByTestId('chat-header-workspace'), 'legal');
    expect(onSwitch).toHaveBeenCalledWith('legal');
  });
});
