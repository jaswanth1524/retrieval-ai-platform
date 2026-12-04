import { render, renderHook, act, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, questionRequestBody } from '../../src/api/client';
import ScopePopover from '../../src/components/ScopePopover';
import { sanitizeScope } from '../../src/hooks/chatPersistence';
import { isEmptyScope, type ConversationScope } from '../../src/hooks/chat/model';
import { useConversationScope } from '../../src/hooks/useConversationScope';
import { spansWorkspaces } from '../../src/utils/savedCheck';

afterEach(() => vi.restoreAllMocks());

function popover(spanned: string[] | undefined, onChange: (w: string[]) => void) {
  return (
    <ScopePopover
      indexedFilenames={['a.md']}
      selectedFilenames={[]}
      onSelectedFilenamesChange={() => undefined}
      availableTags={[]}
      selectedTags={[]}
      scopePresets={[]}
      workspaceNames={['', 'legal', 'hr']}
      currentWorkspace=""
      spannedWorkspaces={spanned}
      onSpannedWorkspacesChange={onChange}
    />
  );
}

describe('Also search other workspaces', () => {
  it('lists the other workspaces and keeps the one in use first', async () => {
    const onChange = vi.fn();
    const { rerender } = render(popover(undefined, onChange));
    const boxes = screen.getAllByTestId('scope-workspace');
    expect(boxes).toHaveLength(2);
    await userEvent.click(boxes[0]);
    expect(onChange).toHaveBeenLastCalledWith(['default', 'legal']);
    rerender(popover(['default', 'legal'], onChange));
    await userEvent.click(screen.getAllByTestId('scope-workspace')[1]);
    expect(onChange).toHaveBeenLastCalledWith(['default', 'legal', 'hr']);
    rerender(popover(['default', 'legal'], onChange));
    await userEvent.click(screen.getAllByTestId('scope-workspace')[0]);
    // Unticking the last other one: back to the workspace in use alone.
    expect(onChange).toHaveBeenLastCalledWith([]);
  });

  it('is not shown with one workspace', () => {
    render(
      <ScopePopover
        indexedFilenames={['a.md']}
        selectedFilenames={[]}
        onSelectedFilenamesChange={() => undefined}
        availableTags={[]}
        selectedTags={[]}
        scopePresets={[]}
        workspaceNames={['']}
        onSpannedWorkspacesChange={() => undefined}
      />,
    );
    expect(screen.queryByTestId('scope-workspaces')).toBeNull();
  });

  it('is kept with the conversation and sent with each question', () => {
    expect(sanitizeScope({ filenames: [], tags: [], workspaces: ['default', 'legal', 'BAD name'] })).toEqual({
      filenames: [],
      tags: [],
      workspaces: ['default', 'legal'],
    });
    // One alone is the workspace in use: dropped.
    expect(sanitizeScope({ filenames: [], tags: [], workspaces: ['legal'] })).toEqual({ filenames: [], tags: [] });
    expect(isEmptyScope({ filenames: [], tags: [], workspaces: ['default', 'legal'] })).toBe(false);
    expect(questionRequestBody('q', undefined, undefined, undefined, undefined, { workspaces: ['default', 'legal'] }).workspaces).toEqual([
      'default',
      'legal',
    ]);
    expect(questionRequestBody('q', undefined, undefined, undefined, undefined, { workspaces: ['legal'] }).workspaces).toBeUndefined();
  });

  it('shows in the scope label', () => {
    let scope: ConversationScope = { filenames: [], tags: [] };
    const setScope = (next: ConversationScope | ((prev: ConversationScope) => ConversationScope)) => {
      scope = typeof next === 'function' ? next(scope) : next;
    };
    const { result, rerender } = renderHook(() => useConversationScope(scope, setScope, ['a.md']));
    act(() => result.current.setScopeWorkspaces(['default', 'legal']));
    rerender();
    expect(result.current.scopeWorkspaces).toEqual(['default', 'legal']);
    expect(result.current.currentScopeLabel).toContain('2 workspaces');
    act(() => result.current.setScopeWorkspaces([]));
    rerender();
    expect(result.current.scopeWorkspaces).toBeUndefined();
  });
});

describe('answers from several workspaces', () => {
  it('are told apart by their sources', () => {
    expect(spansWorkspaces([{ workspace: null }, {}])).toBe(false);
    expect(spansWorkspaces([{ workspace: '' }, { workspace: 'legal' }])).toBe(true);
  });

  it('read a cited passage in its own workspace', async () => {
    const content = vi.spyOn(api, 'getDocumentContent').mockResolvedValue({ chunks: [] } as never);
    const { default: DocumentViewer } = await import('../../src/components/DocumentViewer');
    render(<DocumentViewer filename="nda.md" chunkId="c1" workspace="legal" onClose={() => undefined} />);
    expect(content).toHaveBeenCalled();
    expect(content.mock.calls[0][2]).toMatchObject({ workspace: 'legal' });
  });
});

describe('the corpus listing', () => {
  it('is not sent again when unchanged, until what is held changes', async () => {
    const { forgetListing } = await import('../../src/api/client');
    forgetListing();
    const seen: (string | null)[] = [];
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
      const sent = new Headers((init as RequestInit).headers).get('If-None-Match');
      seen.push(sent);
      if (sent === '"v1"') return new Response(null, { status: 304, headers: { ETag: '"v1"' } });
      return new Response(JSON.stringify({ filenames: ['a.md'] }), {
        status: 200,
        headers: { ETag: '"v1"', 'Content-Type': 'application/json' },
      });
    });
    const { rememberListing } = await import('../../src/api/client');
    const first = await api.listDocuments(undefined, '');
    expect(first?.filenames).toEqual(['a.md']);
    // Not applied (dropped, or its body never came): the next is asked in full.
    expect((await api.listDocuments(undefined, ''))?.filenames).toEqual(['a.md']);
    rememberListing('', first!);
    expect(await api.listDocuments(undefined, '')).toBeNull();
    forgetListing('');
    expect((await api.listDocuments(undefined, ''))?.filenames).toEqual(['a.md']);
    expect(seen).toEqual([null, null, '"v1"', null]);
    fetchMock.mockRestore();
  });
});
