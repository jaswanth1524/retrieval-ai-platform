import { useCallback, useEffect, useRef, useState } from 'react';
import { api, apiErrorMessage } from '../../../api/client';
import type {
  BackupCheckResponse,
  BackupListResponse,
  DocumentJobAcceptedResponse,
} from '../../../api/types';
import { formatRelativeTime } from '../../../utils/relativeTime';
import ConfirmInline from '../../ConfirmInline';
import SkeletonRows from '../../SkeletonRows';
import { useRequestSignal } from '../../../hooks/useRequestSignal';
import { BACKGROUND_IMPORT_STARTED_EVENT, readZipOptions } from '../../../utils/zipOptions';
import { downloadFile } from '../../../utils/exportChat';

const BACKUP_POLL_MS = 5000;
const BACKUP_POLL_TRIES = 12;

// Backup names carry their time (docrag-YYYYmmdd-HHMMSS.zip): the newest sorts last.
const newest = (response: BackupListResponse) =>
  response.backups.map((backup) => backup.name).sort().at(-1) ?? null;

export default function Backups({
  onRestored,
}: {
  onRestored?: (jobs: DocumentJobAcceptedResponse[]) => void;
}) {
  const [listing, setListing] = useState<BackupListResponse | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  // "Restore only…": the backup whose document names are being typed, and the names.
  const [choosing, setChoosing] = useState<string | null>(null);
  const [onlyNames, setOnlyNames] = useState('');
  // A preview or drill running (one at a time, like a check).
  const [rehearsing, setRehearsing] = useState<string | null>(null);
  const [checks, setChecks] = useState<Record<string, BackupCheckResponse>>({});
  // The stored backup being checked (one at a time: the server checks one at a time).
  const [checking, setChecking] = useState<string | null>(null);
  // A restore in the background queues every document as room frees (followed under
  // Imports in the corpus panel); now, it queues the queue's worth and defers the rest.
  const [inBackground, setInBackground] = useState(() => readZipOptions().background);
  const checkRequest = useRequestSignal();
  const alive = useRef(true);
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    // Set again on mount: StrictMode (dev) mounts twice, and a flag only ever cleared
    // dropped every response, leaving the panel on its skeleton.
    alive.current = true;
    return () => {
      alive.current = false;
      if (pollTimer.current !== null) clearTimeout(pollTimer.current);
    };
  }, []);
  const load = useCallback(() => {
    api
      .listBackups()
      .then((response) => alive.current && setListing(response))
      .catch(
        (err) => alive.current && setMessage(apiErrorMessage(err, 'Could not list the backups.')),
      );
  }, []);
  useEffect(load, [load]);
  // After "Back up now": the list is read again until the new backup shows (or a minute
  // passes), instead of asking the reader to refresh it.
  // "Back up now" is starting one: pressed twice, two backups were asked for and the
  // first poll's timer was lost (the unmount cleared only the last).
  const [starting, setStarting] = useState(false);
  const followNewBackup = useCallback((known: string | null, triesLeft: number) => {
    if (pollTimer.current !== null) clearTimeout(pollTimer.current);
    // Not there yet, or the list couldn't be read (a blip): both count as a try.
    const again = () => {
      if (!alive.current) return;
      if (triesLeft > 1) followNewBackup(known, triesLeft - 1);
      else setMessage('The backup isn’t listed yet. Press Refresh to look again.');
    };
    pollTimer.current = setTimeout(() => {
      void api
        .listBackups()
        .then((response) => {
          if (!alive.current) return;
          setListing(response);
          if (newest(response) !== known) {
            setMessage('The backup is written.');
          } else {
            again();
          }
        })
        .catch(again);
    }, BACKUP_POLL_MS);
  }, []);
  if (listing === null) {
    return message ? (
      <p className="settings__hint" data-testid="backups-off">
        {message}
      </p>
    ) : (
      <SkeletonRows rows={2} label="Loading backups" />
    );
  }
  return (
    <section aria-label="Scheduled backups" data-testid="backups">
      <h4 className="settings__subhead">Backups</h4>
      <p className="settings__hint">
        Every {listing.interval_hours} h, the newest {listing.keep} kept.
      </p>
      <button
        type="button"
        disabled={starting}
        onClick={() => {
          setStarting(true);
          void api
            .runBackup()
            .then(() => {
              setMessage('A backup is being written…');
              followNewBackup(newest(listing), BACKUP_POLL_TRIES);
            })
            .catch((err) => setMessage(apiErrorMessage(err, 'Could not start a backup.')))
            .finally(() => alive.current && setStarting(false));
        }}
        data-testid="backups-run"
      >
        {starting ? 'Starting…' : 'Back up now'}
      </button>{' '}
      <button
        type="button"
        onClick={() => {
          setMessage(null);
          load();
        }}
        data-testid="backups-refresh"
      >
        Refresh
      </button>
      {message && (
        <p className="settings__hint" role="status">
          {message}
        </p>
      )}
      <label className="settings__row">
        <input
          type="checkbox"
          checked={inBackground}
          onChange={(event) => setInBackground(event.target.checked)}
          data-testid="backups-restore-background"
        />{' '}
        Restore in the background (every document queued as room frees, instead of the
        queue&apos;s worth now and the rest deferred)
      </label>
      <ul className="settings__backups">
        {listing.backups.map((backup) => {
          const check = checks[backup.name];
          const verified = check ? check.ok : backup.verified;
          return (
            <li key={backup.name} data-testid="backup-item">
              <span className="mono">{backup.name}</span> ·{' '}
              {formatRelativeTime(backup.created_at * 1000)} ·{' '}
              {verified === true ? 'verified' : verified === false ? 'damaged' : 'not checked'}{' '}
              {checking === backup.name ? (
                <button
                  type="button"
                  onClick={() => {
                    checkRequest.cancel();
                    setChecking(null);
                    setMessage('Check cancelled.');
                  }}
                  data-testid="backup-verify-cancel"
                >
                  Checking… Cancel
                </button>
              ) : (
                <button
                  type="button"
                  disabled={checking !== null}
                  onClick={() => {
                    const signal = checkRequest.start();
                    setChecking(backup.name);
                    void api
                      .verifyStoredBackup(backup.name, signal)
                      .then((result) => setChecks((prev) => ({ ...prev, [backup.name]: result })))
                      .catch((err) => {
                        if (!signal.aborted) setMessage(apiErrorMessage(err, 'Could not check it.'));
                      })
                      .finally(() => {
                        if (!signal.aborted) setChecking(null);
                      });
                  }}
                  data-testid="backup-verify"
                >
                  Check
                </button>
              )}{' '}
              <button
                type="button"
                onClick={() =>
                  void api
                    .downloadStoredBackup(backup.name)
                    .then((blob) => downloadFile(backup.name, 'application/zip', blob))
                    .catch((err) => setMessage(apiErrorMessage(err, 'Could not download it.')))
                }
                data-testid="backup-download"
              >
                Download
              </button>{' '}
              {deleting === backup.name ? (
                <ConfirmInline
                  tone="main"
                  prompt="Delete this backup?"
                  confirmLabel="Delete"
                  onCancel={() => setDeleting(null)}
                  onConfirm={() => {
                    setDeleting(null);
                    void api
                      .deleteStoredBackup(backup.name)
                      .then(() => {
                        setMessage(`Deleted ${backup.name}.`);
                        load();
                      })
                      .catch((err) => setMessage(apiErrorMessage(err, 'Could not delete it.')));
                  }}
                  confirmTestId="backup-delete-confirm"
                />
              ) : (
                <button type="button" onClick={() => setDeleting(backup.name)} data-testid="backup-delete">
                  Delete
                </button>
              )}{' '}
              {confirming === backup.name ? (
                <ConfirmInline
                  tone="main"
                  prompt="Restore? Documents already here are kept as they are."
                  confirmLabel="Restore"
                  onCancel={() => setConfirming(null)}
                  onConfirm={() => {
                    setConfirming(null);
                    void api
                      .restoreStoredBackup(backup.name, inBackground)
                      .then((outcome) => {
                        if (outcome.import_id) {
                          window.dispatchEvent(new Event(BACKGROUND_IMPORT_STARTED_EVENT));
                          setMessage(
                            `Restoring ${backup.name} in the background: its documents are queued as there is room. Follow it under Imports in the corpus panel.`,
                          );
                          return;
                        }
                        // What didn't come back is said too: a partial restore read
                        // as a whole one.
                        const left = [
                          outcome.deferred?.length
                            ? `${outcome.deferred.length} not queued (the indexing queue was full: restore again later)`
                            : '',
                          outcome.rejected?.length ? `${outcome.rejected.length} refused` : '',
                          outcome.missing_originals?.length
                            ? `${outcome.missing_originals.length} with no original in the backup`
                            : '',
                        ].filter(Boolean);
                        setMessage(
                          `${outcome.jobs.length} document(s) queued, ${outcome.skipped.length} already here` +
                            (left.length ? `; ${left.join(', ')}.` : '.'),
                        );
                        onRestored?.(outcome.jobs);
                      })
                      .catch((err) => setMessage(apiErrorMessage(err, 'Could not restore it.')));
                  }}
                  confirmTestId="backup-restore-confirm"
                />
              ) : (
                <button type="button" onClick={() => setConfirming(backup.name)} data-testid="backup-restore">
                  Restore
                </button>
              )}{' '}
              <button
                type="button"
                disabled={rehearsing !== null}
                onClick={() => {
                  setRehearsing(backup.name);
                  void api
                    .restoreStoredBackup(backup.name, false, { dryRun: true })
                    .then((outcome) =>
                      alive.current &&
                      setMessage(
                        `Preview of ${backup.name}: ${outcome.would_restore?.length ?? 0} would be restored, ` +
                          `${outcome.skipped.length} already here, ${outcome.rejected.length} refused` +
                          (outcome.missing_originals.length
                            ? `, ${outcome.missing_originals.length} with no original`
                            : '') +
                          '. Nothing was changed.',
                      ),
                    )
                    .catch((err) => setMessage(apiErrorMessage(err, 'Could not preview it.')))
                    .finally(() => alive.current && setRehearsing(null));
                }}
                data-testid="backup-preview"
              >
                {rehearsing === backup.name ? 'Working…' : 'Preview'}
              </button>{' '}
              <button
                type="button"
                disabled={rehearsing !== null}
                title="Parse a sample of its documents as a restore would, indexing nothing"
                onClick={() => {
                  setRehearsing(backup.name);
                  void api
                    .drillBackup(backup.name)
                    .then((drill) => {
                      if (!alive.current) return;
                      const failed = drill.documents.filter((document) => !document.ok);
                      setMessage(
                        `Drill of ${backup.name}: ${drill.ok ? 'passed' : 'failed'} — ${drill.checked} of ${drill.listed} documents read, ${drill.failed} failed` +
                          (failed.length
                            ? ` (${failed
                                .slice(0, 3)
                                .map((document) => `${document.filename}: ${document.error ?? 'failed'}`)
                                .join('; ')})`
                            : '') +
                          (drill.problems.length ? `. ${drill.problems.join(' ')}` : '.'),
                      );
                    })
                    .catch((err) => setMessage(apiErrorMessage(err, 'Could not drill it.')))
                    .finally(() => alive.current && setRehearsing(null));
                }}
                data-testid="backup-drill"
              >
                Drill
              </button>{' '}
              {choosing === backup.name ? (
                <span className="settings__row">
                  <input
                    type="text"
                    value={onlyNames}
                    onChange={(event) => setOnlyNames(event.target.value)}
                    placeholder="a.pdf, notes/b.md"
                    aria-label="Documents to restore, separated by commas"
                    data-testid="backup-only-names"
                  />
                  <button
                    type="button"
                    disabled={!onlyNames.trim()}
                    onClick={() => {
                      const only = onlyNames
                        .split(',')
                        .map((name) => name.trim())
                        .filter(Boolean);
                      setChoosing(null);
                      setOnlyNames('');
                      void api
                        .restoreStoredBackup(backup.name, false, { only })
                        .then((outcome) => {
                          setMessage(
                            `${outcome.jobs.length} of ${only.length} document(s) queued, ${outcome.skipped.length} already here` +
                              (outcome.rejected.length ? `, ${outcome.rejected.length} refused.` : '.'),
                          );
                          onRestored?.(outcome.jobs);
                        })
                        .catch((err) => setMessage(apiErrorMessage(err, 'Could not restore them.')));
                    }}
                    data-testid="backup-only-confirm"
                  >
                    Restore these
                  </button>
                  <button type="button" onClick={() => setChoosing(null)}>
                    Cancel
                  </button>
                </span>
              ) : (
                <button type="button" onClick={() => setChoosing(backup.name)} data-testid="backup-only">
                  Restore only…
                </button>
              )}
              {check && checkProblems(check) && (
                <span className="settings__hint"> {checkProblems(check)}</span>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** What a check found: damage, then documents a restore would refuse (not damage: the
 *  backup is intact, but they wouldn't come back). */
function checkProblems(check: BackupCheckResponse): string {
  const refused = check.rejected ?? [];
  return [
    ...check.problems,
    ...(refused.length > 0 ? [`a restore would refuse ${refused.length}: ${refused.join('; ')}`] : []),
  ].join(' · ');
}

/** Any backup zip read through before restoring it (Download a backup's, or one kept
 *  elsewhere): its checksums, and what a restore would bring back or refuse. */
export function CheckUploadedBackup() {
  const [result, setResult] = useState<{ name: string; check: BackupCheckResponse } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const checkRequest = useRequestSignal();
  return (
    <section aria-label="Check a backup file" data-testid="backup-check-upload">
      <h4 className="settings__subhead">Check a backup file</h4>
      <input
        type="file"
        accept=".zip,application/zip"
        aria-label="Backup zip to check"
        disabled={busy}
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (!file) return;
          setBusy(true);
          setError(null);
          const signal = checkRequest.start();
          api
            .verifyBackup(file, signal)
            .then((check) => setResult({ name: file.name, check }))
            .catch((err) => {
              if (!signal.aborted) setError(apiErrorMessage(err, 'Could not check it.'));
            })
            .finally(() => {
              if (!signal.aborted) setBusy(false);
            });
        }}
        data-testid="backup-check-file"
      />
      {busy && (
        <p className="settings__hint">
          Reading it…{' '}
          <button
            type="button"
            onClick={() => {
              checkRequest.cancel();
              setBusy(false);
            }}
            data-testid="backup-check-cancel"
          >
            Cancel
          </button>
        </p>
      )}
      {error && <p className="settings__hint">{error}</p>}
      {result && (
        <p className="settings__hint" role="status" data-testid="backup-check-result">
          {result.name}: {result.check.documents} document(s)
          {typeof result.check.would_restore === 'number'
            ? `, ${result.check.would_restore} a restore would bring back`
            : ''}
          {checkProblems(result.check) ? ` — ${checkProblems(result.check)}` : ' — restores as written.'}
        </p>
      )}
    </section>
  );
}
