import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import DocumentViewer from '../../src/components/DocumentViewer';

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return { ...actual, api: { ...actual.api, getDocumentContent: vi.fn(), getDocumentOriginal: vi.fn() } };
});
// The marked-quote pane's chunk can't be fetched (a tab open across a redeploy).
vi.mock('../../src/components/viewer/PdfQuotePane', () => {
  throw new Error('Failed to fetch dynamically imported module');
});

beforeEach(() => {
  vi.mocked(api.getDocumentContent).mockResolvedValue({
    filename: 'report.pdf',
    chunks: [{ chunk_id: 'p4', page: 4, section: 'Costs', text: 'Fourteen days ahead.', chunk_ordinal: 4 }],
    total_chunks: 1,
    target_found: true,
  });
  vi.mocked(api.getDocumentOriginal).mockResolvedValue(new Blob(['%PDF-1.4']));
  vi.stubGlobal('URL', { ...URL, createObjectURL: () => 'blob:report', revokeObjectURL: () => {} });
});
afterEach(() => vi.unstubAllGlobals());

describe('pass 42: the marked-quote pane failing to load', () => {
  it('falls back to the browser viewer at the page instead of failing the dialog', async () => {
    render(
      <DocumentViewer
        filename="report.pdf"
        chunkId="p4"
        highlights={['Fourteen days ahead']}
        onClose={() => {}}
        canPreviewOriginal
      />,
    );
    await screen.findByTestId('viewer-chunk');
    await userEvent.click(screen.getByTestId('viewer-mode-original'));
    const frame = await screen.findByTestId('viewer-original-frame');
    expect(frame.getAttribute('src')).toBe('blob:report#page=4');
  });
});
