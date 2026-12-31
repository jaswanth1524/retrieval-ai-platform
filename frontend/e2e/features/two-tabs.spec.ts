import type { Route } from '@playwright/test';
import { answerStream, expect, test } from '../fixtures';
import { ask, open } from '../helpers';

/** Holds every question's stream until ``release(question)``. */
function heldStreams() {
  const held = new Map<string, () => void>();
  return {
    stream: async (route: Route) => {
      const { question } = route.request().postDataJSON() as { question: string };
      await new Promise<void>((resolve) => held.set(question, resolve));
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: answerStream(`About ${question} [1].`),
      });
    },
    waiting: (question: string) => held.has(question),
    release: (question: string) => held.get(question)?.(),
  };
}

test('two tabs asking in one conversation at once keep both questions', async ({ page, api, consoleErrors }) => {
  await open(page);
  await ask(page, 'The first question');

  const other = await page.context().newPage();
  other.on('console', (message) => message.type() === 'error' && consoleErrors.push(message.text()));
  other.on('pageerror', (error) => consoleErrors.push(`pageerror: ${error.message}`));
  await api.install(other);
  await open(other);
  await expect(other.getByTestId('chat-thread')).toContainText('The first question');

  const streams = heldStreams();
  api.stream = streams.stream;
  for (const [tab, question] of [[page, 'Asked in tab one'], [other, 'Asked in tab two']] as const) {
    await tab.getByTestId('question-textarea').fill(question);
    await tab.getByTestId('question-textarea').press('Enter');
    await expect.poll(() => streams.waiting(question)).toBe(true);
  }
  streams.release('Asked in tab two');
  await expect(other.getByTestId('question-submit')).toHaveText('Ask');
  streams.release('Asked in tab one');
  await expect(page.getByTestId('question-submit')).toHaveText('Ask');

  const expectAll = async (tab: typeof page) => {
    for (const text of ['The first question', 'Asked in tab one', 'Asked in tab two']) {
      await expect(tab.getByTestId('chat-thread').getByText(text, { exact: true })).toHaveCount(1);
    }
    await expect(tab.getByTestId('chat-thread')).toContainText('About Asked in tab one');
    await expect(tab.getByTestId('chat-thread')).toContainText('About Asked in tab two');
  };
  await expectAll(page);
  await expectAll(other);
  await page.reload();
  await expectAll(page);
});
