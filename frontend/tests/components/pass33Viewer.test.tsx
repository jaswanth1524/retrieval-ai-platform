import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import DocumentViewer from '../../src/components/DocumentViewer';
import { api } from '../../src/api/client';

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return {
    ...actual,
    api: { ...actual.api, getDocumentContent: vi.fn(), getDocumentOriginal: vi.fn() },
  };
});

const getContentMock = vi.mocked(api.getDocumentContent);

afterEach(() => getContentMock.mockReset());

describe('pass 33: the viewer and workspaces', () => {
  it('reads the same document and passage again from another workspace', async () => {
    getContentMock.mockImplementation(async (filename, _signal, page = {}) => ({
      filename,
      chunks: [
        {
          chunk_id: 'c1',
          page: 1,
          section: 'Intro',
          text: page.workspace === 'legal' ? 'Legal copy.' : 'Default copy.',
          chunk_ordinal: 1,
        },
      ],
      total_chunks: 1,
      target_found: true,
    }));
    const { rerender } = render(<DocumentViewer filename="guide.md" chunkId="c1" onClose={vi.fn()} />);
    expect(await screen.findByText('Default copy.')).toBeInTheDocument();
    // Same name and chunk id (an id is its text's hash): the copy on screen was kept.
    rerender(<DocumentViewer filename="guide.md" chunkId="c1" workspace="legal" onClose={vi.fn()} />);
    expect(await screen.findByText('Legal copy.')).toBeInTheDocument();
    await waitFor(() => expect(getContentMock).toHaveBeenCalledTimes(2));
    expect(getContentMock.mock.calls[1][2]).toMatchObject({ workspace: 'legal' });
  });
});
