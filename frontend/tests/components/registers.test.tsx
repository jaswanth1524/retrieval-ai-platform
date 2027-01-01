import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { RegisterResponse, RegisterRowResponse } from '../../src/api/types';
import ExtractionDialog from '../../src/components/corpus/ExtractionDialog';
import RegistersDialog from '../../src/components/corpus/RegistersDialog';

const CONTRACTS: RegisterResponse = {
  id: 'g1',
  name: 'Contracts',
  fields: [{ name: 'value' }, { name: 'start' }],
  filenames: ['a.pdf', 'b.pdf'],
  tags: [],
  all_documents: false,
  created_at: 1,
  created_by: 'open',
  documents: 5,
  waiting: 0,
  failed: 0,
  updating: true,
};
const LEASES: RegisterResponse = { ...CONTRACTS, id: 'g2', name: 'Leases', fields: [{ name: 'rent' }] };

const ROWS: RegisterRowResponse[] = [
  {
    filename: 'a.pdf',
    state: 'read',
    values: [
      {
        field: 'value',
        status: 'found',
        value: '40,000 EUR',
        sources: [{ page: 3, section: 'Terms', chunk_id: 'c7', quotes: ['The value is 40,000 EUR.'] }],
      },
      { field: 'start', status: 'not_in_source', value: '1 March 2026', sources: [{ page: 4, section: '', chunk_id: 'c8' }] },
    ],
  },
  {
    filename: 'b.pdf',
    state: 'changed',
    values: [
      { field: 'value', status: 'unsupported', value: '9,000 EUR' },
      { field: 'start', status: 'not_found' },
    ],
    uncertain: ['value'],
  },
  { filename: 'c.pdf', state: 'waiting', uncertain: ['value'] },
  { filename: 'd.pdf', state: 'failed', error: 'the model gave no table', uncertain: ['value'] },
];

function respond(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

interface Call {
  method: string;
  path: string;
  query: URLSearchParams;
  body: string | undefined;
  workspace: string | null;
}

let calls: Call[];
let registers: RegisterResponse[];
let rows: RegisterRowResponse[];
let total: number;
/** Answers in place of the usual one: undefined leaves it. */
let instead: (call: Call) => Response | Promise<Response> | undefined;

beforeEach(() => {
  calls = [];
  registers = [CONTRACTS];
  rows = ROWS;
  total = ROWS.length;
  instead = () => undefined;
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string, init?: RequestInit) => {
      const url = new URL(input, 'http://test');
      const call: Call = {
        method: init?.method ?? 'GET',
        path: url.pathname,
        query: url.searchParams,
        body: init?.body as string | undefined,
        workspace: new Headers(init?.headers).get('X-Workspace'),
      };
      calls.push(call);
      const other = await instead(call);
      if (other) return other;
      if (url.pathname === '/registers') return respond({ registers });
      const kept = registers.find((each) => url.pathname.startsWith(`/registers/${each.id}`));
      if (!kept) return respond({ detail: 'No such register here.' }, 404);
      if (url.pathname.endsWith('/csv')) return new Response('document,value\r\n');
      if (call.method === 'DELETE') {
        registers = registers.filter((each) => each !== kept);
        return new Response(null, { status: 204 });
      }
      if (call.method === 'PATCH') {
        const renamed = { ...kept, ...JSON.parse(call.body ?? '{}') };
        registers = registers.map((each) => (each === kept ? renamed : each));
        return respond(renamed);
      }
      if (url.pathname.endsWith('/run')) return respond(kept, 202);
      return respond({
        register_info: kept,
        rows,
        total,
        uncertain: rows.filter((row) => row.uncertain?.length).length,
      });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const reads = (id = 'g1') => calls.filter((call) => call.method === 'GET' && call.path === `/registers/${id}`);
const rowOf = async (name: string) => (await screen.findByText(name)).closest('tr') as HTMLElement;

async function filterBy(field: string, operation: string, value: string) {
  await userEvent.selectOptions(screen.getByTestId('register-filter-field'), field);
  await userEvent.selectOptions(screen.getByTestId('register-filter-operation'), operation);
  await userEvent.type(screen.getByTestId('register-filter-value'), value);
  await userEvent.click(screen.getByTestId('register-filter-add'));
}

describe('a register', () => {
  it('marks what a value lacks, and what its document is waiting for', async () => {
    render(<RegistersDialog onClose={vi.fn()} onOpenSource={vi.fn()} />);
    const a = await rowOf('a.pdf');
    expect(a).toHaveTextContent('40,000 EUR (p. 3)');
    expect(a).toHaveTextContent('1 March 2026 (p. 4) not stated there, check it');
    const b = await rowOf('b.pdf');
    expect(b).toHaveTextContent('9,000 EUR (no source cited)');
    expect(b).toHaveTextContent('not found');
    expect(b).toHaveTextContent('changed since');
    expect(await rowOf('c.pdf')).toHaveTextContent('not read yet');
    expect(await rowOf('d.pdf')).toHaveTextContent('Not read: the model gave no table');
  });

  it('opens the passage a value was read from, in the workspace it was opened in', async () => {
    const onOpenSource = vi.fn();
    render(<RegistersDialog onClose={vi.fn()} onOpenSource={onOpenSource} workspace="legal" />);
    await userEvent.click(within(await rowOf('a.pdf')).getAllByTestId('register-source')[0]);
    expect(onOpenSource).toHaveBeenCalledWith('a.pdf', 'c7', ['The value is 40,000 EUR.'], 'legal');
    expect(calls.every((call) => call.workspace === 'legal')).toBe(true);
  });

  it('has the server filter, and says which documents could not be compared', async () => {
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    await filterBy('value', 'at least', '40,000 EUR');
    await waitFor(() => expect(reads().at(-1)?.query.getAll('filter')).toEqual(['value >= 40,000 EUR']));
    // Not compared: they stay in the table, each marked in the column asked about.
    expect(await screen.findByTestId('register-uncertain')).toHaveTextContent(
      '3 of the 4 documents shown have no value there that can be compared',
    );
    for (const name of ['b.pdf', 'c.pdf', 'd.pdf']) expect(await rowOf(name)).toHaveTextContent('not compared');
    expect(await rowOf('a.pdf')).not.toHaveTextContent('not compared');

    await userEvent.click(screen.getByRole('button', { name: /Remove the filter value at least/ }));
    await waitFor(() => expect(reads().at(-1)?.query.getAll('filter')).toEqual([]));
  });

  it('asks for a date with a date input, sent as the server reads it', async () => {
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    await userEvent.selectOptions(screen.getByTestId('register-filter-operation'), 'on or before');
    expect(screen.getByTestId('register-filter-value')).toHaveAttribute('type', 'date');
    await filterBy('start', 'on or before', '2026-04-01');
    await waitFor(() => expect(reads().at(-1)?.query.getAll('filter')).toEqual(['start <= 2026-04-01']));
  });

  it('shows no rows under a filter the server refused', async () => {
    instead = (call) =>
      call.query.has('filter') ? respond({ detail: "'soon' is no amount or date." }, 422) : undefined;
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    await filterBy('value', 'at least', 'soon');
    expect(await screen.findByRole('alert')).toHaveTextContent('is no amount or date');
    expect(screen.queryByText('a.pdf')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /Remove the filter/ }));
    expect(await rowOf('a.pdf')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('sorts by a column, the other way round, and by document again', async () => {
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    const header = () => screen.getByRole('columnheader', { name: /value/ });
    await userEvent.click(within(header()).getByRole('button'));
    await waitFor(() => expect(reads().at(-1)?.query.get('sort')).toBe('value'));
    expect(header()).toHaveAttribute('aria-sort', 'ascending');
    await userEvent.click(within(header()).getByRole('button'));
    await waitFor(() => expect(reads().at(-1)?.query.get('descending')).toBe('true'));
    expect(header()).toHaveAttribute('aria-sort', 'descending');
    await userEvent.click(within(screen.getByRole('columnheader', { name: /Document/ })).getByRole('button'));
    await waitFor(() => expect(reads().at(-1)?.query.has('sort')).toBe(false));
  });

  it('pages through a long one, from the start again under another filter', async () => {
    total = 250;
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(reads().at(-1)?.query.get('offset')).toBe('100'));
    await filterBy('value', 'contains', 'EUR');
    await waitFor(() => expect(reads().at(-1)?.query.getAll('filter')).toEqual(['value ~ EUR']));
    expect(reads().at(-1)?.query.get('offset')).toBe('0');
  });

  it('saves the CSV of what is filtered, not of the page', async () => {
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => undefined }));
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    await filterBy('value', 'contains', 'EUR');
    await userEvent.click(screen.getByTestId('register-csv'));
    await waitFor(() => expect(calls.some((call) => call.path === '/registers/g1/csv')).toBe(true));
    const sent = calls.find((call) => call.path === '/registers/g1/csv');
    expect(sent?.query.getAll('filter')).toEqual(['value ~ EUR']);
    expect(sent?.query.has('limit')).toBe(false);
  });

  it('starts another one without the filters and order of the first', async () => {
    registers = [CONTRACTS, LEASES];
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    await filterBy('value', 'contains', 'EUR');
    await userEvent.selectOptions(screen.getByTestId('register-choose'), 'Leases');
    await waitFor(() => expect(reads('g2')).toHaveLength(1));
    expect(reads('g2')[0].query.has('filter')).toBe(false);
    expect(await screen.findByRole('columnheader', { name: /rent/ })).toBeInTheDocument();
  });

  it('ignores the answer to a question asked before the last one', async () => {
    let late: (response: Response) => void = () => undefined;
    instead = (call) =>
      call.query.get('sort') === 'value'
        ? new Promise<Response>((resolve) => {
            late = resolve;
          })
        : undefined;
    registers = [CONTRACTS, LEASES];
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    await userEvent.click(within(screen.getByRole('columnheader', { name: /value/ })).getByRole('button'));
    await userEvent.selectOptions(screen.getByTestId('register-choose'), 'Leases');
    expect(await screen.findByRole('columnheader', { name: /rent/ })).toBeInTheDocument();
    late(respond({ register_info: CONTRACTS, rows: [], total: 0, uncertain: 0 }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.getByRole('columnheader', { name: /rent/ })).toBeInTheDocument();
  });

  it('counts what could not be compared for the filter shown, not the one before', async () => {
    let waiting = false;
    instead = (call) => (waiting && call.query.has('filter') ? new Promise<Response>(() => undefined) : undefined);
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    waiting = true;
    await filterBy('value', 'contains', 'EUR');
    expect(screen.getByTestId('register-table')).toHaveAttribute('aria-busy', 'true');
    expect(screen.queryByTestId('register-uncertain')).toBeNull();
  });

  it('says when nothing keeps it up to date, and what waits', async () => {
    registers = [{ ...CONTRACTS, waiting: 2, updating: false }];
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    expect(screen.getByTestId('register-status')).toHaveTextContent('2 to read');
    expect(screen.getByTestId('register-status')).toHaveTextContent('not kept up to date');
  });

  it('is renamed, its failed ones read again, and deleted after a confirmation', async () => {
    registers = [{ ...CONTRACTS, failed: 1 }];
    render(<RegistersDialog onClose={vi.fn()} />);
    await rowOf('a.pdf');
    await userEvent.click(screen.getByTestId('register-run'));
    await waitFor(() => expect(calls.some((call) => call.path === '/registers/g1/run')).toBe(true));

    await userEvent.click(screen.getByTestId('register-rename'));
    const name = screen.getByTestId('register-rename-name');
    await userEvent.clear(name);
    await userEvent.type(name, 'Supplier contracts{Enter}');
    expect(await screen.findByRole('heading', { name: 'Supplier contracts' })).toBeInTheDocument();

    await userEvent.click(screen.getByTestId('register-delete'));
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false);
    await userEvent.click(screen.getByTestId('register-delete-confirm'));
    expect(await screen.findByTestId('registers-empty')).toBeInTheDocument();
  });

  it('offers no changes to a read-only key', async () => {
    registers = [{ ...CONTRACTS, failed: 1 }];
    render(<RegistersDialog onClose={vi.fn()} readOnly />);
    await rowOf('a.pdf');
    for (const id of ['register-run', 'register-rename', 'register-delete']) expect(screen.queryByTestId(id)).toBeNull();
    expect(screen.getByTestId('register-csv')).toBeInTheDocument();
  });

  it('is tried again after a failure', async () => {
    let failing = true;
    instead = () => (failing ? respond({ detail: 'Storage is away.' }, 503) : undefined);
    render(<RegistersDialog onClose={vi.fn()} />);
    expect(await screen.findByRole('alert', {}, { timeout: 8000 })).toHaveTextContent('Storage is away.');
    failing = false;
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await rowOf('a.pdf')).toBeInTheDocument();
  }, 12_000);

  it('reads again by itself while documents wait, not while hidden', async () => {
    registers = [{ ...CONTRACTS, waiting: 1 }];
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const { rerender } = render(<RegistersDialog onClose={vi.fn()} />);
      await rowOf('a.pdf');
      const before = reads().length;
      await vi.advanceTimersByTimeAsync(5500);
      await waitFor(() => expect(reads().length).toBe(before + 1));
      rerender(<RegistersDialog onClose={vi.fn()} hidden />);
      await vi.advanceTimersByTimeAsync(20_000);
      expect(reads().length).toBe(before + 1);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('keeping an extraction', () => {
  const done = {
    extraction_id: 'x1',
    state: 'done',
    fields: ['value'],
    total: 1,
    done: 1,
    created_at: 1,
    rows: [{ filename: 'a.pdf', values: [] }],
  };

  it('covers its own documents unless more is chosen, and opens the register', async () => {
    instead = (call) =>
      call.path === '/extractions/x1'
        ? respond(done)
        : call.method === 'POST'
          ? respond({ ...CONTRACTS, id: 'g9' }, 201)
          : undefined;
    const onKept = vi.fn();
    render(<ExtractionDialog filenames={[]} resumeId="x1" onClose={vi.fn()} onKept={onKept} />);
    await userEvent.click(await screen.findByTestId('register-keep'));
    expect(screen.getByTestId('register-create')).toBeDisabled();
    await userEvent.type(screen.getByTestId('register-name'), 'Contracts');
    await userEvent.click(screen.getByTestId('register-create'));
    await waitFor(() => expect(onKept).toHaveBeenCalledWith('g9'));
    const sent = () => JSON.parse(calls.filter((call) => call.method === 'POST').at(-1)?.body ?? '{}');
    expect(sent()).toEqual({ name: 'Contracts', extraction_id: 'x1' });
  });

  it('sends a tag, and says why it could not be kept', async () => {
    instead = (call) =>
      call.path === '/extractions/x1' ? respond(done) : respond({ detail: 'Delete some first.' }, 409);
    render(<ExtractionDialog filenames={[]} resumeId="x1" onClose={vi.fn()} onKept={vi.fn()} />);
    await userEvent.click(await screen.findByTestId('register-keep'));
    await userEvent.type(screen.getByTestId('register-name'), 'Contracts');
    await userEvent.selectOptions(screen.getByTestId('register-scope'), 'tag');
    expect(screen.getByTestId('register-create')).toBeDisabled();
    await userEvent.type(screen.getByTestId('register-tag'), 'supplier');
    await userEvent.click(screen.getByTestId('register-create'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Delete some first.');
    const sent = JSON.parse(calls.at(-1)?.body ?? '{}');
    expect(sent).toEqual({ name: 'Contracts', extraction_id: 'x1', tags: ['supplier'] });
  });

  it.each(['cancelled', 'failed'])('is not offered for an extraction that ended %s', async (state) => {
    instead = () => respond({ ...done, state });
    render(<ExtractionDialog filenames={[]} resumeId="x1" onClose={vi.fn()} onKept={vi.fn()} />);
    expect(await screen.findByTestId('extraction-csv')).toBeInTheDocument();
    expect(screen.queryByTestId('register-keep')).toBeNull();
  });

  it('is not offered where registers are off', async () => {
    instead = () => respond(done);
    render(<ExtractionDialog filenames={[]} resumeId="x1" onClose={vi.fn()} />);
    expect(await screen.findByTestId('extraction-csv')).toBeInTheDocument();
    expect(screen.queryByTestId('register-keep')).toBeNull();
  });
});
