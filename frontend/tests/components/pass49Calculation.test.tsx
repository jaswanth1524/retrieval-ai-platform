import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import { api } from '../../src/api/client';
import CitationCard from '../../src/components/CitationCard';
import SharedView from '../../src/components/SharedView';
import { sanitizeTurn } from '../../src/hooks/chat/sanitize';
import { stageLabel } from '../../src/hooks/useChat';
import { calculationNote } from '../../src/utils/calculation';
import { recheckRequest } from '../../src/utils/savedCheck';
import { sharedTurns } from '../../src/utils/shares';

const calculation = {
  query: { operation: 'sum' as const, column: 'Q1', sheet: 'Sales', filters: [], group_by: null },
  value: '1,300',
  rows_used: 1412,
  rows_skipped: 3,
  text: 'Calculated from every row of the sheet "Sales": sum of "Q1" = 1,300.',
};
const source: CitationResponse = {
  source_number: 1,
  filename: 'sales.xlsx',
  page: 1,
  section: 'Sales',
  chunk_id: 'c1',
  text: 'x',
  calculation,
};
const turn = { id: 'a', role: 'assistant', content: '1,300 [1].', sources: [source], timestamp: 1 };

describe('pass 49: a figure worked out over a whole sheet', () => {
  it('says how many rows it came from', () => {
    expect(calculationNote(calculation)).toBe('Calculated from 1,412 rows; 3 skipped');
    expect(calculationNote({ ...calculation, rows_used: 1, rows_skipped: 0 })).toBe('Calculated from 1 row');
    render(
      <CitationCard sourceNumber={1} filename="sales.xlsx" page={1} section="Sales" calculation={calculation} />,
    );
    expect(screen.getByTestId('citation-calculation')).toHaveTextContent('Calculated from 1,412 rows');
    expect(screen.getByTestId('citation-calculation')).toHaveAttribute('title', calculation.text);
    expect(screen.getByRole('button', { name: /Calculated from 1,412 rows; 3 skipped/ })).toBeVisible();
    expect(stageLabel('calculating')).toMatch(/calculating/);
  });

  it('is kept in a saved chat, and dropped when it is not one', () => {
    expect(sanitizeTurn(turn)?.sources[0].calculation).toEqual(calculation);
    for (const broken of ['x', {}, { ...calculation, query: null }, { ...calculation, rows_used: '9' }]) {
      const read = sanitizeTurn({ ...turn, sources: [{ ...source, calculation: broken }] });
      expect(read?.sources).toHaveLength(1);
      expect(read?.sources[0]).not.toHaveProperty('calculation');
    }
  });

  it('goes with a shared answer, and shows there', async () => {
    const answer = { ...turn, role: 'assistant' as const, timings: null, traceId: null };
    const conversation = sharedTurns([answer]);
    expect(conversation[0].sources[0].calculation).toEqual(calculation);
    vi.spyOn(api, 'readShare').mockResolvedValue({
      id: 'AbC_def-123456',
      title: 'Q1',
      workspace: 'default',
      created_at: 1,
      created_by: 'bob',
      turns: 1,
      conversation,
    });
    render(<SharedView shareId="AbC_def-123456" onClose={() => undefined} />);
    expect(await screen.findByTestId('shared-calculation')).toHaveTextContent('Calculated from 1,412 rows');
  });

  it('is done again by Check again', () => {
    const saved = sanitizeTurn(turn)!;
    const item = { conversationId: 'c', conversationTitle: '', workspace: '', turn: saved, question: '?' };
    expect(recheckRequest(item).sources).toEqual([
      { source_number: 1, filename: 'sales.xlsx', chunk_id: 'c1', calculation: calculation.query },
    ]);
  });
});
