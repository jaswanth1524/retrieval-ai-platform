import { useState } from 'react';
import { isImeComposing } from '../../utils/keyboard';
import { extensionOf } from './cardHelpers';

interface RenameFormProps {
  filename: string;
  disabled?: boolean;
  onRename: (filename: string, newName: string) => void;
  /** The card puts focus back on what opened this. */
  onClose: () => void;
}

const suffixOf = (name: string) => /\.[^./]+$/.exec(name)?.[0].toLowerCase() ?? '';

/** Another name (and folder) for a document. It is indexed again under it, followed
 *  like an upload; the server says when a name can't be taken. */
export default function RenameForm({ filename, disabled, onRename, onClose }: RenameFormProps) {
  const [draft, setDraft] = useState(filename);
  const wanted = draft.trim();
  const problem =
    suffixOf(wanted) === suffixOf(filename) ? null : `The name must end in ${suffixOf(filename) || extensionOf(filename)}.`;
  const blocked = disabled || !wanted || wanted === filename || problem !== null;
  const submit = () => {
    if (blocked) return;
    onRename(filename, wanted);
    onClose();
  };
  return (
    <div className="corpus-panel__tags-edit">
      <input
        type="text"
        className="corpus-panel__tags-input"
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (isImeComposing(event)) return;
          if (event.key === 'Enter') {
            event.preventDefault();
            submit();
          } else if (event.key === 'Escape') {
            // Closes this only, not the drawer the panel may sit in.
            event.stopPropagation();
            onClose();
          }
        }}
        // The name without its file type, which stays: what is usually typed over.
        onFocus={(event) =>
          event.target.setSelectionRange(
            filename.lastIndexOf('/') + 1,
            filename.length - suffixOf(filename).length,
          )
        }
        aria-label={`New name for ${filename}`}
        aria-invalid={problem !== null || undefined}
        maxLength={1024}
        autoFocus
        data-testid="corpus-rename-input"
      />
      <div className="corpus-panel__tags-actions">
        <button
          type="button"
          className="corpus-panel__tags-button"
          onClick={submit}
          disabled={blocked}
          data-testid="corpus-rename-save"
        >
          Rename
        </button>
        <button type="button" className="corpus-panel__tags-button" onClick={onClose}>
          Cancel
        </button>
      </div>
      <span role="status">
        {problem ?? 'Indexed again under the new name. Earlier answers keep citing the old one.'}
      </span>
    </div>
  );
}
