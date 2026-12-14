import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const pdf = vi.hoisted(() => ({ fail: false, items: [] as string[], pageDelay: 0 }));

vi.mock('pdfjs-dist', () => {
  class TextLayer {
    textContentItemsStr: string[] = [];
    textDivs: HTMLElement[] = [];
    private readonly container: HTMLElement;
    constructor(options: { container: HTMLElement }) {
      this.container = options.container;
    }
    async render() {
      this.textContentItemsStr = [...pdf.items];
      this.textDivs = pdf.items.map((item) => {
        const span = document.createElement('span');
        span.textContent = item;
        this.container.append(span);
        return span;
      });
    }
  }
  const page = {
    getViewport: ({ scale }: { scale: number }) => ({ width: 600 * scale, height: 800 * scale }),
    render: () => ({ promise: Promise.resolve() }),
    getTextContent: async () => {
      await new Promise((resolve) => setTimeout(resolve, pdf.pageDelay));
      return { items: [] };
    },
  };
  return {
    GlobalWorkerOptions: { workerPort: {} },
    TextLayer,
    getDocument: () => ({
      promise: pdf.fail ? Promise.reject(new Error('bad pdf')) : Promise.resolve({ numPages: 2, getPage: async () => { await new Promise((resolve) => setTimeout(resolve, pdf.pageDelay)); return page; } }),
      destroy: () => Promise.resolve(),
    }),
  };
});

import PdfQuotePane from '../../src/components/viewer/PdfQuotePane';

function blob(): Blob {
  const data = new Blob(['%PDF-1.4']);
  // jsdom's Blob has no arrayBuffer().
  Object.defineProperty(data, 'arrayBuffer', { value: async () => new ArrayBuffer(8) });
  return data;
}

describe('pass 42: the cited quote marked on the original PDF page', () => {
  beforeEach(() => {
    pdf.fail = false;
    pdf.pageDelay = 0;
    pdf.items = ['Flights must be booked at least', 'fourteen days ahead.', 'Meals are covered.'];
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('marks the text items the quote covers', async () => {
    render(
      <PdfQuotePane
        filename="policy.pdf"
        blob={blob()}
        page={1}
        quotes={['booked at least fourteen days ahead']}
        onFailed={vi.fn()}
        onBrowserViewer={vi.fn()}
      />,
    );
    expect(await screen.findByText(/The quoted passage is marked/)).toBeInTheDocument();
    const marks = document.querySelectorAll('.pdf-quote__mark');
    expect([...marks].map((mark) => mark.textContent)).toEqual([
      'Flights must be booked at least',
      'fourteen days ahead.',
    ]);
  });

  it('says so when the quote is not in the page text, and offers the browser viewer', async () => {
    const onBrowserViewer = vi.fn();
    render(
      <PdfQuotePane
        filename="policy.pdf"
        blob={blob()}
        page={1}
        pageEnd={2}
        quotes={['parking permits cost forty dollars a month']}
        onFailed={vi.fn()}
        onBrowserViewer={onBrowserViewer}
      />,
    );
    expect(await screen.findByText(/isn't in this page's text/)).toBeInTheDocument();
    expect(document.querySelectorAll('.pdf-quote__page')).toHaveLength(2);
    await userEvent.click(screen.getByTestId('viewer-pdf-browser'));
    expect(onBrowserViewer).toHaveBeenCalled();
  });

  it('hands over to the browser viewer when pdf.js cannot read the file', async () => {
    pdf.fail = true;
    const onFailed = vi.fn();
    render(
      <PdfQuotePane
        filename="policy.pdf"
        blob={blob()}
        page={1}
        quotes={['anything at all here']}
        onFailed={onFailed}
        onBrowserViewer={vi.fn()}
      />,
    );
    await waitFor(() => expect(onFailed).toHaveBeenCalled());
  });
});


describe('pass 42: a render the viewer moved on from', () => {
  it('leaves the pages to the newer render', async () => {
    pdf.fail = false;
    pdf.items = ['Flights must be booked at least', 'fourteen days ahead.'];
    pdf.pageDelay = 30;
    Element.prototype.scrollIntoView = vi.fn();
    const props = {
      filename: 'policy.pdf',
      blob: blob(),
      quotes: ['booked at least fourteen days ahead'],
      onFailed: vi.fn(),
      onBrowserViewer: vi.fn(),
    };
    const { rerender } = render(<PdfQuotePane {...props} page={1} pageEnd={2} />);
    // Moved to another page while the first render waits for its first page.
    await new Promise((resolve) => setTimeout(resolve, 10));
    rerender(<PdfQuotePane {...props} page={2} />);
    expect(await screen.findByText(/The quoted passage is marked/)).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 150));
    expect([...document.querySelectorAll('.pdf-quote__page')].map((page) => (page as HTMLElement).dataset.page)).toEqual(['2']);
  });
});
