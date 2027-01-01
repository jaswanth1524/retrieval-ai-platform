import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { type ChatStorageV2, type Conversation, mergeConversations } from '../../src/hooks/chatPersistence';
import { useScopePresets } from '../../src/hooks/useScopePresets';
import { SCOPE_PRESETS_STORAGE_KEY, readScopePresets, writeScopePresets } from '../../src/utils/scopePresets';

const api = vi.hoisted(() => ({ listDocuments: vi.fn() }));
vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return { ...actual, api };
});

const turn = (id: string): ChatTurn => ({
  id,
  role: 'user',
  content: id,
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: null,
});
const chat = (turns: ChatTurn[], updatedAt: number): Conversation => ({
  id: 'c1',
  title: 'Long',
  createdAt: 1,
  updatedAt,
  turns,
});
const storage = (conversation: Conversation): ChatStorageV2 => ({
  version: 2,
  activeConversationId: conversation.id,
  conversations: [conversation],
});

describe('pass 47: two tabs', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("puts back the turns this tab's shortened copy dropped, from another tab's full one", () => {
    const all = Array.from({ length: 150 }, (_, index) => turn(`t${index}`));
    const mine = storage(chat(all.slice(-100), 9));

    const merged = mergeConversations(mine, [chat(all, 5)]);

    expect(merged.conversations[0].turns).toHaveLength(150);
    expect(merged.conversations[0].updatedAt).toBe(9);
    // Not while an answer is streaming into it here.
    expect(mergeConversations(mine, [chat(all, 5)], false, undefined, 10, 'c1')).toBe(mine);
  });

  const scope = (name: string) => ({ filenames: [name], tags: [] });

  it('keeps a scope saved in another tab', () => {
    const files = ['a.md', 'b.md'];
    const { result } = renderHook(() => useScopePresets('', files, true, vi.fn(), vi.fn()));

    writeScopePresets('', [{ name: 'Theirs', scope: scope('a.md') }]);
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: SCOPE_PRESETS_STORAGE_KEY }));
    });
    act(() => result.current.savePreset('Mine', scope('b.md')));

    expect(readScopePresets('').map((preset) => preset.name)).toEqual(['Mine', 'Theirs']);
    expect(result.current.presets).toHaveLength(2);
  });
});
