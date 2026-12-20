import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

// pdf.js whose first load fails (a chunk that couldn't be fetched), the next works.
const load = vi.hoisted(() => ({ calls: 0 }));

vi.mock('pdfjs-dist', () => {
  class TextLayer {
    textContentItemsStr = ['Parking permits cost forty euros.'];
    textDivs: HTMLElement[] = [];
    private readonly container: HTMLElement;
    constructor(options: { container: HTMLElement }) {
      this.container = options.container;
    }
    async render() {
      const span = document.createElement('span');
      span.textContent = this.textContentItemsStr[0];
      this.container.append(span);
      this.textDivs = [span];
    }
  }
  const page = {
    getViewport: ({ scale }: { scale: number }) => ({ width: 600 * scale, height: 800 * scale }),
    render: () => ({ promise: Promise.resolve() }),
    getTextContent: async () => ({ items: [] }),
  };
  return {
    get GlobalWorkerOptions() {
      load.calls += 1;
      if (load.calls === 1) throw new Error('Failed to fetch dynamically imported module');
      return { workerPort: {} };
    },
    TextLayer,
    getDocument: () => ({
      promise: Promise.resolve({ numPages: 1, getPage: async () => page }),
      destroy: () => Promise.resolve(),
    }),
  };
});

import PdfQuotePane from '../../src/components/viewer/PdfQuotePane';

function blob(): Blob {
  const data = new Blob(['%PDF-1.4']);
  Object.defineProperty(data, 'arrayBuffer', { value: async () => new ArrayBuffer(8) });
  return data;
}

describe('pass 43: a failed pdf.js load is tried again', () => {
  it('reads the next PDF after one load failed', async () => {
    Element.prototype.scrollIntoView = vi.fn();
    const first = vi.fn();
    const { unmount } = render(
      <PdfQuotePane filename="a.pdf" blob={blob()} page={1} quotes={['forty euros']} onFailed={first} onBrowserViewer={vi.fn()} />,
    );
    await waitFor(() => expect(first).toHaveBeenCalled());
    unmount();
    const second = vi.fn();
    render(
      <PdfQuotePane filename="b.pdf" blob={blob()} page={1} quotes={['forty euros']} onFailed={second} onBrowserViewer={vi.fn()} />,
    );
    expect(await screen.findByText(/The quoted passage is marked/)).toBeInTheDocument();
    expect(second).not.toHaveBeenCalled();
  });
});
