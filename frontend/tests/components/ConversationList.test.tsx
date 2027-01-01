import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ConversationList from '../../src/components/ConversationList';
import type { ConversationSummary } from '../../src/hooks/useChat';
import { COMPACT_ACTIONS_QUERY } from '../../src/hooks/useCompactActions';

afterEach(() => {
  window.matchMedia = originalMatchMedia;
  localStorage.clear();
});

const CONVERSATIONS: ConversationSummary[] = [
  { id: 'c1', title: 'First chat', updatedAt: 2, turnCount: 4 },
  { id: 'c2', title: 'Second chat', updatedAt: 1, turnCount: 9 },
];

function setup(overrides: Partial<Parameters<typeof ConversationList>[0]> = {}) {
  const props = {
    conversations: CONVERSATIONS,
    activeId: 'c1',
    onSwitch: vi.fn(),
    onRename: vi.fn(),
    onDelete: vi.fn(),
    ...overrides,
  };
  render(<ConversationList {...props} />);
  return props;
}

describe('ConversationList', () => {
  it('renders a row per conversation', () => {
    setup();
    expect(screen.getAllByTestId('conversation-item')).toHaveLength(2);
  });

  it('renders the turn count and marks the active conversation', () => {
    setup();
    const rows = screen.getAllByTestId('conversation-select');
    expect(rows[0]).toHaveTextContent('4 turns');
    expect(rows[1]).toHaveTextContent('9 turns');
    expect(rows[0].closest('.conversation-list__row')).toHaveClass('conversation-list__row--active');
  });

  it('is a labelled list that exposes the active conversation to assistive tech', () => {
    setup();
    const list = screen.getByRole('list', { name: 'Conversations' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    const rows = screen.getAllByTestId('conversation-select');
    expect(rows[0]).toHaveAttribute('aria-current', 'true');
    expect(rows[1]).not.toHaveAttribute('aria-current');
  });

  it('keeps keyboard focus in the list after a confirmed delete', async () => {
    const onDelete = vi.fn();
    const { rerender } = render(
      <ConversationList
        conversations={CONVERSATIONS}
        activeId="c1"
        onSwitch={vi.fn()}
        onRename={vi.fn()}
        onDelete={onDelete}
      />,
    );
    await userEvent.click(screen.getByRole('button', { name: 'Delete First chat' }));
    await userEvent.click(screen.getByTestId('conversation-delete-confirm'));
    expect(onDelete).toHaveBeenCalledWith('c1');

    rerender(
      <ConversationList
        conversations={CONVERSATIONS.slice(1)}
        activeId="c2"
        onSwitch={vi.fn()}
        onRename={vi.fn()}
        onDelete={onDelete}
      />,
    );
    // The focused Delete button unmounted with its row; focus lands on the row that
    // took its place instead of falling back to <body>.
    expect(screen.getByTestId('conversation-select')).toHaveFocus();
  });

  it('fires onSwitch with the conversation id', async () => {
    const props = setup();
    await userEvent.click(screen.getByTitle('Second chat'));
    expect(props.onSwitch).toHaveBeenCalledWith('c2');
  });

  it('deleting requires an inline confirm before onDelete fires', async () => {
    const props = setup();
    await userEvent.click(screen.getByLabelText('Delete First chat'));
    expect(props.onDelete).not.toHaveBeenCalled();
    expect(screen.getByText('Delete this conversation?')).toBeInTheDocument();

    await userEvent.click(screen.getByTestId('conversation-delete-confirm'));
    expect(props.onDelete).toHaveBeenCalledWith('c1');
  });

  it('cancelling the delete confirm does not call onDelete', async () => {
    const props = setup();
    await userEvent.click(screen.getByLabelText('Delete First chat'));
    await userEvent.click(screen.getByText('Cancel'));

    expect(props.onDelete).not.toHaveBeenCalled();
    expect(screen.queryByText('Delete this conversation?')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Delete First chat')).toBeInTheDocument();
  });

  it('dismisses the delete confirm on Escape', async () => {
    const props = setup();
    await userEvent.click(screen.getByLabelText('Delete First chat'));
    // Cancel takes focus on open, so Escape reaches the handler without tabbing.
    await userEvent.keyboard('{Escape}');

    expect(props.onDelete).not.toHaveBeenCalled();
    expect(screen.queryByText('Delete this conversation?')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Delete First chat')).toBeInTheDocument();
  });

  it('clears a pending delete confirm when the active conversation changes', async () => {
    const handlers = { onSwitch: vi.fn(), onRename: vi.fn(), onDelete: vi.fn() };
    const { rerender } = render(
      <ConversationList conversations={CONVERSATIONS} activeId="c1" {...handlers} />,
    );
    // Arm the confirmation, then switch conversations. Left armed, the row keeps its
    // prompt and stays unselectable (the confirm block replaces its switch button).
    await userEvent.click(screen.getByLabelText('Delete First chat'));
    expect(screen.getByText('Delete this conversation?')).toBeInTheDocument();

    rerender(<ConversationList conversations={CONVERSATIONS} activeId="c2" {...handlers} />);

    expect(screen.queryByText('Delete this conversation?')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Delete First chat')).toBeInTheDocument();
    expect(handlers.onDelete).not.toHaveBeenCalled();
  });

  it('keeps the confirm armed when an unrelated turn updates the list', async () => {
    const base = { activeId: 'c1', onSwitch: vi.fn(), onRename: vi.fn(), onDelete: vi.fn() };
    const { rerender } = render(<ConversationList conversations={CONVERSATIONS} {...base} />);
    await userEvent.click(screen.getByLabelText('Delete First chat'));
    expect(screen.getByText('Delete this conversation?')).toBeInTheDocument();

    // New array identity, same ids — what an appended turn or a rename produces. The
    // prompt must survive this, or unrelated activity yanks it away mid-decision.
    rerender(
      <ConversationList
        conversations={[{ id: 'c1', title: 'First chat', updatedAt: 9, turnCount: 5 }, CONVERSATIONS[1]]}
        {...base}
      />,
    );

    expect(screen.getByText('Delete this conversation?')).toBeInTheDocument();
  });

  it('renames via the inline edit field on Enter', async () => {
    const props = setup();
    await userEvent.click(screen.getByLabelText('Rename First chat'));
    const input = screen.getByLabelText('Rename First chat');
    await userEvent.clear(input);
    await userEvent.type(input, 'Renamed{Enter}');
    expect(props.onRename).toHaveBeenCalledWith('c1', 'Renamed');
  });

  it('puts focus back on the row once a rename closes from the keyboard', async () => {
    setup();
    await userEvent.click(screen.getByLabelText('Rename Second chat'));
    await userEvent.type(screen.getByLabelText('Rename Second chat'), ' 2{Enter}');
    expect(screen.getAllByTestId('conversation-select')[1]).toHaveFocus();

    await userEvent.click(screen.getByLabelText('Rename First chat'));
    await userEvent.keyboard('{Escape}');
    expect(screen.getAllByTestId('conversation-select')[0]).toHaveFocus();
  });

  it('ignores the Enter that confirms an input-method candidate', async () => {
    const props = setup();
    await userEvent.click(screen.getByLabelText('Rename First chat'));
    const input = screen.getByLabelText('Rename First chat');
    await userEvent.clear(input);
    await userEvent.type(input, 'nihon');

    fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
    expect(props.onRename).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(props.onRename).toHaveBeenCalledWith('c1', 'nihon');
  });

  it('filters a long list by title, always keeping the active conversation', async () => {
    const many = Array.from({ length: 7 }, (_, i) => ({
      id: `c${i}`,
      title: i === 3 ? 'Contract caps' : `Chat ${i}`,
      updatedAt: i,
      turnCount: 1,
    }));
    setup({ conversations: many, activeId: 'c0' });

    await userEvent.type(screen.getByTestId('conversation-search'), 'contract');

    const titles = screen.getAllByTestId('conversation-select').map((row) => row.getAttribute('title'));
    expect(titles).toEqual(['Chat 0', 'Contract caps']);
  });

  it('shows no search box for a short list', () => {
    setup();
    expect(screen.queryByTestId('conversation-search')).not.toBeInTheDocument();
  });

  it('lists pinned conversations first and pins from the row', async () => {
    const onPin = vi.fn();
    setup({
      conversations: [
        { id: 'c1', title: 'Recent', updatedAt: 3, turnCount: 1 },
        { id: 'c2', title: 'Pinned one', updatedAt: 1, turnCount: 1, pinned: true },
      ],
      onPin,
    });

    const rows = screen.getAllByTestId('conversation-item');
    expect(rows[0]).toHaveAttribute('data-pinned', 'true');
    expect(rows[0]).toHaveTextContent('Pinned one');
    // Said in words: the star is hidden from screen readers.
    expect(
      within(rows[0]).getByRole('button', { name: /^Pinned: Pinned one/ }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Pin Recent' }));
    expect(onPin).toHaveBeenCalledWith('c1', true);
    await userEvent.click(screen.getByRole('button', { name: 'Unpin Pinned one' }));
    expect(onPin).toHaveBeenCalledWith('c2', false);
  });

  it('disables pinning once the pin limit is reached', () => {
    const conversations: ConversationSummary[] = Array.from({ length: 11 }, (_, index) => ({
      id: `c${index}`,
      title: `Chat ${index}`,
      updatedAt: index,
      turnCount: 1,
      pinned: index < 10,
    }));
    setup({ conversations, onPin: vi.fn() });
    expect(screen.getByRole('button', { name: 'Pin Chat 10' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Unpin Chat 0' })).toBeEnabled();
  });

  it('matches question and answer text, shows where, and opens the matching turn', async () => {
    const conversations: ConversationSummary[] = Array.from({ length: 6 }, (_, index) => ({
      id: `c${index}`,
      title: `Chat ${index}`,
      updatedAt: 10 - index,
      turnCount: 1,
    }));
    const onSearch = vi.fn((query: string) =>
      query === 'economy'
        ? new Map([['c4', { turnId: 't9', snippet: '…allows economy fares…' }]])
        : new Map(),
    );
    const onSwitch = vi.fn();
    setup({ conversations, activeId: 'c0', onSearch, onSwitch });

    await userEvent.type(screen.getByTestId('conversation-search'), 'economy');

    const titles = screen.getAllByTestId('conversation-select').map((row) => row.textContent);
    expect(titles).toHaveLength(2); // the active one always stays, plus the match
    expect(screen.getByTestId('conversation-snippet')).toHaveTextContent('…allows economy fares…');
    await userEvent.click(screen.getAllByTestId('conversation-select')[1]);
    expect(onSwitch).toHaveBeenCalledWith('c4', 't9');
  });
});

const conversations = (count: number): ConversationSummary[] =>
  Array.from({ length: count }, (_, index) => ({
    id: `c${index}`,
    title: `Chat ${index}`,
    updatedAt: count - index,
    turnCount: 2,
  }));

describe('its search box', () => {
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

describe('its labels', () => {
  it('conversations are labelled and the list filtered by a label', async () => {
    const onSetLabels = vi.fn();
    render(
      <ConversationList
        conversations={[
          { id: 'c1', title: 'Leave', updatedAt: 2, turnCount: 2, labels: ['hr'] },
          { id: 'c2', title: 'Servers', updatedAt: 1, turnCount: 2 },
        ]}
        activeId={null}
        onSwitch={vi.fn()}
        onRename={vi.fn()}
        onDelete={vi.fn()}
        onSetLabels={onSetLabels}
      />,
    );
    await userEvent.click(screen.getByTestId('conversation-label-filter'));
    expect(screen.getAllByTestId('conversation-select')).toHaveLength(1);
    await userEvent.click(screen.getByTestId('conversation-label-filter'));
    expect(screen.getAllByTestId('conversation-select')).toHaveLength(2);

    await userEvent.click(screen.getByRole('button', { name: 'Label Servers' }));
    await userEvent.type(screen.getByTestId('conversation-labels-input'), 'ops, infra{Enter}');
    expect(onSetLabels).toHaveBeenCalledWith('c2', ['ops', ' infra']);
  });
});

const originalMatchMedia = window.matchMedia;

describe('phone actions menu', () => {
  it('puts a conversation’s actions in one ⋯ menu on touch screens', async () => {
    window.matchMedia = ((query: string) => ({
      ...originalMatchMedia(query),
      matches: query === COMPACT_ACTIONS_QUERY,
      addEventListener: () => {},
      removeEventListener: () => {},
    })) as typeof window.matchMedia;
    const onDelete = vi.fn();
    const onPin = vi.fn();
    render(
      <ConversationList
        conversations={[{ id: 'c1', title: 'Leave', updatedAt: 1, turnCount: 2 }]}
        activeId="c1"
        onSwitch={vi.fn()}
        onRename={vi.fn()}
        onDelete={onDelete}
        onPin={onPin}
      />,
    );
    expect(screen.queryByTestId('conversation-pin')).toBeNull();
    const toggle = screen.getByTestId('conversation-menu');
    await userEvent.click(toggle);
    const menu = screen.getByRole('menu', { name: 'Actions for Leave' });
    expect(within(menu).getAllByRole('menuitem').map((item) => item.textContent)).toEqual([
      'Pin',
      'Rename',
      'Delete',
    ]);
    // Focus is in the menu; the arrows move through it and Escape goes back.
    expect(document.activeElement).toHaveTextContent('Pin');
    await userEvent.keyboard('{ArrowDown}');
    expect(document.activeElement).toHaveTextContent('Rename');
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(toggle);

    await userEvent.click(toggle);
    await userEvent.click(screen.getByTestId('conversation-menu-pin'));
    expect(onPin).toHaveBeenCalledWith('c1', true);
    await userEvent.click(toggle);
    await userEvent.click(screen.getByTestId('conversation-menu-delete'));
    // The usual confirm follows.
    expect(screen.getByTestId('conversation-delete-confirm')).toBeInTheDocument();
  });
});
