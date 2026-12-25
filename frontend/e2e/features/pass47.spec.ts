import { answerStream, expect, test } from '../fixtures';
import { ask, open } from '../helpers';

test('on a phone the Reader/Engineer switch keeps its labels, and the header fits', async ({
  page,
  api,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  api.config = { ...api.config, workspaces_enabled: true };
  api.workspaceNames = ['a-workspace-with-a-long-name'];
  api.stream = answerStream('DocRAG uses hybrid retrieval [1].');
  await open(page);
  await ask(page);

  for (const [mode, label] of [['reader', 'Read'], ['engineer', 'Eng']]) {
    const button = page.getByTestId(`mode-${mode}`);
    await expect(button.getByText(label, { exact: true })).toBeVisible();
    expect((await button.innerText()).trim()).not.toBe('');
  }
  const header = page.locator('.chat-header');
  expect(await header.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
  const chooser = await page.getByTestId('chat-header-workspace').boundingBox();
  // 9ch, not the 14ch of a wide window.
  expect(chooser!.width).toBeLessThan(100);
});

test('a docked document stays out of a printed conversation', async ({ page, api }) => {
  await page.setViewportSize({ width: 1500, height: 900 });
  api.stream = answerStream('DocRAG uses hybrid retrieval [1].');
  await open(page);
  await ask(page);
  await page.getByTestId('citation-card').first().click();
  await page.getByTestId('viewer-dock').click();
  await expect(page.locator('.app-shell--viewer-docked')).toBeVisible();

  await page.emulateMedia({ media: 'print' });
  await expect(page.getByTestId('document-viewer')).toBeHidden();
  await expect(page.getByText('DocRAG uses hybrid retrieval')).toBeVisible();
  // Nor is its room kept free beside the text.
  expect(
    await page.locator('.app-shell').evaluate((el) => getComputedStyle(el).paddingRight),
  ).toBe('0px');
});

test('an API key works in a browser that stores nothing', async ({ page, api }) => {
  await page.addInitScript(() => {
    Storage.prototype.setItem = () => {
      throw new DOMException('blocked', 'QuotaExceededError');
    };
  });
  api.apiKey = 'secret-key';
  await page.goto('/');
  await page.getByTestId('open-settings').click();
  await page.getByTestId('settings-api-key').fill('secret-key');
  await page.getByTestId('settings-save').click();

  await expect(page.getByTestId('context-panel-footer')).toContainText('api ok');
  await expect(page.getByTestId('question-textarea')).toBeEnabled();
});
