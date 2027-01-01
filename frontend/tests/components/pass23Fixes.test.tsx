import { createEvent, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import Composer from '../../src/components/Composer';
import DocumentViewer from '../../src/components/DocumentViewer';
import { MAX_QUESTION_CHARS } from '../../src/utils/limits';
import { saveTemplate } from '../../src/utils/questionTemplates';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

function composer() {
  return (
    <Composer
      onSubmit={vi.fn()}
      disabled={false}
      pending={false}
      onCancel={vi.fn()}
      scopeLabel="All documents"
      indexedFilenames={[]}
      selectedFilenames={[]}
      onSelectedFilenamesChange={vi.fn()}
      config={null}
      provider="ollama"
      onProviderChange={vi.fn()}
      providerLabel="model"
    />
  );
}

const box = () => screen.getByTestId<HTMLTextAreaElement>('question-textarea');

describe('pass 23: the question box', () => {
  it('leaves Tab alone in a question that only happens to hold braces', () => {
    render(composer());
    fireEvent.change(box(), { target: { value: 'What is \\frac{a}{b}?' } });
    box().setSelectionRange(0, 0);
    const event = createEvent.keyDown(box(), { key: 'Tab' });
    fireEvent(box(), event);
    expect(event.defaultPrevented).toBe(false);
  });

  it('cuts a template added to a long draft at the question limit', async () => {
    saveTemplate('Long', 'x'.repeat(2000));
    render(composer());
    fireEvent.change(box(), { target: { value: 'y'.repeat(MAX_QUESTION_CHARS - 100) } });
    await userEvent.click(screen.getByTestId('composer-templates-button'));
    await userEvent.click(screen.getByTestId('template-insert'));
    expect(box().value).toHaveLength(MAX_QUESTION_CHARS);
  });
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
