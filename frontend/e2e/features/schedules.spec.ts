// Scheduled questions (SCHEDULED_QUESTIONS_ENABLED): add one, ask it now, read the change.
import { expect, test } from '../fixtures';
import { ask, open } from '../helpers';

test('a question is scheduled, asked again, and its change read', async ({ page, api }) => {
  api.config = { scheduled_questions_enabled: true };
  await open(page);
  await page.keyboard.press('ControlOrMeta+Comma');
  await page.getByTestId('schedule-question').fill('What is the notice period?');
  await page.getByTestId('schedule-every').selectOption({ label: 'every week' });
  await page.getByTestId('schedule-add').click();
  const row = page.getByTestId('scheduled-question');
  await expect(row).toContainText('every week · no change so far');
  expect(api.schedules[0]).toMatchObject({ question: 'What is the notice period?', every_hours: 168 });

  await page.getByTestId('schedule-run').click();
  await expect(row).toContainText('other figures');
  await row.locator('summary').click();
  await expect(page.getByTestId('schedule-change')).toContainText('After: The notice period is 60 days');

  await page.getByTestId('schedule-delete').click();
  await page.getByTestId('schedule-delete-confirm').click();
  await expect(row).toHaveCount(0);
  expect(api.schedules).toEqual([]);
});

test('nothing of it is shown while the server has it off', async ({ page }) => {
  await open(page);
  await page.keyboard.press('ControlOrMeta+Comma');
  await expect(page.getByTestId('settings-single-keys')).toBeVisible();
  await expect(page.getByTestId('scheduled-questions')).toHaveCount(0);
});

test('an answer’s question is taken to the schedule form with its documents', async ({ page, api }) => {
  api.config = { scheduled_questions_enabled: true };
  api.documents = ['guide.md', 'notes.md'];
  await open(page);
  await page.getByTestId('composer-scope-button').click();
  await page.getByRole('checkbox', { name: 'guide.md' }).check();
  await page.keyboard.press('Escape');
  await ask(page, 'What is the notice period?');
  await page.getByTestId('chat-message-schedule').click();
  await expect(page.getByTestId('schedule-question')).toHaveValue('What is the notice period?');
  await expect(page.getByTestId('schedule-question')).toBeFocused();
  await expect(page.getByTestId('schedule-question')).toBeInViewport();
  await page.getByTestId('schedule-add').click();
  await expect(page.getByTestId('scheduled-question')).toContainText('What is the notice period?');
  expect(api.schedules[0]).toMatchObject({ filenames: ['guide.md'], tags: [] });

  // Opened the usual way, the form is empty again.
  await page.keyboard.press('Escape');
  await page.keyboard.press('ControlOrMeta+Comma');
  await expect(page.getByTestId('schedule-question')).toHaveValue('');
  await expect(page.getByTestId('schedule-within')).toHaveCount(0);
  await page.keyboard.press('Escape');

  // Not for a key that may only read.
  api.access = 'read';
  await page.reload();
  await expect(page.getByTestId('chat-message-save')).toBeVisible();
  await expect(page.getByTestId('chat-message-schedule')).toHaveCount(0);
});
