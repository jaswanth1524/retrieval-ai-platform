import { describe, expect, it } from 'vitest';
import type { CitationResponse } from '../../src/api/types';
import type { ChatTurn } from '../../src/components/ChatMessage';
import {
  chatToMarkdown,
  citedSourcesCsv,
  passageLinksIn,
  safeFilename,
  savedAnswersToMarkdown,
} from '../../src/utils/exportChat';
import { chatToHtml, escapeHtml } from '../../src/utils/exportHtml';

describe('exports', () => {
  const turns: ChatTurn[] = [
    { id: 'u', role: 'user', content: 'What is <b>leave</b>?', sources: [], timestamp: 0, timings: null, traceId: null },
    {
      id: 'a',
      role: 'assistant',
      content: 'Employees get **twenty** days [1].\n\n<script>alert(1)</script>\n\n![chart](http://x/y.png)',
      sources: [
        {
          source_number: 1,
          filename: 'policy.pdf',
          page: 3,
          section: 'Leave',
          chunk_id: 'c1',
          text: '',
          spans: [{ start: 0, end: 10, quote: 'twenty days of leave' }],
        },
      ],
      timestamp: 0,
      timings: null,
      traceId: null,
    },
  ];

  it('puts the title and each source quote in the Markdown', () => {
    const md = chatToMarkdown(turns, 'Leave questions');
    expect(md.startsWith('# Leave questions\n\n')).toBe(true);
    expect(md).toContain('[1] policy.pdf · p.3 · Leave\n> twenty days of leave');
  });

  it('writes one self-contained page with nothing executable or fetched', async () => {
    const html = await chatToHtml(turns, 'Leave <questions>');
    expect(html).toContain('<title>Leave &lt;questions&gt;</title>');
    expect(html).toContain('<strong>twenty</strong>');
    expect(html).toContain('What is &lt;b&gt;leave&lt;/b&gt;?');
    expect(html).toContain('<blockquote dir="auto">twenty days of leave</blockquote>');
    expect(html).toContain('[chart]');
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('<img');
    expect(html).toContain("default-src 'none'");
    expect(escapeHtml(`"'&`)).toBe('&quot;&#39;&amp;');
  });
});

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

describe('exported links of an answer drawn from several workspaces', () => {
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

describe('cited sources CSV', () => {
  const source = (overrides: Partial<CitationResponse> = {}): CitationResponse => ({
    source_number: 1,
    filename: 'guide.md',
    page: 2,
    section: 'Intro',
    chunk_id: 'c1',
    text: 'Alpha.',
    ...overrides,
  });

  it('lists each source under its answer and question, quotes included, formulas defused', () => {
    const turns: ChatTurn[] = [
      { id: 'q', role: 'user', content: '=SUM(A1)', sources: [], timestamp: 1, timings: null, traceId: null },
      {
        id: 'a',
        role: 'assistant',
        content: 'Alpha [1].',
        sources: [source({ spans: [{ start: 0, end: 6, quote: 'Alpha.' }] }), source({ source_number: 2, page_end: 3 })],
        timestamp: 2,
        timings: null,
        traceId: null,
      },
    ];
    const lines = citedSourcesCsv(turns, 'Guide talk').trimEnd().split('\r\n');
    expect(lines[0]).toBe('conversation,question,answer,source,filename,page,section,chunk_id,quote');
    expect(lines[1]).toBe("Guide talk,'=SUM(A1),1,1,guide.md,p.2,Intro,c1,Alpha.");
    expect(lines).toHaveLength(3);
    expect(lines[2]).toContain('guide.md,p.2–3,Intro,c1,');
  });
});

describe('names of downloads', () => {
  it('keep the letters of every alphabet', () => {
    expect(safeFilename('docrag-Договор аренды.md')).toBe('docrag-Договор-аренды.md');
    expect(safeFilename('docrag-Größe & Maß.md')).toBe('docrag-Größe-Maß.md');
    expect(safeFilename('docrag-契約/賃貸?.md')).toBe('docrag-契約-賃貸-.md');
    expect(safeFilename('docrag-हिन्दी.md')).toBe('docrag-हिन्दी.md');
  });
});
