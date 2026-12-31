import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useCollected } from '../../src/hooks/useCollected';
import { useScopePresets } from '../../src/hooks/useScopePresets';
import type { ToastInput } from '../../src/hooks/useToasts';
import {
  BASKET_STORAGE_KEY,
  QUOTES_STORAGE_KEY,
  addToBasket,
  readBasket,
  readQuotes,
  saveQuote,
  type BasketPassage,
  type Quote,
} from '../../src/utils/collected';
import { readScopePresets, writeScopePresets } from '../../src/utils/scopePresets';

/* A quote, a passage or a saved scope deleted by mistake can be had back from the toast,
   as a conversation can. */

afterEach(() => localStorage.clear());

const quote = (id: string, savedAt: number): Quote => ({
  id,
  text: `Quote ${id}`,
  source: null,
  filename: null,
  chunkId: null,
  workspace: '',
  savedAt,
});
const passage = (chunkId: string): BasketPassage => ({
  chunkId,
  filename: 'a.pdf',
  page: 1,
  pageEnd: null,
  section: '',
  snippet: '',
  workspace: '',
  addedAt: 1,
});
const ids = (items: { id?: string; chunkId?: string | null }[]) => items.map((item) => item.id ?? item.chunkId);

function collected() {
  const toasts: ToastInput[] = [];
  const push = (toast: ToastInput) => {
    toasts.push(toast);
    return 'toast';
  };
  const { result } = renderHook(() => useCollected(push));
  const undo = () => act(() => toasts.at(-1)!.action!.run());
  return { result, toasts, undo };
}

describe('a quote deleted', () => {
  it('comes back where it was', () => {
    saveQuote(quote('a', 1));
    saveQuote(quote('b', 2));
    saveQuote(quote('c', 3));
    const { result, toasts, undo } = collected();
    act(() => result.current.deleteQuote('b'));
    expect(ids(readQuotes())).toEqual(['c', 'a']);
    expect(toasts.at(-1)).toMatchObject({ title: 'Quote deleted', action: { label: 'Undo' } });

    act(() => result.current.keepQuote({ text: 'Newer', source: null, filename: null, chunkId: null } as never));
    undo();
    expect(ids(result.current.quotes).slice(1)).toEqual(['c', 'b', 'a']);
    expect(result.current.quotes).toEqual(readQuotes());
    undo(); // pressed again: still once
    expect(readQuotes()).toHaveLength(4);
  });

  it('is not offered back when another tab had deleted it already', () => {
    saveQuote(quote('a', 1));
    const { result, toasts } = collected();
    localStorage.setItem(QUOTES_STORAGE_KEY, '[]');
    act(() => result.current.deleteQuote('a'));
    expect(toasts).toEqual([]);
    expect(result.current.quotes).toEqual([]);
  });
});

describe('passages taken out of the basket', () => {
  it('come back in their places, beside what was added since', () => {
    addToBasket(['1', '2', '3', '4'].map(passage));
    const { result, toasts, undo } = collected();
    act(() => result.current.removePassages(['2']));
    expect(toasts.at(-1)?.title).toBe('Passage taken out of the basket');
    act(() => result.current.collectPassages([passage('5')]));
    act(() => toasts[0].action!.run());
    expect(ids(result.current.basket)).toEqual(['1', '2', '3', '4', '5']);

    act(() => result.current.emptyBasket());
    expect(readBasket()).toEqual([]);
    expect(toasts.at(-1)?.title).toBe('Basket emptied (5 passages)');
    undo();
    expect(ids(readBasket())).toEqual(['1', '2', '3', '4', '5']);
    expect(localStorage.getItem(BASKET_STORAGE_KEY)).not.toBeNull();
  });

  it('never push out what was added since, in a full basket', () => {
    addToBasket(Array.from({ length: 50 }, (_, index) => passage(`p${index}`)));
    const { result, toasts } = collected();
    act(() => result.current.removePassages(['p0']));
    act(() => result.current.collectPassages([passage('new')]));
    act(() => toasts[0].action!.run());
    expect(result.current.basket).toHaveLength(50);
    expect(ids(result.current.basket)).toContain('new');
    expect(ids(result.current.basket)).not.toContain('p0');
  });
});

describe('a saved scope deleted', () => {
  const preset = (name: string, filename = 'a.pdf') => ({ name, scope: { filenames: [filename], tags: [] } });
  const names = (workspace: string) => readScopePresets(workspace).map((each) => each.name);

  it('comes back in its place, in the workspace it was saved in', () => {
    writeScopePresets('legal', [preset('One'), preset('Two'), preset('Three')]);
    const push = vi.fn();
    const { result, rerender } = renderHook(
      ({ workspace }) => useScopePresets(workspace, [], false, vi.fn(), push),
      { initialProps: { workspace: 'legal' } },
    );
    act(() => result.current.deletePreset('Two'));
    expect(names('legal')).toEqual(['One', 'Three']);
    const toast = push.mock.calls[0][0] as ToastInput;
    expect(toast).toMatchObject({ title: 'Deleted the scope “Two”', action: { label: 'Undo' } });

    rerender({ workspace: 'finance' });
    act(() => toast.action!.run());
    expect(result.current.presets).toEqual([]);
    expect(names('finance')).toEqual([]);
    expect(names('legal')).toEqual(['One', 'Two', 'Three']);
    rerender({ workspace: 'legal' });
    expect(result.current.presets.map((each) => each.name)).toEqual(['One', 'Two', 'Three']);
  });

  it('does not replace one saved under its name since', () => {
    writeScopePresets('', [preset('One')]);
    const push = vi.fn();
    const { result } = renderHook(() => useScopePresets('', [], false, vi.fn(), push));
    act(() => result.current.deletePreset('One'));
    act(() => result.current.savePreset('One', { filenames: ['b.pdf'], tags: [] }));
    act(() => (push.mock.calls[0][0] as ToastInput).action!.run());
    expect(result.current.presets).toEqual([preset('One', 'b.pdf')]);
  });
});
