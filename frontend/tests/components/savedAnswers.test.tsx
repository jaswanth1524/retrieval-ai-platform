import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import ConversationList from '../../src/components/ConversationList';
import SavedPanel from '../../src/components/SavedPanel';
import { loadMarkdown } from '../../src/components/markdownLoader';
import type { SavedAnswer } from '../../src/hooks/useChat';
import { useDialog } from '../../src/hooks/useDialog';
import { savedAnswersToMarkdown } from '../../src/utils/exportChat';

afterEach(() => localStorage.clear());

beforeAll(async () => {
  await loadMarkdown();
});

describe('saved answers panel', () => {
  const answer = (id: string, content: string, timestamp: number): ChatTurn => ({
    id,
    role: 'assistant',
    content,
    sources: [],
    timestamp,
    timings: null,
    traceId: null,
    saved: true,
  });

  it('lists, filters, opens and unsaves saved answers', async () => {
    const onOpen = vi.fn();
    const onUnsave = vi.fn();
    render(
      <SavedPanel
        answers={[
          { conversationId: 'c1', conversationTitle: 'Leave', workspace: '', turn: answer('t1', 'Twenty days.', 2), question: 'How long?' },
          { conversationId: 'c2', conversationTitle: 'Travel', workspace: '', turn: answer('t2', 'Economy.', 1), question: 'Which class?' },
        ]}
        onOpen={onOpen}
        onUnsave={onUnsave}
      />,
    );
    expect(screen.getAllByTestId('saved-row')).toHaveLength(2);
    await userEvent.type(screen.getByTestId('saved-filter'), 'economy');
    expect(screen.getAllByTestId('saved-row')).toHaveLength(1);
    await userEvent.click(screen.getByTestId('saved-open'));
    expect(onOpen).toHaveBeenCalledWith('c2', 't2');
    await userEvent.click(screen.getByTestId('saved-unsave'));
    expect(onUnsave).toHaveBeenCalledWith('c2', 't2');
  });

  it('says how to save one when there are none', () => {
    render(<SavedPanel answers={[]} onOpen={vi.fn()} onUnsave={vi.fn()} />);
    expect(screen.getByText(/Nothing saved yet/)).toBeInTheDocument();
  });
});

const source: CitationResponse = {
  source_number: 1,
  filename: 'leave.pdf',
  page: 2,
  section: 'Vacation',
  chunk_id: 'c1',
  text: 'Staff receive twenty-eight vacation days.',
} as CitationResponse;

function answer(overrides: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id: 'a1',
    role: 'assistant',
    content: 'Staff get 30 days [1].',
    sources: [source],
    timestamp: 1_700_000_000_000,
    timings: null,
    traceId: 't1',
    ...overrides,
  };
}

describe('notes on saved answers', () => {
  const item: SavedAnswer = {
    conversationId: 'conv',
    conversationTitle: 'Leave',
    workspace: 'hr',
    turn: answer({ note: 'Double-check' }),
    question: 'How many vacation days?',
  };

  it('takes a note and asks again', async () => {
    const onSetNote = vi.fn();
    const onAskAgain = vi.fn();
    const { rerender } = render(
      <SavedPanel
        answers={[{ ...item, turn: answer() }]}
        onOpen={vi.fn()}
        onUnsave={vi.fn()}
        onSetNote={onSetNote}
        onAskAgain={onAskAgain}
      />,
    );
    // Another workspace's answer can't be asked again from here (it would search these
    // documents).
    expect(screen.queryByTestId('saved-ask-again')).toBeNull();
    rerender(
      <SavedPanel
        answers={[{ ...item, turn: answer() }]}
        onOpen={vi.fn()}
        onUnsave={vi.fn()}
        onSetNote={onSetNote}
        onAskAgain={onAskAgain}
        workspace="hr"
      />,
    );
    await userEvent.click(screen.getByTestId('saved-note-edit'));
    await userEvent.type(screen.getByTestId('saved-note-input'), 'Ask HR');
    await userEvent.click(screen.getByTestId('saved-note-save'));
    expect(onSetNote).toHaveBeenCalledWith('conv', 'a1', 'Ask HR');
    await userEvent.click(screen.getByTestId('saved-ask-again'));
    expect(onAskAgain).toHaveBeenCalled();
  });

  it('exports notes and links back to each cited passage', () => {
    const markdown = savedAnswersToMarkdown([item], true);
    expect(markdown).toContain('**Note:** Double-check');
    expect(markdown).toMatch(/\[1\] \[leave\.pdf · p\.2 · Vacation\]\(http[^)]*#d=leave\.pdf&k=c1&w=hr\)/);
  });
});

describe('unsave', () => {
  const answer = (id: string, extra: Partial<ChatTurn> = {}): ChatTurn => ({
    id,
    role: 'assistant',
    content: 'Ten days.',
    sources: [],
    timestamp: Date.now(),
    timings: null,
    traceId: null,
    ...extra,
  });

  it('moves focus to the next saved answer, then to the panel once none is left', async () => {
    const item = (id: string): SavedAnswer =>
      ({
        conversationId: 'c',
        conversationTitle: 'Leave',
        workspace: '',
        question: `Question ${id}`,
        turn: answer(id, { saved: true }),
      }) as SavedAnswer;
    function Harness() {
      const [items, setItems] = useState([item('a1'), item('a2')]);
      return (
        <SavedPanel
          answers={items}
          onOpen={() => {}}
          onUnsave={(_, turnId) => setItems((prev) => prev.filter((entry) => entry.turn.id !== turnId))}
        />
      );
    }
    render(<Harness />);
    await userEvent.click(screen.getAllByTestId('saved-unsave')[0]);
    expect(document.activeElement).toBe(screen.getByTestId('saved-open'));
    expect(document.activeElement).toHaveAccessibleName('Open the saved answer to “Question a2”');
    await userEvent.click(screen.getByTestId('saved-unsave'));
    expect(document.activeElement).toBe(screen.getByTestId('saved-empty'));
  });
});

describe('Escape in a saved answer’s note', () => {
  const saved = {
    conversationId: 'c',
    conversationTitle: 'Leave',
    workspace: '',
    question: 'How long?',
    turn: {
      id: 'a1',
      role: 'assistant',
      content: 'Ten days.',
      sources: [],
      timestamp: 1,
      timings: null,
      traceId: null,
      saved: true,
    } as ChatTurn,
  } as SavedAnswer;

  function Drawer({ onClose }: { onClose: () => void }) {
    const [open] = useState(true);
    const ref = useDialog(open, onClose);
    return (
      <div ref={ref} role="dialog" aria-modal="true">
        <SavedPanel answers={[saved]} onOpen={vi.fn()} onUnsave={vi.fn()} onSetNote={vi.fn()} workspace="" />
      </div>
    );
  }

  it('closes the note, not the drawer it is in, and goes back to its button', async () => {
    const onClose = vi.fn();
    render(<Drawer onClose={onClose} />);
    await userEvent.click(screen.getByTestId('saved-note-edit'));
    await userEvent.type(screen.getByTestId('saved-note-input'), 'draft');

    await userEvent.keyboard('{Escape}');

    expect(screen.queryByTestId('saved-note-input')).not.toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByTestId('saved-note-edit')).toHaveFocus());
    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('cancels a composition (typing Japanese, say), not the note', async () => {
    render(<Drawer onClose={vi.fn()} />);
    await userEvent.click(screen.getByTestId('saved-note-edit'));
    fireEvent.keyDown(screen.getByTestId('saved-note-input'), { key: 'Escape', isComposing: true });
    expect(screen.getByTestId('saved-note-input')).toBeInTheDocument();
  });
});

describe('saving an answer', () => {
  function answer(overrides: Partial<ChatTurn> = {}): ChatTurn {
    return {
      id: 'a1',
      role: 'assistant',
      content: 'Twenty days [1].',
      sources: [
        {
          source_number: 1,
          filename: 'leave.pdf',
          page: 2,
          section: 'Leave',
          chunk_id: 'c9',
          text: 'Twenty days',
          rerank_score: 0.82,
        },
      ],
      timestamp: Date.now(),
      timings: null,
      traceId: null,
      ...overrides,
    };
  }

  it('are toggled from the answer and named in its label', async () => {
    const onToggleSaved = vi.fn();
    const { rerender } = render(
      <ChatMessage turn={answer()} engineerMode={false} onToggleSaved={onToggleSaved} answerNumber={3} />,
    );
    expect(screen.getByRole('article', { name: 'Answer 3' })).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('chat-message-save'));
    expect(onToggleSaved).toHaveBeenCalledWith('a1', true);

    rerender(
      <ChatMessage
        turn={answer({ saved: true })}
        engineerMode={false}
        onToggleSaved={onToggleSaved}
        answerNumber={3}
      />,
    );
    expect(screen.getByRole('article', { name: 'Answer 3, saved' })).toBeInTheDocument();
    expect(screen.getByTestId('chat-message-save')).toHaveAttribute('aria-pressed', 'true');
  });

  it('are a filter of the conversation list, which reports its order', async () => {
    const onSwitch = vi.fn();
    const onVisibleOrder = vi.fn();
    render(
      <ConversationList
        conversations={[
          { id: 'a', title: 'Plain', updatedAt: Date.now(), turnCount: 1 },
          {
            id: 'b',
            title: 'With a saved answer',
            updatedAt: Date.now() - 1000,
            turnCount: 2,
            savedCount: 1,
            firstSavedTurnId: 't7',
          },
        ]}
        activeId="a"
        onSwitch={onSwitch}
        onRename={vi.fn()}
        onDelete={vi.fn()}
        onVisibleOrder={onVisibleOrder}
      />,
    );
    expect(onVisibleOrder).toHaveBeenLastCalledWith(['a', 'b']);
    expect(screen.getAllByTestId('conversation-group')[0]).toHaveTextContent('Today');
    await userEvent.click(screen.getByTestId('conversation-filter-saved'));
    expect(onVisibleOrder).toHaveBeenLastCalledWith(['b']);
    await userEvent.click(screen.getByText('With a saved answer'));
    expect(onSwitch).toHaveBeenCalledWith('b', 't7');
  });
});

const errorTurn = (id: string): ChatTurn => ({
  id,
  role: 'error',
  content: 'The model did not answer.',
  sources: [],
  timestamp: Date.now(),
  timings: null,
  traceId: null,
});

describe('saved answers across workspaces', () => {
  it("never flags another workspace's sources as deleted", async () => {
    const { default: SavedPanel } = await import('../../src/components/SavedPanel');
    const source = {
      source_number: 1,
      filename: 'policy.md',
      page: 1,
      section: 'Intro',
      chunk_id: 'c1',
      text: 'Alpha.',
    };
    const turn = (id: string): ChatTurn => ({
      ...errorTurn(id),
      role: 'assistant',
      content: 'Alpha [1].',
      sources: [source as ChatTurn['sources'][number]],
      saved: true,
    });
    render(
      <SavedPanel
        answers={[
          { conversationId: 'a', conversationTitle: 'Here', workspace: '', turn: turn('t1'), question: 'Q?' },
          { conversationId: 'b', conversationTitle: 'Legal', workspace: 'legal', turn: turn('t2'), question: 'Q?' },
        ]}
        onOpen={() => {}}
        onUnsave={() => {}}
        sourceChangeOf={() => 'deleted'}
        workspace=""
      />,
    );
    // Checked only for the answer from the listed workspace.
    expect(screen.getAllByText(/deleted: policy.md/)).toHaveLength(1);
  });
});
