import type { Route } from '@playwright/test';
import { answerStream, expect, sse, test } from '../fixtures';
import { DEFAULT_QUESTION, askWithButton, open } from '../helpers';

const ANSWER = 'DocRAG uses hybrid retrieval [1].';

/** The first events of an answer on a connection that then closes. */
function dropped(events: number) {
  const body = answerStream(ANSWER)
    .split('\n\n')
    .slice(0, events)
    .map((frame, index) => `id: ${index + 1}\n${frame}\n\n`)
    .join('');
  return (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      headers: { 'X-Resume-Seconds': '30' },
      body,
    });
}

/** The events after the first ``events``, numbered as the server numbers them. */
function rest(events: number): string {
  return answerStream(ANSWER)
    .split('\n\n')
    .filter(Boolean)
    .map((frame, index) => `id: ${index + 1}\n${frame}\n\n`)
    .slice(events)
    .join('');
}

test('an answer goes on where its connection dropped', async ({ page, api }) => {
  api.stream = dropped(3);
  // Two connections: the first brings one more part and drops too.
  api.resumed = [rest(3).split('\n\n')[0] + '\n\n', rest(4)];
  await open(page);
  await askWithButton(page, DEFAULT_QUESTION);

  await expect(page.locator('[data-role="assistant"]')).toContainText('DocRAG uses hybrid retrieval');
  await expect(page.locator('[data-role="assistant"]')).not.toContainText('hybrid retrieval [1].DocRAG');
  await expect(page.locator('[data-role="error"]')).toHaveCount(0);
  expect(api.resumedAfter).toEqual([3, 4]);
  expect(api.questionBodies).toHaveLength(1);
});

test('says it is reconnecting, and Stop then tells the server', async ({ page, api, consoleErrors }) => {
  api.stream = dropped(3);
  api.resumed = Array.from({ length: 30 }, () => null);
  await open(page);
  await page.getByTestId('question-textarea').fill(DEFAULT_QUESTION);
  await page.getByTestId('question-submit').click();
  await expect(page.getByTestId('chat-message-stage')).toContainText('reconnecting');
  await expect.poll(() => api.resumedAfter.length).toBeGreaterThan(1);

  await page.getByTestId('question-submit').click();
  await expect.poll(() => api.stoppedStreams.length).toBe(1);
  await expect(page.getByTestId('question-submit')).toHaveText('Ask');
  await expect(page.getByTestId('chat-message-stage')).toHaveCount(0);
  await expect(page.locator('[data-role="assistant"]')).toContainText('DocRAG');
  // The browser's own line for each connection this test refused.
  expect(consoleErrors.every((line) => line.includes('ERR_CONNECTION_RESET'))).toBe(true);
  consoleErrors.splice(0);
});

test('an answer that can no longer be had is an error with Retry', async ({ page, api }) => {
  api.stream = dropped(3);
  await open(page);
  await askWithButton(page, DEFAULT_QUESTION);
  await expect(page.locator('[data-role="error"]')).toContainText('The answer stream ended');
  api.stream = sse({ type: 'done', answer: ANSWER, sources: [], timings: null, trace_id: null });
  await page.getByRole('button', { name: 'Retry' }).click();
  await expect(page.locator('[data-role="assistant"]').last()).toContainText('hybrid retrieval');
});
