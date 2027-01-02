import { useEffect, useState } from 'react';
import { api, apiErrorMessage } from '../../../api/client';
import { parseWordList, wordListText } from '../../../utils/wordList';
import { useSettingsDraft } from '../drafts';

/** The workspace's word list: "PTO" means "annual leave", so a question asked with the
 *  one finds passages written with the other. */
export default function WordList({ workspace }: { workspace: string }) {
  const [text, setText] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setStatus(null);
    setText(null);
    api
      .glossary(workspace, controller.signal)
      .then((response) => {
        setText(wordListText(response.entries));
        setSaved(wordListText(response.entries));
      })
      .catch((err) => {
        if (!controller.signal.aborted) setStatus(apiErrorMessage(err, 'Could not load the word list.'));
      });
    return () => controller.abort();
  }, [workspace]);

  const save = async (): Promise<string | null> => {
    const { entries, badLine } = parseWordList(text ?? '');
    if (badLine !== null) {
      const problem = `Line ${badLine} isn’t “term = meaning”.`;
      setStatus(problem);
      return problem;
    }
    setSaving(true);
    try {
      const response = await api.putGlossary(workspace, entries);
      setText(wordListText(response.entries));
      setSaved(wordListText(response.entries));
      const count = response.entries.length;
      setStatus(
        `Saved: ${count} ${count === 1 ? 'entry' : 'entries'}.` +
          (count > 0 && response.kept === false
            ? ' The server keeps it only until it restarts (GLOSSARY_PATH isn’t set).'
            : ''),
      );
      return null;
    } catch (err) {
      const problem = apiErrorMessage(err, 'Could not save the word list.');
      setStatus(problem);
      return problem;
    } finally {
      setSaving(false);
    }
  };
  useSettingsDraft({ name: 'word list', dirty: text !== saved, save });

  if (text === null) return <p className="settings__hint">{status ?? 'Loading the word list…'}</p>;
  return (
    <section aria-label="This workspace's word list" data-testid="word-list">
      <h4 className="settings__subhead">Word list of “{workspace}”</h4>
      <p className="settings__hint">
        Words people ask with that the documents write differently, one per line: PTO = annual leave.
      </p>
      <textarea
        className="settings__word-list"
        aria-label="Word list, one “term = meaning” per line"
        rows={5}
        spellCheck={false}
        // What comes back replaces it.
        readOnly={saving}
        value={text}
        onChange={(event) => setText(event.target.value)}
        data-testid="word-list-text"
      />
      <button type="button" onClick={() => void save()} disabled={saving} data-testid="word-list-save">
        {saving ? 'Saving…' : 'Save word list'}
      </button>
      {status && (
        <p className="settings__hint" role="status">
          {status}
        </p>
      )}
    </section>
  );
}
