import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import ScopePopover from '../../src/components/ScopePopover';

const names = (count: number) => Array.from({ length: count }, (_, index) => `file-${String(index).padStart(4, '0')}.pdf`);

function Scope({ files, start = [] }: { files: string[]; start?: string[] }) {
  const [selected, setSelected] = useState(start);
  return (
    <>
      <button type="button" onClick={() => setSelected(['file-0700.pdf'])}>
        preset
      </button>
      <ScopePopover
        indexedFilenames={files}
        selectedFilenames={selected}
        onSelectedFilenamesChange={setSelected}
        availableTags={[]}
        selectedTags={[]}
        scopePresets={[]}
        onSelectedTagsChange={vi.fn()}
      />
    </>
  );
}

const shown = () => screen.getAllByTestId('scope-item').map((item) => item.textContent);
const box = (name: string) => screen.getByRole('checkbox', { name });
// The focused box's own row. Finding a box by its name works out the name of every one of
// several hundred, which took a busy CI machine longer than the test may run.
const focused = () => document.activeElement?.closest('[data-testid="scope-item"]')?.textContent;

describe('ScopePopover with many documents', () => {
  it('draws 200 at a time, going on from the first new one', async () => {
    render(<Scope files={names(450)} />);
    expect(shown()).toHaveLength(200);
    const more = screen.getByTestId('scope-more');
    expect(more).toHaveTextContent('Show 200 more (250 not shown)');
    await userEvent.click(more);
    expect(shown()).toHaveLength(400);
    await waitFor(() => expect(focused()).toBe('file-0200.pdf'));
    expect(more).toHaveTextContent('Show 50 more');
    await userEvent.click(more);
    expect(shown()).toEqual(names(450));
    expect(screen.queryByTestId('scope-more')).toBeNull();
    await waitFor(() => expect(focused()).toBe('file-0400.pdf'));
  });

  it('lists the selected ones first, and moves nothing under the pointer', async () => {
    render(<Scope files={names(450)} start={['file-0440.pdf', 'file-0003.pdf']} />);
    expect(shown().slice(0, 3)).toEqual(['file-0003.pdf', 'file-0440.pdf', 'file-0000.pdf']);
    expect(shown()).toHaveLength(202);
    await userEvent.click(box('file-0002.pdf'));
    await userEvent.click(box('file-0440.pdf'));
    expect(shown().slice(0, 5)).toEqual([
      'file-0003.pdf',
      'file-0440.pdf',
      'file-0000.pdf',
      'file-0001.pdf',
      'file-0002.pdf',
    ]);
    // Another filter is another list: what is selected by then leads it.
    await userEvent.type(screen.getByTestId('composer-scope-search'), '044');
    expect(shown().slice(0, 3)).toEqual(['file-0002.pdf', 'file-0003.pdf', 'file-0044.pdf']);
  });

  it('never leaves out a selected one, which could then not be taken off', async () => {
    render(<Scope files={names(900)} />);
    await userEvent.click(screen.getByRole('button', { name: 'preset' }));
    expect(box('file-0700.pdf')).toBeChecked();
    expect(shown()).toHaveLength(201);
  });

  it('finds any document by its name, however far down', async () => {
    render(<Scope files={names(900)} />);
    await userEvent.type(screen.getByTestId('composer-scope-search'), '0899');
    expect(shown()).toEqual(['file-0899.pdf']);
  });

  it('shows a short list as it was', () => {
    render(<Scope files={names(200)} />);
    expect(shown()).toEqual(names(200));
    expect(screen.queryByTestId('scope-more')).toBeNull();
  });
});
