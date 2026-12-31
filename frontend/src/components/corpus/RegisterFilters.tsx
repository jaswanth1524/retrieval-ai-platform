import { useState } from 'react';
import {
  FILTER_OPERATIONS,
  MAX_REGISTER_FILTERS,
  operationOf,
  type RegisterFilter,
} from '../../utils/registers';

interface RegisterFiltersProps {
  fields: string[];
  filters: RegisterFilter[];
  onChange: (filters: RegisterFilter[]) => void;
}

/** The filters on a register, all of which must fit, and the form that adds one. */
export default function RegisterFilters({ fields, filters, onChange }: RegisterFiltersProps) {
  const [field, setField] = useState(fields[0] ?? '');
  const [operation, setOperation] = useState(FILTER_OPERATIONS[0].label);
  const [value, setValue] = useState('');
  const { date } = operationOf(operation);
  const full = filters.length >= MAX_REGISTER_FILTERS;
  return (
    <>
      <form
        className="extraction-dialog__lists registers-dialog__filters"
        aria-label="Filter the register"
        onSubmit={(event) => {
          event.preventDefault();
          if (!value.trim() || full) return;
          onChange([...filters, { field, operation, value: value.trim() }]);
          setValue('');
        }}
      >
        <select
          value={field}
          onChange={(event) => setField(event.target.value)}
          aria-label="Field"
          data-testid="register-filter-field"
        >
          {fields.map((name) => (
            <option key={name}>{name}</option>
          ))}
        </select>
        <select
          value={operation}
          onChange={(event) => {
            // A date input takes no other text, and leaves its own to no other kind.
            if (Boolean(operationOf(event.target.value).date) !== Boolean(date)) setValue('');
            setOperation(event.target.value);
          }}
          aria-label="Comparison"
          data-testid="register-filter-operation"
        >
          {FILTER_OPERATIONS.map((each) => (
            <option key={each.label}>{each.label}</option>
          ))}
        </select>
        <input
          type={date ? 'date' : 'text'}
          value={value}
          onChange={(event) => setValue(event.target.value)}
          placeholder={date ? undefined : 'text, or an amount: 40,000 EUR'}
          aria-label="Value to compare with"
          maxLength={200}
          data-testid="register-filter-value"
        />
        <button type="submit" disabled={!value.trim() || full} data-testid="register-filter-add">
          Filter
        </button>
      </form>
      {filters.length > 0 && (
        <div className="extraction-dialog__lists" data-testid="register-filters">
          {filters.map((each, index) => {
            const text = `${each.field} ${each.operation} ${each.value}`;
            return (
              <button
                key={`${index} ${text}`}
                type="button"
                onClick={() => onChange(filters.filter((_, other) => other !== index))}
                aria-label={`Remove the filter ${text}`}
              >
                {text} ✕
              </button>
            );
          })}
        </div>
      )}
    </>
  );
}
