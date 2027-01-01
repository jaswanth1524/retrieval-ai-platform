import { describe, expect, it, vi } from 'vitest';
import { unchangedNote, withoutUnchanged } from '../../src/utils/folderFiles';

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
