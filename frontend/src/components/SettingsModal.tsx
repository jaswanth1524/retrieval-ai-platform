import { useRef, useState } from 'react';
import { ApiClientError, api, apiErrorMessage, getApiKey, setApiKey } from '../api/client';
import { setSingleKeyShortcuts, singleKeyShortcutsOn } from '../utils/shortcuts';
import type {
  DocumentJobAcceptedResponse,
  PublicConfigResponse,
  QuestionOverrides,
  ReadinessResponse,
} from '../api/types';
import { useApiKeyVersion } from '../hooks/useApiKeyVersion';
import { useDialog } from '../hooks/useDialog';
import type { ServerHistory } from '../hooks/useServerHistory';
import { describeKey } from '../utils/keyAccess';
import { formatRelativeTime } from '../utils/relativeTime';
import { notificationsSupported } from '../hooks/useBackgroundNotice';
import './SettingsModal.css';
import AdminTools from './settings/AdminTools';
import ConfirmInline from './ConfirmInline';
import { type SettingsDraft, SettingsDrafts } from './settings/drafts';
import ServerHistoryChoice from './settings/ServerHistoryChoice';
import { shortcutLabel } from '../utils/platform';
import ScheduledQuestions, { type ScheduleDraft } from './settings/ScheduledQuestions';
import SharedLinks from './settings/SharedLinks';
import { ANSWER_FORMATS, EMPTY_OVERRIDES, isAnswerFormat, isAnswerLanguage } from '../utils/overrides';
import Icon from './Icon';

const FORMAT_LABELS: Record<string, string> = {
  default: 'prose',
  bullets: 'bullet points',
  table: 'a table where it fits',
  brief: 'brief (two or three sentences)',
};

interface SettingsModalProps {
  config: PublicConfigResponse;
  overrides: QuestionOverrides;
  onOverridesChange: (value: QuestionOverrides) => void;
  onClose: () => void;
  onSaved: () => void;
  disabled?: boolean;
  /** Show a system notification when an answer finishes in a background tab. */
  notifyOnAnswer?: boolean;
  onNotifyOnAnswerChange?: (value: boolean) => void;
  /** The server's DocRAG version (/health); null when it doesn't say. */
  serverVersion?: string | null;
  /** The server's last readiness report (/health/ready); null until one arrived. */
  readiness?: ReadinessResponse | null;
  /** The full key: workspace settings, cached answers, backups, consistency. */
  showAdmin?: boolean;
  /** A backup was restored: the corpus listing should be read again. */
  onRestored?: (jobs: DocumentJobAcceptedResponse[]) => void;
  /** The saved key's name (API_KEYS_FILE) and the workspaces it may use (null: all). */
  keyName?: string | null;
  keyWorkspaces?: string[] | null;
  /** This browser's chats and the server's copy of them (CHAT_HISTORY_ENABLED). */
  serverHistory?: ServerHistory;
  /** Opened from an answer's "Ask this on a schedule": what the form starts with. */
  scheduleFrom?: ScheduleDraft | null;
}

const SYSTEM_FIELDS: Array<[label: string, key: keyof PublicConfigResponse]> = [
  ['Qdrant collection', 'qdrant_collection'],
  ['Dense embedding model', 'dense_embedding_model'],
  ['Sparse embedding model', 'sparse_embedding_model'],
  ['Reranker model', 'reranker_model'],
  ['Embedding model tag', 'embedding_model_tag'],
  ['RRF k', 'rrf_k'],
  ['Fused top N', 'fused_top_n'],
  ['Min rerank score', 'rerank_min_score'],
  ['Dense retrieval limit', 'dense_retrieval_limit'],
  ['Sparse retrieval limit', 'sparse_retrieval_limit'],
];

interface SliderRowProps {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  format: (value: number) => string;
  onChange: (value: number) => void;
  disabled?: boolean;
  testId: string;
}

function SliderRow({
  label,
  value,
  min,
  max,
  step,
  format,
  onChange,
  disabled,
  testId,
}: SliderRowProps) {
  return (
    <label className="settings__slider-row">
      <span className="settings__slider-label">{label}</span>
      <input
        type="range"
        className="settings__slider"
        min={min}
        max={max}
        step={step}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(Number(event.target.value))}
        data-testid={testId}
      />
      <span className="settings__slider-value mono">{format(value)}</span>
    </label>
  );
}

function SettingsModal({
  config,
  overrides,
  onOverridesChange,
  onClose,
  onSaved,
  disabled,
  notifyOnAnswer = false,
  onNotifyOnAnswerChange,
  serverVersion = null,
  readiness = null,
  showAdmin = false,
  onRestored,
  keyName = null,
  keyWorkspaces = null,
  serverHistory,
  scheduleFrom,
}: SettingsModalProps) {
  // The word list and the workspace's settings: saved on the server, by Save as well as
  // by their own buttons.
  const [drafts] = useState(() => new Map<string, SettingsDraft>());
  const unsaved = () => [...drafts.values()].filter((draft) => draft.dirty);
  const [discarding, setDiscarding] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // Closed while a save was under way: what comes of it changes nothing here.
  const closedRef = useRef(false);
  const close = () => {
    closedRef.current = true;
    onClose();
  };
  const requestClose = () => {
    const names = unsaved().map((draft) => draft.name);
    if (names.length === 0) close();
    else {
      const verb = names.length > 1 || names[0].endsWith('s') ? 'aren’t' : 'isn’t';
      setDiscarding(`The ${names.join(' and the ')} ${verb} saved. Close anyway?`);
    }
  };
  const dialogRef = useDialog(true, requestClose);
  // Once opened it stays, folded away or not: folding it dropped what was typed there.
  const [adminOpen, setAdminOpen] = useState(false);
  // Null until it is typed in: a key set in another tab meanwhile is shown, and Save
  // doesn't put the old one back.
  const [typedKey, setApiKeyDraft] = useState<string | null>(null);
  useApiKeyVersion();
  const apiKeyDraft = typedKey ?? getApiKey();
  // Staged like the API key: sliders only touch this draft, never onOverridesChange
  // directly, so a drag doesn't localStorage-write on every tick and Cancel (unmount,
  // since the modal is only ever conditionally rendered) discards it for free.
  const [draftOverrides, setDraftOverrides] = useState(overrides);
  const [languageDraft, setLanguageDraft] = useState(overrides.answerLanguage ?? '');
  const [notifyDraft, setNotifyDraft] = useState(notifyOnAnswer);
  const [notifyBlocked, setNotifyBlocked] = useState(false);
  const [singleKeysDraft, setSingleKeysDraft] = useState(singleKeyShortcutsOn);
  const [keyTest, setKeyTest] = useState<string | null>(null);
  // Only the latest test's verdict is shown: an earlier key's answer arriving last said
  // "refused" under the key typed since.
  const keyTestRef = useRef(0);
  const testKey = () => {
    const run = ++keyTestRef.current;
    const shown = (verdict: string) => run === keyTestRef.current && setKeyTest(verdict);
    setKeyTest('Checking…');
    api
      .accessWithKey(apiKeyDraft.trim())
      .then((answer) => shown(describeKey(answer)))
      .catch((err) =>
        shown(
          err instanceof ApiClientError && err.statusCode === 401
            ? 'The server refused this key.'
            : apiErrorMessage(err, 'Could not reach the server.'),
        ),
      );
  };

  const rerankTopK = draftOverrides.rerankTopK ?? config.rerank_top_k;
  const maxContextChunks = draftOverrides.maxContextChunks ?? config.max_context_chunks;
  const llmTemperature = draftOverrides.llmTemperature ?? config.llm_temperature;
  // An explicit rerank top K caps the context slider: more context chunks than reranked
  // ones is a request the server refuses.
  const contextMax =
    draftOverrides.rerankTopK !== null
      ? Math.min(config.max_context_chunks_limit, draftOverrides.rerankTopK)
      : config.max_context_chunks_limit;

  const save = async () => {
    if (saving) return;
    setDiscarding(null);
    setProblem(null);
    const parts = unsaved();
    if (parts.length > 0) {
      // First, with the key that read them; the rest only once these are saved.
      setSaving(true);
      const problems = await Promise.all(
        parts.map(async (part) => {
          const reason = await part.save();
          const verb = part.name.endsWith('s') ? 'weren’t' : 'wasn’t';
          return reason === null ? null : `The ${part.name} ${verb} saved: ${reason}`;
        }),
      );
      if (closedRef.current) return;
      setSaving(false);
      const failed = problems.filter((each) => each !== null);
      if (failed.length > 0) {
        setProblem(failed.join(' '));
        return;
      }
    }
    onOverridesChange(draftOverrides);
    // Only a changed key: setting it forgets every listing's ETag and the cached traces.
    if (apiKeyDraft.trim() !== getApiKey()) setApiKey(apiKeyDraft.trim());
    setSingleKeyShortcuts(singleKeysDraft);
    onNotifyOnAnswerChange?.(notifyDraft);
    onSaved();
    close();
  };

  return (
    <div
      className="settings__backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) requestClose();
      }}
      data-testid="settings-backdrop"
    >
      <div
        className="settings"
        role="dialog"
        aria-modal="true"
        aria-label="Settings"
        ref={dialogRef}
        data-testid="settings-modal"
      >
        <header className="settings__header">
          <h2 className="settings__title">Settings</h2>
          <button
            type="button"
            className="settings__close"
            onClick={requestClose}
            aria-label="Close settings"
            data-testid="settings-close"
          >
            <Icon name="close" size={14} />
          </button>
        </header>

        <div className="settings__body">
          <section className="settings__section">
            <h3 className="settings__section-title mono">Model</h3>
            <div className="settings__provider-cards">
              <div
                className={`settings__provider${config.ollama_available ? '' : ' settings__provider--off'}`}
              >
                <span className="settings__provider-name">Ollama</span>
                <span className="settings__provider-model mono">{config.llm_model}</span>
                <span className="settings__provider-status mono">
                  {config.ollama_available ? 'reachable' : 'unreachable'}
                </span>
              </div>
              <div
                className={`settings__provider${config.openai_available ? '' : ' settings__provider--off'}`}
              >
                <span className="settings__provider-name">OpenAI</span>
                <span className="settings__provider-model mono">{config.openai_model}</span>
                <span className="settings__provider-status mono">
                  {config.openai_available ? 'key configured' : 'no key'}
                </span>
              </div>
              {config.openai_compatible_available && (
                <div className="settings__provider" data-testid="settings-provider-openai-compatible">
                  <span className="settings__provider-name">OpenAI-compatible</span>
                  <span className="settings__provider-model mono">
                    {config.openai_compatible_model}
                  </span>
                  <span className="settings__provider-status mono">configured</span>
                </div>
              )}
              {config.anthropic_available && (
                <div className="settings__provider" data-testid="settings-provider-anthropic">
                  <span className="settings__provider-name">Anthropic</span>
                  <span className="settings__provider-model mono">{config.anthropic_model}</span>
                  <span className="settings__provider-status mono">key configured</span>
                </div>
              )}
            </div>
          </section>

          <section className="settings__section">
            <h3 className="settings__section-title mono">Retrieval</h3>
            {/* Bounds come from the server's own limits, never hardcoded — a slider
                that can reach a value the backend rejects is a 400 waiting to happen,
                and rerank_top_k_limit in particular is capped by the live fused_top_n. */}
            <SliderRow
              label="Rerank top K"
              value={rerankTopK}
              min={1}
              max={config.rerank_top_k_limit}
              step={1}
              format={String}
              disabled={disabled}
              testId="settings-rerank-top-k"
              onChange={(value) =>
                // With both set, the server refuses more context chunks than reranked
                // ones (422 on every question): lowering rerank lowers context with it.
                setDraftOverrides({
                  ...draftOverrides,
                  rerankTopK: value,
                  maxContextChunks:
                    draftOverrides.maxContextChunks !== null && draftOverrides.maxContextChunks > value
                      ? value
                      : draftOverrides.maxContextChunks,
                })
              }
            />
            <SliderRow
              label="Context chunks"
              value={contextMax < maxContextChunks ? contextMax : maxContextChunks}
              min={1}
              max={contextMax}
              step={1}
              format={String}
              disabled={disabled}
              testId="settings-max-context-chunks"
              onChange={(value) =>
                setDraftOverrides({ ...draftOverrides, maxContextChunks: value })
              }
            />
            <SliderRow
              label="Temperature"
              value={llmTemperature}
              min={0}
              max={config.llm_temperature_max}
              step={0.1}
              format={(value) => value.toFixed(1)}
              disabled={disabled}
              testId="settings-temperature"
              onChange={(value) =>
                // Guard against binary float drift across repeated drags.
                setDraftOverrides({
                  ...draftOverrides,
                  llmTemperature: Math.round(value * 10) / 10,
                })
              }
            />
            <button
              type="button"
              className="settings__reset"
              onClick={() => {
                setDraftOverrides(EMPTY_OVERRIDES);
                setLanguageDraft('');
              }}
              disabled={disabled}
              data-testid="settings-reset"
            >
              Reset to server defaults
            </button>
          </section>

          <section className="settings__section">
            <h3 className="settings__section-title mono">Answers</h3>
            <label className="settings__field-label" htmlFor="settings-answer-format">
              Layout
            </label>
            <select
              id="settings-answer-format"
              className="settings__input"
              value={draftOverrides.answerFormat ?? ''}
              onChange={(event) =>
                setDraftOverrides({
                  ...draftOverrides,
                  answerFormat: isAnswerFormat(event.target.value) ? event.target.value : null,
                })
              }
              disabled={disabled}
              data-testid="settings-answer-format"
            >
              <option value="">Server default ({FORMAT_LABELS[config.answer_format ?? 'default'] ?? 'prose'})</option>
              {ANSWER_FORMATS.map((format) => (
                <option key={format} value={format}>
                  {FORMAT_LABELS[format]}
                </option>
              ))}
            </select>
            <label className="settings__field-label" htmlFor="settings-answer-language">
              Language
            </label>
            <input
              id="settings-answer-language"
              className="settings__input"
              value={languageDraft}
              onChange={(event) => {
                const value = event.target.value;
                setLanguageDraft(value);
                setDraftOverrides({
                  ...draftOverrides,
                  answerLanguage: isAnswerLanguage(value) ? value.trim() : null,
                });
              }}
              placeholder={config.answer_language || 'the model’s choice'}
              disabled={disabled}
              data-testid="settings-answer-language"
            />
            <p className="settings__hint">
              {languageDraft.trim() && !isAnswerLanguage(languageDraft)
                ? 'A language name (“German”), or “match” to answer in the question’s language.'
                : 'A language name, or “match” for the question’s own. Empty uses the server’s setting.'}
            </p>
            <label className="settings__checkbox">
              <input
                type="checkbox"
                checked={Boolean(draftOverrides.passagesOnly)}
                onChange={(event) =>
                  setDraftOverrides({ ...draftOverrides, passagesOnly: event.target.checked })
                }
                disabled={disabled}
                data-testid="settings-passages-only"
              />
              Matched passages only
            </label>
            <p className="settings__hint">
              Leave out the text around each matched passage: stricter, for checking exactly
              what a passage says.
            </p>
            <label className="settings__checkbox">
              <input
                type="checkbox"
                checked={Boolean(draftOverrides.strongMatchesOnly)}
                onChange={(event) =>
                  setDraftOverrides({ ...draftOverrides, strongMatchesOnly: event.target.checked })
                }
                disabled={disabled}
                data-testid="settings-strong-only"
              />
              Strong matches only
            </label>
            <p className="settings__hint">
              Say “not found” rather than answer from passages that only match weakly.
            </p>
          </section>

          <section className="settings__section">
            <h3 className="settings__section-title mono">Access</h3>
            {/* Not in the design, but not prototype UI either: a deployment with
                API_KEY set is unusable from the browser without this field, and every
                /documents call 401s until it is filled in. */}
            <label className="settings__field-label" htmlFor="settings-api-key">
              API key
            </label>
            <input
              id="settings-api-key"
              type="password"
              // Not a login: a browser offering to save it, or filling in a site password,
              // put the key in its password manager or another secret in the header.
              autoComplete="off"
              className="settings__input"
              value={apiKeyDraft}
              onChange={(event) => {
                setApiKeyDraft(event.target.value);
                // The verdict was for the key as it was.
                keyTestRef.current += 1;
                setKeyTest(null);
              }}
              placeholder="X-API-Key"
              data-testid="settings-api-key"
            />
            <p className="settings__hint">
              Only needed when the server has <code>API_KEY</code> set. Stored in this browser.
            </p>
            {keyName && keyName !== 'full' && keyName !== 'read' && (
              <p className="settings__hint" data-testid="settings-key-name">
                Using the key named <strong>{keyName}</strong>
                {keyWorkspaces ? ` (${keyWorkspaces.join(', ')} only)` : ''}.
              </p>
            )}
            <button type="button" onClick={testKey} data-testid="settings-test-key">
              Test key
            </button>
            {keyTest && (
              <p className="settings__hint" role="status" data-testid="settings-key-test">
                {keyTest}
              </p>
            )}
          </section>

          {config.chat_history_enabled && serverHistory && (
            <section className="settings__section">
              <h3 className="settings__section-title mono">Chat history</h3>
              <ServerHistoryChoice history={serverHistory} />
            </section>
          )}

          {config.scheduled_questions_enabled && (
            <section className="settings__section">
              <h3 className="settings__section-title mono">Scheduled questions</h3>
              <ScheduledQuestions from={scheduleFrom} />
            </section>
          )}

          {config.shares_enabled && (
            <section className="settings__section">
              <h3 className="settings__section-title mono">Shared links</h3>
              <SharedLinks />
            </section>
          )}

          <section className="settings__section">
            <h3 className="settings__section-title mono">Keyboard</h3>
            <label className="settings__checkbox">
              <input
                type="checkbox"
                checked={singleKeysDraft}
                onChange={(event) => setSingleKeysDraft(event.target.checked)}
                data-testid="settings-single-keys"
              />
              Single-key shortcuts (/ ? [ ] j k 1-9)
            </label>
            <p className="settings__hint">
              Off if speech input or a switch sets them off by accident; {shortcutLabel('⌘K')} and
              the others like it stay.
            </p>
          </section>

          {onNotifyOnAnswerChange && notificationsSupported() && (
            <section className="settings__section">
              <h3 className="settings__section-title mono">Notifications</h3>
              <label className="settings__checkbox">
                <input
                  type="checkbox"
                  checked={notifyDraft}
                  onChange={(event) => {
                    const checked = event.target.checked;
                    setNotifyBlocked(false);
                    if (!checked) {
                      setNotifyDraft(false);
                      return;
                    }
                    // Asked from this click, never unprompted: browsers block (and
                    // remember) a permission request with no user gesture behind it.
                    void Notification.requestPermission().then((permission) => {
                      setNotifyDraft(permission === 'granted');
                      setNotifyBlocked(permission === 'denied');
                    });
                  }}
                  data-testid="settings-notify"
                />
                Notify me when an answer finishes in a background tab
              </label>
              {notifyBlocked && (
                <p className="settings__hint">
                  The browser blocked notifications for this site; allow them in its site settings.
                </p>
              )}
            </section>
          )}

          {showAdmin && (
            <details
              className="settings__system"
              onToggle={(event) => setAdminOpen((was) => was || (event.target as HTMLDetailsElement).open)}
              data-testid="settings-admin-toggle"
            >
              <summary className="mono">Administration</summary>
              {adminOpen && (
                <SettingsDrafts value={drafts}>
                  <AdminTools config={config} onRestored={onRestored} />
                </SettingsDrafts>
              )}
            </details>
          )}

          <details className="settings__system">
            <summary className="mono">System info</summary>
            <table className="settings__table">
              <tbody>
                {serverVersion && (
                  <tr>
                    <td>DocRAG version</td>
                    <td className="mono" data-testid="settings-server-version">
                      {serverVersion}
                    </td>
                  </tr>
                )}
                {readiness && (
                  <>
                    <tr data-testid="settings-ready">
                      <td>Server status</td>
                      <td className="mono">
                        {readiness.status === 'ok'
                          ? 'ready'
                          : readiness.status === 'warming'
                            ? 'warming up'
                            : 'degraded'}
                      </td>
                    </tr>
                    <tr>
                      <td>Vector store (Qdrant)</td>
                      <td className="mono">{readiness.qdrant ? 'reachable' : 'unreachable'}</td>
                    </tr>
                    <tr>
                      <td>Language model ({readiness.llm_provider})</td>
                      <td className="mono">
                        {readiness.generation_provider ? 'reachable' : 'unreachable'}
                      </td>
                    </tr>
                    {readiness.index_compatible !== undefined && (
                      <tr>
                        <td>Index</td>
                        <td className="mono">
                          {readiness.index_compatible ? 'matches the embedding setup' : 'built for another setup'}
                        </td>
                      </tr>
                    )}
                    {Object.entries(readiness.models ?? {}).map(([name, state]) => (
                      <tr key={name}>
                        <td>Model: {name}</td>
                        <td className="mono">{state}</td>
                      </tr>
                    ))}
                    {readiness.last_backup && (
                      <tr data-testid="settings-last-backup">
                        <td>Last backup ({readiness.last_backup.workspace})</td>
                        <td className="mono">
                          {formatRelativeTime(readiness.last_backup.at * 1000)}
                          {readiness.last_backup.ok
                            ? ` · ${readiness.last_backup.file ?? 'written'}`
                            : ` · failed: ${readiness.last_backup.error ?? 'see the server log'}`}
                          {readiness.last_backup.ok &&
                          (readiness.last_backup.originals_missing ?? 0) > 0
                            ? ` · ${readiness.last_backup.originals_missing} without an original (not restorable)`
                            : ''}
                        </td>
                      </tr>
                    )}
                  </>
                )}
                {SYSTEM_FIELDS.map(([label, key]) => (
                  <tr key={key}>
                    <td>{label}</td>
                    <td className="mono">{String(config[key])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        </div>

        <footer className="settings__footer">
          {problem && (
            <p className="settings__problem" role="alert">
              {problem}
            </p>
          )}
          {discarding ? (
            <ConfirmInline
              tone="main"
              className="settings__discard"
              prompt={discarding}
              confirmLabel="Close without saving"
              onConfirm={close}
              onCancel={() => setDiscarding(null)}
              confirmTestId="settings-discard"
              returnTo="settings-save"
            />
          ) : (
            <>
              <button type="button" className="settings__cancel" onClick={requestClose}>
                Cancel
              </button>
              <button
                type="button"
                className="settings__save"
                onClick={() => void save()}
                // Not disabled meanwhile: that dropped the focus.
                aria-disabled={saving}
                data-testid="settings-save"
              >
                {saving ? 'Saving…' : 'Save'}
              </button>
            </>
          )}
        </footer>
      </div>
    </div>
  );
}

export default SettingsModal;
