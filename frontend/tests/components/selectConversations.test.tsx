import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ConversationList from '../../src/components/ConversationList';
import type { ConversationSummary } from '../../src/hooks/useChat';

const CONVERSATIONS: ConversationSummary[] = [
  { id: 'a', title: 'Alpha', updatedAt: 3, turnCount: 2 },
  { id: 'b', title: 'Beta', updatedAt: 2, turnCount: 2, labels: ['hr'] },
  { id: 'c', title: 'Gamma', updatedAt: 1, turnCount: 2, pinned: true },
];

function setup() {
  const props = {
    conversations: CONVERSATIONS,
    activeId: 'a',
    onSwitch: vi.fn(),
    onRename: vi.fn(),
    onDelete: vi.fn(),
    onDeleteMany: vi.fn(),
    onPin: vi.fn(),
    onSetLabels: vi.fn(),
  };
  render(<ConversationList {...props} />);
  return props;
}

async function pick(...titles: string[]) {
  await userEvent.click(screen.getByTestId('conversation-select-mode'));
  for (const title of titles) {
    await userEvent.click(screen.getByRole('checkbox', { name: `Select ${title}` }));
  }
}

afterEach(() => localStorage.clear());

describe('selecting several conversations', () => {
  it('deletes the picked ones after one confirmation', async () => {
    const props = setup();
    await pick('Alpha', 'Beta');
    expect(screen.getByTestId('conversation-bulk')).toHaveTextContent('2 selected');
    await userEvent.click(screen.getByTestId('conversation-bulk-delete'));
    await userEvent.click(screen.getByTestId('conversation-bulk-delete-confirm'));
    expect(props.onDeleteMany).toHaveBeenCalledWith(['a', 'b']);
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0);
  });

  it('pins them, or unpins them when all are pinned', async () => {
    const props = setup();
    await pick('Beta', 'Gamma');
    await userEvent.click(screen.getByTestId('conversation-bulk-pin'));
    // Gamma is pinned already: only Beta needs it (pass 22: within the cap).
    expect(props.onPin.mock.calls).toEqual([['b', true]]);
  });

  it('adds a label to each, keeping their own', async () => {
    const props = setup();
    await pick('Alpha', 'Beta');
    await userEvent.click(screen.getByTestId('conversation-bulk-label'));
    await userEvent.type(screen.getByTestId('conversation-bulk-label-input'), 'audit{Enter}');
    expect(props.onSetLabels.mock.calls).toEqual([
      ['a', ['audit']],
      ['b', ['hr', 'audit']],
    ]);
  });

  it('adds the label with a button too, and Cancel keeps the selection', async () => {
    const props = setup();
    await pick('Alpha', 'Beta');
    await userEvent.click(screen.getByTestId('conversation-bulk-label'));
    expect(screen.getByTestId('conversation-bulk-label-add')).toBeDisabled();
    await userEvent.type(screen.getByTestId('conversation-bulk-label-input'), 'audit');
    await userEvent.click(screen.getByTestId('conversation-bulk-label-cancel'));
    expect(props.onSetLabels).not.toHaveBeenCalled();
    expect(screen.getByTestId('conversation-bulk')).toHaveTextContent('2 selected');
    await waitFor(() => expect(screen.getByTestId('conversation-bulk-label')).toHaveFocus());

    await userEvent.click(screen.getByTestId('conversation-bulk-label'));
    // Opened again, it starts empty.
    await userEvent.type(screen.getByTestId('conversation-bulk-label-input'), ' tax ');
    await userEvent.click(screen.getByTestId('conversation-bulk-label-add'));
    expect(props.onSetLabels.mock.calls).toEqual([
      ['a', ['tax']],
      ['b', ['hr', 'tax']],
    ]);
  });

  it('selects all shown with All, and leaves with Done', async () => {
    setup();
    await pick();
    await userEvent.click(screen.getByTestId('conversation-select-all'));
    expect(within(screen.getByTestId('conversation-bulk')).getByText('3 selected')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('conversation-select-done'));
    expect(screen.getByTestId('conversation-select-mode')).toBeInTheDocument();
  });
});

describe('bulk actions', () => {
  const CONVERSATIONS: ConversationSummary[] = [
    { id: 'a', title: 'Alpha', updatedAt: 3, turnCount: 2 },
    { id: 'b', title: 'Beta', updatedAt: 2, turnCount: 2 },
    { id: 'c', title: 'Gamma', updatedAt: 1, turnCount: 2 },
  ];

  it('act on the picked rows still shown', async () => {
    const onDeleteMany = vi.fn();
    // Enough rows for the search box to show.
    const many: ConversationSummary[] = [
      ...CONVERSATIONS,
      ...Array.from({ length: 10 }, (_, i) => ({
        id: `x${i}`,
        title: `Other ${i}`,
        updatedAt: 0,
        turnCount: 2,
      })),
    ];
    render(
      <ConversationList
        conversations={many}
        activeId="a"
        onSwitch={vi.fn()}
        onRename={vi.fn()}
        onDelete={vi.fn()}
        onDeleteMany={onDeleteMany}
        onPin={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByTestId('conversation-select-mode'));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Beta' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Gamma' }));
    await userEvent.type(screen.getByTestId('conversation-search'), 'Gam');
    await waitFor(() =>
      expect(within(screen.getByTestId('conversation-bulk')).getByText('1 selected')).toBeInTheDocument(),
    );
    await userEvent.click(screen.getByTestId('conversation-bulk-delete'));
    await userEvent.click(screen.getByTestId('conversation-bulk-delete-confirm'));
    expect(onDeleteMany).toHaveBeenCalledWith(['c']);
  });

  it('pin no more than there is room for', async () => {
    const pinnedNine: ConversationSummary[] = [
      ...Array.from({ length: 9 }, (_, i) => ({
        id: `p${i}`,
        title: `Pinned ${i}`,
        updatedAt: 100 + i,
        turnCount: 2,
        pinned: true,
      })),
      ...CONVERSATIONS,
    ];
    const onPin = vi.fn(() => true);
    render(
      <ConversationList
        conversations={pinnedNine}
        activeId="a"
        onSwitch={vi.fn()}
        onRename={vi.fn()}
        onDelete={vi.fn()}
        onPin={onPin}
      />,
    );
    await userEvent.click(screen.getByTestId('conversation-select-mode'));
    for (const title of ['Alpha', 'Beta', 'Gamma']) {
      await userEvent.click(screen.getByRole('checkbox', { name: `Select ${title}` }));
    }
    await userEvent.click(screen.getByTestId('conversation-bulk-pin'));
    expect(onPin.mock.calls).toEqual([['a', true]]);
  });
});

function conversations(count: number, pinned = 0): ConversationSummary[] {
  return Array.from({ length: count }, (_, index) => ({
    id: `c${index}`,
    title: `Chat ${index}`,
    updatedAt: count - index,
    turnCount: 1,
    ...(index < pinned ? { pinned: true } : {}),
  }));
}

describe('selecting conversations', () => {
  const list = (items: ConversationSummary[], onPin = vi.fn()) => (
    <ConversationList
      conversations={items}
      activeId="c0"
      onSwitch={vi.fn()}
      onRename={vi.fn()}
      onDelete={vi.fn()}
      onDeleteMany={vi.fn()}
      onPin={onPin}
    />
  );

  it('ends when only one conversation is left', async () => {
    const { rerender } = render(list(conversations(2)));
    await userEvent.click(screen.getByTestId('conversation-select-mode'));
    expect(screen.getAllByTestId('conversation-pick')).toHaveLength(2);
    rerender(list(conversations(1)));
    expect(screen.queryByTestId('conversation-pick')).toBeNull();
  });

  it('says when only some of those picked could be pinned', async () => {
    const onPin = vi.fn();
    render(list(conversations(13, 8), onPin));
    await userEvent.click(screen.getByTestId('conversation-select-mode'));
    await userEvent.click(screen.getByTestId('conversation-select-all'));
    await userEvent.click(screen.getByTestId('conversation-bulk-pin'));
    expect(onPin).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId('conversation-pin-note')).toHaveTextContent('Pinned 2 of 5');
  });
});

describe('selecting conversations found by a search', () => {
  it('"All" leaves out the open one, listed though it doesn’t match', async () => {
    const onDeleteMany = vi.fn();
    render(
      <ConversationList
        conversations={[
          { id: 'c1', title: 'Budget', updatedAt: 3, turnCount: 2 },
          { id: 'c2', title: 'Leave rules', updatedAt: 2, turnCount: 2 },
          { id: 'c3', title: 'Leave dates', updatedAt: 1, turnCount: 2 },
          // Enough of them for the search box to be offered.
          ...Array.from({ length: 8 }, (_, i) => ({ id: `d${i}`, title: `Notes ${i}`, updatedAt: 0, turnCount: 2 })),
        ]}
        activeId="c1"
        onSwitch={vi.fn()}
        onRename={vi.fn()}
        onDelete={vi.fn()}
        onDeleteMany={onDeleteMany}
      />,
    );
    await userEvent.type(screen.getByTestId('conversation-search'), 'leave');
    await waitFor(() => expect(screen.getAllByTestId('conversation-item')).toHaveLength(3));
    await userEvent.click(screen.getByTestId('conversation-select-mode'));
    await userEvent.click(screen.getByTestId('conversation-select-all'));
    expect(screen.getByText('2 selected')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('conversation-bulk-delete'));
    await userEvent.click(screen.getByTestId('conversation-bulk-delete-confirm'));
    expect(onDeleteMany).toHaveBeenCalledWith(['c2', 'c3']);
  });
});
