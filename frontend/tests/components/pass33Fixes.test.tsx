import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import OriginalPane from '../../src/components/viewer/OriginalPane';

describe('pass 33 frontend fixes', () => {
  it('keeps the PDF preview out of the Tab order', () => {
    render(<OriginalPane filename="guide.pdf" page={2} original={{ url: 'blob:x', error: null }} />);
    expect(screen.getByTestId('viewer-original-frame')).toHaveAttribute('tabindex', '-1');
  });
});

describe('pass 33: keys inside the PDF preview', () => {
  it('says when the PDF holds the keys, and gives them back', async () => {
    const { act } = await import('@testing-library/react');
    render(<OriginalPane filename="guide.pdf" page={2} original={{ url: 'blob:x', error: null }} />);
    const frame = screen.getByTestId('viewer-original-frame');
    await act(async () => {
      frame.focus();
      window.dispatchEvent(new Event('blur'));
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    expect(screen.getByTestId('viewer-pdf-keys')).toHaveTextContent('Keys go to the PDF now');
    await userEvent.click(screen.getByRole('button', { name: 'Back to the viewer' }));
    expect(screen.queryByTestId('viewer-pdf-keys')).not.toBeInTheDocument();
  });
});
