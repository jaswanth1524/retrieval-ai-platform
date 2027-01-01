import { describe, expect, it, vi } from 'vitest';
import {
  type EntryLike,
  filesUnder,
  folderPickNote,
  MAX_FOLDER_FILES,
  pickFolderFiles,
  unchangedNote,
  withoutUnchanged,
} from '../../src/utils/folderFiles';

const EXTENSIONS = ['.pdf', '.md', '.txt'];

function file(name: string, relative = ''): File {
  const created = new File(['x'], name);
  if (relative) Object.defineProperty(created, 'webkitRelativePath', { value: relative });
  return created;
}

function fileEntry(name: string): EntryLike {
  return { isFile: true, isDirectory: false, name, file: (ok) => ok(new File(['x'], name)) };
}

/** A folder whose reader answers in batches of ``batch``, as browsers do. */
function folderEntry(name: string, children: EntryLike[], batch = 2): EntryLike {
  return {
    isFile: false,
    isDirectory: true,
    name,
    createReader: () => {
      let offset = 0;
      return {
        readEntries: (ok) => {
          const next = children.slice(offset, offset + batch);
          offset += batch;
          ok(next);
        },
      };
    },
  };
}

describe('folder uploads', () => {
  it('keeps one file per name of a supported type and reports the rest', () => {
    const pick = pickFolderFiles(
      [
        file('a.pdf', 'docs/a.pdf'),
        file('notes.md', 'docs/notes.md'),
        file('A.PDF', 'docs/old/A.PDF'),
        file('photo.jpg', 'docs/photo.jpg'),
        file('secret.md', 'docs/.git/secret.md'),
        file('.env', 'docs/.env'),
      ],
      EXTENSIONS,
    );
    expect(pick.files.map((item) => item.name)).toEqual(['a.pdf', 'notes.md']);
    expect(pick.duplicates).toEqual(['A.PDF']);
    expect(pick.otherTypes).toBe(3);
    expect(pick.truncated).toBe(false);
    expect(folderPickNote(pick)).toBe(
      'Left out 3 files of other types, 1 with a name already used in the folder (A.PDF).',
    );
  });

  it('stops at the folder limit', () => {
    const files = Array.from({ length: MAX_FOLDER_FILES + 5 }, (_, index) => file(`f${index}.txt`));
    const pick = pickFolderFiles(files, EXTENSIONS);
    expect(pick.files).toHaveLength(MAX_FOLDER_FILES);
    expect(pick.truncated).toBe(true);
    expect(folderPickNote({ ...pick, otherTypes: 0 })).toContain(`first ${MAX_FOLDER_FILES}`);
  });

  it('walks nested folders, reading every batch, and skips hidden ones', async () => {
    const tree = [
      folderEntry('docs', [
        fileEntry('a.md'),
        fileEntry('b.md'),
        fileEntry('c.md'),
        folderEntry('.git', [fileEntry('config.txt')]),
        folderEntry('nested', [fileEntry('d.md')]),
      ]),
      fileEntry('top.pdf'),
    ];
    const files = await filesUnder(tree);
    expect(files.map((item) => item.name).sort()).toEqual(['a.md', 'b.md', 'c.md', 'd.md', 'top.pdf']);
  });
});

describe('a folder sent again', () => {
  it('leaves out files indexed with the same bytes', async () => {
    const same = new File(['alpha'], 'a.md');
    const changed = new File(['beta'], 'b.md');
    const missing = vi.fn(async (documents: { name: string; sha256: string }[]) => {
      expect(documents[0].sha256).toMatch(/^[0-9a-f]{64}$/);
      return ['b.md'];
    });
    const result = await withoutUnchanged([same, changed], missing);
    expect(result.files).toEqual([changed]);
    expect(result.unchanged).toBe(1);
    expect(unchangedNote(1)).toContain('1 file is indexed already');
  });

  it('sends everything when upload tags are set (the same bytes give them)', async () => {
    const files = [new File(['x'], 'x.md')];
    const missing = vi.fn();
    expect(await withoutUnchanged(files, missing, ['hr'])).toEqual({ files, unchanged: 0 });
    expect(missing).not.toHaveBeenCalled();
  });

  it('sends everything when the server cannot say', async () => {
    const files = [new File(['x'], 'x.md')];
    const result = await withoutUnchanged(files, async () => {
      throw new Error('offline');
    });
    expect(result).toEqual({ files, unchanged: 0 });
  });
});
