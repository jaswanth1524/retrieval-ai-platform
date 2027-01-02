import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError } from '../../src/api/errors';

const api = vi.hoisted(() => ({ addNewDocument: vi.fn(), pollDocumentJob: vi.fn() }));
vi.mock('../../src/api/client', async (original) => ({
  ...(await original<typeof import('../../src/api/client')>()),
  api,
}));

import AddAnswerForm from '../../src/components/AddAnswerForm';
import { addAnswerNote, noteText } from '../../src/utils/answerNote';

beforeEach(() => {
  vi.clearAllMocks();
  api.addNewDocument.mockImplementation((name: string) =>
    Promise.resolve({ job_id: 'j', filename: name, state: 'queued' }),
  );
  api.pollDocumentJob.mockResolvedValue({ state: 'done', result: null });
});

describe('the document an answer becomes', () => {
  it('has the question as its heading, and says it was added by hand', () => {
    expect(noteText(' Who approves\ntravel? ', ' Dana does.\n', new Date(2026, 11, 3))).toBe(
      '# Who approves travel?\n\nDana does.\n\nThis answer was added by hand on 2026-12-03.\n',
    );
    const long = 'why '.repeat(80).trim();
    expect(noteText(long, 'x', new Date(2026, 0, 1))).toMatch(/^# Answer\n\nwhy why/);
  });

  it('is named after the question, in any alphabet', async () => {
    for (const [question, name] of [
      ['Who approves travel?', 'answers/who-approves-travel.md'],
      ['Кто утверждает поездки?', 'answers/кто-утверждает-поездки.md'],
      ['../../etc?', 'answers/etc.md'],
      ['?!', 'answers/note.md'],
      ['出'.repeat(90), `answers/${'出'.repeat(60)}.md`],
    ]) {
      expect(await addAnswerNote(question, 'x', 'hr')).toBe(name);
    }
    expect(api.addNewDocument).toHaveBeenLastCalledWith(expect.any(String), expect.any(String), ['note'], 'hr');
  });

  it('never replaces an earlier note of the same question', async () => {
    api.addNewDocument.mockRejectedValueOnce(
      new ApiClientError("'answers/a.md' is already indexed; nothing was changed.", 409),
    );
    expect(await addAnswerNote('a', 'x', '')).toBe('answers/a-2.md');
  });

  it('says why it was not added', async () => {
    api.addNewDocument.mockRejectedValueOnce(new ApiClientError('Embedding model mismatch.', 409));
    await expect(addAnswerNote('a', 'x', '')).rejects.toThrow('mismatch');
    api.pollDocumentJob.mockResolvedValueOnce({ state: 'failed', error: 'Qdrant is away.' });
    await expect(addAnswerNote('a', 'x', '')).rejects.toThrow('Qdrant is away.');
  });
});

describe('writing the answer', () => {
  it('adds it, then offers to ask again', async () => {
    const onAdd = vi.fn().mockResolvedValue('answers/a.md');
    const onAskAgain = vi.fn();
    render(<AddAnswerForm question="A?" onAdd={onAdd} onAskAgain={onAskAgain} onClose={vi.fn()} />);
    expect(screen.getByTestId<HTMLButtonElement>('add-answer-save').disabled).toBe(true);
    fireEvent.change(screen.getByTestId('add-answer-text'), { target: { value: 'B.' } });
    fireEvent.click(screen.getByTestId('add-answer-save'));
    const again = await screen.findByTestId('add-answer-ask');
    expect(onAdd).toHaveBeenCalledWith('A?', 'B.');
    expect(again).toHaveFocus();
    fireEvent.click(again);
    expect(onAskAgain).toHaveBeenCalledTimes(1);
  });

  it('keeps what was typed when it fails or is closed', async () => {
    const onAdd = vi.fn().mockRejectedValue(new Error('Qdrant is away.'));
    const form = () => <AddAnswerForm question="Kept?" onAdd={onAdd} onClose={vi.fn()} />;
    const { unmount } = render(form());
    fireEvent.change(screen.getByTestId('add-answer-text'), { target: { value: 'Long text.' } });
    await act(async () => fireEvent.click(screen.getByTestId('add-answer-save')));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Qdrant is away.'));
    unmount();
    render(form());
    expect(screen.getByTestId('add-answer-text')).toHaveValue('Long text.');
  });
});
