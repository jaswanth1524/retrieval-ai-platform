import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import ServerNotices from '../../src/components/ServerNotices';

afterEach(() => vi.restoreAllMocks());

const notices = (lostIndexes?: string[], workspacesEnabled = true) => (
  <ServerNotices
    indexProblem={null}
    updatedTo={null}
    onReload={vi.fn()}
    lostIndexes={lostIndexes}
    workspacesEnabled={workspacesEnabled}
  />
);

describe('a lost index', () => {
  it('is named though readiness hides it, and rebuilt once confirmed', async () => {
    vi.spyOn(api, 'lostIndexes').mockResolvedValue({
      lost: [
        { workspace: 'legal', originals: 3 },
        { workspace: 'hr', originals: 1 },
      ],
    });
    const rebuild = vi.spyOn(api, 'rebuild').mockResolvedValue({ import_id: 'r1', originals: 3 });
    render(notices(['(hidden)']));
    const [legal, hr] = await screen.findAllByTestId('lost-index-row');
    expect(screen.getByTestId('lost-index')).toHaveTextContent('The indexes of 2 workspaces are empty');
    expect(legal).toHaveTextContent('legal · 3 original files');
    expect(hr).toHaveTextContent('hr · 1 original file');

    await userEvent.click(screen.getAllByTestId('lost-index-rebuild')[0]);
    expect(rebuild).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('lost-index-confirm'));
    expect(rebuild).toHaveBeenCalledWith('legal');
    expect(await screen.findByTestId('lost-index-started')).toHaveTextContent('Indexing 3 documents again');
    expect(screen.getAllByTestId('lost-index-rebuild')).toHaveLength(1);
  });

  it('says why a rebuild was refused, and offers it again', async () => {
    vi.spyOn(api, 'lostIndexes').mockResolvedValue({ lost: [{ workspace: 'default', originals: 2 }] });
    vi.spyOn(api, 'rebuild').mockRejectedValue(new ApiClientError('An import is still running.', 409));
    render(notices(['default'], false));
    expect(await screen.findByTestId('lost-index')).toHaveTextContent('The index is empty, but 2 original');
    await userEvent.click(screen.getByTestId('lost-index-rebuild'));
    await userEvent.click(screen.getByTestId('lost-index-confirm'));
    expect(await screen.findByTestId('lost-index-error')).toHaveTextContent('still running');
    expect(screen.getByTestId('lost-index-rebuild')).toBeEnabled();
  });

  it('shows the names an older server gives, and nothing for a refused key', async () => {
    const lost = vi.spyOn(api, 'lostIndexes').mockRejectedValue(new ApiClientError('Not found', 404));
    const { unmount } = render(notices(['legal']));
    expect(await screen.findByTestId('lost-index')).toHaveTextContent('“legal” is empty, but original files');
    unmount();

    lost.mockRejectedValue(new ApiClientError('No', 403));
    render(notices(['legal']));
    await waitFor(() => expect(lost).toHaveBeenCalledTimes(2));
    expect(screen.queryByTestId('lost-index')).not.toBeInTheDocument();
  });

  it('sends the workspace as JSON, past the one this tab is in', async () => {
    const fetched = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(() => Promise.resolve(new Response('{"import_id":null,"originals":0}')));
    await api.rebuild('legal');
    await api.watchScan({ allow_deletions: true, workspace: 'legal', names: ['a.md'] });
    for (const [, init] of fetched.mock.calls) {
      expect(new Headers(init?.headers).get('Content-Type')).toBe('application/json');
      expect(JSON.parse(String(init?.body))).toMatchObject({ workspace: 'legal' });
    }
    expect(fetched).toHaveBeenCalledTimes(2);
  });

  it('asks nothing while no index is lost', () => {
    const lost = vi.spyOn(api, 'lostIndexes');
    const { container } = render(notices());
    expect(container).toBeEmptyDOMElement();
    expect(lost).not.toHaveBeenCalled();
  });
});
