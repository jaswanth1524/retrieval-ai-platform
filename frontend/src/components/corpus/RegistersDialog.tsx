import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { api, apiErrorMessage } from '../../api/client';
import type {
  RegisterResponse,
  RegisterRowResponse,
  RegisterRowsResponse,
  RegisterValueResponse,
} from '../../api/types';
import { useDialog } from '../../hooks/useDialog';
import { downloadFile } from '../../utils/exportChat';
import { PLAIN_VIEW, registerStatus, viewQuery, type RegisterView } from '../../utils/registers';
import ConfirmInline from '../ConfirmInline';
import SkeletonRows from '../SkeletonRows';
import RegisterFilters from './RegisterFilters';
import RegisterTable from './RegisterTable';
import '../SummaryDialog.css';
import '../VerifyDialog.css';
import './RegistersDialog.css';

const PAGE_ROWS = 100;
const POLL_MS = 5000;

export interface RegistersDialogProps {
  /** The register to open at; the newest without one. */
  openId?: string;
  workspace?: string;
  /** This key can read them, not change them. */
  readOnly?: boolean;
  onClose: () => void;
  onOpenSource?: (filename: string, chunkId: string, highlights?: string[], workspace?: string) => void;
  /** Hidden, not closed, while the viewer it opened shows. */
  hidden?: boolean;
}

/** The workspace's registers: extractions kept as tables the server reads again as their
 *  documents change. The server filters and sorts (amounts and dates as such), and keeps
 *  every document it can't compare in the table: those are marked here. */
export default function RegistersDialog({
  openId,
  workspace: openedIn,
  readOnly = false,
  onClose,
  onOpenSource,
  hidden = false,
}: RegistersDialogProps) {
  // Fixed when the dialog opens: a switch meanwhile mustn't send its reads elsewhere.
  const [workspace] = useState(openedIn);
  const dialogRef = useDialog(!hidden, onClose);
  const [registers, setRegisters] = useState<RegisterResponse[] | null>(null);
  const [chosen, setChosen] = useState(openId);
  const [view, setView] = useState<RegisterView>(PLAIN_VIEW);
  const [offset, setOffset] = useState(0);
  // What was read last, and the question it answers: another's rows are never shown as
  // this one's.
  const [read, setRead] = useState<{ key: string; page: RegisterRowsResponse } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [listTick, setListTick] = useState(0);
  const [rowsTick, setRowsTick] = useState(0);
  // Counts readings that ended, so the next look is timed from there.
  const [settled, setSettled] = useState(0);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);

  const listed = registers?.find((each) => each.id === chosen) ?? registers?.[0];
  const id = listed?.id;
  const query = viewQuery(view);
  const filterQuery = query.toString();
  query.set('offset', String(offset));
  query.set('limit', String(PAGE_ROWS));
  const pageQuery = query.toString();
  const key = `${id} ${pageQuery}`;

  useEffect(() => {
    const controller = new AbortController();
    api
      .registers(controller.signal, workspace)
      .then((found) => {
        if (controller.signal.aborted) return;
        setError(null);
        setRegisters(found.registers);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(apiErrorMessage(err, 'Could not read the registers.'));
      });
    return () => controller.abort();
  }, [workspace, listTick]);

  useEffect(() => {
    if (id === undefined) return;
    const controller = new AbortController();
    api
      .register(id, new URLSearchParams(pageQuery), controller.signal, workspace)
      .then((page) => {
        if (controller.signal.aborted) return;
        setError(null);
        setRead({ key: `${id} ${pageQuery}`, page });
        // Fewer rows than when this page was asked for.
        if (page.rows.length === 0 && page.total > 0) setOffset(0);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(apiErrorMessage(err, 'Could not read the register.'));
      })
      .finally(() => {
        if (!controller.signal.aborted) setSettled((count) => count + 1);
      });
    return () => controller.abort();
  }, [id, pageQuery, workspace, rowsTick]);

  const mine = read !== null && read.page.register_info.id === id ? read.page : null;
  const register = mine?.register_info ?? listed;
  const following = !hidden && Boolean(register?.updating && register.waiting > 0);
  useEffect(() => {
    if (!following) return;
    const timer = setTimeout(() => setRowsTick((tick) => tick + 1), POLL_MS);
    return () => clearTimeout(timer);
  }, [following, settled]);

  const look = (next: RegisterView) => {
    setError(null);
    setOffset(0);
    setView(next);
  };
  const choose = (next: string | undefined) => {
    look(PLAIN_VIEW);
    setChosen(next);
    setConfirming(false);
    setRenaming(null);
  };
  const act = async (action: () => Promise<unknown>, failure: string) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(apiErrorMessage(err, failure));
    } finally {
      setBusy(false);
    }
  };
  const rename = (target: RegisterResponse, name: string) =>
    act(async () => {
      const renamed = await api.renameRegister(target.id, name, workspace);
      setRegisters((all) => all?.map((each) => (each.id === renamed.id ? renamed : each)) ?? null);
      setRenaming(null);
      setRowsTick((tick) => tick + 1);
    }, 'Could not rename the register.');
  const remove = (target: RegisterResponse) =>
    act(async () => {
      await api.deleteRegister(target.id, workspace);
      setRegisters((all) => all?.filter((each) => each.id !== target.id) ?? null);
      choose(undefined);
    }, 'Could not delete the register.');
  const openValue = (row: RegisterRowResponse, value: RegisterValueResponse) => {
    const source = value.sources?.[0];
    if (!source || !onOpenSource) return;
    const quotes = (value.sources ?? [])
      .filter((each) => each.chunk_id === source.chunk_id)
      .flatMap((each) => each.quotes ?? [])
      .filter(Boolean);
    onOpenSource(row.filename, source.chunk_id, quotes.length ? quotes : undefined, workspace);
  };

  const current = read?.key === key;
  // The last rows stay, dimmed, while others are read; not under an error, where they'd
  // pass for the answer to a filter that was refused.
  const page = current || error === null ? mine : null;
  const fields = register?.fields.map((field) => field.name) ?? [];
  return createPortal(
    <div
      className="summary-dialog__backdrop"
      hidden={hidden}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="summary-dialog registers-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Registers"
        ref={dialogRef}
        data-testid="registers-dialog"
      >
        <h2 className="summary-dialog__title">{register?.name ?? 'Registers'}</h2>
        {registers === null && error === null && <SkeletonRows rows={4} />}
        {registers?.length === 0 && (
          <p className="verify-dialog__hint" data-testid="registers-empty">
            No registers yet. Select documents, choose Extract, and keep the finished table as a register: the
            server then reads its documents again as they change.
          </p>
        )}
        {register && (
          <>
            {registers && registers.length > 1 && (
              <div className="registers-dialog__head">
                <select
                  value={register.id}
                  onChange={(event) => choose(event.target.value)}
                  aria-label="Register"
                  data-testid="register-choose"
                >
                  {registers.map((each) => (
                    <option key={each.id} value={each.id}>
                      {each.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <p className="verify-dialog__hint" role="status" data-testid="register-status">
              {registerStatus(register)}
            </p>
            <RegisterFilters
              key={register.id}
              fields={fields}
              filters={view.filters}
              onChange={(filters) => look({ ...view, filters })}
            />
            {page ? (
              <>
                {current && view.filters.length > 0 && page.uncertain > 0 && (
                  <p className="extraction-dialog__doubt" role="status" data-testid="register-uncertain">
                    {page.uncertain} of the {page.total} documents shown have no value there that can be
                    compared. They stay listed: check them yourself.
                  </p>
                )}
                {page.total === 0 ? (
                  <p className="verify-dialog__hint">
                    {view.filters.length > 0 ? 'No document fits.' : 'It covers no document now.'}
                  </p>
                ) : (
                  <RegisterTable
                    fields={fields}
                    rows={page.rows}
                    sort={view.sort}
                    descending={view.descending}
                    onSort={(field) =>
                      look({
                        ...view,
                        sort: field,
                        descending: field !== null && field === view.sort && !view.descending,
                      })
                    }
                    onOpenValue={onOpenSource && openValue}
                    old={!current}
                  />
                )}
                {(offset > 0 || page.total > PAGE_ROWS) && (
                  <div className="summary-dialog__pages">
                    <button
                      type="button"
                      disabled={offset === 0}
                      onClick={() => setOffset(Math.max(0, offset - PAGE_ROWS))}
                    >
                      Previous
                    </button>
                    <span>
                      {offset + 1}–{Math.min(offset + PAGE_ROWS, page.total)} of {page.total}
                    </span>
                    <button
                      type="button"
                      disabled={offset + PAGE_ROWS >= page.total}
                      onClick={() => setOffset(offset + PAGE_ROWS)}
                    >
                      Next
                    </button>
                  </div>
                )}
              </>
            ) : (
              error === null && <SkeletonRows rows={4} />
            )}
          </>
        )}
        {error && (
          <p className="verify-dialog__error" role="alert">
            {error}{' '}
            <button
              type="button"
              onClick={() => {
                setError(null);
                setListTick((tick) => tick + 1);
                setRowsTick((tick) => tick + 1);
              }}
            >
              Try again
            </button>
          </p>
        )}
        {register && renaming !== null && (
          <form
            className="extraction-dialog__lists"
            onSubmit={(event) => {
              event.preventDefault();
              if (renaming.trim() && !busy) void rename(register, renaming.trim());
            }}
          >
            <input
              type="text"
              value={renaming}
              onChange={(event) => setRenaming(event.target.value)}
              aria-label="New name"
              maxLength={100}
              autoFocus
              data-testid="register-rename-name"
            />
            <button type="submit" disabled={busy || !renaming.trim()}>
              Rename
            </button>
            <button type="button" onClick={() => setRenaming(null)}>
              Cancel
            </button>
          </form>
        )}
        <div className="summary-dialog__actions">
          {register && !readOnly && (
            <>
              {register.failed > 0 && register.updating && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void act(async () => {
                      await api.runRegister(register.id, workspace);
                      setRowsTick((tick) => tick + 1);
                    }, 'Could not start reading.')
                  }
                  data-testid="register-run"
                >
                  Read the failed again
                </button>
              )}
              {renaming === null && (
                <button type="button" onClick={() => setRenaming(register.name)} data-testid="register-rename">
                  Rename
                </button>
              )}
              {confirming ? (
                <ConfirmInline
                  prompt="Delete this register?"
                  confirmLabel="Delete"
                  tone="main"
                  busy={busy}
                  onConfirm={() => void remove(register)}
                  onCancel={() => setConfirming(false)}
                  confirmTestId="register-delete-confirm"
                  returnTo="register-delete"
                />
              ) : (
                <button type="button" onClick={() => setConfirming(true)} data-testid="register-delete">
                  Delete
                </button>
              )}
            </>
          )}
          {register && (
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  const csv = await api.registerCsv(register.id, new URLSearchParams(filterQuery), workspace);
                  downloadFile(`${register.name.replace(/[/\\]/g, '-')}.csv`, 'text/csv', csv);
                }, 'Could not save the CSV.')
              }
              data-testid="register-csv"
            >
              Save as CSV
            </button>
          )}
          <button type="button" className="summary-dialog__cancel" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
