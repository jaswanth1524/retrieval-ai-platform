import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import ChatThread from '../../src/components/ChatThread';
import type { ChatTurn } from '../../src/components/ChatMessage';
import IconRail from '../../src/components/IconRail';
import { busyStageLabel } from '../../src/utils/stages';

const turn = (overrides: Partial<ChatTurn>): ChatTurn => ({
  id: 'q1',
  role: 'user',
  content: 'Leave?',
  sources: [],
  timestamp: 0,
  timings: null,
  traceId: null,
  ...overrides,
});

describe('pass 27: the chat', () => {
  it('animates only turns added while the conversation is open', () => {
    const shown = [turn({ id: 'q1' }), turn({ id: 'a1', role: 'assistant', content: 'Yes.' })];
    const { rerender } = render(<ChatThread turns={shown} pending={false} engineerMode={false} />);
    for (const message of screen.getAllByTestId('chat-message')) {
      expect(message).not.toHaveClass('chat-message--new');
    }
    rerender(
      <ChatThread turns={[...shown, turn({ id: 'q2', content: 'And sick leave?' })]} pending engineerMode={false} />,
    );
    const messages = screen.getAllByTestId('chat-message');
    expect(messages[2]).toHaveClass('chat-message--new');
    expect(messages[0]).not.toHaveClass('chat-message--new');
  });

  it('marks the answer streaming (its caret) only once text has come', () => {
    const asked = turn({ id: 'q1' });
    const { rerender } = render(
      <ChatThread
        turns={[asked, turn({ id: 'a1', role: 'assistant', content: '' })]}
        pending
        streamingTurnId="a1"
        engineerMode={false}
      />,
    );
    expect(screen.getAllByTestId('chat-message')[1]).not.toHaveClass('chat-message--streaming');
    rerender(
      <ChatThread
        turns={[asked, turn({ id: 'a1', role: 'assistant', content: 'Staff take' })]}
        pending
        streamingTurnId="a1"
        engineerMode={false}
      />,
    );
    expect(screen.getAllByTestId('chat-message')[1]).toHaveClass('chat-message--streaming');
  });

  it('announces the server-busy countdown once, not every second', () => {
    const asked = [turn({ id: 'q1' })];
    const { rerender } = render(
      <ChatThread turns={asked} pending stage={busyStageLabel(12)} engineerMode={false} />,
    );
    const said = screen.getByTestId('chat-status').textContent;
    expect(said).toBe('Server busy, asking again shortly.');
    rerender(<ChatThread turns={asked} pending stage={busyStageLabel(11)} engineerMode={false} />);
    expect(screen.getByTestId('chat-status').textContent).toBe(said);
  });

  it('says it once for a Continue too, whose answer already has text', () => {
    const cut = [turn({ id: 'q1' }), turn({ id: 'a1', role: 'assistant', content: 'Staff take' })];
    const { rerender } = render(
      <ChatThread turns={cut} pending streamingTurnId="a1" stage={busyStageLabel(9)} engineerMode={false} />,
    );
    expect(screen.getByTestId('chat-status').textContent).toBe('Server busy, asking again shortly.');
    rerender(
      <ChatThread turns={cut} pending streamingTurnId="a1" stage={busyStageLabel(8)} engineerMode={false} />,
    );
    expect(screen.getByTestId('chat-status').textContent).toBe('Server busy, asking again shortly.');
  });
});

describe('pass 27: the rail', () => {
  it('draws each entry with an icon of its own, named for screen readers by its label', () => {
    render(
      <IconRail active="chat" onSelect={() => {}} theme="dark" onToggleTheme={() => {}} onOpenSettings={() => {}} />,
    );
    const saved = screen.getByTestId('rail-saved');
    const feedback = screen.getByTestId('rail-feedback');
    expect(saved).toHaveAccessibleName('Saved answers');
    expect(saved.querySelector('svg')?.dataset.icon).toBe('saved');
    expect(feedback.querySelector('svg')?.dataset.icon).toBe('feedback');
  });
});
