import type { RegisterRowResponse, RegisterValueResponse } from '../../api/types';
import { hasValue } from '../../utils/extraction';
import { registerRowNote } from '../../utils/registers';

interface RegisterTableProps {
  fields: string[];
  rows: RegisterRowResponse[];
  sort: string | null;
  descending: boolean;
  /** A column's header was pressed (null: the documents'). */
  onSort: (field: string | null) => void;
  onOpenValue?: (row: RegisterRowResponse, value: RegisterValueResponse) => void;
  /** Other rows are on their way: these are the last ones. */
  old: boolean;
}

/** A register's rows: a document each, a field per column, every value with its page. */
export default function RegisterTable({
  fields,
  rows,
  sort,
  descending,
  onSort,
  onOpenValue,
  old,
}: RegisterTableProps) {
  const header = (field: string | null, label: string) => {
    const sorted = sort === field;
    const down = sorted && descending;
    return (
      <th
        key={field ?? ''}
        scope="col"
        aria-sort={sorted ? (down ? 'descending' : 'ascending') : undefined}
      >
        <button type="button" className="registers-dialog__sort" onClick={() => onSort(field)}>
          {label}
          <span aria-hidden="true">{sorted ? (down ? ' ↓' : ' ↑') : ''}</span>
        </button>
      </th>
    );
  };
  return (
    <div
      className={`extraction-dialog__table${old ? ' registers-dialog__table--old' : ''}`}
      aria-busy={old}
      data-testid="register-table"
    >
      <table>
        <thead>
          <tr>
            {header(null, 'Document')}
            {fields.map((field) => header(field, field))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const note = registerRowNote(row);
            return (
              <tr key={row.filename} data-testid="register-row">
                <th scope="row">
                  {row.filename}
                  {note && <span className="verify-dialog__note"> ({note})</span>}
                </th>
                {row.values?.length ? (
                  fields.map((field) => (
                    <td key={field} dir="auto">
                      <Value
                        value={row.values?.find((each) => each.field === field)}
                        onOpen={onOpenValue && ((value) => onOpenValue(row, value))}
                      />
                      {row.uncertain?.includes(field) && <NotCompared />}
                    </td>
                  ))
                ) : (
                  <td colSpan={fields.length}>
                    <em>{row.error ? `Not read: ${row.error}` : 'not read yet'}</em>
                    {Boolean(row.uncertain?.length) && <NotCompared />}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Beside a value a filter couldn't be held against: the document stays listed for it. */
function NotCompared() {
  return <span className="extraction-dialog__doubt"> not compared</span>;
}

function Value({
  value,
  onOpen,
}: {
  value: RegisterValueResponse | undefined;
  onOpen?: (value: RegisterValueResponse) => void;
}) {
  if (!value || !hasValue(value.status)) {
    return (
      <span className="verify-dialog__note">{value?.status === 'not_found' ? 'not found' : 'not read'}</span>
    );
  }
  const pages = [...new Set((value.sources ?? []).map((source) => source.page))].join(', ');
  return (
    <>
      {value.value}{' '}
      {pages === '' ? (
        <span className="verify-dialog__note">(no source cited)</span>
      ) : onOpen ? (
        <button
          type="button"
          className="verify-dialog__note extraction-dialog__source"
          onClick={() => onOpen(value)}
          aria-label={`Open the passage ${value.field} was read from (p. ${pages})`}
          data-testid="register-source"
        >
          (p. {pages})
        </button>
      ) : (
        <span className="verify-dialog__note">(p. {pages})</span>
      )}
      {value.status === 'not_in_source' && (
        <span className="extraction-dialog__doubt"> not stated there, check it</span>
      )}
    </>
  );
}
