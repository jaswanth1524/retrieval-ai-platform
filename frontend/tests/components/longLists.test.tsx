import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ChatThread from '../../src/components/ChatThread';
import type { ChatTurn } from '../../src/components/ChatMessage';
import CorpusPanel, { type DocumentMeta, type UploadItem } from '../../src/components/CorpusPanel';

// jsdom has no IntersectionObserver, so the lazy mounts fell back to mounting everything
// and no test ran them: a stub whose observers the test triggers by hand.
const observers: { callback: IntersectionObserverCallback; options?: IntersectionObserverInit }[] = [];
class StubObserver {
  private entry: { callback: IntersectionObserverCallback; options?: IntersectionObserverInit };
  constructor(callback: IntersectionObserverCallback, options?: IntersectionObserverInit) {
    this.entry = { callback, options };
  }
  observe() {
    observers.push(this.entry);
  }
  disconnect() {
    const index = observers.indexOf(this.entry);
    if (index !== -1) observers.splice(index, 1);
  }
  unobserve() {}
  takeRecords() {
    return [];
  }
}
function intersect() {
  const live = [...observers];
  act(() => {
    for (const { callback } of live) {
      callback([{ isIntersecting: true } as IntersectionObserverEntry], {} as IntersectionObserver);
    }
  });
}

beforeEach(() => {
  observers.length = 0;
  vi.stubGlobal('IntersectionObserver', StubObserver);
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

function turnsOf(pairs: number, prefix = 't'): ChatTurn[] {
  return Array.from({ length: pairs * 2 }, (_, i) => ({
    id: `${prefix}${i}`,
    role: i % 2 === 0 ? ('user' as const) : ('assistant' as const),
    content: i % 2 === 0 ? `Question ${prefix}${i}?` : `Answer ${prefix}${i}.`,
    sources: [],
    timestamp: 0,
    timings: null,
    traceId: null,
  }));
}

const shownTurns = () => document.querySelectorAll('[data-turn-id]').length;

describe('a long conversation opened with its latest turns', () => {
  it('moves focus to the turn above the button, which is gone once they are shown', () => {
    render(<ChatThread turns={turnsOf(15)} pending={false} engineerMode={false} />);
    const button = screen.getByRole('button', { name: 'Show 10 earlier messages' });
    button.focus();
    fireEvent.click(button);
    expect(document.activeElement).not.toBe(document.body);
    expect(document.activeElement?.closest('[data-turn-id]')?.getAttribute('data-turn-id')).toBe('t9');
  });

  it('shows the questions asked after a Clear', () => {
    // The thread keeps its key through a Clear: a count of hidden turns outlived the
    // turns it counted, and every new turn stayed hidden behind "Show N earlier".
    const { rerender } = render(<ChatThread turns={turnsOf(50)} pending={false} engineerMode={false} />);
    rerender(<ChatThread turns={[]} pending={false} engineerMode={false} />);
    rerender(<ChatThread turns={turnsOf(1, 'new')} pending={false} engineerMode={false} />);
    expect(shownTurns()).toBe(2);
    expect(screen.queryByRole('button', { name: /earlier/ })).not.toBeInTheDocument();
  });

  it('mounts every turn before printing', () => {
    render(<ChatThread turns={turnsOf(30)} pending={false} engineerMode={false} />);
    expect(shownTurns()).toBe(20);
    act(() => {
      window.dispatchEvent(new Event('beforeprint'));
    });
    expect(shownTurns()).toBe(60);
  });
});

describe('a long corpus mounted in batches', () => {
  it('watches for the end of the list inside the panel it scrolls in', () => {
    // With the page as the root, the panel clipped the end-of-list marker and its 800px
    // margin did nothing: the next 200 cards mounted only once the reader reached the end.
    const filenames = Array.from({ length: 450 }, (_, i) => `doc${String(i).padStart(3, '0')}.md`);
    const documents: Record<string, DocumentMeta> = Object.fromEntries(
      filenames.map((name) => [name, { chunks: 1, stale: false, reindexable: false, tags: [] }]),
    );
    render(
      <div data-testid="panel" style={{ overflowY: 'auto' }}>
        <CorpusPanel
          filenames={filenames}
          documents={documents}
          uploads={[]}
          onUpload={vi.fn().mockResolvedValue(undefined)}
          onDelete={vi.fn().mockResolvedValue(undefined)}
        />
      </div>,
    );
    expect(screen.getAllByTestId('corpus-panel-item')).toHaveLength(200);
    expect(observers.at(-1)?.options?.root).toBe(screen.getByTestId('panel'));
    intersect();
    expect(screen.getAllByTestId('corpus-panel-item')).toHaveLength(400);
  });
});

describe('uploads in a long corpus', () => {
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
