import { act, createEvent, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import DocumentViewer from '../../src/components/DocumentViewer';

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

function later<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe('passages loaded around the cited one', () => {
  const passage = (n: number) => ({
    chunk_id: `c${n}`,
    page: 1,
    section: 'Intro',
    text: `Passage ${n} about leave.`,
    chunk_ordinal: n,
  });

  function serve() {
    vi.spyOn(api, 'getDocumentContent').mockImplementation(async (filename, _signal, page = {}) => {
      const from = page.start ?? 11;
      const to = page.end ?? 12;
      const chunks = Array.from({ length: to - from + 1 }, (_, i) => passage(from + i));
      return { filename, chunks, total_chunks: 12, target_found: true } as never;
    });
  }

  it('the find counter follows the match when earlier passages are loaded', async () => {
    serve();
    render(<DocumentViewer filename="guide.md" chunkId="c11" onClose={vi.fn()} />);
    await screen.findByText(/Passage 11/);
    await userEvent.click(screen.getByTestId('viewer-find-open'));
    await userEvent.type(screen.getByTestId('viewer-find-input'), 'leave');
    await userEvent.click(screen.getByTestId('viewer-find-next'));
    const shown = () => document.querySelector('mark[data-current="true"]')?.closest('[data-chunk-id]');
    await waitFor(() => expect(shown()?.getAttribute('data-chunk-id')).toBe('c12'));
    expect(screen.getByTestId('viewer-find-count')).toHaveTextContent('2 of 2');

    await userEvent.click(screen.getByTestId('viewer-load-earlier'));
    await screen.findByText(/Passage 10 /);

    await waitFor(() => expect(shown()?.getAttribute('data-chunk-id')).toBe('c12'));
    const count = screen.getByTestId('viewer-find-count').textContent ?? '';
    const [at, of] = [...count.matchAll(/\d+/g)].map((found) => Number(found[0]));
    expect(of).toBeGreaterThan(2);
    expect(at).toBe(of);
  });

  it('"Load more" beside the chat leaves the keyboard where it is', async () => {
    serve();
    const read = vi.mocked(api.getDocumentContent);
    const answer = read.getMockImplementation()!;
    const landed = later<void>();
    render(
      <>
        <input aria-label="Question" />
        <DocumentViewer filename="guide.md" chunkId="c11" onClose={vi.fn()} docked />
      </>,
    );
    await screen.findByText(/Passage 11/);
    read.mockImplementation(async (...args) => {
      await landed.promise;
      return answer(...args);
    });
    await userEvent.click(screen.getByTestId('viewer-load-earlier'));
    screen.getByLabelText('Question').focus();
    await act(async () => landed.resolve());
    await screen.findByText(/Passage 10 /);
    expect(screen.getByLabelText('Question')).toHaveFocus();
  });
});

describe('the document viewer', () => {
  it('asks a question about one passage', async () => {
    vi.spyOn(api, 'getDocumentContent').mockResolvedValue({
      filename: 'guide.md',
      chunks: [{ chunk_id: 'c1', page: 1, section: 'Intro', text: 'First chunk.', chunk_ordinal: 1 }],
      total_chunks: 1,
    });
    const onAsk = vi.fn();
    render(
      <DocumentViewer filename="guide.md" chunkId={null} onClose={vi.fn()} onAskAboutPassage={onAsk} />,
    );
    await userEvent.click(await screen.findByTestId('viewer-ask'));
    await userEvent.type(screen.getByTestId('viewer-ask-input'), 'What comes first?');
    await userEvent.click(screen.getByTestId('viewer-ask-submit'));
    expect(onAsk).toHaveBeenCalledWith('What comes first?', 'c1');
    await waitFor(() => expect(screen.queryByTestId('viewer-ask-input')).toBeNull());
  });
});

describe('the viewer’s keys', () => {
  it('keeps Alt+arrows from the browser with no passage to step to', () => {
    vi.spyOn(api, 'getDocumentContent').mockReturnValue(new Promise(() => {}));
    render(<DocumentViewer filename="guide.md" chunkId="c1" onClose={vi.fn()} docked />);
    const target = screen.getByTestId('document-viewer');
    const event = createEvent.keyDown(target, { key: 'ArrowLeft', altKey: true });
    fireEvent(target, event);
    expect(event.defaultPrevented).toBe(true);
  });
});

describe('selection actions', () => {
  it('offers ask, search and copy for text selected in a passage', async () => {
    const { vi } = await import('vitest');
    const { act } = await import('@testing-library/react');
    const { default: SelectionActions } = await import('../../src/components/SelectionActions');
    const onAsk = vi.fn();
    const onSearch = vi.fn();
    const passage = document.createElement('div');
    passage.setAttribute('data-quote-source', 'policy.pdf, p. 3');
    passage.textContent = 'Employees accrue twenty days of leave.';
    document.body.appendChild(passage);
    Range.prototype.getBoundingClientRect = () =>
      ({ top: 100, left: 20, width: 50, height: 10, bottom: 110, right: 70 }) as DOMRect;
    render(<SelectionActions onAsk={onAsk} onSearch={onSearch} />);
    await act(async () => {
      const range = document.createRange();
      range.selectNodeContents(passage);
      const selection = document.getSelection()!;
      selection.removeAllRanges();
      selection.addRange(range);
      document.dispatchEvent(new Event('selectionchange'));
      await new Promise((resolve) => requestAnimationFrame(() => resolve(null)));
    });
    await userEvent.click(await screen.findByTestId('selection-search'));
    expect(onSearch).toHaveBeenCalledWith('Employees accrue twenty days of leave.');
    passage.remove();
  });
});
