import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import OriginalPane from '../../src/components/viewer/OriginalPane';
import { useOriginalPreview } from '../../src/hooks/viewer/useOriginalPreview';

afterEach(() => vi.restoreAllMocks());

describe('the original preview', () => {
  it('can be tried again after a failure, in the document’s workspace', async () => {
    const created = vi.fn(() => 'blob:pdf');
    Object.assign(URL, { createObjectURL: created, revokeObjectURL: vi.fn() });
    const fetchOriginal = vi
      .spyOn(api, 'getDocumentOriginal')
      .mockRejectedValueOnce(new ApiClientError('Server busy', 503))
      .mockResolvedValueOnce(new Blob(['%PDF']));
    const { result } = renderHook(() => useOriginalPreview('a.pdf', true, 'team'));
    await waitFor(() => expect(result.current?.error).toBe('Server busy'));
    expect(fetchOriginal).toHaveBeenCalledWith('a.pdf', expect.any(AbortSignal), 'team');
    act(() => result.current?.retry?.());
    await waitFor(() => expect(result.current?.url).toBe('blob:pdf'));
    expect(fetchOriginal).toHaveBeenCalledTimes(2);
  });

  it('offers no retry for an original that isn’t stored', async () => {
    vi.spyOn(api, 'getDocumentOriginal').mockRejectedValue(new ApiClientError('Not found', 404));
    const { result } = renderHook(() => useOriginalPreview('a.pdf', true));
    await waitFor(() => expect(result.current?.error).toContain('not stored'));
    expect(result.current?.retry).toBeUndefined();
    render(<OriginalPane filename="a.pdf" page={1} original={result.current} />);
    expect(screen.queryByTestId('viewer-original-retry')).not.toBeInTheDocument();
  });
});

describe('keys inside the PDF preview', () => {
  it('says when the PDF holds the keys, and gives them back', async () => {
    const { act } = await import('@testing-library/react');
    render(<OriginalPane filename="guide.pdf" page={2} original={{ url: 'blob:x', error: null }} />);
    const frame = screen.getByTestId('viewer-original-frame');
    await act(async () => {
      frame.focus();
      window.dispatchEvent(new Event('blur'));
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    expect(screen.getByTestId('viewer-pdf-keys')).toHaveTextContent('Keys go to the PDF now');
    await userEvent.click(screen.getByRole('button', { name: 'Back to the viewer' }));
    expect(screen.queryByTestId('viewer-pdf-keys')).not.toBeInTheDocument();
  });
});

describe('the preview and the Tab order', () => {
  it('keeps the PDF preview out of the Tab order', () => {
    render(<OriginalPane filename="guide.pdf" page={2} original={{ url: 'blob:x', error: null }} />);
    expect(screen.getByTestId('viewer-original-frame')).toHaveAttribute('tabindex', '-1');
  });
});
