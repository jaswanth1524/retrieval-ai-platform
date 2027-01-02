import { api } from '../api/client';
import { ApiClientError } from '../api/errors';

/** The tag every note carries: `docrag documents --tag note`, or the scope's tag, finds them. */
export const NOTE_TAG = 'note';

const MAX_TITLE_CHARS = 200;
const MAX_SLUG_CHARS = 60;
/** Names tried before giving up, when notes of the same question exist. */
const MAX_NAMES = 50;

/** "Who approves travel?" → "who-approves-travel", in any alphabet. */
function slug(question: string): string {
  const words = question.normalize('NFC').toLowerCase().match(/[\p{L}\p{M}\p{N}]+/gu) ?? [];
  let made = '';
  for (const word of words) {
    const next = made ? `${made}-${word}` : word;
    if ([...next].length > MAX_SLUG_CHARS) break;
    made = next;
  }
  return made || [...(words[0] ?? 'note')].slice(0, MAX_SLUG_CHARS).join('');
}

/** The document an answer written by hand becomes: the question its heading, so it is
 *  found and cited like any other section. */
export function noteText(question: string, answer: string, when: Date): string {
  const asked = question.replace(/\s+/g, ' ').trim();
  const day = [when.getFullYear(), when.getMonth() + 1, when.getDate()]
    .map((part) => String(part).padStart(2, '0'))
    .join('-');
  const head = asked.length <= MAX_TITLE_CHARS ? `# ${asked}` : `# Answer\n\n${asked}`;
  return `${head}\n\n${answer.trim()}\n\nThis answer was added by hand on ${day}.\n`;
}

/** Index ``answer`` as a document of its own; its name, once it can be searched. A note of
 *  the same question is never replaced: this one gets the next free name. */
export async function addAnswerNote(
  question: string,
  answer: string,
  workspace: string,
): Promise<string> {
  const text = noteText(question, answer, new Date());
  const base = `answers/${slug(question)}`;
  for (let attempt = 1; ; attempt += 1) {
    const name = attempt === 1 ? `${base}.md` : `${base}-${attempt}.md`;
    let accepted;
    try {
      accepted = await api.addNewDocument(name, text, [NOTE_TAG], workspace);
    } catch (err) {
      const taken =
        err instanceof ApiClientError && err.statusCode === 409 && err.message.includes('already indexed');
      if (taken && attempt < MAX_NAMES) continue;
      throw err;
    }
    const job = await api.pollDocumentJob(accepted.job_id, undefined, undefined, workspace);
    if (job.state === 'failed') throw new Error(job.error ?? 'It could not be indexed.');
    return job.result?.filename ?? accepted.filename;
  }
}
