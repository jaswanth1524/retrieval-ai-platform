import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import { loadMarkdown } from '../../src/components/markdownLoader';
import AnswerVersions from '../../src/components/chat/AnswerVersions';

afterEach(() => localStorage.clear());

describe('answer versions', () => {
  it('compares word by word while side by side, each column marking its own changes', async () => {
    render(
      <AnswerVersions
        versions={[{ content: 'Leave is ten days.', sources: [], timestamp: 1 }]}
        components={{}}
        current="Leave is twelve days."
      />,
    );
    await userEvent.click(screen.getByTestId('answer-versions-open'));
    await userEvent.click(screen.getByTestId('answer-version-side-by-side'));
    await userEvent.click(screen.getByTestId('answer-version-compare'));
    const before = screen.getByTestId('answer-version-diff-before');
    const after = screen.getByTestId('answer-version-diff-after');
    expect(before.querySelector('del')).toHaveTextContent('ten');
    expect(before.querySelector('ins')).toBeNull();
    expect(after.querySelector('ins')).toHaveTextContent('twelve');
    expect(after.querySelector('del')).toBeNull();
    // Back to one at a time, the comparison stays on.
    await userEvent.click(screen.getByTestId('answer-version-side-by-side'));
    expect(screen.getByTestId('answer-version-diff')).toBeInTheDocument();
  });
});

describe('asking another model', () => {
  it('offers the other usable providers in Reformat and passes the model on', async () => {
    const { vi } = await import('vitest');
    const { default: ReformatMenu } = await import('../../src/components/chat/ReformatMenu');
    const { otherUsableProviders } = await import('../../src/utils/providers');
    const config = {
      ollama_available: true,
      openai_available: true,
      llm_model: 'qwen2.5',
      openai_model: 'gpt-4o-mini',
    } as never;
    const others = otherUsableProviders('ollama', config);
    expect(others).toEqual([{ id: 'openai', label: 'gpt-4o-mini' }]);
    const onReformat = vi.fn();
    render(<ReformatMenu onReformat={onReformat} providers={others} />);
    await userEvent.click(screen.getByTestId('chat-message-reformat'));
    await userEvent.click(screen.getByTestId('chat-message-ask-openai'));
    expect(onReformat).toHaveBeenCalledWith({ provider: 'openai', modelLabel: 'gpt-4o-mini' });
  });

  it('shows an earlier version next to the current answer', async () => {
    const { default: AnswerVersions } = await import('../../src/components/chat/AnswerVersions');
    render(
      <AnswerVersions
        versions={[{ content: 'Old answer.', sources: [], timestamp: 1, model: 'qwen2.5' }]}
        components={{}}
        current="New answer."
      />,
    );
    await userEvent.click(screen.getByTestId('answer-versions-open'));
    await userEvent.click(screen.getByTestId('answer-version-side-by-side'));
    const side = screen.getByTestId('answer-version-side');
    expect(side).toHaveTextContent('This version · qwen2.5');
    expect(side).toHaveTextContent('The current answer');
  });
});

const answer = (extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id: 'a1',
  role: 'assistant',
  content: 'Ten days [1].',
  sources: [{ source_number: 1, filename: 'a.md', page: 1, section: 'S', chunk_id: 'c1', text: '' }],
  timestamp: Date.now(),
  timings: null,
  traceId: null,
  ...extra,
});

describe('earlier and reshaped answers', () => {
  it('earlier answers are stepped through under the current one', async () => {
    await loadMarkdown();
    render(
      <ChatMessage
        turn={answer({
          versions: [
            { content: 'Older one.', sources: [], timestamp: 1 },
            { content: 'Newer one.', sources: [], timestamp: 2 },
          ],
        })}
        engineerMode={false}
      />,
    );
    await userEvent.click(screen.getByTestId('answer-versions-open'));
    expect(screen.getByTestId('answer-versions-position')).toHaveTextContent('2/2');
    expect(screen.getByTestId('answer-version-content')).toHaveTextContent('Newer one.');
    await userEvent.click(screen.getByRole('button', { name: 'Older answer' }));
    expect(screen.getByTestId('answer-version-content')).toHaveTextContent('Older one.');
  });

  it('Reformat asks again in the chosen shape or language, replacing this answer', async () => {
    const onReformat = vi.fn();
    render(
      <ChatMessage
        turn={answer()}
        engineerMode={false}
        regenerateQuestion="How long?"
        onRetry={vi.fn()}
        onReformat={onReformat}
      />,
    );
    await userEvent.click(screen.getByTestId('chat-message-reformat'));
    await userEvent.click(screen.getByTestId('chat-message-reformat-table'));
    expect(onReformat).toHaveBeenCalledWith('How long?', undefined, { answerFormat: 'table' }, 'a1');

    await userEvent.click(screen.getByTestId('chat-message-reformat'));
    await userEvent.type(screen.getByTestId('chat-message-reformat-language'), 'German{Enter}');
    expect(onReformat).toHaveBeenLastCalledWith('How long?', undefined, { answerLanguage: 'German' }, 'a1');
  });
});
