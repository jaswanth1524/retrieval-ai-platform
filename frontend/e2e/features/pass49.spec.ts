// Pass 49: the chat history kept on the server, and a workspace's word list.
import { answerStream, expect, GUIDE_SOURCE, MockApi, test } from '../fixtures';
import { ask, open } from '../helpers';

test('chats asked about once open on another device, and changes go both ways', async ({
  page,
  api,
  browser,
}) => {
  api.config = { chat_history_enabled: true };
  api.stream = answerStream('DocRAG uses hybrid retrieval [1].');
  await open(page);
  await ask(page, 'What does the laptop ask?');
  const question = page.getByText('Keep the chat in this browser on the server too?');
  await expect(question).toBeVisible();
  expect(api.chats.size).toBe(0);
  await page.getByRole('button', { name: 'Keep them' }).click();
  await expect.poll(() => api.chats.size).toBe(1);

  const context = await browser.newContext();
  const phone = await context.newPage();
  await api.install(phone);
  await open(phone);
  await phone.getByTestId('rail-chat').click();
  const there = phone.getByTestId('conversation-item').filter({ hasText: 'What does the laptop ask?' });
  await expect(there).toHaveCount(1);
  await there.getByRole('button', { name: /What does the laptop ask/ }).first().click();
  await expect(phone.getByText('DocRAG uses hybrid').first()).toBeVisible();
  await ask(phone, 'And the phone?');
  const [id] = [...api.chats.keys()];
  await expect.poll(() => api.chats.get(id)?.conversation?.turns.length).toBe(4);

  // Back in front, the laptop shows what the phone asked.
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(page.getByText('And the phone?').first()).toBeVisible();

  await page.getByTestId('open-settings').click();
  await expect(page.getByTestId('server-history')).toContainText('your key (alice)');
  await expect(page.getByTestId('server-history-all')).toBeChecked();
  await page.getByTestId('server-history-off').check();
  await expect(page.getByTestId('server-history')).toContainText('Nothing is sent or fetched');
  await context.close();
});

test('without the setting, nothing about it shows and nothing is asked', async ({ page, api }) => {
  await open(page);
  await ask(page);
  await page.getByTestId('open-settings').click();
  await expect(page.getByTestId('server-history')).toHaveCount(0);
  expect(api).toBeInstanceOf(MockApi);
  expect(api.chats.size).toBe(0);
});

test('a word list is written, saved and shown again', async ({ page, api }) => {
  api.glossary = [{ term: 'PTO', meaning: 'annual leave' }];
  await open(page);
  await page.getByTestId('open-settings').click();
  await page.getByTestId('settings-admin-toggle').locator('summary').click();
  const text = page.getByTestId('word-list-text');
  await expect(text).toHaveValue(/PTO.*annual leave/);
  await text.fill('PTO = annual leave\nWFH = working from home');
  await page.getByTestId('word-list-save').click();
  await expect.poll(() => api.glossary).toEqual([
    { term: 'PTO', meaning: 'annual leave' },
    { term: 'WFH', meaning: 'working from home' },
  ]);
});

test('a figure worked out over a sheet says how many rows it came from', async ({ page, api }) => {
  const calculation = {
    query: { operation: 'sum', column: 'Q1', sheet: 'Sales', filters: [], group_by: null },
    value: '1,300',
    rows_used: 412,
    rows_skipped: 3,
    text: 'Calculated from every row of the sheet "Sales": sum of "Q1" = 1,300.',
  };
  api.stream = answerStream('The total of Q1 is 1,300 [1].', {
    sources: [{ ...GUIDE_SOURCE, calculation }],
  });
  await open(page);
  await ask(page, 'What is the total of Q1?');
  const card = page.getByTestId('chat-message-sources').getByTestId('citation-calculation');
  await expect(card).toHaveText('Calculated from 412 rows; 3 skipped');
  // Kept with the chat.
  await page.reload();
  await expect(page.getByTestId('citation-calculation').first()).toBeVisible();
});
