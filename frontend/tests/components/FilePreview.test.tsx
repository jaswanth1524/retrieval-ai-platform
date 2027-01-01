import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import FilePreview from '../../src/components/corpus/FilePreview';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('file preview', () => {
  it('shows how a file would be indexed, indexing nothing', async () => {
    const preview = vi.spyOn(api, 'previewDocument').mockResolvedValue({
      filename: 'policy.md',
      section_count: 2,
      chunk_count: 3,
      page_count: 1,
      section_labels: ['Leave', 'Travel'],
      first_chunks: [{ ordinal: 1, page: 1, section: 'Leave', text: 'Annual leave is twenty days.' }],
    });
    const upload = vi.spyOn(api, 'uploadDocument');
    render(<FilePreview accept={['.md']} workspace="" />);
    const file = new File(['# Leave'], 'policy.md', { type: 'text/markdown' });
    await userEvent.upload(screen.getByTestId('preview-file-input'), file);

    expect(await screen.findByTestId('preview-result')).toHaveTextContent(
      'policy.md: 3 passages in 2 sections — not indexed',
    );
    expect(screen.getByText('Annual leave is twenty days.')).toBeInTheDocument();
    expect(preview).toHaveBeenCalledWith(file, expect.any(AbortSignal), '');
    expect(upload).not.toHaveBeenCalled();
  });
});

describe('a preview cancelled', () => {
  it('a file preview can be cancelled, and its late result is not shown', async () => {
    let signal: AbortSignal | undefined;
    vi.spyOn(api, 'previewDocument').mockImplementation((_file, given) => {
      signal = given;
      return new Promise(() => {});
    });
    render(<FilePreview accept={['.md']} workspace="" />);
    const file = new File(['# A'], 'a.md', { type: 'text/markdown' });
    await userEvent.upload(screen.getByTestId('preview-file-input'), file);
    await userEvent.click(screen.getByTestId('preview-cancel'));
    expect(signal?.aborted).toBe(true);
    expect(screen.getByTestId('preview-file')).toHaveTextContent('Preview a file…');
    expect(screen.queryByTestId('preview-error')).toBeNull();
  });
});
