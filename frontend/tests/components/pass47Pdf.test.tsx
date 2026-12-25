import { render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';

// The shared worker: a document opened while the last one is still closing is refused.
const worker = vi.hoisted(() => ({ closing: false }));

vi.mock('pdfjs-dist', () => {
  class TextLayer {
    textContentItemsStr = ['Flights are booked ahead.', 'Meals are covered.'];
    textDivs: HTMLElement[] = this.textContentItemsStr.map(() => document.createElement('span'));
    async render() {}
  }
  const page = {
    getViewport: ({ scale }: { scale: number }) => ({ width: 600 * scale, height: 800 * scale }),
    render: () => ({ promise: Promise.resolve() }),
    getTextContent: async () => ({ items: [] }),
  };
  return {
    GlobalWorkerOptions: { workerPort: {} },
    TextLayer,
    getDocument: () => ({
      promise: worker.closing
        ? Promise.reject(new Error('PDFWorker.create - the worker is being destroyed.'))
        : Promise.resolve({ numPages: 2, getPage: async () => page }),
      destroy: async () => {
        worker.closing = true;
        await new Promise((resolve) => setTimeout(resolve, 30));
        worker.closing = false;
      },
    }),
  };
});

import PdfQuotePane from '../../src/components/viewer/PdfQuotePane';

it('pass 47: a second quote of the same PDF is marked too', async () => {
  Element.prototype.scrollIntoView = vi.fn();
  const blob = new Blob(['%PDF-1.4']);
  Object.defineProperty(blob, 'arrayBuffer', { value: async () => new ArrayBuffer(8) });
  const onFailed = vi.fn();
  const pane = (quote: string) => (
    <PdfQuotePane
      filename="policy.pdf"
      blob={blob}
      page={1}
      quotes={[quote]}
      onFailed={onFailed}
      onBrowserViewer={vi.fn()}
    />
  );
  const { rerender } = render(pane('Flights are booked ahead'));
  expect(await screen.findByText(/The quoted passage is marked/)).toBeInTheDocument();

  rerender(pane('Meals are covered'));

  await waitFor(() => expect(screen.getByText(/Finding the quote/)).toBeInTheDocument());
  expect(await screen.findByText(/The quoted passage is marked/)).toBeInTheDocument();
  expect(onFailed).not.toHaveBeenCalled();
});
