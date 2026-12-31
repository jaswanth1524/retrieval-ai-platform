import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import CorpusPanel from '../../src/components/CorpusPanel';

// This window has no WebCrypto (see vite.config.ts), without which nothing is compared.
beforeEach(() => vi.stubGlobal('crypto', { subtle: { digest: async () => new ArrayBuffer(32) } }));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const file = (name: string) => new File([`content of ${name}`], name, { type: 'text/plain' });

describe('a folder being compared with what is indexed', () => {
  it('says so, and takes no other folder until it is done', async () => {
    let answer!: (names: string[]) => void;
    vi.spyOn(api, 'missingDocuments').mockReturnValue(new Promise((resolve) => (answer = resolve)));
    render(<CorpusPanel filenames={[]} documents={{}} uploads={[]} onUpload={vi.fn()} onDelete={vi.fn()} />);
    const input = screen.getByTestId('upload-folder-input');
    const open = vi.spyOn(input as HTMLInputElement, 'click').mockImplementation(() => undefined);
    const button = screen.getByTestId('upload-folder');
    button.focus();
    fireEvent.change(input, { target: { files: [file('a.txt'), file('b.txt'), file('c.exe')] } });

    expect(await screen.findByText('Checking 2 files…')).toHaveAttribute('role', 'status');
    expect(button).toHaveAttribute('aria-disabled', 'true');
    expect(button).toHaveFocus();
    fireEvent.click(button);
    expect(open).not.toHaveBeenCalled();

    await waitFor(() => expect(api.missingDocuments).toHaveBeenCalled());
    await act(async () => answer(['a.txt']));
    expect(screen.queryByText(/Checking/)).toBeNull();
    expect(screen.getByTestId('upload-folder-note')).toHaveTextContent('1 file is indexed already');
    fireEvent.click(button);
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('ends when the server can’t say, and everything is sent', async () => {
    let fail!: (error: Error) => void;
    vi.spyOn(api, 'missingDocuments').mockReturnValue(new Promise((_, reject) => (fail = reject)));
    render(<CorpusPanel filenames={[]} documents={{}} uploads={[]} onUpload={vi.fn()} onDelete={vi.fn()} />);
    fireEvent.change(screen.getByTestId('upload-folder-input'), { target: { files: [file('a.txt')] } });
    expect(await screen.findByText('Checking 1 file…')).toBeInTheDocument();
    await waitFor(() => expect(api.missingDocuments).toHaveBeenCalled());
    await act(async () => fail(new Error('down')));
    expect(await screen.findByText('a.txt')).toBeInTheDocument();
    expect(screen.queryByText(/Checking/)).toBeNull();
    expect(screen.getByTestId('upload-folder')).not.toHaveAttribute('aria-disabled');
  });
});
