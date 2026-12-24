import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { type ChatStorageV2, persistStorage } from '../../src/hooks/chatPersistence';

const read = vi.fn();
const save = vi.fn(async (_value: unknown) => true);
vi.mock('../../src/hooks/chatStore', () => ({
  chatStoreAvailable: () => true,
  readChatStore: () => read(),
  loadChatStore: async () => null,
  saveChatStore: (value: unknown) => save(value),
  clearChatStore: async () => true,
  resetChatStoreConnection: () => {},
}));

const { useChat } = await import('../../src/hooks/useChat');

afterEach(() => {
  read.mockReset();
  save.mockClear();
  localStorage.clear();
});

const texts = (turns: ChatTurn[]) => turns.filter((turn) => turn.sources[0]?.text).length;

it('pass 46: a rename made after the last full save costs no turns or passages on reload', async () => {
  const turns: ChatTurn[] = Array.from({ length: 150 }, (_, index) => ({
    id: `t${index}`,
    role: index % 2 === 0 ? 'user' : 'assistant',
    content: `Turn ${index}`,
    sources:
      index % 2 === 0
        ? []
        : [{ source_number: 1, filename: 'a.md', page: 1, section: 'S', chunk_id: `c${index}`, text: 'Passage' }],
    timestamp: 1_700_000_000_000 + index,
    timings: null,
    traceId: null,
  }));
  const at = 1_700_000_000_000;
  const stored: ChatStorageV2 = {
    version: 2,
    activeConversationId: 'c1',
    conversations: [{ id: 'c1', title: 'Old name', createdAt: at, updatedAt: at + 200, turns }],
  };
  // The rename reached localStorage; the IndexedDB write never landed.
  persistStorage({
    ...stored,
    conversations: [{ ...stored.conversations[0], title: 'New name', editedAt: at + 900 }],
  });
  read.mockResolvedValue({ status: 'data', value: stored });

  const { result } = renderHook(() => useChat());
  await waitFor(() => expect(result.current.historyReady).toBe(true));

  expect(result.current.conversations[0].title).toBe('New name');
  expect(result.current.turns).toHaveLength(150);
  expect(texts(result.current.turns)).toBe(75);

  // And what is stored next is the full history, not the compact copy.
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 500)));
  const written = save.mock.calls.at(-1)?.[0] as ChatStorageV2;
  expect(written.conversations[0].title).toBe('New name');
  expect(written.conversations[0].turns).toHaveLength(150);
  expect(texts(written.conversations[0].turns)).toBe(75);
});
