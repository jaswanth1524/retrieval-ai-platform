import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ExtractionResponse } from '../../src/api/types';
import ExtractionDialog from '../../src/components/corpus/ExtractionDialog';
import { extractionCsv, parseFields } from '../../src/utils/extraction';

const DONE: ExtractionResponse = {
  extraction_id: 'x1',
  state: 'done',
  fields: ['value', 'start_date'],
  total: 2,
  done: 2,
  created_at: 1,
  rows: [
    {
      filename: 'a.pdf',
      values: [
        {
          field: 'value',
          status: 'found',
          value: '40,000 EUR',
          sources: [{ source_number: 1, filename: 'a.pdf', page: 3, section: 'Terms', chunk_id: 'c', text: 't' }],
        },
        { field: 'start_date', status: 'unsupported', value: 'March' },
      ],
    },
    { filename: 'b.pdf', error: 'No indexed document by that name.' },
  ],
};

describe('pass 42: structured extraction', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('reads fields as typed, one per line, without repeats', () => {
    expect(parseFields('value: the total\n\nstart_date\nValue: again\nbad*name!: x')).toEqual([
      { name: 'value', description: 'the total' },
      { name: 'start_date', description: '' },
      { name: 'badname', description: 'x' },
    ]);
  });

  it('writes the table as CSV with each value\'s pages', () => {
    expect(extractionCsv(DONE).split('\r\n')).toEqual([
      'document,value,start_date,value (source),start_date (source),error',
      'a.pdf,"40,000 EUR",March,p. 3,no source cited,',
      'b.pdf,,,,,No indexed document by that name.',
      '',
    ]);
  });

  it('starts an extraction and shows its rows', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://x').pathname;
      const body =
        path === '/extractions' && init?.method === 'POST' ? { extraction_id: 'x1', total: 2 } : DONE;
      return new Response(JSON.stringify(body), {
        status: path === '/extractions' ? 202 : 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<ExtractionDialog filenames={['a.pdf', 'b.pdf']} onClose={vi.fn()} />);
    await userEvent.type(screen.getByTestId('extraction-fields'), 'value: the total{enter}start_date');
    await userEvent.click(screen.getByTestId('extraction-start'));
    const sent = JSON.parse(String(fetchMock.mock.calls[0][1]?.body));
    expect(sent).toEqual({
      fields: [
        { name: 'value', description: 'the total' },
        { name: 'start_date', description: '' },
      ],
      filenames: ['a.pdf', 'b.pdf'],
    });
    expect(await screen.findAllByTestId('extraction-row', {}, { timeout: 4000 })).toHaveLength(2);
    expect(screen.getByText('40,000 EUR')).toBeInTheDocument();
    expect(screen.getByText('(no source cited)')).toBeInTheDocument();
    expect(screen.getByText(/Not read: No indexed document/)).toBeInTheDocument();
  });
});
