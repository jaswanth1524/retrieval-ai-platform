import { render, screen } from '@testing-library/react';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

it('the index notice names Ctrl off Apple devices, and ⌘ on them', async () => {
  for (const [platform, key] of [
    ['Win32', 'Ctrl+K'],
    ['MacIntel', '⌘K'],
  ]) {
    vi.stubGlobal('navigator', { ...navigator, platform, userAgent: '' });
    vi.resetModules();
    const { default: ServerNotices } = await import('../../src/components/ServerNotices');
    const { unmount } = render(
      <ServerNotices indexProblem={{ detail: 'Another model.', originalsKept: true }} updatedTo={null} onReload={vi.fn()} />,
    );
    expect(screen.getByText(/In this app:/)).toHaveTextContent(
      `In this app: ${key} → “Download a backup of all documents”, delete every document, then ${key} →`,
    );
    unmount();
  }
});

it('no component writes ⌘ on its own', () => {
  const files = readdirSync(join(__dirname, '../../src'), { recursive: true, encoding: 'utf8' });
  const bare = files
    .filter((file) => file.endsWith('.tsx'))
    .flatMap((file) =>
      readFileSync(join(__dirname, '../../src', file), 'utf8')
        .replace(/\/\*[\s\S]*?\*\//g, '')
        .replace(/^\s*\/\/.*$/gm, '')
        .replace(/shortcutLabel\([^)]*\)/g, '')
        .split('\n')
        .filter((line) => line.includes('⌘'))
        .map((line) => `${file}: ${line.trim()}`),
    );
  expect(bare).toEqual([]);
});
