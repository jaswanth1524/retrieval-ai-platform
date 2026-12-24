import type { Page } from '@playwright/test';
import { answerStream, expect, test } from '../fixtures';

// Phone width: a row's actions are in its "⋯" menu, drawn over the rows below it.
test.use({ viewport: { width: 390, height: 844 } });

/** The open menu's items with something else on top where a finger would land. */
const covered = (page: Page) =>
  page.getByRole('menuitem').evaluateAll((items) =>
    items
      .filter((item) => {
        const box = item.getBoundingClientRect();
        const at = [0.1, 0.5].map((x) =>
          document.elementFromPoint(box.x + box.width * x, box.y + box.height / 2),
        );
        return at.some((top) => !item.contains(top));
      })
      .map((item) => item.textContent),
  );

test('a conversation’s menu can be tapped, over the conversations below it', async ({ page }) => {
  await page.addInitScript(() => {
    const at = Date.now();
    localStorage.setItem(
      'docrag-chat-history',
      JSON.stringify({
        version: 2,
        activeConversationId: 'c0',
        conversations: Array.from({ length: 6 }, (_, index) => ({
          id: `c${index}`,
          title: `Conversation number ${index}`,
          createdAt: at,
          updatedAt: at - index * 1000,
          turns: [
            { id: `q${index}`, role: 'user', content: 'Q?', sources: [], timestamp: at, timings: null, traceId: null },
          ],
        })),
      }),
    );
  });
  await page.goto('/');
  await page.getByTestId('rail-chat').click();
  // The open one, and one that isn't.
  for (const index of [0, 1]) {
    await page.getByRole('button', { name: `Actions for Conversation number ${index}` }).click();
    await expect(page.getByRole('menuitem', { name: 'Rename' })).toBeVisible();
    expect(await covered(page)).toEqual([]);
    await page.keyboard.press('Escape');
  }
  await page.getByRole('button', { name: 'Actions for Conversation number 0' }).click();
  await page.getByRole('menuitem', { name: 'Rename' }).click();
  const field = page.getByRole('dialog').getByRole('textbox');
  await expect(field).toHaveValue('Conversation number 0');
  const box = (await field.boundingBox())!;
  expect(box.width).toBeGreaterThan(200);
  expect(box.x + box.width).toBeLessThanOrEqual(390);
});

test('a document’s menu can be tapped, over the documents below it', async ({ page, api }) => {
  api.documents = Array.from({ length: 6 }, (_, index) => `doc${index}.md`);
  await page.goto('/');
  await page.getByTestId('rail-corpus').click();
  await page.getByRole('button', { name: 'More actions for doc0.md' }).click();
  await expect(page.getByTestId('corpus-menu-delete')).toBeVisible();
  expect(await covered(page)).toEqual([]);
});

test('a group’s heading is above its first conversation, not beside it', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.addInitScript(() => {
    const at = Date.now();
    localStorage.setItem(
      'docrag-chat-history',
      JSON.stringify({
        version: 2,
        activeConversationId: 'c0',
        conversations: [
          {
            id: 'c0',
            title: 'A conversation with a fairly long title',
            createdAt: at,
            updatedAt: at,
            pinned: true,
            turns: [
              { id: 'q', role: 'user', content: 'Q?', sources: [], timestamp: at, timings: null, traceId: null },
            ],
          },
          { id: 'c1', title: 'Another one', createdAt: at, updatedAt: at, turns: [
            { id: 'q1', role: 'user', content: 'Q?', sources: [], timestamp: at, timings: null, traceId: null },
          ] },
        ],
      }),
    );
  });
  await page.goto('/');
  await page.getByTestId('rail-chat').click();
  const heading = await page.getByTestId('conversation-group').first().boundingBox();
  const row = await page.locator('.conversation-list__row').first().boundingBox();
  expect(heading!.y + heading!.height).toBeLessThanOrEqual(row!.y + 1);
  // The row and its delete confirm have the panel's whole width.
  expect(row!.width).toBeGreaterThan(200);
  await page.locator('.conversation-list__row').first().hover();
  await page.getByRole('button', { name: /^Delete A conversation/ }).click();
  const panel = await page.locator('.context-panel').boundingBox();
  const confirm = await page.locator('.conversation-list__confirm button').last().boundingBox();
  expect(confirm!.x + confirm!.width).toBeLessThanOrEqual(panel!.x + panel!.width);
  await page.locator('.conversation-list__confirm button').first().click();

  // Everything else that takes the row's place, and the row beside its checkbox.
  const fits = async (selector: string) => {
    const box = (await page.locator(selector).first().boundingBox())!;
    expect(box.width).toBeGreaterThan(200);
    expect(box.x).toBeGreaterThanOrEqual(panel!.x);
    expect(box.x + box.width).toBeLessThanOrEqual(panel!.x + panel!.width);
    expect(box.y).toBeGreaterThanOrEqual(heading!.y + heading!.height - 1);
  };
  for (const action of [/^Rename A conversation/, /^Label A conversation/]) {
    await page.locator('.conversation-list__row').first().hover();
    await page.locator('.conversation-list__row').first().getByRole('button', { name: action }).click();
    await fits('.conversation-list__edit');
    await page.keyboard.press('Escape');
  }
  await page.getByRole('button', { name: 'Select', exact: true }).click();
  await fits('.conversation-list__row');
  const pick = (await page.getByTestId('conversation-pick').first().boundingBox())!;
  const beside = (await page.locator('.conversation-list__row').first().boundingBox())!;
  expect(pick.y).toBeGreaterThan(beside.y);
  expect(pick.y + pick.height).toBeLessThan(beside.y + beside.height);
});

test('the conversation header fits its column at every width, cost and all', async ({ page, api }) => {
  test.slow(); // Two sweeps of 161 widths.
  // A hosted model's answers show a cost: that label, the workspace chooser and the
  // open inspector together pushed the last controls over the inspector at 1440 px.
  api.config = { workspaces_enabled: true, shares_enabled: true };
  api.workspaceNames = ['legal'];
  api.stream = answerStream(undefined, {
    usage: { prompt_tokens: 12_345, completion_tokens: 678, cost_usd: 0.001234 },
  });
  await page.setViewportSize({ width: 1440, height: 860 });
  await page.goto('/');
  await page.getByTestId('question-textarea').fill('How is retrieval fused?');
  await page.getByTestId('question-submit').click();
  await expect(page.getByTestId('citation-card').first()).toBeVisible();
  const header = page.locator('.chat-header');
  const tooWide = async () => {
    const found: string[] = [];
    // Fine steps: the header overflowed in bands of 8 px, between steps of 40.
    for (let width = 360; width <= 1640; width += 8) {
      await page.setViewportSize({ width, height: 860 });
      // The panels close or open a moment after the resize: two frames, then the width.
      const over = () =>
        header.evaluate(async (el) => {
          for (let i = 0; i < 2; i += 1) await new Promise(requestAnimationFrame);
          return el.scrollWidth - el.clientWidth;
        });
      await expect.poll(over, { timeout: 500 }).toBeLessThanOrEqual(0).catch(async () => {
        found.push(`${width}px: ${await over()}`);
      });
    }
    return found;
  };
  expect(await tooWide()).toEqual([]);
  await expect(page.getByTestId('chat-header-usage')).toBeVisible();
  await page.getByTestId('chat-header-clear').click();
  await expect(page.locator('.chat-header__confirm')).toBeVisible();
  expect(await tooWide()).toEqual([]);
});
