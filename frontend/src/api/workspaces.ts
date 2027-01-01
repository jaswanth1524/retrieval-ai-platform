/** Workspaces, their settings, word list and answer cache. */
import { toJson } from '../utils/text';
import { request } from './transport';
import type {
  AnswerCacheResponse,
  GlossaryItem,
  GlossaryRequest,
  GlossaryResponse,
  WorkspaceListResponse,
  WorkspaceSettingsRequest,
  WorkspaceSettingsResponse,
} from './types';

export const workspacesApi = {
  // Workspaces besides the default (GET answers {enabled: false} when they are off).
  listWorkspaces: (signal?: AbortSignal) =>
    request<WorkspaceListResponse>('/workspaces', { signal }),

  createWorkspace: (name: string) =>
    request<{ name: string }>('/workspaces', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ name }),
    }),

  // Only an empty one (409 while it holds documents).
  deleteWorkspace: (name: string) =>
    request<{ name: string }>(`/workspaces/${encodeURIComponent(name)}`, { method: 'DELETE' }),

  // A workspace's own relevance settings ("default" for the default workspace).
  workspaceSettings: (name: string, signal?: AbortSignal) =>
    request<WorkspaceSettingsResponse>(`/workspaces/${encodeURIComponent(name)}/settings`, {
      signal,
    }),

  putWorkspaceSettings: (name: string, settings: WorkspaceSettingsRequest) =>
    request<WorkspaceSettingsResponse>(`/workspaces/${encodeURIComponent(name)}/settings`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(settings),
    }),

  // A workspace's word list ("PTO" means "annual leave"), replaced whole.
  glossary: (name: string, signal?: AbortSignal) =>
    request<GlossaryResponse>(`/workspaces/${encodeURIComponent(name)}/glossary`, { signal }),

  putGlossary: (name: string, entries: GlossaryItem[]) =>
    request<GlossaryResponse>(`/workspaces/${encodeURIComponent(name)}/glossary`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ entries } satisfies GlossaryRequest),
    }),

  // This workspace's cached answers, and clearing them.
  answerCache: (signal?: AbortSignal) => request<AnswerCacheResponse>('/answer-cache', { signal }),

  clearAnswerCache: () => request<{ removed: number }>('/answer-cache', { method: 'DELETE' }),
};
