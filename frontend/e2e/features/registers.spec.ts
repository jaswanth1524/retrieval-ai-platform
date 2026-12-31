// Registers (REGISTER_STORE_PATH): an extraction kept as a table, filtered, its passage opened.
import { expect, test } from '../fixtures';

const VALUE = {
  field: 'value',
  status: 'found',
  value: '40,000 EUR',
  sources: [{ page: 3, section: 'Terms', chunk_id: 'c', quotes: ['40,000 EUR'] }],
};

test('an extraction is kept as a register, filtered and sorted, and its passage opened', async ({ page, api }) => {
  api.config = { extraction_enabled: true, registers_enabled: true };
  api.documents = ['a.pdf', 'b.pdf'];
  api.extractionRows = [{ filename: 'a.pdf', values: [] }];
  api.registerRows = [
    { filename: 'a.pdf', state: 'read', values: [VALUE] },
    { filename: 'b.pdf', state: 'read', values: [{ field: 'value', status: 'not_found' }], uncertain: ['value'] },
  ];
  await page.goto('/');
  await page.getByTestId('rail-corpus').click();
  await page.getByTestId('corpus-select-all').check();
  await page.getByTestId('corpus-bulk-extract').click();
  await page.getByTestId('extraction-fields').fill('value');
  await page.getByTestId('extraction-start').click();
  await page.getByTestId('register-keep').click();
  await page.getByTestId('register-name').fill('Contracts');
  await page.getByTestId('register-scope').selectOption('all');
  await page.getByTestId('register-create').click();
  expect(api.registerBodies).toEqual([{ name: 'Contracts', extraction_id: 'x1', all_documents: true }]);

  // One dialog takes the other's place.
  const dialog = page.getByTestId('registers-dialog');
  await expect(page.getByTestId('extraction-dialog')).toHaveCount(0);
  await expect(dialog.getByRole('heading', { name: 'Contracts' })).toBeVisible();
  await expect(dialog.getByTestId('register-row')).toHaveCount(2);
  // Wide enough for a table: the shared dialog's narrow width once won.
  expect((await dialog.boundingBox())?.width).toBeGreaterThan(900);

  await dialog.getByTestId('register-filter-operation').selectOption('at least');
  await dialog.getByTestId('register-filter-value').fill('40,000 EUR');
  await dialog.getByTestId('register-filter-add').click();
  await dialog.getByRole('button', { name: 'value', exact: true }).click();
  await expect
    .poll(() => new URLSearchParams(api.registerQueries.at(-1)).toString())
    .toContain('filter=value+%3E%3D+40%2C000+EUR&sort=value');
  await expect(dialog.getByTestId('register-uncertain')).toContainText('1 of the 2 documents');

  const saved = page.waitForEvent('download');
  await dialog.getByTestId('register-csv').click();
  expect((await saved).suggestedFilename()).toBe('Contracts.csv');

  // The viewer takes its place, and the table is still there after it, filter and all.
  await dialog.getByTestId('register-source').click();
  const viewer = page.getByRole('dialog', { name: /a\.pdf/ });
  await expect(viewer).toBeVisible();
  await expect(dialog).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId('register-filters')).toContainText('value at least 40,000 EUR');

  await dialog.getByTestId('register-delete').click();
  await dialog.getByTestId('register-delete-confirm').click();
  await expect(dialog.getByTestId('registers-empty')).toBeVisible();
});

test('nothing of it is shown while the server has it off', async ({ page, api }) => {
  api.documents = ['a.pdf', 'b.pdf'];
  await page.goto('/');
  await page.getByTestId('rail-corpus').click();
  await expect(page.getByTestId('corpus-select-all')).toBeVisible();
  await expect(page.getByTestId('open-registers')).toHaveCount(0);
});
