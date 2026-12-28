import type { HistoryChoice, ServerHistory } from '../../hooks/useServerHistory';
import { formatRelativeTimeAgo } from '../../utils/relativeTime';

const CHOICES: { value: HistoryChoice; label: string }[] = [
  { value: 'all', label: 'Keep all my chats on the server too' },
  { value: 'new', label: 'Only chats started from now on' },
  { value: 'off', label: 'Keep chats in this browser only' },
];

/** Settings → Chat history: which of this browser's chats the server keeps. */
export default function ServerHistoryChoice({ history }: { history: ServerHistory }) {
  const { choice, shared, owner, syncedAt, problem, choose } = history;
  // Until the server has said whose history it is, a choice has nothing to apply to, and
  // the line above it could promise a private history that everyone sees.
  const known = shared || owner !== null;
  return (
    <div data-testid="server-history">
      <p className="settings__hint">
        {!known
          ? 'Asking the server whose chat history this is…'
          : shared
            ? 'Everyone who uses this server sees the same chat history: it has no separate keys. Anyone can read, change or delete a chat kept there.'
            : owner
              ? `Chats kept on the server open on any device that uses your key (${owner}).`
              : 'Chats kept on the server open on any device that uses your key.'}
      </p>
      {CHOICES.map(({ value, label }) => (
        <label key={value} className="settings__checkbox">
          <input
            type="radio"
            name="server-history"
            checked={choice === value}
            disabled={!known}
            onChange={() => choose(value)}
            data-testid={`server-history-${value}`}
          />
          <span>{label}</span>
        </label>
      ))}
      <p className="settings__hint" role="status">
        {problem ??
          (choice === 'off'
            ? 'Nothing is sent or fetched. Chats already on the server stay there.'
            : syncedAt !== null
              ? `Last synced ${formatRelativeTimeAgo(syncedAt)}.`
              : 'Not synced yet.')}
      </p>
    </div>
  );
}
