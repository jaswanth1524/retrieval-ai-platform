import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import RenameForm from '../../src/components/corpus/RenameForm';

function setup(filename = 'policies/leave.md') {
  const onRename = vi.fn();
  const onClose = vi.fn();
  render(<RenameForm filename={filename} onRename={onRename} onClose={onClose} />);
  return { onRename, onClose, input: screen.getByTestId<HTMLInputElement>('corpus-rename-input') };
}

describe('renaming a document', () => {
  it('selects the name without its folder and file type', () => {
    const { input } = setup();
    expect(input.value.slice(input.selectionStart ?? 0, input.selectionEnd ?? 0)).toBe('leave');
  });

  it('sends the whole new name and closes', () => {
    const { input, onRename, onClose } = setup();
    fireEvent.change(input, { target: { value: ' hr/parental.md ' } });
    fireEvent.click(screen.getByTestId('corpus-rename-save'));
    expect(onRename).toHaveBeenCalledWith('policies/leave.md', 'hr/parental.md');
    expect(onClose).toHaveBeenCalled();
  });

  it('sends nothing for another file type, an empty name or the same one', () => {
    const { input, onRename } = setup();
    for (const value of ['policies/leave.txt', 'policies/leave', '  ', 'policies/leave.md']) {
      fireEvent.change(input, { target: { value } });
      fireEvent.keyDown(input, { key: 'Enter' });
      expect(screen.getByTestId<HTMLButtonElement>('corpus-rename-save').disabled).toBe(true);
    }
    expect(onRename).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: 'a.MD' } });
    expect(screen.getByRole('status').textContent).toContain('Indexed again');
  });

  it('Escape closes it and nothing around it', () => {
    const around = vi.fn();
    const onClose = vi.fn();
    render(
      <div onKeyDown={around}>
        <RenameForm filename="a.md" onRename={vi.fn()} onClose={onClose} />
      </div>,
    );
    fireEvent.keyDown(screen.getByTestId('corpus-rename-input'), { key: 'Escape' });
    expect(onClose).toHaveBeenCalled();
    expect(around).not.toHaveBeenCalled();
  });
});
