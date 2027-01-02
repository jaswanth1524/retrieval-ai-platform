import { useId, useState } from 'react';
import { apiErrorMessage } from '../api/client';
import { useKeptDraft } from '../hooks/useKeptDraft';
import './AddAnswerForm.css';

interface AddAnswerFormProps {
  /** The question the documents didn't answer, as it is worth keeping (a follow-up's
   *  rewritten form). */
  question: string;
  workspace?: string;
  /** Adds it to the documents; resolves with the new document's name once indexed. */
  onAdd: (question: string, answer: string) => Promise<string>;
  onAskAgain?: () => void;
  /** Asking has to wait (another answer is being written). */
  busy?: boolean;
  onClose: () => void;
}

/** Write the answer the documents lack: it becomes a small document of its own, found and
 *  cited like any other. */
export default function AddAnswerForm({
  question,
  workspace,
  onAdd,
  onAskAgain,
  busy = false,
  onClose,
}: AddAnswerFormProps) {
  const id = useId();
  const [asked, setAsked] = useState(question);
  const [answer, setAnswer] = useKeptDraft(`answer\n${workspace ?? ''}\n${question}`);
  const [adding, setAdding] = useState(false);
  const [added, setAdded] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const add = async () => {
    if (adding || !asked.trim() || !answer.trim()) return;
    setAdding(true);
    setError(null);
    try {
      setAdded(await onAdd(asked, answer));
      setAnswer('');
    } catch (err) {
      setError(
        err instanceof Error && err.name === 'Error'
          ? err.message
          : apiErrorMessage(err, 'It could not be added.'),
      );
    } finally {
      setAdding(false);
    }
  };

  if (added !== null) {
    return (
      <div className="add-answer" data-testid="add-answer-done">
        <p role="status">
          Added as <span className="mono">{added}</span>.
        </p>
        <div className="add-answer__actions">
          {onAskAgain && (
            <button
              type="button"
              className="add-answer__button"
              onClick={() => !busy && onAskAgain()}
              aria-disabled={busy || undefined}
              // The button that had the focus is gone.
              autoFocus
              data-testid="add-answer-ask"
            >
              Ask again
            </button>
          )}
          <button type="button" className="add-answer__button" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    );
  }
  return (
    <form
      className="add-answer"
      data-testid="add-answer"
      onSubmit={(event) => {
        event.preventDefault();
        void add();
      }}
      onKeyDown={(event) => {
        // Closes this only; what is typed is kept.
        if (event.key !== 'Escape' || adding) return;
        event.stopPropagation();
        onClose();
      }}
    >
      <label htmlFor={`${id}-question`}>Question</label>
      <input
        id={`${id}-question`}
        type="text"
        value={asked}
        onChange={(event) => setAsked(event.target.value)}
        readOnly={adding}
        maxLength={2000}
        dir="auto"
        data-testid="add-answer-question"
      />
      <label htmlFor={`${id}-answer`}>Answer</label>
      <textarea
        id={`${id}-answer`}
        value={answer}
        onChange={(event) => setAnswer(event.target.value)}
        readOnly={adding}
        rows={4}
        maxLength={20000}
        dir="auto"
        autoFocus
        data-testid="add-answer-text"
      />
      <p>Saved as a document of its own, tagged “note”, that answers can cite. Delete it like any other.</p>
      {error && <p role="alert">{error}</p>}
      <div className="add-answer__actions">
        <button
          type="submit"
          className="add-answer__button"
          disabled={!asked.trim() || !answer.trim()}
          aria-disabled={adding || undefined}
          data-testid="add-answer-save"
        >
          {adding ? 'Adding…' : 'Add to the documents'}
        </button>
        <button type="button" className="add-answer__button" onClick={onClose} disabled={adding}>
          Cancel
        </button>
      </div>
    </form>
  );
}
