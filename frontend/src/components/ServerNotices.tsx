import { shortcutLabel } from '../utils/platform';
import { memo } from 'react';
import type { IndexProblem, ServiceDown } from '../hooks/useServerHealth';
import LostIndexNotice from './LostIndexNotice';
import './ServerNotices.css';

interface ServerNoticesProps {
  indexProblem: IndexProblem | null;
  /** Models that failed to load ("embedding", "reranker", "tokenizer"). */
  failedModels?: string[];
  /** Models still loading ("embedding", "reranker", "llm"). */
  warmingModels?: string[];
  /** Services the server can't reach now. */
  servicesDown?: ServiceDown[];
  /** The generation provider's name ("ollama"), for the notice. */
  llmProvider?: string;
  /** The language model Ollama is up without. */
  missingModel?: string | null;
  /** Signed in through a proxy, but not a person this server lets in. */
  notListed?: boolean;
  updatedTo: string | null;
  /** Workspaces whose index looks lost; empty without the full key, which the way back
   *  needs. */
  lostIndexes?: readonly string[];
  /** Workspaces are on: the index check covers the default workspace only. */
  workspacesEnabled?: boolean;
  onReload: () => void;
}

/** What the server reported about itself that the user has to act on. */
const MODEL_NAMES: Record<string, string> = {
  embedding: 'embedding models',
  reranker: 'reranker',
  tokenizer: 'tokenizer',
  llm: 'language model',
};

function ServerNotices({
  indexProblem,
  failedModels = [],
  warmingModels = [],
  servicesDown = [],
  llmProvider,
  missingModel,
  notListed = false,
  updatedTo,
  lostIndexes = [],
  workspacesEnabled,
  onReload,
}: ServerNoticesProps) {
  // The tokenizer loading is never worth a notice (chunking falls back meanwhile).
  const loading = warmingModels.filter((name) => name !== 'tokenizer');
  if (
    !indexProblem &&
    !updatedTo &&
    !missingModel &&
    !notListed &&
    lostIndexes.length === 0 &&
    failedModels.length === 0 &&
    loading.length === 0 &&
    servicesDown.length === 0
  ) {
    return null;
  }
  const models = failedModels.map((name) => MODEL_NAMES[name] ?? name).join(' and ');
  const loadingNames = loading.map((name) => MODEL_NAMES[name] ?? name).join(' and ');
  return (
    <div className="server-notices">
      {notListed && (
        <div className="server-notice server-notice--bad" role="alert" data-testid="not-listed">
          <p className="server-notice__title">
            You are signed in, but not on this server’s list of people.
          </p>
          <p className="server-notice__body">Ask whoever runs it to add you, then reload.</p>
        </div>
      )}
      {servicesDown.includes('qdrant') && (
        <div className="server-notice server-notice--bad" role="alert" data-testid="qdrant-down">
          <p className="server-notice__title">
            The server can’t reach its vector store (Qdrant): questions, searches and uploads
            fail until it is back.
          </p>
        </div>
      )}
      {servicesDown.includes('llm') && (
        <div className="server-notice server-notice--bad" role="alert" data-testid="llm-down">
          <p className="server-notice__title">
            The server can’t reach its language model{llmProvider ? ` (${llmProvider})` : ''}:
            answers fail, but passage search still works.
          </p>
        </div>
      )}
      {missingModel && (
        <div className="server-notice server-notice--bad" role="alert" data-testid="llm-missing">
          <p className="server-notice__title">
            Ollama has no {missingModel}: answers fail until it is downloaded.
          </p>
          <p className="server-notice__body">
            On the machine Ollama runs on: <code>ollama pull {missingModel}</code>. With Docker
            Compose’s own Ollama: <code>docker compose exec ollama ollama pull {missingModel}</code>
          </p>
        </div>
      )}
      {failedModels.length > 0 && (
        <div className="server-notice server-notice--bad" role="alert" data-testid="models-failed">
          <p className="server-notice__title">
            The server couldn’t load its {models}: questions and searches will fail.
          </p>
          <p className="server-notice__body">
            It keeps retrying in the background. If this stays, check the model settings and the
            server log.
          </p>
        </div>
      )}
      {loading.length > 0 && (
        <div className="server-notice" role="status" data-testid="models-warming">
          <p className="server-notice__title">
            The server is still loading its {loadingNames}: a question asked now waits for{' '}
            {loading.length > 1 ? 'them' : 'it'}.
          </p>
        </div>
      )}
      {indexProblem && (
        <div className="server-notice server-notice--bad" role="alert" data-testid="index-mismatch">
          <p className="server-notice__title">
            The index doesn’t match this server’s embedding setup
            {workspacesEnabled ? ' (default workspace)' : ''}: questions are refused.
          </p>
          <p className="server-notice__body">{indexProblem.detail}</p>
          {/* The server's detail already names the way out; with originals kept, this
              says where its steps are in the app. */}
          {indexProblem.originalsKept && (
            <p className="server-notice__body">
              In this app: {shortcutLabel('⌘K')} → “Download a backup of all documents”, delete every
              document, then {shortcutLabel('⌘K')} → “Restore documents from a backup”.
            </p>
          )}
        </div>
      )}
      {lostIndexes.length > 0 && (
        <LostIndexNotice reported={lostIndexes} workspacesEnabled={workspacesEnabled} />
      )}
      {updatedTo && (
        <div className="server-notice" role="status" data-testid="server-updated">
          <p className="server-notice__title">DocRAG was updated to {updatedTo}.</p>
          <button type="button" className="server-notice__action" onClick={onReload}>
            Reload
          </button>
        </div>
      )}
    </div>
  );
}

export default memo(ServerNotices);
