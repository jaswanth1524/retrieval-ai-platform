import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, ApiClientError } from '../../src/api/client';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { useShares } from '../../src/hooks/useShares';

afterEach(() => vi.restoreAllMocks());

const turn = (role: 'user' | 'assistant', content: string): ChatTurn => ({
  id: role,
  role,
  content,
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: null,
});

describe('a share the server refuses', () => {
  it('brings up the key banner for a refused key, and a toast for anything else', async () => {
    const create = vi.spyOn(api, 'createShare').mockRejectedValue(new ApiClientError('Invalid key', 401));
    const pushToast = vi.fn();
    const onAuthFailure = vi.fn((err: unknown) => err instanceof ApiClientError && err.statusCode === 401);
    const { result } = renderHook(() =>
      useShares({
        enabled: true,
        turns: [turn('user', 'Q?'), turn('assistant', 'A.')],
        conversationTitle: 't',
        pushToast,
        onAuthFailure,
      }),
    );
    act(() => result.current.shareAnswer!('assistant'));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(onAuthFailure).toHaveBeenCalledTimes(1));
    expect(pushToast).not.toHaveBeenCalled();

    create.mockRejectedValue(new ApiClientError('Full', 409));
    act(() => result.current.shareConversation!());
    await waitFor(() => expect(pushToast).toHaveBeenCalledWith(expect.objectContaining({ title: 'Could not share' })));
  });
});
