/** Conversations kept on the server, shared answers and scheduled questions. */
import { toJson } from '../utils/text';
import { request } from './transport';
import type {
  ChatChangesResponse,
  ChatRecordResponse,
  ChatRevisionResponse,
  ChatSaveRequest,
  ScheduleCreateRequest,
  ScheduleListResponse,
  ScheduleResponse,
  ShareCreateRequest,
  ShareListResponse,
  ShareSummaryResponse,
  SharedConversationResponse,
} from './types';

// A page of chats is a few megabytes, passages' text included.
const CHATS_TIMEOUT_MS = 60_000;

export const chatsApi = {
  // Shared answers (SHARES_ENABLED): a frozen copy opened by link (#s=<id>) with a key
  // that may use its workspace.
  createShare: (body: ShareCreateRequest) =>
    request<ShareSummaryResponse>('/shares', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
    }),

  listShares: (mine = false, signal?: AbortSignal) =>
    request<ShareListResponse>(`/shares${mine ? '?mine=true' : ''}`, { signal }),

  // From any workspace: a share is found by its id alone.
  readShare: (id: string, signal?: AbortSignal) =>
    request<SharedConversationResponse>(`/shares/${encodeURIComponent(id)}`, {
      signal,
      workspace: '',
    }),

  deleteShare: (id: string) =>
    request<void>(`/shares/${encodeURIComponent(id)}`, { method: 'DELETE', workspace: '' }),

  // Questions the server asks again on its own (SCHEDULED_QUESTIONS_ENABLED).
  schedules: (signal?: AbortSignal) => request<ScheduleListResponse>('/schedules', { signal }),

  createSchedule: (body: ScheduleCreateRequest) =>
    request<ScheduleResponse>('/schedules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
    }),

  runSchedule: (id: string) =>
    request<ScheduleResponse>(`/schedules/${encodeURIComponent(id)}/run`, { method: 'POST' }),

  deleteSchedule: (id: string) =>
    request<void>(`/schedules/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  // The chat history kept on the server (CHAT_HISTORY_ENABLED). One history for every
  // workspace: sent without the one in use.
  chatChanges: (since: number) =>
    request<ChatChangesResponse>(`/chats?since=${since}`, { workspace: '', timeoutMs: CHATS_TIMEOUT_MS }),

  readChat: (id: string) =>
    request<ChatRecordResponse>(`/chats/${encodeURIComponent(id)}`, {
      workspace: '',
      timeoutMs: CHATS_TIMEOUT_MS,
    }),

  saveChat: (id: string, baseRevision: number, conversation: object) =>
    request<ChatRevisionResponse>(`/chats/${encodeURIComponent(id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({
        base_revision: baseRevision,
        conversation: conversation as Record<string, unknown>,
      } satisfies ChatSaveRequest),
      workspace: '',
      timeoutMs: CHATS_TIMEOUT_MS,
    }),

  deleteChat: (id: string, at: number) =>
    request<ChatRevisionResponse>(`/chats/${encodeURIComponent(id)}?at=${at}`, {
      method: 'DELETE',
      workspace: '',
    }),
};
