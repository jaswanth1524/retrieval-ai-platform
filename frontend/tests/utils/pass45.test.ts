import { describe, expect, it } from 'vitest';
import type { ExtractionResponse } from '../../src/api/types';
import { extractionCsv, parseFields } from '../../src/utils/extraction';

describe('pass 45: extraction fields and notes', () => {
  it('takes names the server reads as one only once', () => {
    expect(parseFields('start_date\nStart date\nstart-date: again\nend').map((field) => field.name)).toEqual([
      'start_date',
      'end',
    ]);
  });

  it('says in the CSV when the model read only part of a prompt', () => {
    const job: ExtractionResponse = {
      extraction_id: 'x',
      state: 'done',
      fields: ['value'],
      total: 1,
      done: 1,
      rows: [{ filename: 'a.md', values: [], prompt_cut: true }],
      created_at: 0,
    };
    expect(extractionCsv(job)).toContain('read only part of the prompt');
  });
});
