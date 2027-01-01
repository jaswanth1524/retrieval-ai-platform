import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import VersionHistory from '../../src/components/corpus/VersionHistory';

function jsonFetch(body: unknown, status = 200): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(
    async () =>
      new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe('VersionHistory', () => {
  it('restores an earlier version after a confirm', async () => {
    const fetchMock = jsonFetch({
      filename: 'a.pdf',
      versions: [{ version: 'v2', saved_at: Date.now() / 1000 - 60, size: 2048 }],
    });
    const onRestore = vi.fn();
    const onClose = vi.fn();
    render(<VersionHistory filename="a.pdf" workspace="team" onRestore={onRestore} onClose={onClose} />);

    await userEvent.click(await screen.findByTestId('corpus-version-restore'));
    expect(onRestore).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Restore' }));

    expect(onRestore).toHaveBeenCalledWith('a.pdf', 'v2');
    expect(onClose).toHaveBeenCalled();
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain('/documents/a.pdf/versions');
    expect(new Headers(init.headers).get('X-Workspace')).toBe('team');
  });

  it('says when none are kept', async () => {
    jsonFetch({ filename: 'a.pdf', versions: [] });
    render(<VersionHistory filename="a.pdf" onRestore={vi.fn()} onClose={vi.fn()} />);
    expect(await screen.findByText('No earlier versions are kept.')).toBeInTheDocument();
  });
});

describe('comparing an earlier version with the current one', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('shows the changed sections and counts the rest', async () => {
    const answers: Record<string, unknown> = {
      '/documents/a.md/versions': {
        filename: 'a.md',
        versions: [{ version: 'v1', saved_at: Date.now() / 1000 - 60, size: 10 }],
      },
      '/documents/a.md/versions/v1/text': {
        filename: 'a.md',
        version: 'v1',
        sections: [
          { section: 'Leave', page: 1, text: 'Ten days.' },
          { section: 'Travel', page: 1, text: 'Economy.' },
        ],
      },
      '/documents/a.md/versions/current/text': {
        filename: 'a.md',
        version: 'current',
        sections: [
          { section: 'Leave', page: 1, text: 'Twelve days.' },
          { section: 'Travel', page: 1, text: 'Economy.' },
        ],
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const path = new URL(String(input), 'http://x').pathname;
        return new Response(JSON.stringify(answers[path]), {
          status: path in answers ? 200 : 404,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );
    render(<VersionHistory filename="a.md" onRestore={vi.fn()} onClose={vi.fn()} />);
    await userEvent.click(await screen.findByTestId('corpus-version-compare-toggle'));
    const compare = await screen.findByTestId('corpus-version-compare');
    expect(await within(compare).findByText(/1 section changed, 1 the same/)).toBeInTheDocument();
    expect(compare.querySelector('del')).toHaveTextContent('Ten');
    expect(compare.querySelector('ins')).toHaveTextContent('Twelve');
  });
});

describe('comparing while the server is busy parsing', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('asks for the two texts one at a time and waits out a 429', async () => {
    const calls: string[] = [];
    let busy = 1;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const path = new URL(String(input), 'http://x').pathname;
        calls.push(path);
        if (path.endsWith('/versions')) {
          return Response.json({ filename: 'a.md', versions: [{ version: 'v1', saved_at: 1, size: 1 }] });
        }
        if (path.endsWith('/v1/text') && busy > 0) {
          busy -= 1;
          return Response.json({ detail: 'busy' }, { status: 429, headers: { 'Retry-After': '1' } });
        }
        const text = path.endsWith('/v1/text') ? 'Ten days.' : 'Twelve days.';
        return Response.json({ filename: 'a.md', version: 'x', sections: [{ section: 'Leave', page: 1, text }] });
      }),
    );
    render(<VersionHistory filename="a.md" onRestore={vi.fn()} onClose={vi.fn()} />);
    await userEvent.click(await screen.findByTestId('corpus-version-compare-toggle'));
    const compare = await screen.findByTestId('corpus-version-compare', {}, { timeout: 4000 });
    expect(within(compare).getByText(/1 section changed/)).toBeInTheDocument();
    expect(calls.filter((path) => path.endsWith('/text'))).toEqual([
      '/documents/a.md/versions/v1/text',
      '/documents/a.md/versions/v1/text',
      '/documents/a.md/versions/current/text',
    ]);
  });
});
