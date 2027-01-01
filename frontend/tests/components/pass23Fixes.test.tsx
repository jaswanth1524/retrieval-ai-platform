import { createEvent, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import DocumentViewer from '../../src/components/DocumentViewer';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('pass 23: the viewer', () => {
  it('keeps Alt+arrows from the browser with no passage to step to', () => {
    vi.spyOn(api, 'getDocumentContent').mockReturnValue(new Promise(() => {}));
    render(<DocumentViewer filename="guide.md" chunkId="c1" onClose={vi.fn()} docked />);
    const target = screen.getByTestId('document-viewer');
    const event = createEvent.keyDown(target, { key: 'ArrowLeft', altKey: true });
    fireEvent(target, event);
    expect(event.defaultPrevented).toBe(true);
  });
});
