import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import UrlIngestForm from '../../src/components/corpus/UrlIngestForm';

describe('a zip at a URL', () => {
  it('is sent to its own handler', async () => {
    const archive = vi.fn();
    const plain = vi.fn();
    render(<UrlIngestForm onSubmit={plain} onSubmitSitemap={vi.fn()} onSubmitArchive={archive} />);
    await userEvent.type(screen.getByTestId('url-ingest-input'), 'https://example.com/docs.zip');
    await userEvent.click(screen.getByTestId('url-ingest-archive'));
    expect(screen.getByTestId('url-ingest-submit')).toHaveTextContent('Import the zip');
    await userEvent.click(screen.getByTestId('url-ingest-submit'));
    expect(archive).toHaveBeenCalledWith('https://example.com/docs.zip');
    expect(plain).not.toHaveBeenCalled();
  });
});
