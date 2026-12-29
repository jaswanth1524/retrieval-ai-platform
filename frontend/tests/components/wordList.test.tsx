import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import WordList from '../../src/components/settings/admin/WordList';
import { parseWordList, wordListText } from '../../src/utils/wordList';

afterEach(() => vi.restoreAllMocks());

const PTO = { term: 'PTO', meaning: 'annual leave' };

describe('the word list text', () => {
  it('reads one entry per line, blank lines left out', () => {
    expect(parseWordList('PTO = annual leave\n\n x=y \na = b = c')).toEqual({
      entries: [PTO, { term: 'x', meaning: 'y' }, { term: 'a', meaning: 'b = c' }],
      badLine: null,
    });
    // A term with a "=" of its own (from an imported file) comes back whole.
    const entries = [PTO, { term: 'A=B', meaning: 'the equal split' }];
    expect(parseWordList(wordListText(entries)).entries).toEqual(entries);
  });

  it('names the first line that is not an entry', () => {
    for (const bad of ['PTO', '= leave', 'PTO =']) {
      expect(parseWordList(`a = b\n${bad}`)).toEqual({ entries: [], badLine: 2 });
    }
  });
});

describe('WordList', () => {
  it('shows the list and saves what was typed', async () => {
    vi.spyOn(api, 'glossary').mockResolvedValue({ workspace: 'legal', entries: [PTO] });
    const put = vi
      .spyOn(api, 'putGlossary')
      .mockImplementation(async (_, entries) => ({ workspace: 'legal', entries }));
    render(<WordList workspace="legal" />);
    const text = await screen.findByTestId('word-list-text');
    expect(text).toHaveValue('PTO = annual leave');

    fireEvent.change(text, { target: { value: 'PTO = annual leave\nWFH' } });
    fireEvent.click(screen.getByTestId('word-list-save'));
    expect(screen.getByRole('status')).toHaveTextContent('Line 2');
    expect(put).not.toHaveBeenCalled();

    fireEvent.change(text, { target: { value: 'WFH = working from home' } });
    fireEvent.click(screen.getByTestId('word-list-save'));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved: 1 entry.'));
    expect(put).toHaveBeenCalledWith('legal', [{ term: 'WFH', meaning: 'working from home' }]);
  });

  it('says when a saved list lasts only until the server restarts', async () => {
    vi.spyOn(api, 'glossary').mockResolvedValue({ workspace: 'legal', entries: [PTO], kept: false });
    vi.spyOn(api, 'putGlossary').mockImplementation(async (_, entries) => ({
      workspace: 'legal',
      entries,
      kept: false,
    }));
    render(<WordList workspace="legal" />);
    await screen.findByTestId('word-list-text');
    fireEvent.click(screen.getByTestId('word-list-save'));
    expect(await screen.findByText(/until it restarts/)).toBeInTheDocument();
  });

  it('says why a list could not be loaded or saved', async () => {
    const load = vi.spyOn(api, 'glossary').mockRejectedValue(new ApiClientError('No access.', 403));
    const first = render(<WordList workspace="legal" />);
    expect(await screen.findByText('No access.')).toBeInTheDocument();
    first.unmount();
    load.mockResolvedValue({ workspace: 'legal', entries: [] });
    vi.spyOn(api, 'putGlossary').mockRejectedValue(new ApiClientError("'a' is listed twice.", 422));
    render(<WordList workspace="legal" />);
    await screen.findByTestId('word-list-text');
    fireEvent.click(screen.getByTestId('word-list-save'));
    expect(await screen.findByText("'a' is listed twice.")).toBeInTheDocument();
  });
});
