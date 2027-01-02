import { afterEach, describe, expect, it } from 'vitest';

afterEach(() => {
  localStorage.clear();
});

describe('asking about a selection', () => {
  it('limits the scope to the documents a question can carry, each once', async () => {
    const { scopeForAskAbout } = await import('../../src/appHelpers');
    const many = Array.from({ length: 503 }, (_, n) => `doc-${n}.md`);
    const result = scopeForAskAbout([...many, 'doc-0.md']);
    expect(result.selected).toBe(503);
    expect(result.filenames).toHaveLength(500);
    expect(new Set(result.filenames).size).toBe(500);
    expect(scopeForAskAbout(['a.md', 'a.md'])).toEqual({ filenames: ['a.md'], selected: 1 });
  });
});

describe('reading a conversation file', () => {
  it('tells an export of all conversations from one, and anything else', async () => {
    const { parseConversationFile } = await import('../../src/appHelpers');
    expect(parseConversationFile('not json')).toEqual({ kind: 'none' });
    expect(parseConversationFile('null')).toEqual({ kind: 'none' });
    expect(parseConversationFile('[{"role": "user"}]')).toEqual({
      kind: 'one',
      raw: [{ role: 'user' }],
    });
    expect(
      parseConversationFile('{"docrag_conversations": [{"title": "A", "turns": []}, 3]}'),
    ).toEqual({
      kind: 'many',
      items: [
        { raw: { title: 'A', turns: [] }, title: 'A' },
        { raw: 3, title: undefined },
      ],
    });
  });
});
