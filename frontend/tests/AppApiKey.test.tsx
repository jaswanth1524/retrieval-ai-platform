import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../src/App';

/* A key given in one tab, seen by the others. */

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
let accessAsked: (string | null)[];

beforeEach(() => {
  accessAsked = [];
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://x').pathname;
      if (path === '/config') return json(CONFIG);
      if (path === '/health') return json({ status: 'ok' });
      const key = new Headers(init?.headers).get('X-API-Key');
      if (path === '/access') accessAsked.push(key);
      if (key !== 'secret') return json({ detail: 'Missing or invalid API key.' }, 401);
      if (path === '/access') return json({ access: 'full' });
      if (path === '/documents') return json({ filenames: ['a.pdf'], chunk_counts: {} });
      return json({ detail: 'Not found' }, 404);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

it('a key given in another tab brings the documents here, and one taken away there is asked for', async () => {
  render(<App />);
  expect(await screen.findByText('api key required')).toBeInTheDocument();

  const elsewhere = (key: string | null, change: () => void) =>
    act(async () => {
      change();
      window.dispatchEvent(new StorageEvent('storage', { key }));
    });
  await elsewhere('docrag-api-key', () => localStorage.setItem('docrag-api-key', 'secret'));
  expect(await screen.findByText('What are the key points of a.pdf?')).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText('api key required')).toBeNull());
  expect(accessAsked.at(-1)).toBe('secret');

  await elsewhere(null, () => localStorage.clear());
  expect(await screen.findByText('api key required')).toBeInTheDocument();
});
