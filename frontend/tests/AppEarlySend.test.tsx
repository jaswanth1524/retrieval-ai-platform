import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../src/App';
import * as chatStore from '../src/hooks/chatStore';

/* The composer before the stored history has been read. */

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
let asked: string[];
let answerRead: (read: chatStore.ChatStoreRead) => void;

beforeEach(() => {
  asked = [];
  vi.spyOn(chatStore, 'chatStoreAvailable').mockReturnValue(true);
  vi.spyOn(chatStore, 'saveChatStore').mockResolvedValue(true);
  vi.spyOn(chatStore, 'readChatStore').mockReturnValue(
    new Promise((resolve) => {
      answerRead = resolve;
    }),
  );
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://x').pathname;
      if (path === '/config') return json(CONFIG);
      if (path === '/documents') return json({ filenames: ['a.pdf'], chunk_counts: {} });
      if (path === '/health') return json({ status: 'ok' });
      if (path === '/questions/stream') asked.push((JSON.parse(String(init?.body)) as { question: string }).question);
      return json({ detail: 'Not found' }, 404);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

it('a question sent while the history loads is kept, said to be waiting, and goes once it has', async () => {
  render(<App />);
  expect(await screen.findByText('Loading your conversations…')).toBeInTheDocument();
  await userEvent.type(screen.getByTestId('question-textarea'), 'Early question{Enter}');
  expect(screen.getByText('Your question will be sent as soon as DocRAG is ready.')).toBeInTheDocument();
  expect(screen.getByTestId('question-textarea')).toHaveValue('Early question');
  expect(asked).toEqual([]);

  await act(async () => answerRead({ status: 'empty' }));
  await waitFor(() => expect(asked).toEqual(['Early question']));
  expect(screen.getByTestId('question-textarea')).toHaveValue('');
});
