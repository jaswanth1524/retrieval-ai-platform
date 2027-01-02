import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import CitationCard from '../../src/components/CitationCard';
import { sanitizeTurn } from '../../src/hooks/chat/sanitize';
import { stageLabel } from '../../src/hooks/useChat';
import { chatToMarkdown, withCitationFootnotes } from '../../src/utils/exportChat';
import { recheckRequest } from '../../src/utils/savedCheck';

const note = 'Register “Leases”: 1 of 4 documents fits end date = 2027: oak.txt. 1 has changed since being read.';
const row = 'end date: 31 March 2027; tenant: Oak Ltd. The only document (of 4) with end date = 2027';
const source: CitationResponse = {
  source_number: 1,
  filename: 'oak.txt',
  page: 1,
  section: '',
  chunk_id: 'c1',
  text: 'x',
  register_row: row,
};
const turn = { id: 'a', role: 'assistant', content: 'Oak Ltd [1].', sources: [source], timestamp: 1, registerNote: note };

describe("an answer that rests on a register's rows", () => {
  it('marks the source and says which row it is', () => {
    render(<CitationCard sourceNumber={1} filename="oak.txt" page={1} section="" registerRow={row} />);
    expect(screen.getByTestId('citation-register')).toHaveAttribute('title', row);
    expect(screen.getByRole('button', { name: /from a register/ })).toBeVisible();
    expect(stageLabel('reading_register')).toMatch(/registers/);
  });

  it('is kept in a saved chat, and dropped when it is not one', () => {
    const kept = sanitizeTurn(turn);
    expect(kept?.registerNote).toBe(note);
    expect(kept?.sources[0].register_row).toBe(row);
    const broken = sanitizeTurn({ ...turn, registerNote: 5, sources: [{ ...source, register_row: {} }] });
    expect(broken?.sources).toHaveLength(1);
    expect(broken?.sources[0]).not.toHaveProperty('register_row');
    expect(broken).not.toHaveProperty('registerNote');
  });

  it('says what was left out wherever the answer is copied to', () => {
    expect(withCitationFootnotes('Oak Ltd [1].', [source], note)).toContain(`Oak Ltd [1].\n\n${note}\n\n`);
    expect(chatToMarkdown([sanitizeTurn(turn)!])).toContain(note);
  });

  it('goes with Check again', () => {
    const item = { conversationId: 'c', conversationTitle: '', workspace: '', turn: sanitizeTurn(turn)!, question: '?' };
    expect(recheckRequest(item).sources).toEqual([
      { source_number: 1, filename: 'oak.txt', chunk_id: 'c1', register_row: row },
    ]);
  });
});
