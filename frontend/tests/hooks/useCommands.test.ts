import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { type CommandActions, type CommandState, shortcutKey, useCommands } from '../../src/hooks/useCommands';
import { isShortcutModifier } from '../../src/utils/platform';

function state(overrides: Partial<CommandState> = {}): CommandState {
  return {
    pending: false,
    configLoaded: true,
    inspectorOpen: false,
    mode: 'reader',
    theme: 'dark',
    hasTurns: true,
    conversations: [],
    activeConversationId: null,
    readOnly: false,
    restoring: false,
    exportingBackup: false,
    ...overrides,
  };
}

function actions(): CommandActions {
  return {
    newConversation: vi.fn(),
    upload: vi.fn(),
    openSettings: vi.fn(),
    toggleInspector: vi.fn(),
    setMode: vi.fn(),
    toggleTheme: vi.fn(),
    exportMarkdown: vi.fn(),
    exportJson: vi.fn(),
    browseTraces: vi.fn(),
    showSavedAnswers: vi.fn(),
    exportSavedAnswers: vi.fn(),
    searchPassages: vi.fn(),
    restoreBackup: vi.fn(),
    downloadBackup: vi.fn(),
    importConversation: vi.fn(),
    clear: vi.fn(),
    switchConversation: vi.fn(),
    pinConversation: vi.fn(),
  };
}

function press(key: string, init: KeyboardEventInit = {}) {
  // jsdom reports a non-Apple platform, where the shortcut modifier is Ctrl.
  document.dispatchEvent(new KeyboardEvent('keydown', { key, ctrlKey: true, ...init }));
}

describe('useCommands', () => {
  it('runs the command a shortcut names, and closes the palette first', () => {
    const run = actions();
    const palette = { otherDialogOpen: false, togglePalette: vi.fn(), closePalette: vi.fn() };
    renderHook(() => useCommands(state(), run, palette));

    press('u');
    press('o', { shiftKey: true });
    press('k');

    expect(run.upload).toHaveBeenCalledTimes(1);
    expect(run.newConversation).toHaveBeenCalledTimes(1);
    expect(palette.closePalette).toHaveBeenCalledTimes(2);
    expect(palette.togglePalette).toHaveBeenCalledTimes(1);
  });

  it('runs the latest actions, without rebuilding the list for new closures', () => {
    const first = actions();
    const second = actions();
    const palette = { otherDialogOpen: false, togglePalette: vi.fn(), closePalette: vi.fn() };
    const fixed = state();
    const { result, rerender } = renderHook(
      ({ run }: { run: CommandActions }) => useCommands(fixed, run, palette),
      { initialProps: { run: first } },
    );
    const list = result.current;

    rerender({ run: second });
    result.current.find((command) => command.id === 'toggle-theme')!.run();

    expect(result.current).toBe(list);
    expect(second.toggleTheme).toHaveBeenCalledTimes(1);
    expect(first.toggleTheme).not.toHaveBeenCalled();
  });

  it('binds nothing over another dialog, and starts a new chat mid-answer', () => {
    const run = actions();
    const palette = { otherDialogOpen: true, togglePalette: vi.fn(), closePalette: vi.fn() };
    const { rerender } = renderHook(
      ({ open, pending }: { open: boolean; pending: boolean }) =>
        useCommands(state({ pending }), run, { ...palette, otherDialogOpen: open }),
      { initialProps: { open: true, pending: false } },
    );

    press('k');
    press('u');
    expect(palette.togglePalette).not.toHaveBeenCalled();
    expect(run.upload).not.toHaveBeenCalled();

    // Clearing waits for an answer streaming into the open conversation; a new one
    // doesn't (the answer is written to its own conversation).
    rerender({ open: false, pending: true });
    press('o', { shiftKey: true });
    expect(run.newConversation).toHaveBeenCalled();
  });

  it('offers to summarize one scoped document or compare two, held while an answer streams', () => {
    const palette = { otherDialogOpen: false, togglePalette: vi.fn(), closePalette: vi.fn() };
    const run = { ...actions(), summarize: vi.fn() };
    const command = (overrides: Partial<CommandState>) =>
      renderHook(() => useCommands(state(overrides), run, palette)).result.current.find(
        (item) => item.id === 'summarize-scope',
      );

    expect(command({})).toBeUndefined();
    expect(command({ scopedFilenames: ['a', 'b', 'c'] })).toBeUndefined();
    expect(command({ scopedFilenames: ['a.pdf'] })?.label).toBe('Summarize a.pdf');
    const compare = command({ scopedFilenames: ['a.pdf', 'b.pdf'] });
    expect(compare?.label).toBe('Compare a.pdf and b.pdf');
    compare?.run();
    expect(run.summarize).toHaveBeenCalledWith(['a.pdf', 'b.pdf']);
    expect(command({ scopedFilenames: ['a.pdf'], answerInFlight: true })?.disabled).toBe(true);
    // Booting, or a refused key: like the composer's Send.
    expect(command({ scopedFilenames: ['a.pdf'] })?.disabled).toBeFalsy();
    expect(command({ scopedFilenames: ['a.pdf'], summarizeDisabled: true })?.disabled).toBe(true);
  });

  it('leaves backup and restore out for a read-only key', () => {
    const { result } = renderHook(() =>
      useCommands(state({ readOnly: true }), actions(), {
        otherDialogOpen: false,
        togglePalette: vi.fn(),
        closePalette: vi.fn(),
      }),
    );

    const ids = result.current.map((command) => command.id);
    expect(ids).not.toContain('restore-backup');
    expect(ids).not.toContain('export-corpus');
  });

  it('leaves upload out for a read-only key, shortcut included', () => {
    const run = actions();
    const { result } = renderHook(() =>
      useCommands(state({ readOnly: true }), run, {
        otherDialogOpen: false,
        togglePalette: vi.fn(),
        closePalette: vi.fn(),
      }),
    );

    press('u');

    expect(result.current.map((command) => command.id)).not.toContain('upload');
    expect(run.upload).not.toHaveBeenCalled();
  });
});

describe('isShortcutModifier', () => {
  it('takes ⌘ on a Mac, leaving Ctrl+K to text fields, and Ctrl elsewhere', () => {
    const ctrl = new KeyboardEvent('keydown', { key: 'k', ctrlKey: true });
    const meta = new KeyboardEvent('keydown', { key: 'k', metaKey: true });

    expect(isShortcutModifier(meta, true)).toBe(true);
    expect(isShortcutModifier(ctrl, true)).toBe(false);
    expect(isShortcutModifier(ctrl, false)).toBe(true);
    expect(isShortcutModifier(meta, false)).toBe(false);
  });
});

describe('commands for documents, and keys outside text fields', () => {
  it('lists documents to read or summarize, up to a cap', () => {
    const run = { ...actions(), readDocument: vi.fn(), summarize: vi.fn() };
    const palette = { otherDialogOpen: false, togglePalette: vi.fn(), closePalette: vi.fn() };
    const { result } = renderHook(() =>
      useCommands(state({ documents: ['a.md', 'b.pdf'] }), run, palette),
    );
    const read = result.current.find((command) => command.label === 'Read: b.pdf');
    read?.run();
    expect(run.readDocument).toHaveBeenCalledWith('b.pdf');
    result.current.find((command) => command.label === 'Summarize: a.md')?.run();
    expect(run.summarize).toHaveBeenCalledWith(['a.md']);

    const many = Array.from({ length: 301 }, (_, index) => `d${index}.md`);
    const { result: crowded } = renderHook(() =>
      useCommands(state({ documents: many }), run, palette),
    );
    expect(crowded.current.some((command) => command.label.startsWith('Read: '))).toBe(false);
  });

  it('binds the inspector and search, and plain keys only outside text fields', () => {
    const run = { ...actions(), showShortcuts: vi.fn(), cycleConversation: vi.fn() };
    const palette = { otherDialogOpen: false, togglePalette: vi.fn(), closePalette: vi.fn() };
    renderHook(() => useCommands(state(), run, palette));

    press('\\');
    press('F', { shiftKey: true });
    expect(run.toggleInspector).toHaveBeenCalledTimes(1);
    expect(run.searchPassages).toHaveBeenCalledTimes(1);

    document.dispatchEvent(new KeyboardEvent('keydown', { key: '?' }));
    document.dispatchEvent(new KeyboardEvent('keydown', { key: ']' }));
    document.dispatchEvent(new KeyboardEvent('keydown', { key: '[' }));
    expect(run.showShortcuts).toHaveBeenCalledTimes(1);
    expect(run.cycleConversation).toHaveBeenNthCalledWith(1, 1);
    expect(run.cycleConversation).toHaveBeenNthCalledWith(2, -1);

    // Typed into a text field, they are text.
    const input = document.createElement('textarea');
    document.body.appendChild(input);
    input.dispatchEvent(new KeyboardEvent('keydown', { key: '?', bubbles: true }));
    input.remove();
    expect(run.showShortcuts).toHaveBeenCalledTimes(1);

    // Turned off in Settings: the single keys do nothing (the ⌘ ones still work).
    localStorage.setItem('docrag-single-key-shortcuts', 'off');
    document.dispatchEvent(new KeyboardEvent('keydown', { key: '?' }));
    press('\\');
    expect(run.showShortcuts).toHaveBeenCalledTimes(1);
    expect(run.toggleInspector).toHaveBeenCalledTimes(2);
    localStorage.removeItem('docrag-single-key-shortcuts');
  });
});

describe('answer and panel keys', () => {
  const state: CommandState = {
    pending: false,
    configLoaded: true,
    inspectorOpen: false,
    mode: 'reader',
    theme: 'dark',
    hasTurns: true,
    conversations: [],
    activeConversationId: null,
    readOnly: false,
    restoring: false,
    exportingBackup: false,
  };

  it('r c + - press the answer buttons; t s b open panels', () => {
    const run = {
      browseTraces: vi.fn(),
      showSavedAnswers: vi.fn(),
      showCollected: vi.fn(),
      pressAnswerAction: vi.fn(),
    } as unknown as CommandActions;
    const palette = { otherDialogOpen: false, togglePalette: vi.fn(), closePalette: vi.fn() };
    renderHook(() => useCommands(state, run, palette));
    for (const key of ['r', 'c', '+', '-', 't', 's', 'b']) {
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
    }
    expect(run.pressAnswerAction).toHaveBeenNthCalledWith(1, 'regenerate');
    expect(run.pressAnswerAction).toHaveBeenNthCalledWith(2, 'continue');
    expect(run.pressAnswerAction).toHaveBeenNthCalledWith(3, 'up');
    expect(run.pressAnswerAction).toHaveBeenNthCalledWith(4, 'down');
    expect(run.browseTraces).toHaveBeenCalledTimes(1);
    expect(run.showSavedAnswers).toHaveBeenCalledTimes(1);
    expect(run.showCollected).toHaveBeenCalledTimes(1);
  });
});

describe('shortcuts on another keyboard layout', () => {
  it('reads a shortcut’s physical key on a non-Latin layout', () => {
    expect(shortcutKey({ key: 'л', code: 'KeyK' })).toBe('K');
    expect(shortcutKey({ key: 'k', code: 'KeyK' })).toBe('K');
    expect(shortcutKey({ key: 'Enter', code: 'Enter' })).toBe('Enter');
  });
});
