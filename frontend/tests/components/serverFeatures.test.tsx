import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PublicConfigResponse } from '../../src/api/types';
import Features from '../../src/components/settings/admin/Features';
import { SERVER_FEATURES } from '../../src/utils/serverFeatures';

const read = (path: string) => readFileSync(resolve(__dirname, '../../..', path), 'utf8');

const config = (flags: Partial<PublicConfigResponse>) => flags as PublicConfigResponse;

describe('the server features table', () => {
  it('has an entry for every *_enabled flag GET /config reports', () => {
    const types = read('frontend/src/api/types.ts');
    const start = types.indexOf('export interface PublicConfigResponse {');
    const body = types.slice(start, types.indexOf('\n}', start));
    const flags = [...body.matchAll(/^ {2}(\w+_enabled)\??:/gm)].map((match) => match[1]);
    expect(flags.length).toBeGreaterThan(9);
    expect(SERVER_FEATURES.map((feature) => feature.flag).sort()).toEqual(flags.sort());
  });

  it('names settings that exist, with lines that turn them on', () => {
    const example = read('.env.example');
    for (const { env } of SERVER_FEATURES) {
      for (const line of env) {
        const [name, value] = line.split('=');
        const setting = example.match(new RegExp(`^${name}=(.*)$`, 'm'));
        expect(setting, name).not.toBeNull();
        expect(value, name).not.toBe('');
        expect(value, name).not.toBe('false');
      }
    }
  });
});

describe('Features', () => {
  const allOn = Object.fromEntries(SERVER_FEATURES.map(({ flag }) => [flag, true]));

  it('lists what is off, what it needs and its line', () => {
    render(<Features config={config({ ...allOn, shares_enabled: false, document_versions_enabled: false })} />);
    const rows = screen.getAllByTestId('feature-off');
    expect(rows).toHaveLength(2);
    expect(rows.map((row) => row.textContent).join(' ')).toContain('SHARES_ENABLED=true');
    const versions = rows.find((row) => row.textContent?.includes('RAW_DOCUMENT_VERSIONS='))!;
    // Originals are on here: the line that turns them on isn't asked for again.
    expect(within(versions).queryByText(/RAW_DOCUMENT_DIR=/)).toBeNull();
  });

  it('asks for the other line too while what it needs is off', () => {
    render(<Features config={config({ ...allOn, raw_documents_enabled: false, document_versions_enabled: false })} />);
    const versions = screen.getAllByTestId('feature-off').find((row) => row.textContent?.includes('VERSIONS='))!;
    expect(versions).toHaveTextContent('RAW_DOCUMENT_DIR=./data/originals');
  });

  it('says so when nothing is off, and doesn’t guess for an older server', () => {
    const { unmount } = render(<Features config={config(allOn)} />);
    expect(screen.getByText('The server reports none of its optional features as off.')).toBeInTheDocument();
    unmount();
    render(<Features config={config({ feedback_enabled: false })} />);
    expect(screen.getAllByTestId('feature-off')).toHaveLength(1);
  });
});
