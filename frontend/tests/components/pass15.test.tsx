import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import ConversationList from '../../src/components/ConversationList';
import type { DocumentMeta } from '../../src/components/corpus/types';
import { keepUnchanged } from '../../src/hooks/useCorpus';
import type { ConversationSummary } from '../../src/hooks/useChat';

const meta = (chunks: number, tags: string[] = []): DocumentMeta => ({
  chunks,
  stale: false,
  reindexable: false,
  tags,
});

const conversations = (count: number): ConversationSummary[] =>
  Array.from({ length: count }, (_, index) => ({
    id: `c${index}`,
    title: `Chat ${index}`,
    updatedAt: count - index,
    turnCount: 2,
  }));

describe('pass 15', () => {
  it('an unchanged listing keeps its objects, and a changed record only that one', () => {
    const prev = { 'a.md': meta(3, ['hr']), 'b.md': meta(5) };
    expect(keepUnchanged(prev, { 'a.md': meta(3, ['hr']), 'b.md': meta(5) })).toBe(prev);

    const next = keepUnchanged(prev, { 'a.md': meta(3, ['hr']), 'b.md': meta(6) });
    expect(next).not.toBe(prev);
    expect(next['a.md']).toBe(prev['a.md']);
    expect(next['b.md'].chunks).toBe(6);
    expect(keepUnchanged(prev, { 'a.md': meta(3, ['hr']) })).not.toBe(prev);
  });

  it('the conversation search stays while a search is typed, even below the threshold', async () => {
    const props = {
      activeId: 'c0',
      onSwitch: vi.fn(),
      onRename: vi.fn(),
      onDelete: vi.fn(),
    };
    const { rerender } = render(<ConversationList {...props} conversations={conversations(6)} />);
    await userEvent.type(screen.getByTestId('conversation-search'), 'Chat 1');

    rerender(<ConversationList {...props} conversations={conversations(5)} />);

    expect(screen.getByTestId('conversation-search')).toHaveValue('Chat 1');
    await userEvent.clear(screen.getByTestId('conversation-search'));
    expect(screen.queryByTestId('conversation-search')).toBeNull();
  });
});
