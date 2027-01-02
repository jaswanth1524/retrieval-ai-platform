// What the server found and only a person can settle: held deletions, a lost index.
import { expect, test } from '../fixtures';
import { open } from '../helpers';

const folder = (over: object) => ({
  folder: '/srv/inbox',
  workspace: 'default',
  last_scan_at: null,
  files: 12,
  problems: [],
  deferred: [],
  retrying: [],
  gave_up: [],
  held_deletions: [],
  held_reason: null,
  ...over,
});

test('deletions a watched folder holds are shown by name and deleted once confirmed', async ({ page, api }) => {
  const legal = folder({
    folder: '/srv/legal',
    workspace: 'legal',
    files: 0,
    held_deletions: ['lease-2024.pdf', 'supplier-terms.docx'],
    held_reason: 'the folder lists no files at all',
  });
  api.config = { watch_enabled: true };
  api.watchStatus = { ...folder({}), folders: [folder({}), legal] };
  api.watchStatusAfter = { ...folder({}), folders: [folder({}), { ...legal, held_deletions: [] }] };
  await open(page);
  await page.getByTestId('rail-corpus').click();
  await expect(page.getByTestId('watch-folder')).toHaveCount(2);
  await page.getByTestId('watch-held-delete').click();
  await expect(page.getByTestId('watch-held-names')).toContainText('supplier-terms.docx');
  expect(api.watchScans).toEqual([]);
  await page.getByRole('button', { name: 'Delete 2 documents' }).click();
  await expect(page.getByTestId('watch-held')).toHaveCount(0);
  expect(api.watchScans).toEqual([
    { allow_deletions: true, workspace: 'legal', names: ['lease-2024.pdf', 'supplier-terms.docx'] },
  ]);
});

test('a lost index is said, and rebuilt from the originals', async ({ page, api }) => {
  api.readiness = { lost_indexes: ['(hidden)'] };
  api.lostIndexes = [{ workspace: 'default', originals: 14 }];
  await open(page);
  await expect(page.getByTestId('lost-index')).toContainText('14 original files are still stored');
  await page.getByTestId('lost-index-rebuild').click();
  expect(api.rebuilds).toBe(0);
  await page.getByTestId('lost-index-confirm').click();
  await expect(page.getByTestId('lost-index-started')).toContainText('Indexing 2 documents again');
  expect(api.rebuildBodies).toEqual([{ workspace: 'default' }]);
});
