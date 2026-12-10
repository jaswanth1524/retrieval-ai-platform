import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, setApiKey } from '../../src/api/client';
import type { TraceDetailResponse } from '../../src/api/types';
import type { ConversationScope } from '../../src/hooks/chat/model';
import { useAskActions } from '../../src/hooks/useAskActions';
import { PresenceClosing } from '../../src/hooks/presenceClosing';
import { useDialog } from '../../src/hooks/useDialog';
import { useLinks } from '../../src/hooks/useLinks';
import { clearTraceCache, useTrace } from '../../src/hooks/useTrace';
import { batchStateLabel, jobStateLabel } from '../../src/utils/stateLabels';

afterEach(() => {
  vi.restoreAllMocks();
  clearTraceCache();
  window.history.replaceState(null, '', '/');
});

function askActions(scopeWorkspaces?: string[]) {
  const ask = vi.fn(async (..._args: unknown[]) => undefined);
  const editAndResend = vi.fn(async (..._args: unknown[]) => undefined);
  const setScope = vi.fn();
  const { result } = renderHook(() =>
    useAskActions(
      {
        provider: 'ollama',
        overrides: {} as never,
        scopeFilenames: undefined,
        selectedTags: [],
        scopePages: undefined,
        scopeWorkspaces,
        modelLabel: undefined,
      },
      {
        ask: ask as never,
        editAndResend: editAndResend as never,
        setScope,
        pushToast: vi.fn(() => 'id'),
        panelCollapsed: false,
        setPanelDrawerOpen: vi.fn(),
        closeSourceView: vi.fn(),
        setPinnedTraceId: vi.fn(),
        summarizeDisabled: false,
      },
    ),
  );
  return { result, ask, editAndResend, setScope };
}

function applied(setScope: ReturnType<typeof vi.fn>, prev: ConversationScope): ConversationScope {
  const update = setScope.mock.calls.at(-1)?.[0] as (p: ConversationScope) => ConversationScope;
  return update(prev);
}

describe('pass 38: "Also search" is kept', () => {
  it('when a question is edited', async () => {
    const { result, editAndResend } = askActions(['', 'legal']);
    await act(() => result.current.editQuestion('turn-1', 'and for contractors?'));
    const options = editAndResend.mock.calls[0]?.[5] as { workspaces?: string[] } | undefined;
    expect(options?.workspaces).toEqual(['', 'legal']);
  });

  it('by "ask across all documents" and "ask about these"', async () => {
    const { result, ask, setScope } = askActions(['', 'legal']);
    const prev: ConversationScope = {
      filenames: ['a.md'],
      tags: ['hr'],
      pageMin: 2,
      uploadedAfter: 10,
      workspaces: ['', 'legal'],
    };
    await act(() => result.current.askEverywhere('how much leave?'));
    expect(applied(setScope, prev)).toEqual({ filenames: [], tags: [], workspaces: ['', 'legal'] });
    expect((ask.mock.calls[0]?.[4] as { workspaces?: string[] } | undefined)?.workspaces).toEqual(['', 'legal']);
    act(() => result.current.askAbout(['b.md']));
    expect(applied(setScope, prev)).toEqual({
      filenames: ['b.md'],
      tags: [],
      workspaces: ['', 'legal'],
      uploadedAfter: 10,
    });
  });
});

describe('pass 38: a passage link from another workspace', () => {
  it('opens the passage there without switching the app to it', () => {
    window.history.replaceState(null, '', '/#d=guide.md&k=c1&w=legal');
    const setSourceView = vi.fn();
    renderHook(() =>
      useLinks({
        historyReady: true,
        conversations: [],
        activeConversationId: null,
        workspace: '',
        sourceView: null,
        setSourceView,
        setPanelDrawerOpen: vi.fn(),
        switchConversationFromList: vi.fn(),
        pushToast: vi.fn(),
      }),
    );
    expect(setSourceView).toHaveBeenCalledWith(
      expect.objectContaining({ filename: 'guide.md', workspace: 'legal' }),
    );
  });
});

describe('pass 38: a trace read under the last key', () => {
  it('is not cached once the key changed meanwhile', async () => {
    const trace = { trace_id: 't38' } as unknown as TraceDetailResponse;
    let resolve: (value: TraceDetailResponse) => void = () => undefined;
    const getTrace = vi
      .spyOn(api, 'getTrace')
      .mockImplementationOnce(() => new Promise((done) => (resolve = done)))
      .mockResolvedValue(trace);
    // The inspector closed while the read was out, then the key was changed.
    renderHook(() => useTrace('t38', true)).unmount();
    act(() => setApiKey('another-key'));
    try {
      await act(async () => resolve(trace));
      const again = renderHook(() => useTrace('t38', true));
      // Read again under the new key, not served from what the old one read.
      expect(again.result.current.status).toBe('loading');
      await waitFor(() => expect(again.result.current.status).toBe('ready'));
      expect(getTrace).toHaveBeenCalledTimes(2);
    } finally {
      setApiKey('');
    }
  });
});

function Dialog({ onClose }: { onClose: () => void }) {
  const ref = useDialog<HTMLDivElement>(true, onClose);
  return (
    <div ref={ref} role="dialog" aria-modal="true">
      <button type="button">Inside</button>
    </div>
  );
}

describe('pass 38: a closing dialog', () => {
  it('gives focus back as its exit starts, not when the fade ends', () => {
    // Presence provides this while it plays the exit (no exit runs under test).
    const page = (closing: boolean) => (
      <>
        <button type="button">Opener</button>
        <PresenceClosing.Provider value={closing}>
          <Dialog onClose={() => undefined} />
        </PresenceClosing.Provider>
      </>
    );
    const { rerender } = render(<button type="button">Opener</button>);
    screen.getByText('Opener').focus();
    rerender(page(false));
    expect(document.activeElement).toBe(screen.getByText('Inside'));
    rerender(page(true));
    // Still mounted for its fade, but already let go.
    expect(screen.getByText('Inside')).toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByText('Opener'));
  });
});

describe('pass 38: server states', () => {
  it('read as words, and a state this client does not know as a neutral one', () => {
    expect(jobStateLabel('parsing')).toBe('Reading');
    expect(jobStateLabel('some_new_state')).toBe('Working');
    expect(batchStateLabel('running')).toBe('running');
    expect(batchStateLabel('paused_for_quota')).toBe('in progress');
  });
});
