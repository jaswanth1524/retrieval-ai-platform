import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ExtractionResponse } from '../../src/api/types';
import ExtractionDialog from '../../src/components/corpus/ExtractionDialog';
import {
  deleteFieldList,
  extractionCsv,
  loadFieldLists,
  parseFields,
  saveFieldList,
} from '../../src/utils/extraction';

const DONE: ExtractionResponse = {
  extraction_id: 'x1',
  state: 'done',
  fields: ['value'],
  total: 1,
  done: 1,
  created_at: 1,
  rows: [
    {
      filename: 'a.pdf',
      truncated: true,
      values: [
        {
          field: 'value',
          status: 'found',
          value: '40,000 EUR',
          sources: [
            {
              source_number: 1,
              filename: 'a.pdf',
              page: 3,
              section: 'Terms',
              chunk_id: 'c7',
              text: 't',
              spans: [{ start: 0, end: 10, quote: 'The value is 40,000 EUR.' }],
            },
          ],
        },
      ],
    },
  ],
};

function respond(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

describe('values an extraction is unsure of', () => {
  it('are marked in the CSV, and what was not read is said', () => {
    const csv = extractionCsv({
      extraction_id: 'x',
      state: 'done',
      fields: ['rent', 'term'],
      total: 1,
      done: 1,
      created_at: 0,
      rows: [
        {
          filename: 'a.md',
          incomplete: 'not read: term (model gone)',
          values: [
            {
              field: 'rent',
              status: 'not_in_source',
              value: '4,200',
              sources: [{ page: 3 } as never],
            },
            { field: 'term', status: 'not_read' },
          ],
        },
      ],
    });
    expect(csv).toContain('p. 3 doesn’t state it');
    expect(csv).toContain('not read: term (model gone)');
  });
});

describe('pass 43: extraction fixes and features', () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it('keeps letters of every script in field names, as the server does', () => {
    expect(parseFields('Prénom: given name\n合同金额\nmontant dû').map((field) => field.name)).toEqual([
      'Prénom',
      '合同金额',
      'montant dû',
    ]);
  });

  it('says when a reply was cut off, in the CSV too', () => {
    expect(extractionCsv(DONE)).toContain('reply cut off');
  });

  it('saves, lists and deletes named field lists', () => {
    saveFieldList('Contracts', 'value: the total\nstart_date');
    saveFieldList('Invoices', 'number');
    saveFieldList('Contracts', 'value');
    expect(loadFieldLists()).toEqual([
      { name: 'Contracts', text: 'value' },
      { name: 'Invoices', text: 'number' },
    ]);
    expect(deleteFieldList('Invoices')).toEqual([{ name: 'Contracts', text: 'value' }]);
    localStorage.setItem('docrag.extractionFieldLists', '{not json');
    expect(loadFieldLists()).toEqual([]);
  });

  it('applies a saved list and saves a new one from the dialog', async () => {
    saveFieldList('Contracts', 'value: the total');
    render(<ExtractionDialog filenames={['a.pdf']} onClose={vi.fn()} />);
    await userEvent.selectOptions(screen.getByTestId('extraction-lists'), 'Contracts');
    expect(screen.getByTestId('extraction-fields')).toHaveValue('value: the total');
    await userEvent.clear(screen.getByTestId('extraction-list-name'));
    await userEvent.type(screen.getByTestId('extraction-list-name'), 'Leases');
    await userEvent.click(screen.getByTestId('extraction-list-save'));
    expect(loadFieldLists().map((list) => list.name)).toEqual(['Leases', 'Contracts']);
  });

  it('follows the last extraction again after a failed poll, and opens a value at its passage', async () => {
    let polls = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        polls += 1;
        // One poll fails (a restart, a blip): the dialog used to stop following for good.
        return polls === 1 ? respond({ detail: 'busy' }, 503) : respond(DONE);
      }),
    );
    const onOpenSource = vi.fn();
    render(
      <ExtractionDialog filenames={[]} resumeId="x1" onClose={vi.fn()} onOpenSource={onOpenSource} workspace="legal" />,
    );
    expect(await screen.findByText('40,000 EUR', {}, { timeout: 6000 })).toBeInTheDocument();
    expect(screen.getByTestId('extraction-truncated')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('extraction-source'));
    expect(onOpenSource).toHaveBeenCalledWith('a.pdf', 'c7', ['The value is 40,000 EUR.'], 'legal');
  }, 10_000);

  it('hides, without closing, while the viewer it opened shows', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => respond(DONE)));
    const { rerender } = render(<ExtractionDialog filenames={['a.pdf']} resumeId="x1" onClose={vi.fn()} hidden />);
    await waitFor(() => expect(screen.getByTestId('extraction-dialog').parentElement).toHaveAttribute('hidden'));
    rerender(<ExtractionDialog filenames={['a.pdf']} resumeId="x1" onClose={vi.fn()} hidden={false} />);
    expect(screen.getByTestId('extraction-dialog').parentElement).not.toHaveAttribute('hidden');
    expect(await screen.findByText('40,000 EUR')).toBeInTheDocument();
  });

  it('is drawn on the page, not inside the panel that opens it', () => {
    // Inside the corpus panel it took the dark panel's text colour, and in the
    // narrow-screen drawer it was positioned against the drawer, cut off on the left.
    const { container } = render(
      <div className="corpus-panel">
        <ExtractionDialog filenames={['a.pdf']} onClose={vi.fn()} />
      </div>,
    );
    const dialog = screen.getByTestId('extraction-dialog');
    expect(container.contains(dialog)).toBe(false);
    expect(dialog.closest('.summary-dialog__backdrop')?.parentElement).toBe(document.body);
  });
});
