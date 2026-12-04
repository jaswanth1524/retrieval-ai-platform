// Pass 28: a batch of questions, text checked against the documents, answer keys.
import { answerStream, expect, test } from '../fixtures';
import { ask, open } from '../helpers';

test('a batch of questions is asked from the palette and its answers saved', async ({ page, api }) => {
  await open(page);
  await page.keyboard.press('ControlOrMeta+k');
  await page.getByRole('combobox').fill('batch');
  await page.getByRole('option', { name: /Ask a batch of questions/ }).click();
  const dialog = page.getByTestId('batch-dialog');
  await dialog.getByTestId('batch-questions').fill('How long is leave?\nIs travel paid?');
  await dialog.getByTestId('batch-start').click();
  await expect(dialog.getByTestId('batch-answer')).toHaveCount(2);
  await expect(dialog).toContainText('Answer to Is travel paid?');
  expect(api.batchQuestions).toEqual(['How long is leave?', 'Is travel paid?']);
  const download = page.waitForEvent('download');
  await dialog.getByTestId('batch-export-csv').click();
  expect((await download).suggestedFilename()).toBe('docrag-batch.csv');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
});

test('text is checked against the documents, a passage per sentence', async ({ page, api }) => {
  api.verifyResult = {
    sentences: [
      { sentence: 'DocRAG uses hybrid retrieval.', status: 'supported', filename: 'guide.md', page: 1, chunk_id: 'c1', quote: 'hybrid retrieval' },
      { sentence: 'It runs on the moon.', status: 'unsupported' },
    ],
  };
  await open(page);
  await page.keyboard.press('ControlOrMeta+k');
  await page.getByRole('combobox').fill('check text');
  await page.getByRole('option', { name: /Check text against the documents/ }).click();
  const dialog = page.getByTestId('verify-dialog');
  await dialog.getByTestId('verify-text').fill('DocRAG uses hybrid retrieval. It runs on the moon.');
  await dialog.getByTestId('verify-run').click();
  await expect(dialog.getByTestId('verify-sentence')).toHaveCount(2);
  await expect(dialog.getByTestId('verify-sentence').nth(1)).toContainText('Not found');
  expect(api.verifyBodies[0]).toEqual({ text: 'DocRAG uses hybrid retrieval. It runs on the moon.' });
});

test('r regenerates the latest answer from the keyboard', async ({ page, api }) => {
  api.stream = answerStream();
  await open(page);
  await ask(page);
  await expect(page.getByTestId('chat-message-regenerate').last()).toBeVisible();
  await page.locator('body').click({ position: { x: 5, y: 5 } });
  const asked = page.waitForRequest((request) => request.url().includes('/questions/stream'));
  await page.keyboard.press('r');
  await asked;
});

test('"Also search" sends the workspaces and opens a citation where it lives', async ({ page, api }) => {
  api.config = { workspaces_enabled: true, feedback_enabled: true };
  api.workspaceNames = ['legal'];
  api.stream = answerStream('An NDA lasts two years [1].', {
    sources: [
      {
        source_number: 1,
        filename: 'nda.md',
        page: 1,
        section: 'NDA',
        chunk_id: 'n1',
        text: 'An NDA lasts two years.',
        workspace: 'legal',
      },
    ],
  });
  await open(page);
  await page.getByTestId('composer-scope-button').click();
  await page.getByTestId('scope-workspace').first().check();
  await page.keyboard.press('Escape');
  const viewerRead = page.waitForRequest(
    (request) => request.url().includes('/documents/nda.md/content') && request.headers()['x-workspace'] === 'legal',
  );
  await ask(page, 'How long is an NDA?');
  expect(api.questionBodies.at(-1)?.workspaces).toEqual(['default', 'legal']);
  await page.getByTestId('citation-card').first().click();
  await viewerRead;
  // Not rated: its text would be kept in one workspace.
  await expect(page.getByTestId('chat-message-feedback-up')).toHaveCount(0);
});
