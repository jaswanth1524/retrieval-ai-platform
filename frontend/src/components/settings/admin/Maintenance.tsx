import { useEffect, useRef, useState } from 'react';
import { ApiClientError, api, apiErrorMessage } from '../../../api/client';
import type {
  AuditEntryResponse,
  DoctorFindingResponse,
  ConsistencyRepairRequest,
  ConsistencyResponse,
} from '../../../api/types';
import { formatRelativeTime } from '../../../utils/relativeTime';
import ConfirmInline from '../../ConfirmInline';
import { downloadFile } from '../../../utils/exportChat';

// How often a server bundle being written in the background is checked on.
const MIGRATE_POLL_MS = 2000;
// Reads of it that may fail in a row before it is given up on.
const MIGRATE_POLL_FAILURES = 4;
// The bundle being written: Settings closed and opened again goes on following it (it was
// written, and never downloaded).
let pendingBundle: string | null = null;
const WRITING = 'Writing the bundle… (a big server takes a while; you can keep working)';

const CONSISTENCY_SECTIONS: Array<[keyof ConsistencyResponse, string]> = [
  ['originals_without_document', 'Original with no document'],
  ['documents_without_original', 'Document with no original'],
  ['originals_outdated', 'Original older than what is indexed (upload it again)'],
  ['versions_without_document', 'Earlier versions with no document'],
  ['incomplete', 'Incomplete (re-index repairs it)'],
];

// Remedies the repair offers, by the finding they put right.
const REMEDIES: Array<[keyof ConsistencyResponse, keyof ConsistencyRepairRequest, string]> = [
  ['originals_without_document', 'delete_orphan_originals', 'Delete the originals with no document'],
  ['versions_without_document', 'delete_orphan_versions', 'Delete the earlier versions with no document'],
  ['incomplete', 'reindex_incomplete', 'Re-index the incomplete documents'],
];

export function SettingsCheck() {
  const [findings, setFindings] = useState<DoctorFindingResponse[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const run = () => {
    setRunning(true);
    setError(null);
    api
      .doctor()
      .then((report) => setFindings(report.findings))
      .catch((err) => setError(apiErrorMessage(err, 'Could not check.')))
      .finally(() => setRunning(false));
  };
  return (
    <section aria-label="Settings check" data-testid="doctor">
      <h4 className="settings__subhead">Settings check</h4>
      <p className="settings__hint">
        Backups, free disk, the memory budget and access, as this server is set up.
      </p>
      <button type="button" onClick={run} disabled={running} data-testid="doctor-run">
        {running ? 'Checking…' : 'Check settings'}
      </button>
      {error && (
        <p className="settings__hint" role="alert">
          {error}
        </p>
      )}
      {findings !== null && (
        <div role="status" data-testid="doctor-result">
          {findings.length === 0 ? (
            <p className="settings__hint">Nothing to report.</p>
          ) : (
            <ul className="settings__backups">
              {findings.map((finding) => (
                <li key={`${finding.subject}:${finding.message}`} data-testid="doctor-finding">
                  <strong>{finding.level === 'warning' ? 'Warning' : 'Note'}</strong>{' '}
                  <span className="mono">{finding.subject}</span>: {finding.message}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

export function Consistency() {
  const [report, setReport] = useState<ConsistencyResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [chosen, setChosen] = useState<ConsistencyRepairRequest>({});
  const [confirming, setConfirming] = useState(false);
  const [repaired, setRepaired] = useState<string | null>(null);
  const check = () => {
    setRunning(true);
    setError(null);
    api
      .consistency()
      .then((next) => {
        setReport(next);
        setChosen({});
      })
      .catch((err) => setError(apiErrorMessage(err, 'Could not check.')))
      .finally(() => setRunning(false));
  };
  const offered = report
    ? REMEDIES.filter(([finding]) => (report[finding] as string[]).length > 0)
    : [];
  const repair = () => {
    setConfirming(false);
    api
      .repairConsistency(chosen)
      .then((outcome) => {
        const done =
          outcome.originals_deleted.length + outcome.versions_deleted.length + outcome.reindex_jobs.length;
        setRepaired(
          `${done} put right${outcome.left.length ? `; ${outcome.left.length} left as they were` : ''}.`,
        );
        check();
      })
      .catch((err) => setRepaired(apiErrorMessage(err, 'Could not repair.')));
  };
  return (
    <section aria-label="Consistency check" data-testid="consistency">
      <h4 className="settings__subhead">Consistency</h4>
      <button type="button" disabled={running} onClick={check} data-testid="consistency-run">
        {running ? 'Checking…' : 'Check the index against the originals'}
      </button>
      {error && <p className="settings__hint">{error}</p>}
      {report && (
        <div role="status" data-testid="consistency-result">
          <p className="settings__hint">
            {report.problems === 0
              ? `All ${report.documents} documents agree with their originals.`
              : `${report.problems} problem(s) among ${report.documents} documents. Nothing was changed.`}
          </p>
          <ul className="settings__backups">
            {CONSISTENCY_SECTIONS.flatMap(([key, label]) =>
              ((report[key] ?? []) as string[]).map((name) => (
                <li key={`${key}-${name}`} data-testid="consistency-item">
                  {label}: <span className="mono">{name}</span>
                </li>
              )),
            )}
          </ul>
          {offered.length > 0 && (
            <fieldset className="settings__repair" data-testid="consistency-repair">
              <legend>Put right</legend>
              {offered.map(([, remedy, label]) => (
                <label key={remedy}>
                  <input
                    type="checkbox"
                    checked={chosen[remedy] === true}
                    onChange={(event) => setChosen({ ...chosen, [remedy]: event.target.checked })}
                    data-testid={`consistency-repair-${remedy}`}
                  />{' '}
                  {label}
                </label>
              ))}
              {confirming ? (
                <ConfirmInline
                  tone="main"
                  prompt="Deleted originals can't be brought back. Go ahead?"
                  confirmLabel="Repair"
                  onCancel={() => setConfirming(false)}
                  onConfirm={repair}
                  returnTo="consistency-repair-run"
                  leaves="heading"
                  confirmTestId="consistency-repair-confirm"
                />
              ) : (
                <button
                  type="button"
                  disabled={!Object.values(chosen).some(Boolean)}
                  onClick={() => setConfirming(true)}
                  data-testid="consistency-repair-run"
                >
                  Repair
                </button>
              )}
            </fieldset>
          )}
        </div>
      )}
      {repaired && (
        <p className="settings__hint" role="status" data-testid="consistency-repaired">
          {repaired}
        </p>
      )}
    </section>
  );
}

/** Index every stored original with no document again: after a lost index. */
export function Rebuild() {
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const run = () => {
    setConfirming(false);
    setRunning(true);
    setError(null);
    api
      .rebuild()
      .then((started) =>
        setResult(
          started.import_id
            ? `Indexing ${started.originals} document${started.originals === 1 ? '' : 's'} from their originals — the corpus panel’s background imports follow it.`
            : 'Nothing to rebuild: every stored original has its document.',
        ),
      )
      .catch((err) => setError(apiErrorMessage(err, 'Could not start the rebuild.')))
      .finally(() => setRunning(false));
  };
  return (
    <section aria-label="Rebuild from originals" data-testid="rebuild">
      <h4 className="settings__subhead">Rebuild from originals</h4>
      <p className="settings__hint">
        After a lost index (a wiped Qdrant volume, a move): every kept original with no
        document is indexed again, with its tags and source.
      </p>
      {confirming ? (
        <ConfirmInline
          prompt="Index every original that has no document?"
          returnTo="rebuild-run"
          confirmLabel="Rebuild"
          tone="main"
          onConfirm={run}
          onCancel={() => setConfirming(false)}
        />
      ) : (
        <button type="button" onClick={() => setConfirming(true)} disabled={running} data-testid="rebuild-run">
          {running ? 'Starting…' : 'Rebuild'}
        </button>
      )}
      {error && (
        <p className="settings__hint" role="alert">
          {error}
        </p>
      )}
      {result && (
        <p className="settings__hint" role="status" data-testid="rebuild-result">
          {result}
        </p>
      )}
    </section>
  );
}

/** The audit log (AUDIT_LOG_PATH): who changed what, newest first. */
export function AuditLog() {
  const [entries, setEntries] = useState<AuditEntryResponse[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [event, setEvent] = useState('');
  const [loading, setLoading] = useState(false);
  const load = () => {
    setLoading(true);
    setError(null);
    api
      .audit({ event: event.trim() || undefined, limit: 200 })
      .then((report) => setEntries(report.entries))
      .catch((err) => setError(apiErrorMessage(err, 'Could not read the audit log.')))
      .finally(() => setLoading(false));
  };
  return (
    <section aria-label="Audit log" data-testid="audit-log">
      <h4 className="settings__subhead">Audit log</h4>
      <p className="settings__hint">
        Uploads, deletes, tag changes, restores and settings, with the kind of key used.
      </p>
      <form
        className="settings__row"
        onSubmit={(formEvent) => {
          formEvent.preventDefault();
          load();
        }}
      >
        <input
          className="settings__input"
          value={event}
          onChange={(change) => setEvent(change.target.value)}
          placeholder="Event, or a prefix like document."
          aria-label="Only this event (or prefix ending in a dot)"
          data-testid="audit-event"
        />
        <button type="submit" disabled={loading} data-testid="audit-load">
          {loading ? 'Loading…' : entries ? 'Reload' : 'Show'}
        </button>
      </form>
      {error && (
        <p className="settings__hint" role="alert">
          {error}
        </p>
      )}
      {entries !== null &&
        (entries.length === 0 ? (
          <p className="settings__hint">No events.</p>
        ) : (
          <ul className="settings__backups" data-testid="audit-entries">
            {entries.map((entry, index) => (
              <li key={`${entry.created_at}:${index}`} data-testid="audit-entry">
                <span className="mono">{formatRelativeTime(entry.created_at * 1000)}</span>{' '}
                <strong>{entry.event}</strong> <span className="mono">({entry.key})</span>{' '}
                {auditDetail(entry)}
              </li>
            ))}
          </ul>
        ))}
    </section>
  );
}

/** An audit event's fields in one line ("filename=guide.pdf, tags=hr"). */
function auditDetail(entry: AuditEntryResponse): string {
  return Object.entries(entry.fields ?? {})
    .filter(([, value]) => value !== null && value !== undefined && value !== '')
    .slice(0, 6)
    .map(([name, value]) => `${name}=${Array.isArray(value) ? value.join(' ') : String(value)}`)
    .join(', ')
    .slice(0, 300);
}

/** Send one notification through NOTIFY_URL, to check it reaches the operator. */
export function NotifyTest() {
  const [result, setResult] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const run = () => {
    setRunning(true);
    api
      .notifyTest()
      .then((sent) =>
        setResult(sent.sent ? 'Sent — check where notifications arrive.' : `Not sent: ${sent.error ?? 'no reason given'}`),
      )
      .catch((err) => setResult(apiErrorMessage(err, 'Notifications are off (NOTIFY_URL).')))
      .finally(() => setRunning(false));
  };
  return (
    <section aria-label="Failure notifications" data-testid="notify-test">
      <h4 className="settings__subhead">Failure notifications</h4>
      <p className="settings__hint">
        A failed backup, a file the watcher gave up on or a failed scheduled re-index is
        posted to NOTIFY_URL.
      </p>
      <button type="button" onClick={run} disabled={running} data-testid="notify-test-run">
        {running ? 'Sending…' : 'Send a test notification'}
      </button>
      {result && (
        <p className="settings__hint" role="status" data-testid="notify-test-result">
          {result}
        </p>
      )}
    </section>
  );
}

/** The whole server as one file (every workspace, with index snapshots), and back. */
export function MoveServer() {
  const [busy, setBusy] = useState<'pack' | 'unpack' | null>(pendingBundle ? 'pack' : null);
  const [message, setMessage] = useState<string | null>(pendingBundle ? WRITING : null);
  const [includeShares, setIncludeShares] = useState(false);
  const [includeAudit, setIncludeAudit] = useState(false);
  const [includeChats, setIncludeChats] = useState(false);
  // The bundle picked to unpack, waiting for its confirm: unpacking replaces what a
  // workspace holds when its snapshot fits.
  const [pending, setPending] = useState<File | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const alive = useRef(true);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    // Set again on mount: StrictMode (dev) mounts twice, and a flag only ever cleared
    // dropped every response, leaving the panel on its skeleton.
    alive.current = true;
    if (pendingBundle) follow(pendingBundle);
    return () => {
      alive.current = false;
      if (timer.current !== null) clearTimeout(timer.current);
    };
    // Once, on open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const say = (text: string) => alive.current && setMessage(text);
  const finish = () => alive.current && setBusy(null);

  // Written in the background and followed: the old GET held the request (and a
  // proxy's timeout) for the whole pack, which cut big servers off.
  const download = (importId: string) =>
    api
      .migrateExportDownload(importId)
      .then(({ blob, filename }) => {
        downloadFile(filename, 'application/zip', blob);
        pendingBundle = null;
        say('The bundle is downloaded.');
        // Arrived whole: the server's copy is removed (it would be kept for a day).
        return api.migrateExportForget(importId).catch(() => undefined);
      })
      .catch((err) => {
        pendingBundle = null;
        say(apiErrorMessage(err, 'Could not download the bundle.'));
      })
      .finally(finish);

  const follow = (importId: string, failures = 0) => {
    timer.current = setTimeout(() => {
      api
        .backgroundImport(importId, undefined, '')
        .then((status) => {
          if (!alive.current) return;
          if (status.state === 'done') {
            say('The bundle is written; downloading…');
            void download(importId);
          } else if (status.state === 'failed' || status.state === 'cancelled') {
            pendingBundle = null;
            say(status.problems?.[0] ?? 'The bundle could not be written.');
            finish();
          } else {
            follow(importId);
          }
        })
        .catch((err) => {
          if (!alive.current) return;
          // A blip mustn't lose a bundle that took an hour to write.
          const gone = err instanceof ApiClientError && err.statusCode === 404;
          if (!gone && failures + 1 < MIGRATE_POLL_FAILURES) {
            follow(importId, failures + 1);
            return;
          }
          pendingBundle = null;
          say(apiErrorMessage(err, 'Lost track of the bundle being written.'));
          finish();
        });
    }, MIGRATE_POLL_MS);
  };

  const pack = () => {
    setBusy('pack');
    setMessage(null);
    api
      .migrateExportStart({ includeShares, includeAudit, includeChats })
      .then(({ import_id }) => {
        pendingBundle = import_id;
        say(WRITING);
        if (alive.current) follow(import_id);
      })
      .catch((err) => {
        say(apiErrorMessage(err, 'Could not write the bundle.'));
        finish();
      });
  };
  const unpack = (file: File) => {
    setPending(null);
    setBusy('unpack');
    setMessage(null);
    api
      .migrateImport(file)
      .then((started) =>
        say(
          `Unpacking ${started.workspaces.join(', ') || 'nothing'} — the default workspace’s background imports follow it.`,
        ),
      )
      .catch((err) => say(apiErrorMessage(err, 'Could not unpack the bundle.')))
      .finally(finish);
  };
  return (
    <section aria-label="Move this server" data-testid="move-server">
      <h4 className="settings__subhead">Move this server</h4>
      <p className="settings__hint">
        One file with every workspace’s documents, history, settings and index. Unpacked on
        a server with the same embedding setup, nothing is embedded again.
      </p>
      <div className="settings__row">
        <label>
          <input
            type="checkbox"
            checked={includeShares}
            onChange={(change) => setIncludeShares(change.target.checked)}
            data-testid="migrate-include-shares"
          />{' '}
          Shared links
        </label>
        <label>
          <input
            type="checkbox"
            checked={includeAudit}
            onChange={(change) => setIncludeAudit(change.target.checked)}
            data-testid="migrate-include-audit"
          />{' '}
          Audit log
        </label>
        <label>
          <input
            type="checkbox"
            checked={includeChats}
            onChange={(change) => setIncludeChats(change.target.checked)}
            data-testid="migrate-include-chats"
          />{' '}
          Everyone’s chats
        </label>
      </div>
      <div className="settings__row">
        <button type="button" onClick={pack} disabled={busy !== null} data-testid="migrate-pack">
          {busy === 'pack' ? 'Writing…' : 'Download bundle'}
        </button>
        {pending ? (
          <ConfirmInline
            tone="main"
            prompt={`Unpack ${pending.name}? Workspaces whose snapshot fits get their index back as it was in the bundle.`}
            confirmLabel="Unpack"
            onCancel={() => setPending(null)}
            onConfirm={() => unpack(pending)}
            returnTo="migrate-unpack"
            confirmTestId="migrate-unpack-confirm"
          />
        ) : (
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            disabled={busy !== null}
            data-testid="migrate-unpack"
          >
            {busy === 'unpack' ? 'Uploading…' : 'Unpack a bundle…'}
          </button>
        )}
        <input
          ref={fileRef}
          type="file"
          accept=".zip,application/zip"
          hidden
          onChange={(change) => {
            const file = change.target.files?.[0];
            change.target.value = '';
            if (file) setPending(file);
          }}
          data-testid="migrate-file"
        />
      </div>
      {message && (
        <p className="settings__hint" role="status" data-testid="migrate-result">
          {message}
        </p>
      )}
    </section>
  );
}
