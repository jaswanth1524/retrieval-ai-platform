import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../src/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../src/api/client')>();
  return {
    ...actual,
    api: { ...actual.api, config: vi.fn(), access: vi.fn() },
  };
});

import { ApiClientError, api } from '../../src/api/client';
import type { PublicConfigResponse } from '../../src/api/types';
import { useAppBoot } from '../../src/hooks/useAppBoot';

describe('useAppBoot', () => {
  it('reads /config again on request without re-running the boot callback', async () => {
    const configMock = vi.mocked(api.config);
    vi.mocked(api.access).mockResolvedValue({ access: 'full' } as never);
    configMock.mockResolvedValueOnce({ ollama_available: false } as PublicConfigResponse);
    configMock.mockResolvedValueOnce({ ollama_available: true } as PublicConfigResponse);
    const onConfig = vi.fn();
    const { result } = renderHook(() =>
      useAppBoot({ refreshDocuments: async () => {}, onConfig }),
    );
    await waitFor(() => expect(result.current.config?.ollama_available).toBe(false));
    await act(async () => {
      await result.current.refreshConfig();
    });
    expect(result.current.config?.ollama_available).toBe(true);
    expect(onConfig).toHaveBeenCalledTimes(1);
  });

  it('says so when the person signed in is not on the server’s list', async () => {
    const refused = new ApiClientError(
      "You are signed in, but not on this server's list of people. Ask whoever runs it to add you.",
      403,
    );
    vi.mocked(api.access).mockRejectedValue(refused);
    vi.mocked(api.config).mockResolvedValue({} as PublicConfigResponse);
    const { result } = renderHook(() =>
      useAppBoot({ refreshDocuments: () => Promise.reject(refused), onConfig: vi.fn() }),
    );
    await waitFor(() => expect(result.current.notListed).toBe(true));
    // Not a missing key, nor a read-only one; and nothing to retry.
    expect(result.current.apiStatus).toBe('ok');
    expect(result.current.access).toBe('full');
    expect(result.current.corpusListed).toBe(false);
  });
});
