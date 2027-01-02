/** What this browser remembers between requests: the API key, the workspace, the
 *  listings it holds. */
import { readStored, writeStored } from '../utils/safeStorage';
import type { DocumentListResponse } from './types';

// Only relevant when the server has API_KEY set (see api/settings.py); with no key
// configured server-side, the header is harmless to send and ignored.
const API_KEY_STORAGE_KEY = 'docrag-api-key';

// The key as set in this tab when storage wouldn't take it (blocked, or full): kept for
// the session, or every request went out without it. Null: storage has it.
let sessionKey: string | null = null;

export function getApiKey(): string {
  return sessionKey ?? readStored(API_KEY_STORAGE_KEY) ?? '';
}

type ApiKeyListener = (elsewhere: boolean) => void;

const apiKeyListeners = new Set<ApiKeyListener>();

// Bumped on every setApiKey: what was read under one key is stale under the next.
let apiKeyVersion = 0;

/** How many times the API key has been set this page; a dependency for what one key
 *  read (lists, traces), so it is read again under the new one. */
export function getApiKeyVersion(): number {
  return apiKeyVersion;
}

/** ``listener`` runs whenever the API key is set (caches of what one key may read), told
 *  whether that was in another tab; returns the unsubscribe. */
export function onApiKeyChange(listener: ApiKeyListener): () => void {
  apiKeyListeners.add(listener);
  return () => apiKeyListeners.delete(listener);
}

export function setApiKey(key: string): void {
  sessionKey = writeStored(API_KEY_STORAGE_KEY, key || null) ? null : key;
  keyChanged(false);
}

// The key in use, as last seen here.
let keyInUse = getApiKey();

function keyChanged(elsewhere: boolean): void {
  keyInUse = getApiKey();
  // Another key may see other documents (or a key that failed saw none): every next
  // listing comes in full.
  forgetListing();
  apiKeyVersion += 1;
  apiKeyListeners.forEach((listener) => listener(elsewhere));
}

// Set or cleared in another tab: this one went on with the new key on what the old one
// read, or with "key required" on screen until a reload. ``key`` is null when all of the
// storage was cleared.
window.addEventListener('storage', (event) => {
  if (event.key !== API_KEY_STORAGE_KEY && event.key !== null) return;
  // One this tab could only keep for itself (setApiKey) gives way to a key set since.
  if (event.key !== null) sessionKey = null;
  if (getApiKey() !== keyInUse) keyChanged(true);
});

// The workspace this browser works in (WORKSPACES_ENABLED); '' is the default one,
// which needs no header — so a server without workspaces never sees it.
const WORKSPACE_STORAGE_KEY = 'docrag-workspace';

// Held per tab: storage only seeds the next tab. Read from storage on every request,
// switching in one tab silently sent the other tab's questions to the new workspace.
let currentWorkspace: string | null = null;

export function getWorkspace(): string {
  currentWorkspace ??= readStored(WORKSPACE_STORAGE_KEY) ?? '';
  return currentWorkspace;
}

export function setWorkspace(name: string): void {
  currentWorkspace = name;
  writeStored(WORKSPACE_STORAGE_KEY, name || null);
}

// Told when a request sent with a workspace's header comes back 404 "No workspace named
// …": that workspace was deleted elsewhere (another tab, the CLI). Given the workspace
// the request was sent with, which needn't be the one in use by then.
const WORKSPACE_MISSING_PREFIX = 'No workspace named';

let workspaceMissingListener: ((workspace: string) => void) | null = null;

export function onWorkspaceMissing(listener: ((workspace: string) => void) | null): void {
  workspaceMissingListener = listener;
}

export function noteWorkspaceMissing(sentWorkspace: string, status: number, detail: string): void {
  if (status === 404 && sentWorkspace && detail.startsWith(WORKSPACE_MISSING_PREFIX)) {
    workspaceMissingListener?.(sentWorkspace);
  }
}

// The ETag of the last corpus listing per workspace (GET /documents answers an unchanged
// one with a 304). Forgotten whenever what the client holds stops being that listing.
export const listingTags = new Map<string, string>();

// The ETag each listing came with, until the caller applies it.
export const receivedTags = new WeakMap<DocumentListResponse, string>();

/** ``listing`` (``listDocuments``'s, for ``workspace``) is what the client holds now:
 *  the next listing may be answered with a 304. */
export function rememberListing(workspace: string, listing: DocumentListResponse): void {
  const tag = receivedTags.get(listing);
  if (tag) listingTags.set(workspace, tag);
  else listingTags.delete(workspace);
}

/** Ask for the next listing in full (``workspace``'s, or every one's). */
export function forgetListing(workspace?: string): void {
  if (workspace === undefined) listingTags.clear();
  else listingTags.delete(workspace);
}
