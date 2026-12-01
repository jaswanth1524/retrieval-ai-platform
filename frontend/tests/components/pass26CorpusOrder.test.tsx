import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import CorpusPanel, { type DocumentMeta, type UploadItem } from '../../src/components/CorpusPanel';

describe('pass 26: uploads in a long corpus', () => {
  it('lists uploading and failed files before the indexed ones, so their progress is in view', () => {
    const filenames = Array.from({ length: 60 }, (_, i) => `doc${String(i).padStart(2, '0')}.md`);
    const documents: Record<string, DocumentMeta> = Object.fromEntries(
      filenames.map((name) => [name, { chunks: 1, stale: false, reindexable: false, tags: [] }]),
    );
    const uploads: UploadItem[] = [
      {
        id: 'u1',
        filename: 'big.pdf',
        status: 'uploading',
        progress: { state: 'sending', chunksDone: 5, chunksTotal: 10 },
      },
      { id: 'u2', filename: 'bad.pdf', status: 'error', error: 'Ingestion failed.' },
    ];
    render(
      <CorpusPanel
        filenames={filenames}
        documents={documents}
        uploads={uploads}
        onUpload={vi.fn().mockResolvedValue(undefined)}
        onDelete={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    const items = screen.getAllByTestId('corpus-panel-item');
    expect(items).toHaveLength(62);
    expect(items[0].textContent).toContain('big.pdf');
    expect(items[1].textContent).toContain('bad.pdf');
    expect(items[2].textContent).toContain('doc00.md');
  });
});
