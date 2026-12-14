// The document viewer: find, passage links, outline.
import { answerStream, expect, test } from '../fixtures';
import { open, ask } from '../helpers';

test('the viewer finds a word among its passages', async ({ page, api }) => {
  api.stream = answerStream();
  await open(page);
  await ask(page);
  await page.getByTestId('citation-card').first().click();
  const viewer = page.getByRole('dialog');
  await viewer.getByTestId('viewer-find-open').click();
  await viewer.getByTestId('viewer-find-input').fill('fusion');
  await expect(viewer.getByTestId('viewer-find-count')).toHaveText('1 of 1');
  await expect(viewer.getByTestId('viewer-found')).toHaveText('Fusion');
});

test('a passage link opens the viewer at that passage', async ({ page, api }) => {
  api.stream = answerStream();
  await open(page);
  await page.evaluate(() => {
    window.location.hash = 'd=guide.md';
  });
  await expect(page.getByRole('dialog')).toContainText('guide.md');
  await expect(page.getByTestId('viewer-copy-link')).toBeVisible();
});

test('the viewer lists a document\'s contents and opens a section', async ({ page, api }) => {
  api.stream = answerStream('DocRAG uses hybrid retrieval [1].');
  await open(page);
  await ask(page);
  await page.getByTestId('citation-card').first().click();
  await page.getByTestId('viewer-outline-open').click();
  await expect(page.getByTestId('viewer-outline-entry')).toHaveCount(2);
  await page.getByTestId('viewer-outline-entry').first().click();
  await expect(page.getByTestId('viewer-outline')).toHaveCount(0);
});

/** A one-page PDF whose page says ``lines`` (Helvetica, one line each), offsets exact. */
function pdfWithLines(lines: string[]): Buffer {
  const text = lines
    .map((line, index) => `BT /F1 14 Tf 72 ${720 - index * 24} Td (${line}) Tj ET`)
    .join('\n');
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
    `<< /Length ${text.length} >>\nstream\n${text}\nendstream`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ];
  let body = '%PDF-1.4\n';
  const offsets: number[] = [];
  objects.forEach((object, index) => {
    offsets.push(body.length);
    body += `${index + 1} 0 obj\n${object}\nendobj\n`;
  });
  const xref = body.length;
  body += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets) body += `${String(offset).padStart(10, '0')} 00000 n \n`;
  body += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(body, 'latin1');
}

test('the cited quote is marked on the original PDF page', async ({ page, api }) => {
  api.config = { raw_documents_enabled: true };
  api.documents = ['policy.pdf'];
  api.reindexableFilenames = ['policy.pdf'];
  api.originals = {
    'policy.pdf': pdfWithLines([
      'Travel Policy',
      'Flights must be booked at least fourteen',
      'days ahead of the trip. Meals are covered.',
    ]),
  };
  api.contentChunks = [
    {
      chunk_id: 'p1',
      page: 1,
      section: 'Travel',
      text: 'Flights must be booked at least fourteen days ahead of the trip.',
      chunk_ordinal: 1,
    },
  ];
  api.searchResults = [
    {
      rank: 1,
      filename: 'policy.pdf',
      page: 1,
      section: 'Travel',
      chunk_id: 'p1',
      chunk_ordinal: 1,
      text: 'Flights must be booked at least fourteen days ahead of the trip.',
      retrieval_score: 0.03,
      rerank_score: 0.9,
      spans: [{ start: 0, end: 64, quote: 'booked at least fourteen days ahead of the trip' }],
    },
  ];
  await page.goto('/');
  await page.getByTestId('rail-search').click();
  await page.getByTestId('search-input').fill('flights');
  await page.getByTestId('search-submit').click();
  await page.getByTestId('search-result').click();
  const viewer = page.getByRole('dialog');
  await viewer.getByTestId('viewer-mode-original').click();
  await expect(viewer.getByTestId('viewer-pdf-quote')).toContainText('The quoted passage is marked.');
  await expect(viewer.locator('.pdf-quote__mark')).toHaveCount(2);
  // The passages stay out of sight in this mode (their display: flex beat [hidden]).
  await expect(viewer.getByTestId('viewer-chunk')).toHaveCount(1);
  await expect(viewer.getByTestId('viewer-chunk')).toBeHidden();
  await viewer.getByTestId('viewer-pdf-browser').click();
  await expect(viewer.getByTestId('viewer-original-frame')).toBeVisible();
});
