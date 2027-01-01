import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { useSavedAnswerWatch } from '../src/hooks/useSavedAnswerWatch';
import { SCOPE_PRESETS_STORAGE_KEY } from '../src/utils/scopePresets';

const watch = vi.hoisted(() => ({ options: null as unknown }));
vi.mock('../src/hooks/useSavedAnswerWatch', () => ({
  useSavedAnswerWatch: (options: unknown) => {
    watch.options = options;
  },
}));

const { default: App } = await import('../src/App');
const watchOptions = () => watch.options as Parameters<typeof useSavedAnswerWatch>[0];

const CONFIG = {
  llm_provider: 'ollama',
  llm_model: 'llama3.1:8b',
  llm_temperature: 0,
  openai_model: 'gpt-4o-mini',
  openai_available: false,
  ollama_available: true,
  rerank_top_k: 8,
  max_context_chunks: 6,
  rerank_min_score: 0.3,
  max_upload_bytes: 52428800,
  rerank_top_k_limit: 50,
  max_context_chunks_limit: 20,
  llm_temperature_max: 2.0,
};

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

/** The server: whether it takes this browser's key, and whether /config answers. */
let server: { refuseKey: boolean; configDown: boolean; filenames: string[] };

beforeEach(() => {
  server = { refuseKey: false, configDown: false, filenames: ['a.pdf'] };
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.spyOn(console, 'warn').mockImplementation(() => {});
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), 'http://x').pathname;
      if (path === '/config') {
        if (!server.configDown) return json(CONFIG);
        // After the listing's 401, whose "key required" this failure replaces.
        await new Promise((resolve) => setTimeout(resolve, 20));
        return json({ detail: 'down' }, 500);
      }
      if (path === '/documents') {
        return server.refuseKey
          ? json({ detail: 'Missing or invalid API key.' }, 401)
          : json({ filenames: server.filenames, chunk_counts: {} });
      }
      if (path === '/health') return json({ status: 'ok' });
      return json({ detail: 'Not found' }, 404);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState(null, '', '/');
  localStorage.clear();
});

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)));

describe('saved scopes', () => {
  const presets = { '': [{ name: 'Q3 contracts', scope: { filenames: ['a.pdf', 'b.pdf'], tags: [] } }] };
  const stored = () => JSON.parse(localStorage.getItem(SCOPE_PRESETS_STORAGE_KEY) ?? 'null');
  beforeEach(() => localStorage.setItem(SCOPE_PRESETS_STORAGE_KEY, JSON.stringify(presets)));

  it('survive a refused API key, which also marks no cited source as deleted', async () => {
    server.refuseKey = true;
    render(<App />);
    expect(await screen.findByText('api key required')).toBeInTheDocument();
    await settle();
    expect(stored()).toEqual(presets);
    expect(watchOptions().ready).toBe(false);
  });

  it('survive a refused key when /config does not answer either', async () => {
    server.refuseKey = true;
    server.configDown = true;
    render(<App />);
    expect(await screen.findByText('api unreachable')).toBeInTheDocument();
    await settle();
    expect(stored()).toEqual(presets);
  });

  it('are still pruned once the documents are listed', async () => {
    render(<App />);
    await waitFor(() => expect(stored()[''][0].scope.filenames).toEqual(['a.pdf']));
    expect(watchOptions().ready).toBe(true);
  });
});
