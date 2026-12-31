import { useEffect, useState } from 'react';
import { api, apiErrorMessage } from '../../../api/client';
import type { AnswerFormat, WorkspaceSettingsRequest } from '../../../api/types';
import { useSettingsDraft } from '../drafts';

const FORMATS: AnswerFormat[] = ['default', 'bullets', 'table', 'brief'];

/** ``settings`` to compare: a field emptied is the same as one never set. */
const asText = (settings: WorkspaceSettingsRequest | null) =>
  JSON.stringify(
    Object.entries(settings ?? {})
      .filter(([, value]) => value != null)
      .sort(([a], [b]) => (a < b ? -1 : 1)),
  );

export default function WorkspaceSettings({ workspace, onSaved }: { workspace: string; onSaved?: () => void }) {
  const [draft, setDraft] = useState<WorkspaceSettingsRequest | null>(null);
  const [saved, setSaved] = useState<WorkspaceSettingsRequest | null>(null);
  const [effective, setEffective] = useState<WorkspaceSettingsRequest | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  // A save in flight: a double click sent two PUTs.
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    // Another workspace's "Saved." (or error) no longer applies.
    setStatus(null);
    api
      .workspaceSettings(workspace, controller.signal)
      .then((response) => {
        setDraft(response.settings);
        setSaved(response.settings);
        setEffective(response.effective);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setStatus(apiErrorMessage(err, 'Could not load them.'));
      });
    return () => controller.abort();
  }, [workspace]);

  const save = async (): Promise<string | null> => {
    if (draft === null) return null;
    setSaving(true);
    try {
      const response = await api.putWorkspaceSettings(workspace, draft);
      setDraft(response.settings);
      setSaved(response.settings);
      setEffective(response.effective);
      setStatus('Saved. Answers cached before were cleared.');
      onSaved?.();
      return null;
    } catch (err) {
      const problem = apiErrorMessage(err, 'Could not save them.');
      setStatus(problem);
      return problem;
    } finally {
      setSaving(false);
    }
  };
  useSettingsDraft({ name: 'workspace settings', dirty: asText(draft) !== asText(saved), save });

  if (draft === null || effective === null) {
    return <p className="settings__hint">{status ?? 'Loading this workspace’s settings…'}</p>;
  }
  const number = (value: string) => {
    const parsed = Number.parseFloat(value);
    return Number.isFinite(parsed) ? parsed : null;
  };
  const whole = (value: string) => {
    const parsed = Number.parseInt(value, 10);
    return Number.isInteger(parsed) ? parsed : null;
  };
  return (
    <section aria-label="This workspace's settings" data-testid="workspace-settings">
      <h4 className="settings__subhead">Workspace “{workspace}”</h4>
      <p className="settings__hint">
        Empty fields use the server’s value (now bar {effective.rerank_min_score ?? '–'}).
      </p>
      {/* What comes back from a save replaces them. */}
      <div className="settings__admin-grid" inert={saving}>
        <label>
          Relevance bar
          <input
            type="number"
            min={0}
            max={1}
            step={0.01}
            value={draft.rerank_min_score ?? ''}
            onChange={(event) => setDraft({ ...draft, rerank_min_score: number(event.target.value) })}
            data-testid="workspace-settings-min-score"
          />
        </label>
        <label>
          Newer first (0–1)
          <input
            type="number"
            min={0}
            max={1}
            step={0.05}
            value={draft.recency_boost_weight ?? ''}
            onChange={(event) =>
              setDraft({ ...draft, recency_boost_weight: number(event.target.value) })
            }
          />
        </label>
        <label>
          Answer language
          <input
            type="text"
            maxLength={40}
            placeholder="match / German"
            value={draft.answer_language ?? ''}
            onChange={(event) => setDraft({ ...draft, answer_language: event.target.value || null })}
          />
        </label>
        <label>
          Answer format
          <select
            value={draft.answer_format ?? ''}
            onChange={(event) =>
              setDraft({ ...draft, answer_format: (event.target.value as AnswerFormat) || null })
            }
          >
            <option value="">server’s</option>
            {FORMATS.map((format) => (
              <option key={format} value={format}>
                {format}
              </option>
            ))}
          </select>
        </label>
        <label>
          Closest passages when none clears the bar (0 = say not found)
          <input
            type="number"
            min={0}
            max={20}
            placeholder={String(effective.rerank_fallback_count ?? '')}
            value={draft.rerank_fallback_count ?? ''}
            onChange={(event) =>
              setDraft({ ...draft, rerank_fallback_count: whole(event.target.value) })
            }
            data-testid="workspace-settings-fallback"
          />
        </label>
        <label>
          Relative floor (0–1)
          <input
            type="number"
            min={0}
            max={1}
            step={0.05}
            placeholder={String(effective.rerank_relative_floor ?? '')}
            value={draft.rerank_relative_floor ?? ''}
            onChange={(event) =>
              setDraft({ ...draft, rerank_relative_floor: number(event.target.value) })
            }
          />
        </label>
        <label>
          Passages per answer
          <input
            type="number"
            min={1}
            max={50}
            placeholder={String(effective.max_context_chunks ?? '')}
            value={draft.max_context_chunks ?? ''}
            onChange={(event) => setDraft({ ...draft, max_context_chunks: whole(event.target.value) })}
            data-testid="workspace-settings-passages"
          />
        </label>
        <label>
          Suggested follow-ups
          <select
            value={draft.followups_enabled == null ? '' : draft.followups_enabled ? 'on' : 'off'}
            onChange={(event) =>
              setDraft({
                ...draft,
                followups_enabled: event.target.value === '' ? null : event.target.value === 'on',
              })
            }
          >
            <option value="">server’s</option>
            <option value="on">on</option>
            <option value="off">off</option>
          </select>
        </label>
      </div>
      <button
        type="button"
        onClick={() => void save()}
        disabled={saving}
        data-testid="workspace-settings-save"
      >
        {saving ? 'Saving…' : 'Save workspace settings'}
      </button>
      {status && (
        <p className="settings__hint" role="status">
          {status}
        </p>
      )}
    </section>
  );
}
