import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ChatHeader from '../../src/components/ChatHeader';
import ConversationList from '../../src/components/ConversationList';
import CorpusPanel, { type DocumentMeta } from '../../src/components/CorpusPanel';
import { COMPACT_ACTIONS_QUERY } from '../../src/hooks/useCompactActions';

const originalMatchMedia = window.matchMedia;
afterEach(() => {
  window.matchMedia = originalMatchMedia;
});
const compact = () => {
  window.matchMedia = ((query: string) => ({
    matches: query === COMPACT_ACTIONS_QUERY,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia;
};

const conversations = [
  { id: 'c1', title: 'First chat', updatedAt: 2, turnCount: 4 },
  { id: 'c2', title: 'Second chat', updatedAt: 1, turnCount: 9 },
];
const list = () =>
  render(
    <ConversationList
      conversations={conversations}
      activeId="c1"
      onSwitch={vi.fn()}
      onRename={vi.fn()}
      onDelete={vi.fn()}
    />,
  );

const meta: DocumentMeta = { chunks: 1, stale: false, reindexable: false, tags: [] };
const corpus = () =>
  render(
    <CorpusPanel
      filenames={['a.md', 'b.md']}
      documents={{ 'a.md': meta, 'b.md': meta }}
      uploads={[]}
      onUpload={vi.fn().mockResolvedValue(undefined)}
      onDelete={vi.fn().mockResolvedValue(undefined)}
    />,
  );

describe('backing out of a delete keeps the keyboard’s place', () => {
  it.each(['Cancel', 'Escape'])('in the conversation list (%s): the row', async (how) => {
    list();
    await userEvent.click(screen.getByRole('button', { name: 'Delete Second chat' }));
    if (how === 'Cancel') await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    else await userEvent.keyboard('{Escape}');
    expect(screen.getAllByTestId('conversation-select')[1]).toHaveFocus();
  });

  it('in the corpus panel: the document’s delete button', async () => {
    corpus();
    await userEvent.click(screen.getByRole('button', { name: 'Delete b.md' }));
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('button', { name: 'Delete b.md' })).toHaveFocus();
  });

  it('in the corpus panel on a phone: the document’s menu', async () => {
    compact();
    corpus();
    await userEvent.click(screen.getByRole('button', { name: 'More actions for b.md' }));
    await userEvent.click(screen.getByTestId('corpus-menu-delete'));
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('button', { name: 'More actions for b.md' })).toHaveFocus();
  });

  it('in the corpus panel: asking to delete another one keeps focus on that one', async () => {
    corpus();
    await userEvent.click(screen.getByRole('button', { name: 'Delete a.md' }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete b.md' }));
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
  });

  it('in the chat header: Clear', async () => {
    render(
      <ChatHeader
        title="T"
        scopeLabel="All"
        mode="reader"
        onSetMode={vi.fn()}
        hasTurns
        onClear={vi.fn()}
        onExport={vi.fn()}
        onOpenPalette={vi.fn()}
        inspectorOpen={false}
        onToggleInspector={vi.fn()}
      />,
    );
    expect(screen.getByTestId('chat-header-clear')).not.toHaveFocus();
    await userEvent.click(screen.getByTestId('chat-header-clear'));
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByTestId('chat-header-clear')).toHaveFocus();
  });
});
