import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import DocumentCard from '../../src/components/corpus/DocumentCard';
import type { DocCard } from '../../src/components/corpus/types';

function card(sourceUrl: string): DocCard {
  return {
    key: 'doc:policy.html',
    filename: 'policy.html',
    status: 'indexed',
    detail: '3 chunks',
    pct: 100,
    tags: [],
    sourceUrl,
  };
}

function show(sourceUrl: string) {
  render(
    <DocumentCard
      card={card(sourceUrl)}
      readOnly={false}
      confirming={false}
      deleting={false}
      selectable={false}
      selected={false}
      onToggleSelect={vi.fn()}
      onAskDelete={vi.fn()}
      onCancelDelete={vi.fn()}
      onConfirmDelete={vi.fn()}
    />,
  );
  return screen.getByTestId('corpus-source-link');
}

describe('a document’s source address', () => {
  it('is a link only when it is a web address', () => {
    expect(show('javascript:alert(1)')).not.toHaveAttribute('href');
  });

  it('links a web address', () => {
    expect(show('https://example.com/policy.html')).toHaveAttribute('href', 'https://example.com/policy.html');
  });
});

describe('a document from a URL', () => {
  const card: DocCard = {
    key: 'doc:policy.html',
    filename: 'policy.html',
    status: 'indexed',
    detail: '3 chunks',
    pct: 100,
    tags: [],
    sourceUrl: 'https://example.com/policy.html',
  };

  it('links a URL document to its source, refreshes it, and scopes a chat to it', async () => {
    const onRefresh = vi.fn();
    const onAskAbout = vi.fn();
    render(
      <DocumentCard
        card={card}
        readOnly={false}
        confirming={false}
        deleting={false}
        selectable={false}
        selected={false}
        onToggleSelect={vi.fn()}
        onAskDelete={vi.fn()}
        onCancelDelete={vi.fn()}
        onConfirmDelete={vi.fn()}
        onRefreshFromUrl={onRefresh}
        onAskAbout={onAskAbout}
      />,
    );
    const link = screen.getByTestId('corpus-source-link');
    expect(link).toHaveAttribute('href', 'https://example.com/policy.html');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link).toHaveTextContent('example.com');
    await userEvent.click(screen.getByTestId('corpus-refresh-url'));
    expect(onRefresh).toHaveBeenCalledWith('policy.html');
    await userEvent.click(screen.getByTestId('corpus-ask-about'));
    expect(onAskAbout).toHaveBeenCalledWith(['policy.html']);
  });
});

describe('fetched document refresh setting', () => {
  const card: DocCard = {
    key: 'doc:page.html',
    filename: 'page.html',
    status: 'indexed',
    detail: '3 chunks',
    pct: 100,
    tags: [],
    sourceUrl: 'https://example.com/page.html',
    urlRefresh: { refresh_minutes: null, last_checked: null, failures: 0, next_due: null },
  };

  it('sets how often the document is checked', async () => {
    const onSetRefreshInterval = vi.fn();
    render(
      <DocumentCard
        card={card}
        readOnly={false}
        confirming={false}
        deleting={false}
        selectable={false}
        selected={false}
        onToggleSelect={vi.fn()}
        onAskDelete={vi.fn()}
        onCancelDelete={vi.fn()}
        onConfirmDelete={vi.fn()}
        onSetRefreshInterval={onSetRefreshInterval}
      />,
    );
    await userEvent.selectOptions(screen.getByTestId('corpus-refresh-every'), 'never');
    expect(onSetRefreshInterval).toHaveBeenCalledWith('page.html', 0);
    await userEvent.selectOptions(screen.getByTestId('corpus-refresh-every'), 'server default');
    expect(onSetRefreshInterval).toHaveBeenLastCalledWith('page.html', null);
  });
});

describe('a document with copies', () => {
  it('a duplicate document can keep itself and delete the copies', async () => {
    const onDeleteDuplicates = vi.fn().mockResolvedValue(undefined);
    render(
      <DocumentCard
        card={{
          key: 'doc:a.md',
          filename: 'a.md',
          status: 'indexed',
          detail: '1 chunk',
          pct: 100,
          tags: [],
          sameAs: ['copy.md'],
        }}
        readOnly={false}
        confirming={false}
        deleting={false}
        selectable={false}
        selected={false}
        onToggleSelect={vi.fn()}
        onAskDelete={vi.fn()}
        onCancelDelete={vi.fn()}
        onConfirmDelete={vi.fn()}
        onDeleteDuplicates={onDeleteDuplicates}
      />,
    );
    await userEvent.click(screen.getByTestId('corpus-keep-this'));
    await userEvent.click(screen.getByTestId('corpus-keep-this-confirm'));
    expect(onDeleteDuplicates).toHaveBeenCalledWith(['copy.md']);
  });
});
