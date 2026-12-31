import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import DocumentViewer from '../../src/components/DocumentViewer';
import { api } from '../../src/api/client';
import type { ContentPage } from '../../src/api/client';

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return {
    ...actual,
    api: { ...actual.api, getDocumentContent: vi.fn(), getDocumentOriginal: vi.fn() },
  };
});

const getContentMock = vi.mocked(api.getDocumentContent);
const getOriginalMock = vi.mocked(api.getDocumentOriginal);

afterEach(() => {
  getContentMock.mockReset();
  getOriginalMock.mockReset();
});

const CONTENT = {
  filename: 'guide.md',
  chunks: [
    { chunk_id: 'c1', page: 1, section: 'Intro', text: 'First chunk.', chunk_ordinal: 1 },
    { chunk_id: 'c2', page: 1, section: 'Setup', text: 'Second chunk.', chunk_ordinal: 2 },
  ],
};

// Large-document renders are the slowest thing in the suite; on a loaded machine the
// settle took longer than waitFor's 1s default and failed intermittently. Same
// assertions, just room to finish — not retries.
const SLOW_RENDER = { timeout: 5_000 };

function makeChunk(i: number): { chunk_id: string; page: number; section: string; text: string; chunk_ordinal: number } {
  return { chunk_id: `c${i}`, page: 1, section: 'Body', text: `Chunk ${i}`, chunk_ordinal: i + 1 };
}

/** Answers like the server: whole document without a page, else by ordinal. */
function servePaged(chunks: ReturnType<typeof makeChunk>[]) {
  return async (filename: string, _signal?: AbortSignal, page: ContentPage = {}) => {
    if (page.around === undefined && page.start === undefined && page.end === undefined) {
      return { filename, chunks, total_chunks: chunks.length };
    }
    let first: number;
    let last: number;
    let target_found: boolean | undefined;
    if (page.around !== undefined) {
      const hit = chunks.find((chunk) => chunk.chunk_id === page.around);
      target_found = hit !== undefined;
      const center = hit?.chunk_ordinal ?? 1;
      first = Math.max(1, center - (page.radius ?? 30));
      last = center + (page.radius ?? 30);
    } else {
      first = page.start ?? 1;
      last = page.end ?? first + 200;
    }
    return {
      filename,
      chunks: chunks.filter((chunk) => chunk.chunk_ordinal >= first && chunk.chunk_ordinal <= last),
      total_chunks: chunks.length,
      target_found,
    };
  };
}

describe('DocumentViewer', () => {
  it('fetches and renders document chunks, marking the target', async () => {
    getContentMock.mockResolvedValue(CONTENT);

    render(<DocumentViewer filename="guide.md" chunkId="c2" onClose={vi.fn()} />);

    await waitFor(() => expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(2));
    expect(getContentMock).toHaveBeenCalledWith('guide.md', expect.anything(), {
      around: 'c2',
      radius: 30,
    });
    const target = screen.getAllByTestId('viewer-chunk').find((c) => c.textContent?.includes('Second chunk.'));
    expect(target?.className).toContain('document-viewer__chunk--target');
  });

  it('explains when the cited passage no longer exists after a re-index', async () => {
    getContentMock.mockResolvedValue(CONTENT);

    render(<DocumentViewer filename="guide.md" chunkId="gone" onClose={vi.fn()} />);

    expect(await screen.findByTestId('viewer-passage-missing')).toHaveTextContent('re-indexed');
  });

  it('drops the missing-passage notice when a later citation is already on screen', async () => {
    getContentMock.mockResolvedValue(CONTENT);

    const { rerender } = render(<DocumentViewer filename="guide.md" chunkId="gone" onClose={vi.fn()} />);
    expect(await screen.findByTestId('viewer-passage-missing')).toBeInTheDocument();

    // c2 arrived with the first page, so no new fetch: the notice used to stay up.
    rerender(<DocumentViewer filename="guide.md" chunkId="c2" onClose={vi.fn()} />);

    await waitFor(() =>
      expect(screen.queryByTestId('viewer-passage-missing')).not.toBeInTheDocument(),
    );
    expect(getContentMock).toHaveBeenCalledTimes(1);
  });

  it('shows no such notice when the cited passage is found', async () => {
    getContentMock.mockResolvedValue(CONTENT);

    render(<DocumentViewer filename="guide.md" chunkId="c1" onClose={vi.fn()} />);

    await waitFor(() => expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(2));
    expect(screen.queryByTestId('viewer-passage-missing')).not.toBeInTheDocument();
  });

  it('closes on the close button and Escape', async () => {
    getContentMock.mockResolvedValue(CONTENT);
    const onClose = vi.fn();

    render(<DocumentViewer filename="guide.md" chunkId={null} onClose={onClose} />);
    await waitFor(() => expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(2));

    await userEvent.click(screen.getByTestId('viewer-close'));
    expect(onClose).toHaveBeenCalled();

    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('shows an error message when the fetch fails', async () => {
    const { ApiClientError } = await vi.importActual<typeof import('../../src/api/client')>(
      '../../src/api/client',
    );
    getContentMock.mockRejectedValue(new ApiClientError('nope'));

    render(<DocumentViewer filename="guide.md" chunkId={null} onClose={vi.fn()} />);

    expect(await screen.findByRole('alert')).toHaveTextContent('nope');
  });

  it('tries again after a failed load, at the same passage, keeping the keyboard inside', async () => {
    getContentMock.mockRejectedValueOnce(new Error('offline')).mockRejectedValueOnce(new Error('offline'));
    getContentMock.mockResolvedValue(CONTENT);
    render(<DocumentViewer filename="guide.md" chunkId="c2" onClose={vi.fn()} />);
    await userEvent.click(await screen.findByTestId('viewer-retry'));
    // Still down: said again, with the button again.
    await userEvent.click(await screen.findByTestId('viewer-retry'));

    await waitFor(() => expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(2));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByTestId('viewer-retry')).toBeNull();
    expect(getContentMock).toHaveBeenCalledTimes(3);
    expect(getContentMock.mock.calls[2][2]).toEqual(getContentMock.mock.calls[0][2]);
    expect(screen.getByRole('dialog')).toContainElement(document.activeElement as HTMLElement);
  });

  describe('windowing on a large document', { timeout: 15_000 }, () => {
    const BIG_CONTENT = {
      filename: 'big.md',
      chunks: Array.from({ length: 500 }, (_, i) => makeChunk(i)),
    };

    it('renders far fewer than every chunk, with the deep target still present', async () => {
      // Regression guard: a naive "render the first N" would put a citation deep in a
      // large document (here, chunk 400 of 500) out of reach entirely.
      getContentMock.mockImplementation(servePaged(BIG_CONTENT.chunks));

      render(<DocumentViewer filename="big.md" chunkId="c400" onClose={vi.fn()} />);

      await waitFor(
        () => expect(screen.getAllByTestId('viewer-chunk').length).toBeLessThan(500),
        SLOW_RENDER,
      );
      const rendered = screen.getAllByTestId('viewer-chunk');

      const target = rendered.find((c) => c.textContent?.includes('Chunk 400'));
      expect(target).toBeDefined();
      expect(target?.className).toContain('document-viewer__chunk--target');
    });

    it('expands the window on Load earlier / Load later, and Show all renders everything', async () => {
      getContentMock.mockImplementation(servePaged(BIG_CONTENT.chunks));

      render(<DocumentViewer filename="big.md" chunkId="c400" onClose={vi.fn()} />);
      // Wait for the windowed render specifically, not just "some chunks exist" — the
      // fetch resolving triggers an unwindowed render for one tick before the
      // centering effect settles, and the Load-earlier button only appears once
      // windowed.
      await waitFor(
        () => expect(screen.getByTestId('viewer-load-earlier')).toBeInTheDocument(),
        SLOW_RENDER,
      );

      const before = screen.getAllByTestId('viewer-chunk').length;
      await userEvent.click(screen.getByTestId('viewer-load-earlier'));
      expect(screen.getAllByTestId('viewer-chunk').length).toBeGreaterThan(before);

      await userEvent.click(screen.getByTestId('viewer-show-all'));
      expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(500);
      expect(screen.queryByTestId('viewer-load-earlier')).not.toBeInTheDocument();
      expect(screen.queryByTestId('viewer-load-later')).not.toBeInTheDocument();
    });

    it('clears a failed load\'s error once a retry of it works', async () => {
      const paged = servePaged(BIG_CONTENT.chunks);
      let failNext = false;
      getContentMock.mockImplementation(async (filename: string, signal?: AbortSignal, page: ContentPage = {}) => {
        if (failNext) {
          failNext = false;
          throw new Error('offline');
        }
        return paged(filename, signal, page);
      });

      render(<DocumentViewer filename="big.md" chunkId="c400" onClose={vi.fn()} />);
      await waitFor(
        () => expect(screen.getByTestId('viewer-load-earlier')).toBeInTheDocument(),
        SLOW_RENDER,
      );
      failNext = true;
      await userEvent.click(screen.getByTestId('viewer-load-earlier'));
      await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
      // Its own button is the retry; one that loads the document again would lose the place.
      expect(screen.queryByTestId('viewer-retry')).toBeNull();
      await userEvent.click(screen.getByTestId('viewer-load-earlier'));
      await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    });

    it('drops "Show the first 2000" once those chunks are on screen', async () => {
      // Past the server's unpaged cap the button fetched the same 2000 again and stayed.
      const huge = Array.from({ length: 2100 }, (_, i) => makeChunk(i));
      const paged = servePaged(huge);
      getContentMock.mockImplementation(async (filename: string, signal?: AbortSignal, page: ContentPage = {}) => {
        const response = await paged(filename, signal, page);
        return page.around === undefined && page.start === undefined
          ? { ...response, chunks: huge.slice(0, 2000) }
          : response;
      });

      render(<DocumentViewer filename="huge.md" chunkId="c400" onClose={vi.fn()} />);
      await waitFor(
        () => expect(screen.getByTestId('viewer-show-all')).toHaveTextContent('Show the first 2000'),
        SLOW_RENDER,
      );
      await userEvent.click(screen.getByTestId('viewer-show-all'));

      await waitFor(
        () => expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(2000),
        SLOW_RENDER,
      );
      expect(screen.queryByTestId('viewer-show-all')).not.toBeInTheDocument();
      expect(screen.getByTestId('viewer-load-later')).toBeInTheDocument();
    });

    it('asks the server for a page around the cited chunk, not the whole document', async () => {
      getContentMock.mockImplementation(servePaged(BIG_CONTENT.chunks));

      render(<DocumentViewer filename="big.md" chunkId="c400" onClose={vi.fn()} />);

      await screen.findByText('Chunk 400');
      expect(getContentMock).toHaveBeenCalledWith('big.md', expect.anything(), {
        around: 'c400',
        radius: 30,
      });
      expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(61);
      expect(screen.getByTestId('viewer-load-earlier')).toHaveTextContent('370 hidden');
      expect(screen.getByTestId('viewer-load-later')).toHaveTextContent('69 hidden');
    });

    it('re-centers the window on a new citation into the same open document', async () => {
      // App.tsx doesn't remount DocumentViewer when the reader clicks a different
      // citation for a document that's already open — only the chunkId prop changes.
      getContentMock.mockImplementation(servePaged(BIG_CONTENT.chunks));

      const { rerender } = render(<DocumentViewer filename="big.md" chunkId="c10" onClose={vi.fn()} />);
      // Same reasoning as above: wait for the settled windowed render before asserting
      // Chunk 480 is absent, or this could observe the transient unwindowed render
      // that (briefly) contains every chunk.
      await waitFor(
        () => expect(screen.getAllByTestId('viewer-chunk').length).toBeLessThan(500),
        SLOW_RENDER,
      );
      expect(screen.queryByText('Chunk 480')).not.toBeInTheDocument();

      rerender(<DocumentViewer filename="big.md" chunkId="c480" onClose={vi.fn()} />);

      await waitFor(() => {
        const target = screen
          .getAllByTestId('viewer-chunk')
          .find((c) => c.textContent?.includes('Chunk 480'));
        expect(target?.className).toContain('document-viewer__chunk--target');
      }, SLOW_RENDER);
    });
  });
});

describe('DocumentViewer dialog behaviour', () => {
  // This component declared role="dialog" aria-modal="true" while implementing none of
  // what that promises — it had an Escape listener and nothing else. These pin the
  // three behaviours useDialog provides, which the other two modals already had.
  it('moves focus into the panel on open', async () => {
    getContentMock.mockResolvedValue(CONTENT);

    render(<DocumentViewer filename="guide.md" chunkId={null} onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(2));

    expect(screen.getByTestId('viewer-close')).toHaveFocus();
  });

  it('restores focus to whatever opened it on close', async () => {
    getContentMock.mockResolvedValue(CONTENT);
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    opener.focus();

    const { unmount } = render(<DocumentViewer filename="guide.md" chunkId={null} onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getAllByTestId('viewer-chunk')).toHaveLength(2));
    expect(opener).not.toHaveFocus();

    unmount();

    expect(opener).toHaveFocus();
    opener.remove();
  });

  it('traps Tab inside the dialog', async () => {
    // A document big enough to window, so the panel has the Load-earlier/later and
    // Show-all buttons too — with only a close button, first === last and any wrap
    // assertion passes whether or not a trap exists.
    getContentMock.mockImplementation(servePaged(Array.from({ length: 200 }, (_, i) => makeChunk(i))));

    render(<DocumentViewer filename="big.md" chunkId="c100" onClose={vi.fn()} />);
    await waitFor(
      () => expect(screen.getByTestId('viewer-load-earlier')).toBeInTheDocument(),
      SLOW_RENDER,
    );

    // Shift+Tab off the first focusable wraps to the last one rather than escaping to
    // the page behind the modal.
    expect(screen.getByTestId('viewer-close')).toHaveFocus();
    await userEvent.tab({ shift: true });

    const focusables = Array.from(
      screen.getByRole('dialog').querySelectorAll<HTMLElement>('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'),
    );
    // Otherwise first === last and the wrap assertion below passes without a trap.
    expect(focusables.length).toBeGreaterThan(1);
    expect(document.activeElement).toBe(focusables[focusables.length - 1]);
  });

  describe('original PDF preview', () => {
    const PDF_CONTENT = {
      filename: 'report.pdf',
      chunks: [
        { chunk_id: 'p1', page: 1, section: 'Intro', text: 'Page one.', chunk_ordinal: 1 },
        { chunk_id: 'p4', page: 4, section: 'Costs', text: 'Page four.', chunk_ordinal: 2 },
      ],
    };

    function stubObjectUrls() {
      const created: Blob[] = [];
      const revoked: string[] = [];
      vi.stubGlobal('URL', {
        ...URL,
        createObjectURL: (blob: Blob) => {
          created.push(blob);
          return `blob:docrag/${created.length}`;
        },
        revokeObjectURL: (url: string) => revoked.push(url),
      });
      return { created, revoked };
    }

    afterEach(() => vi.unstubAllGlobals());

    it('shows the stored PDF at the cited page, as a PDF, only when asked', async () => {
      const urls = stubObjectUrls();
      getContentMock.mockResolvedValue(PDF_CONTENT);
      getOriginalMock.mockResolvedValue(new Blob(['%PDF-1.4'], { type: 'application/octet-stream' }));
      const { unmount } = render(
        <DocumentViewer filename="report.pdf" chunkId="p4" onClose={() => {}} canPreviewOriginal />,
      );
      await screen.findByText('Page four.');
      expect(getOriginalMock).not.toHaveBeenCalled();

      await userEvent.click(screen.getByTestId('viewer-mode-original'));

      const frame = await screen.findByTestId('viewer-original-frame');
      expect(frame).toHaveAttribute('src', 'blob:docrag/1#page=4');
      expect(urls.created[0].type).toBe('application/pdf');
      expect(getOriginalMock).toHaveBeenCalledWith('report.pdf', expect.any(AbortSignal), undefined);

      // Back and forth keeps the fetched copy, and its URL stays live: revoking it on
      // the switch left the frame pointing at a dead blob when it came back.
      await userEvent.click(screen.getByTestId('viewer-mode-passages'));
      expect(urls.revoked).toEqual([]);
      await userEvent.click(screen.getByTestId('viewer-mode-original'));
      expect(getOriginalMock).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('viewer-original-frame')).toHaveAttribute(
        'src',
        'blob:docrag/1#page=4',
      );
      expect(urls.revoked).toEqual([]);

      unmount();
      expect(urls.revoked).toEqual(['blob:docrag/1']);
    });

    it('shows the original after switching away while it was still downloading', async () => {
      stubObjectUrls();
      getContentMock.mockResolvedValue(PDF_CONTENT);
      let resolve: (blob: Blob) => void = () => {};
      getOriginalMock.mockReturnValue(new Promise<Blob>((r) => (resolve = r)));
      // Unmounted here, while URL is still stubbed (the stub is gone by RTL's cleanup).
      const { unmount } = render(
        <DocumentViewer filename="report.pdf" chunkId="p4" onClose={() => {}} canPreviewOriginal />,
      );
      await screen.findByText('Page four.');

      await userEvent.click(screen.getByTestId('viewer-mode-original'));
      await userEvent.click(screen.getByTestId('viewer-mode-passages'));
      resolve(new Blob(['%PDF-1.4']));
      await userEvent.click(screen.getByTestId('viewer-mode-original'));

      expect(await screen.findByTestId('viewer-original-frame')).toHaveAttribute(
        'src',
        'blob:docrag/1#page=4',
      );
      expect(getOriginalMock).toHaveBeenCalledTimes(1);
      unmount();
    });

    it('cancels the download and frees the URL when the viewer moves to another document', async () => {
      const urls = stubObjectUrls();
      getContentMock.mockResolvedValue(PDF_CONTENT);
      const signals: AbortSignal[] = [];
      getOriginalMock.mockImplementation((_name: string, signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        return new Promise<Blob>(() => {});
      });
      const { rerender } = render(
        <DocumentViewer filename="report.pdf" chunkId="p4" onClose={() => {}} canPreviewOriginal />,
      );
      await screen.findByText('Page four.');
      await userEvent.click(screen.getByTestId('viewer-mode-original'));
      expect(signals[0].aborted).toBe(false);

      rerender(
        <DocumentViewer filename="other.pdf" chunkId="p1" onClose={() => {}} canPreviewOriginal />,
      );

      expect(signals[0].aborted).toBe(true);
      // The new document opens on its passages, not a stale "Loading the original…".
      expect(screen.queryByTestId('viewer-original')).not.toBeInTheDocument();
      expect(urls.revoked).toEqual([]);
    });

    it('explains a document whose original is not stored', async () => {
      stubObjectUrls();
      getContentMock.mockResolvedValue(PDF_CONTENT);
      const { ApiClientError } = await import('../../src/api/client');
      getOriginalMock.mockRejectedValue(new ApiClientError('Not found', 404));
      render(<DocumentViewer filename="report.pdf" chunkId="p1" onClose={() => {}} canPreviewOriginal />);

      await userEvent.click(screen.getByTestId('viewer-mode-original'));

      expect(await screen.findByRole('alert')).toHaveTextContent(
        'The original file is not stored for this document.',
      );
    });

    it('offers no preview unless the caller allows it', async () => {
      getContentMock.mockResolvedValue(PDF_CONTENT);
      render(<DocumentViewer filename="report.pdf" chunkId="p1" onClose={() => {}} />);
      await screen.findByText('Page one.');
      expect(screen.queryByTestId('viewer-mode-original')).not.toBeInTheDocument();
    });
  });
});

describe('DocumentViewer cited passages', () => {
  it('marks each passage the answer rests on inside the cited chunk only', async () => {
    // Emoji: the server's offsets count code points, JS strings UTF-16 units, so the
    // passage is found by its text.
    const text = '🌴 Holidays. 😀 Employees accrue twenty days. Unused days expire.';
    getContentMock.mockResolvedValue({
      filename: 'policy.md',
      chunks: [
        { chunk_id: 'c1', page: 1, section: 'Leave', text, chunk_ordinal: 1 },
        { chunk_id: 'c2', page: 1, section: 'Other', text: 'Employees accrue twenty days.', chunk_ordinal: 2 },
      ],
      total_chunks: 2,
    });
    render(
      <DocumentViewer
        filename="policy.md"
        chunkId="c1"
        highlights={['Employees accrue twenty days.', 'Unused days expire.', 'Not in the text.']}
        onClose={() => {}}
      />,
    );

    const marks = await screen.findAllByTestId('viewer-quote');
    expect(marks.map((mark) => mark.textContent)).toEqual([
      'Employees accrue twenty days.',
      'Unused days expire.',
    ]);
    // The chunk reads as before, and the other chunk is left alone.
    const [cited, other] = screen.getAllByTestId('viewer-chunk');
    expect(cited).toHaveTextContent(text);
    expect(other.querySelector('mark')).toBeNull();
  });
});


describe('DocumentViewer focus', () => {
  it('moves focus to the first passage loaded when its Load button goes away', async () => {
    const chunks = Array.from({ length: 50 }, (_, i) => makeChunk(i));
    getContentMock.mockImplementation(servePaged(chunks));
    render(<DocumentViewer filename="doc.md" chunkId="c5" onClose={vi.fn()} />);
    const later = await screen.findByTestId('viewer-load-later', {}, SLOW_RENDER);

    await userEvent.click(later);

    await waitFor(() => expect(screen.queryByTestId('viewer-load-later')).toBeNull());
    const focused = document.activeElement as HTMLElement;
    expect(focused.dataset.testid).toBe('viewer-chunk');
    // The first of the passages that just arrived, not the top of the document.
    expect(Number(focused.dataset.chunkId?.slice(1))).toBeGreaterThan(5);
  });
});

describe('DocumentViewer find', () => {
  it('finds a word in the loaded passages and steps through them', async () => {
    getContentMock.mockResolvedValue({
      ...CONTENT,
      chunks: [
        { chunk_id: 'c1', page: 1, section: 'Intro', text: 'Leave rules here.', chunk_ordinal: 1 },
        { chunk_id: 'c2', page: 1, section: 'Setup', text: 'Nothing.', chunk_ordinal: 2 },
        { chunk_id: 'c3', page: 2, section: 'More', text: 'Annual LEAVE again.', chunk_ordinal: 3 },
      ],
      total_chunks: 3,
    } as never);
    render(<DocumentViewer filename="guide.md" chunkId={null} onClose={() => {}} />);
    await screen.findAllByTestId('viewer-chunk');

    await userEvent.click(screen.getByTestId('viewer-find-open'));
    await userEvent.type(screen.getByTestId('viewer-find-input'), 'leave');

    expect(screen.getByTestId('viewer-find-count')).toHaveTextContent('1 of 2 in 2 passages');
    expect(screen.getAllByTestId('viewer-found').map((mark) => mark.textContent)).toEqual(['Leave', 'LEAVE']);
    await userEvent.click(screen.getByTestId('viewer-find-next'));
    expect(screen.getByTestId('viewer-find-count')).toHaveTextContent('2 of 2 in 2 passages');
    await userEvent.keyboard('{Escape}');
  });

  it('typing shows the first match, Enter the next, and closing returns focus', async () => {
    getContentMock.mockResolvedValue({
      ...CONTENT,
      chunks: [
        { chunk_id: 'c1', page: 1, section: 'Intro', text: 'Leave rules here.', chunk_ordinal: 1 },
        { chunk_id: 'c2', page: 2, section: 'More', text: 'Annual leave again.', chunk_ordinal: 2 },
      ],
      total_chunks: 2,
    } as never);
    const scrolled: string[] = [];
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) {
      const id = (this as HTMLElement).dataset?.chunkId;
      if (id) scrolled.push(id);
    };
    try {
      render(<DocumentViewer filename="guide.md" chunkId={null} onClose={() => {}} />);
      await screen.findAllByTestId('viewer-chunk');
      await userEvent.click(screen.getByTestId('viewer-find-open'));
      await userEvent.type(screen.getByTestId('viewer-find-input'), 'leave');
      expect(scrolled.at(-1)).toBe('c1');
      await userEvent.keyboard('{Enter}');
      expect(screen.getByTestId('viewer-find-count')).toHaveTextContent('2 of 2 in 2 passages');
      expect(scrolled.at(-1)).toBe('c2');
      await userEvent.keyboard('{Escape}');
      await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('viewer-find-open')));
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });

  it('steps through each occurrence, marking the current one', async () => {
    getContentMock.mockResolvedValue({
      ...CONTENT,
      chunks: [{ chunk_id: 'c1', page: 1, section: 'Intro', text: 'Leave, leave and more leave.', chunk_ordinal: 1 }],
      total_chunks: 1,
    } as never);
    render(<DocumentViewer filename="guide.md" chunkId={null} onClose={() => {}} />);
    await screen.findAllByTestId('viewer-chunk');
    await userEvent.click(screen.getByTestId('viewer-find-open'));
    await userEvent.type(screen.getByTestId('viewer-find-input'), 'leave');
    expect(screen.getByTestId('viewer-find-count')).toHaveTextContent('1 of 3');
    const current = () => screen.getAllByTestId('viewer-found').findIndex((mark) => mark.dataset.current === 'true');
    expect(current()).toBe(0);
    await userEvent.keyboard('{Enter}');
    expect(current()).toBe(1);
    expect(screen.getByTestId('viewer-find-count')).toHaveTextContent('2 of 3');
  });
});

describe('pass 22: stepping through the passages opened', () => {
  it('keeps focus in the viewer when the button pressed has nowhere further to go', async () => {
    getContentMock.mockResolvedValue(CONTENT);
    const onBack = vi.fn();
    const onForward = vi.fn();
    const { rerender } = render(
      <DocumentViewer filename="guide.md" chunkId="c2" onClose={vi.fn()} docked onBack={onBack} />,
    );
    const back = screen.getByTestId('viewer-back');
    await userEvent.click(back);
    expect(onBack).toHaveBeenCalledTimes(1);
    // Back is spent now (the parent says so): focus goes to Forward, not the page.
    rerender(<DocumentViewer filename="guide.md" chunkId="c1" onClose={vi.fn()} docked onForward={onForward} />);
    await waitFor(() => expect(screen.getByTestId('viewer-forward')).toHaveFocus());
    await userEvent.keyboard('{Alt>}{ArrowRight}{/Alt}');
    expect(onForward).toHaveBeenCalledTimes(1);
  });
});

describe('pass 34: a load cut off by a jump', () => {
  it('leaves the load buttons usable after a jump to another passage mid-load', async () => {
    const chunks = Array.from({ length: 200 }, (_, i) => makeChunk(i));
    const paged = servePaged(chunks);
    // "Load later" (a start/end page) never answers: the jump aborts it.
    getContentMock.mockImplementation((filename: string, signal?: AbortSignal, page: ContentPage = {}) =>
      page.start !== undefined && page.around === undefined && page.start > 1
        ? new Promise(() => undefined)
        : paged(filename, signal, page),
    );
    const { rerender } = render(<DocumentViewer filename="doc.md" chunkId="c5" onClose={vi.fn()} />);
    await userEvent.click(await screen.findByTestId('viewer-load-later', {}, SLOW_RENDER));
    expect(screen.getByTestId('viewer-load-later')).toBeDisabled();
    rerender(<DocumentViewer filename="doc.md" chunkId="c150" onClose={vi.fn()} />);
    const later = await screen.findByTestId('viewer-load-later', {}, SLOW_RENDER);
    await waitFor(() => expect(later).toBeEnabled());
    expect(screen.getByTestId('viewer-load-earlier')).toBeEnabled();
  });
});
