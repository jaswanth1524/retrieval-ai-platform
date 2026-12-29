// Scheduled questions (SCHEDULED_QUESTIONS_ENABLED): add one, ask it now, read the change.
import { expect, test } from '../fixtures';
import { open } from '../helpers';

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
