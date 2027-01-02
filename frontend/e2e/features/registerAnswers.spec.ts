// REGISTER_ANSWERS: an answer with a register's rows says so, and what it can't vouch for.
import { answerStream, expect, GUIDE_SOURCE, test } from '../fixtures';
import { askWithButton } from '../helpers';

test('what a register said stands under the answer, and stays after a reload', async ({ page, api }) => {
  api.documents = ['oak.md', 'ash.md'];
  const text =
    'Register “Supplier contracts”: 2 of 14 documents fit end date = 2027: ash.md, oak.md. ' +
    "1 couldn't be compared, with no value or an unclear one: ivy.md. 1 has changed since being read.";
  const row = (name: string, end: string) =>
    `end date: ${end}; supplier: ${name}. One of 2 documents (of 14) with end date = 2027`;
  api.stream = answerStream('Oak Ltd [1] and Ash SA [2].', {
    sources: [
      { ...GUIDE_SOURCE, filename: 'oak.md', register_row: row('Oak Ltd', '31 March 2027') },
      { ...GUIDE_SOURCE, source_number: 2, filename: 'ash.md', chunk_id: 'c2', register_row: row('Ash SA', '15 May 2027') },
    ],
    register_use: { register_id: 'r1', name: 'Supplier contracts', filters: ['end date = 2027'], text },
  });
  await page.goto('/');
  await askWithButton(page, 'Which contracts end in 2027?');
  await expect(page.getByTestId('chat-message-register')).toHaveText(text);
  await expect(page.getByTestId('citation-register')).toHaveCount(2);
  await expect(page.getByTestId('citation-register').first()).toHaveAttribute('title', /31 March 2027/);
  await page.reload();
  await expect(page.getByTestId('chat-message-register')).toHaveText(text);
});
