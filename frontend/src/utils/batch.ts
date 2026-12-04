import type { BatchJobResponse } from '../api/types';
import { toCsv } from './csv';

// The server's cap on one batch (BatchQuestionRequest.questions).
export const MAX_BATCH_QUESTIONS = 20;

/** One question per non-empty line, at most MAX_BATCH_QUESTIONS. */
export function batchQuestions(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .slice(0, MAX_BATCH_QUESTIONS);
}

/** The batch's answers as CSV: question, answer, status, cited files. Through the
 *  shared writer, which defuses a cell starting like a formula (an answer quotes
 *  documents, and a document can say "=HYPERLINK(...)"). */
export function batchCsv(job: BatchJobResponse): string {
  return toCsv(
    ['question', 'answer', 'status', 'sources'],
    job.answers.map((item) => [
      item.question,
      item.answer?.answer ?? '',
      item.error ? `error: ${item.error}` : (item.answer?.answer_status ?? ''),
      [...new Set((item.answer?.sources ?? []).map((source) => source.filename))].join('; '),
    ]),
  );
}

/** The batch's answers as Markdown, a heading per question. */
export function batchMarkdown(job: BatchJobResponse): string {
  return job.answers
    .map((item) => {
      const sources = (item.answer?.sources ?? [])
        .map((source) => `[${source.source_number}] ${source.filename}${source.page ? ` p.${source.page}` : ''}`)
        .join('\n');
      const body = item.error ? `_Not answered: ${item.error}_` : (item.answer?.answer ?? '');
      return `## ${item.question}\n\n${body}${sources ? `\n\n${sources}` : ''}\n`;
    })
    .join('\n');
}
