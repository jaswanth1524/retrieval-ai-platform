// Server stage labels mapped to what the reader sees. Anything the server sends that
// isn't listed here falls back to the generic label, so a new backend stage can never
// surface a raw protocol string in the UI or break an older frontend.
const STAGE_LABELS: Record<string, string> = {
  condensing: 'reading the conversation…',
  searching: 'searching documents…',
  waiting_for_model: 'waiting for the model — another question is using it…',
  joining_identical_question: 'the same question is being answered — waiting for it…',
  calculating: 'calculating over the spreadsheet…',
  reading_register: 'looking it up in the registers…',
  reading: 'reading the passages…',
  verifying_citations: 'checking citations…',
  continuing: 'continuing the answer…',
  reading_documents: 'reading the document…',
  summarizing: 'taking notes…',
  combining: 'combining notes…',
};
export const DEFAULT_STAGE_LABEL = 'retrieving…';
/** When the question in flight was asked and its current stage began (epoch ms), and how
 *  long the local model should take to read the prompt (the server's estimate). */
export interface StageTiming {
  askedAt: number;
  stageStartedAt: number;
  etaMs: number | null;
}

export function stageLabel(stage: string, progress?: { step: number; steps: number }): string {
  if (stage === 'summarizing' && progress && progress.steps > 1) {
    return `taking notes, part ${progress.step} of ${progress.steps}…`;
  }
  return STAGE_LABELS[stage] ?? DEFAULT_STAGE_LABEL;
}
