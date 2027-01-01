import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import RecentlyDeleted from '../../src/components/RecentlyDeleted';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { withConversationRestored } from '../../src/hooks/chatPersistence';
import { addToTrash, readTrash } from '../../src/utils/trash';

afterEach(() => localStorage.clear());

function answer(id: string, extra: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id,
    role: 'assistant',
    content: 'Alpha [1].',
    sources: [],
    timings: null,
    traceId: null,
    timestamp: 1,
    ...extra,
  } as ChatTurn;
}

describe('recently deleted', () => {
  const conversation = { id: 'c1', title: 'Leave questions', turns: [answer('t1')], createdAt: 1, updatedAt: 2 };

  it('does not offer a conversation that is in the history again', () => {
    addToTrash(conversation as never, Date.now());
    const { rerender } = render(
      <RecentlyDeleted version={0} liveIds={new Set(['c1'])} onRestore={vi.fn()} />,
    );
    expect(screen.queryByTestId('recently-deleted')).toBeNull();
    rerender(<RecentlyDeleted version={0} liveIds={new Set()} onRestore={vi.fn()} />);
    expect(screen.getByText(/Recently deleted \(1\)/)).toBeTruthy();
  });

  it('asks before deleting for good', async () => {
    addToTrash(conversation as never, Date.now());
    render(<RecentlyDeleted version={0} liveIds={new Set()} onRestore={vi.fn()} />);
    await userEvent.click(screen.getByText(/Recently deleted \(1\)/));
    await userEvent.click(screen.getByTestId('recently-deleted-purge'));
    expect(readTrash()).toHaveLength(1);
    await userEvent.click(screen.getByTestId('recently-deleted-purge-confirm'));
    expect(readTrash()).toEqual([]);
  });

  it('a restored conversation counts as used now, so a full history keeps it', () => {
    const storage = { version: 2 as const, conversations: [], activeConversationId: null, deleted: [] };
    const undo = withConversationRestored(storage as never, conversation as never);
    expect(undo.conversations[0].updatedAt).toBe(2);
    const restored = withConversationRestored(storage as never, conversation as never, true);
    expect(restored.conversations[0].updatedAt).toBeGreaterThan(2);
  });
});

describe('giving a conversation back', () => {
  const answer = (id: string, extra: Partial<ChatTurn> = {}): ChatTurn => ({
    id,
    role: 'assistant',
    content: 'Ten days.',
    sources: [],
    timestamp: Date.now(),
    timings: null,
    traceId: null,
    uncited: true,
    ...extra,
  });

  it('keeps a deleted conversation for a while and gives it back', async () => {
    const { addToTrash, readTrash } = await import('../../src/utils/trash');
    const { default: RecentlyDeleted } = await import('../../src/components/RecentlyDeleted');
    const { vi } = await import('vitest');
    localStorage.clear();
    const conversation = {
      id: 'c1',
      title: 'Leave questions',
      turns: [answer('t1', { uncited: false })],
      createdAt: 1,
      updatedAt: 2,
    };
    addToTrash(conversation as never, Date.now());
    // Older than the tombstone window: gone.
    addToTrash({ ...conversation, id: 'old', title: 'Old' } as never, Date.now() - 40 * 86_400_000);
    expect(readTrash().map((entry) => entry.conversation.id)).toEqual(['c1']);

    const onRestore = vi.fn();
    render(<RecentlyDeleted version={0} liveIds={new Set()} onRestore={onRestore} />);
    await userEvent.click(screen.getByText(/Recently deleted \(1\)/));
    await userEvent.click(screen.getByTestId('recently-deleted-restore'));
    expect(onRestore).toHaveBeenCalledWith(expect.objectContaining({ id: 'c1' }));
    expect(readTrash()).toEqual([]);
  });
});
