import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import DocumentViewer from '../../src/components/DocumentViewer';

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return { ...actual, api: { ...actual.api, getDocumentContent: vi.fn(), getDocumentOriginal: vi.fn() } };
});
const drawn = vi.hoisted(() => [] as number[]);
vi.mock('../../src/components/viewer/PdfQuotePane', () => ({
  default: ({ page }: { page: number }) => {
    drawn.push(page);
    return <p data-testid="quote-pane">page {page}</p>;
  },
}));

beforeEach(() => {
  vi.mocked(api.getDocumentOriginal).mockResolvedValue(new Blob(['%PDF-1.4']));
  vi.stubGlobal('URL', { ...URL, createObjectURL: () => 'blob:report', revokeObjectURL: () => {} });
});
afterEach(() => vi.unstubAllGlobals());

describe('pass 42: the marked page waits for the cited passage', () => {
  it('draws no page until it knows which one the passage is on', async () => {
    let resolve: (value: unknown) => void = () => {};
    vi.mocked(api.getDocumentContent).mockImplementation(
      () => new Promise((done) => (resolve = done)) as never,
    );
    render(
      <DocumentViewer
        filename="report.pdf"
        chunkId="p12"
        highlights={['Fourteen days ahead']}
        onClose={() => {}}
        canPreviewOriginal
      />,
    );
    await userEvent.click(await screen.findByTestId('viewer-mode-original'));
    // Long enough for the pane's lazy chunk to load while the passages still haven't.
    await new Promise((done) => setTimeout(done, 400));
    expect(screen.queryByTestId('quote-pane')).not.toBeInTheDocument();
    resolve({
      filename: 'report.pdf',
      chunks: [{ chunk_id: 'p12', page: 12, section: 'Costs', text: 'Fourteen days ahead.', chunk_ordinal: 12 }],
      total_chunks: 1,
      target_found: true,
    });
    expect(await screen.findByTestId('quote-pane')).toHaveTextContent('page 12');
    expect(new Set(drawn)).toEqual(new Set([12]));
  });
});
