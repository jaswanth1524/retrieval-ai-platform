import { describe, expect, it } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { basketPassage } from '../../src/utils/collected';
import { chatToMarkdown, passageLinksIn, savedAnswersToMarkdown } from '../../src/utils/exportChat';

const HERE = { origin: 'http://h', pathname: '/' };
const source = (extra: Partial<CitationResponse> = {}): CitationResponse => ({
  source_number: 1,
  filename: 'nda.pdf',
  page: 2,
  section: 'Terms',
  chunk_id: 'c1',
  text: 'Text',
  ...extra,
});
const turn = (...sources: CitationResponse[]): ChatTurn => ({
  id: 'a',
  role: 'assistant',
  content: 'Two years [1].',
  sources,
  timestamp: 1,
  timings: null,
  traceId: null,
});

describe('pass 46: exported links of an answer drawn from several workspaces', () => {
  it('each opens in the workspace its passage is in', () => {
    const linkOf = passageLinksIn('team', HERE);
    expect(linkOf(source({ workspace: 'legal' }))).toBe('http://h/#d=nda.pdf&k=c1&w=legal');
    // "" is the default workspace, not "none given".
    expect(linkOf(source({ workspace: '' }))).toBe('http://h/#d=nda.pdf&k=c1');
    // An ordinary answer's sources name none: the conversation's.
    expect(linkOf(source())).toBe('http://h/#d=nda.pdf&k=c1&w=team');
    expect(linkOf(source({ workspace: null }))).toBe('http://h/#d=nda.pdf&k=c1&w=team');
  });

  it('in the conversation and in the saved answers', () => {
    const answer = turn(source({ workspace: 'legal' }));
    expect(chatToMarkdown([answer], 'T', passageLinksIn('team', HERE))).toContain('&w=legal)');
    const saved = savedAnswersToMarkdown(
      [{ conversationTitle: 'T', question: 'How long?', turn: answer, workspace: 'team' }],
      true,
    );
    expect(saved).toContain('&w=legal)');
  });
});

describe('pass 46: what the basket keeps of a passage', () => {
  it('its place, and the start of its text on one line', () => {
    const passage = { chunk_id: 'c1', page: 3, page_end: 4, section: 'Setup', text: `Install\n  first. ${'x'.repeat(300)}` };
    const kept = basketPassage('guide.pdf', passage);
    expect(kept).toEqual({
      chunkId: 'c1',
      filename: 'guide.pdf',
      page: 3,
      pageEnd: 4,
      section: 'Setup',
      snippet: `Install first. ${'x'.repeat(185)}`,
    });
    // A cited source may come without its text.
    expect(basketPassage('guide.pdf', { chunk_id: 'c1', page: 3, section: '' })).toMatchObject({
      pageEnd: null,
      snippet: '',
    });
  });
});
