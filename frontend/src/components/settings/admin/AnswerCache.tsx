import { useCallback, useEffect, useRef, useState } from 'react';
import { api, apiErrorMessage } from '../../../api/client';
import type { AnswerCacheResponse } from '../../../api/types';
import ConfirmInline from '../../ConfirmInline';
import SkeletonRows from '../../SkeletonRows';

export default function AnswerCache({ version = 0 }: { version?: number }) {
  const [cache, setCache] = useState<AnswerCacheResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);
  // Settings closed before a read came back: its answer goes nowhere.
  const alive = useRef(true);
  useEffect(() => {
    // Set again on mount: StrictMode (dev) mounts twice, and a flag only ever cleared
    // dropped every response, leaving the panel on its skeleton.
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const load = useCallback(() => {
    api
      .answerCache()
      .then((response) => {
        if (!alive.current) return;
        // A read that works clears an earlier failure (it stayed until reopened).
        setError(null);
        setCache(response);
      })
      .catch((err) => alive.current && setError(apiErrorMessage(err, 'Could not read the cache.')));
  }, []);
  useEffect(load, [load, version]);
  if (error) return <p className="settings__hint">{error}</p>;
  if (cache === null) return <SkeletonRows rows={2} label="Loading cached answers" />;
  if (!cache.enabled) {
    return <p className="settings__hint">Answers aren’t cached (ANSWER_CACHE_SIZE is 0).</p>;
  }
  return (
    <section aria-label="Cached answers" data-testid="answer-cache">
      <h4 className="settings__subhead">Cached answers</h4>
      <p className="settings__hint" data-testid="answer-cache-count">
        {cache.entries.length} in this workspace ({cache.total_entries} of {cache.max_entries} in
        all), kept {Math.round(cache.ttl_seconds / 60)} min
        {cache.in_flight ? `; ${cache.in_flight} being answered now` : ''}.
      </p>
      {cache.entries.length > 0 && (
        <ul className="settings__backups" data-testid="answer-cache-entries">
          {cache.entries.slice(0, 20).map((entry, index) => (
            <li key={`${index}-${entry.question}`} data-testid="answer-cache-entry">
              <span dir="auto">{entry.question}</span> ·{' '}
              <span className="mono">{formatAge(entry.age_seconds)}</span>
            </li>
          ))}
          {cache.entries.length > 20 && <li>and {cache.entries.length - 20} more</li>}
        </ul>
      )}
      {cache.entries.length > 0 &&
        (clearing ? (
          <ConfirmInline
            tone="main"
                  prompt="Clear every cached answer in this workspace?"
            confirmLabel="Clear"
            onCancel={() => setClearing(false)}
            onConfirm={() => {
              setClearing(false);
              void api
                .clearAnswerCache()
                .then(load)
                .catch(
                  (err) => alive.current && setError(apiErrorMessage(err, 'Could not clear the cache.')),
                );
            }}
            returnTo="answer-cache-clear"
            leaves="heading"
            confirmTestId="answer-cache-clear-confirm"
          />
        ) : (
          <button type="button" onClick={() => setClearing(true)} data-testid="answer-cache-clear">
            Clear them
          </button>
        ))}
    </section>
  );
}

/** "40 s ago", "12 min ago". */
function formatAge(seconds: number): string {
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))} s ago`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  return `${Math.round(seconds / 3600)} h ago`;
}
