import { describe, expect, it } from 'vitest';
import type { QueryLogEntryResponse } from '../../src/api/types';
import { UNCOVERED, groupQuestions, mergeQueryLogs, stillUnanswered } from '../../src/utils/questions';

function entry(question: string, createdAt: number, status = 'ok'): QueryLogEntryResponse {
  return { created_at: createdAt, question, status, top_score: null, mode: 'question', trace_id: null };
}

describe('asked questions', () => {
  it('lists as unanswered only what wasn’t answered the last time it was asked', () => {
    const rows = groupQuestions([
      entry('Leave policy?', 30),
      entry('Parking?', 20, UNCOVERED),
      entry('leave  policy?', 10, UNCOVERED),
    ]);
    const leave = rows.find((row) => row.question === 'Leave policy?')!;
    expect(leave.count).toBe(2);
    expect(leave.unanswered).toBe(1);
    expect(stillUnanswered(leave)).toBe(false);
    expect(rows.filter(stillUnanswered).map((row) => row.question)).toEqual(['Parking?']);
  });

  it('adds older unanswered asks after the latest window, each once', () => {
    const recent = [entry('b', 20, UNCOVERED), entry('a', 10)];
    const uncovered = [entry('b', 20, UNCOVERED), entry('old', 5, UNCOVERED)];
    expect(mergeQueryLogs(recent, uncovered).map((row) => row.question)).toEqual(['b', 'a', 'old']);
  });
});
