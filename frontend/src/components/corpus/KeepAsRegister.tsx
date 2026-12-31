import { useState } from 'react';
import { api, apiErrorMessage } from '../../api/client';
import { MAX_TAG_LENGTH } from '../../utils/tags';

interface KeepAsRegisterProps {
  extractionId: string;
  workspace?: string;
  onKept: (registerId: string) => void;
}

type Scope = 'these' | 'tag' | 'all';

/** "Keep as a register": a finished extraction's table saved on the server, which reads
 *  the documents it covers again as they change. More than the extraction's own is a
 *  choice of its own: each document costs model calls. */
export default function KeepAsRegister({ extractionId, workspace, onKept }: KeepAsRegisterProps) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [scope, setScope] = useState<Scope>('these');
  const [tag, setTag] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} data-testid="register-keep">
        Keep as a register…
      </button>
    );
  }
  const ready = name.trim() !== '' && (scope !== 'tag' || tag.trim() !== '');
  const keep = async () => {
    setBusy(true);
    setError(null);
    try {
      const made = await api.createRegister(
        {
          name: name.trim(),
          extraction_id: extractionId,
          ...(scope === 'tag' ? { tags: [tag.trim()] } : {}),
          ...(scope === 'all' ? { all_documents: true } : {}),
        },
        workspace,
      );
      onKept(made.id);
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not keep it as a register.'));
      setBusy(false);
    }
  };
  return (
    <form
      className="extraction-dialog__lists"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready && !busy) void keep();
      }}
    >
      <input
        type="text"
        value={name}
        onChange={(event) => setName(event.target.value)}
        placeholder="Name of the register"
        aria-label="Name of the register"
        maxLength={100}
        autoFocus
        data-testid="register-name"
      />
      <select
        value={scope}
        onChange={(event) => setScope(event.target.value as Scope)}
        aria-label="Documents it covers"
        data-testid="register-scope"
      >
        <option value="these">These documents</option>
        <option value="tag">Every document with a tag</option>
        <option value="all">Every document here</option>
      </select>
      {scope === 'tag' && (
        <input
          type="text"
          value={tag}
          onChange={(event) => setTag(event.target.value)}
          placeholder="Tag"
          aria-label="Tag"
          maxLength={MAX_TAG_LENGTH}
          data-testid="register-tag"
        />
      )}
      <button type="submit" disabled={!ready || busy} data-testid="register-create">
        Keep
      </button>
      <p className="verify-dialog__hint">
        The server reads a document again when it changes
        {scope === 'these' ? '' : ', and each new one'}: one model call each, a few for a long one.
      </p>
      {error && (
        <p className="verify-dialog__error" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}
