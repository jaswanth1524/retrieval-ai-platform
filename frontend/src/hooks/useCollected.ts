import { useEffect, useState } from 'react';
import { getWorkspace } from '../api/client';
import type { SelectedQuote } from '../components/SelectionActions';
import {
  BASKET_STORAGE_KEY,
  QUOTES_STORAGE_KEY,
  addToBasket,
  clearBasket,
  putBackPassages,
  putBackQuote,
  readBasket,
  readQuotes,
  removeFromBasket,
  removeQuote,
  saveQuote,
  type BasketPassage,
} from '../utils/collected';
import { newId } from '../utils/id';
import type { UseToastsResult } from './useToasts';
import { useStableHandler } from './useStableHandler';

/**
 * Quotes and the passage basket ("Quotes & passages"), kept in this browser
 * (utils/collected.ts) and followed across tabs.
 */
export function useCollected(pushToast: UseToastsResult['push']) {
  const [quotes, setQuotes] = useState(readQuotes);
  const [basket, setBasket] = useState(readBasket);
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      // key null: another tab cleared the storage (both lists with it).
      if (event.key === QUOTES_STORAGE_KEY || event.key === null) setQuotes(readQuotes());
      if (event.key === BASKET_STORAGE_KEY || event.key === null) setBasket(readBasket());
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const keepQuote = useStableHandler((quote: SelectedQuote) => {
    setQuotes(
      saveQuote({
        id: newId(),
        ...quote,
        workspace: quote.workspace ?? getWorkspace() ?? '',
        savedAt: Date.now(),
      }),
    );
  });
  const collectPassages = useStableHandler(
    (passages: Omit<BasketPassage, 'workspace' | 'addedAt'>[]) => {
      const next = addToBasket(
        passages.map((passage) => ({
          ...passage,
          workspace: getWorkspace() ?? '',
          addedAt: Date.now(),
        })),
      );
      setBasket(next);
      pushToast({ tone: 'good', title: `${passages.length === 1 ? 'Passage' : `${passages.length} passages`} in the basket` });
    },
  );

  // Each delete offered back for a while, as a deleted conversation is.
  const deleteQuote = useStableHandler((id: string) => {
    const removed = readQuotes().find((quote) => quote.id === id);
    setQuotes(removeQuote(id));
    if (!removed) return;
    pushToast({
      id: `quote-deleted-${id}`,
      tone: 'info',
      title: 'Quote deleted',
      action: { label: 'Undo', run: () => setQuotes(putBackQuote(removed)) },
    });
  });
  const taken = (before: BasketPassage[], removed: BasketPassage[], title: string) => {
    if (removed.length === 0) return;
    pushToast({
      tone: 'info',
      title,
      action: { label: 'Undo', run: () => setBasket(putBackPassages(before, removed)) },
    });
  };
  const removePassages = useStableHandler((chunkIds: string[]) => {
    const before = readBasket();
    setBasket(removeFromBasket(chunkIds));
    const removed = before.filter((passage) => chunkIds.includes(passage.chunkId));
    taken(before, removed, `${removed.length === 1 ? 'Passage' : `${removed.length} passages`} taken out of the basket`);
  });
  const emptyBasket = useStableHandler(() => {
    const before = readBasket();
    setBasket(clearBasket());
    const count = before.length;
    taken(before, before, `Basket emptied (${count} ${count === 1 ? 'passage' : 'passages'})`);
  });

  return { quotes, basket, keepQuote, collectPassages, deleteQuote, removePassages, emptyBasket };
}
