/** The full chat history in IndexedDB.
 *
 * localStorage holds ~5 MB per origin, and passage text filled it after a few hundred
 * answers — from then on only the active conversation survived a reload. IndexedDB has
 * a quota in the hundreds of megabytes, so the complete history (source text included)
 * lives here. localStorage keeps a compact copy for an instant first paint and for
 * other tabs' `storage` events, which IndexedDB doesn't fire.
 *
 * One record per conversation (``conversation:<id>``) beside an ``index`` record with
 * the rest and their order: a save rewrites only the conversations that changed (the
 * history used to be one record, rewritten whole on every rating or scope click).
 * Callers still read and write the history as one value. A tab running the old code
 * knows only the single ``history`` record: whatever is found there is combined with
 * the new records, the newest copy of each conversation winning, and the next save
 * moves it over.
 *
 * Every call degrades to a no-op (load resolves null) where IndexedDB is missing or
 * blocked — private windows in some browsers, test environments.
 */

import { readStored, writeStored } from '../utils/safeStorage';

const DB_NAME = 'docrag';
const STORE = 'chat';
// The single record the history was before, which an old tab may still write.
const LEGACY_KEY = 'history';
const INDEX_KEY = 'index';
const CONVERSATION_PREFIX = 'conversation:';

let connection: Promise<IDBDatabase> | null = null;

export function chatStoreAvailable(): boolean {
  try {
    return typeof indexedDB !== 'undefined' && indexedDB !== null;
  } catch {
    return false;
  }
}

function open(): Promise<IDBDatabase> {
  if (!connection) {
    connection = new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open(DB_NAME, 1);
      request.onupgradeneeded = () => request.result.createObjectStore(STORE);
      request.onsuccess = () => {
        const db = request.result;
        // The browser can close the connection under us (WebKit does, and so does
        // clearing site data), and another tab upgrading the database asks us to.
        // Cached as-is, every later transaction threw and every save failed silently.
        db.onclose = () => {
          connection = null;
        };
        db.onversionchange = () => {
          db.close();
          connection = null;
        };
        resolve(db);
      };
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error('IndexedDB open blocked'));
    });
    // A failed open is retried next time rather than cached forever.
    connection.catch(() => {
      connection = null;
    });
  }
  return connection;
}

/** Run ``work`` against the database, once more on a fresh connection if the cached
 *  one turns out to be closed (``transaction()`` throws InvalidStateError on it). */
async function withDb<T>(work: (db: IDBDatabase) => Promise<T>): Promise<T> {
  try {
    return await work(await open());
  } catch {
    connection = null;
    return work(await open());
  }
}

/** What reading the stored history found. ``failed`` is not ``empty``: a history that
 *  couldn't be read may well still be there, and saving over it would replace it with
 *  localStorage's compact copy. */
export type ChatStoreRead =
  | { status: 'data'; value: unknown }
  | { status: 'empty' }
  | { status: 'failed' };

interface StoredConversation {
  id: string;
  updatedAt?: number;
  editedAt?: number;
}

interface StoredHistory {
  conversations: StoredConversation[];
  deleted?: Array<{ id: string; at: number }>;
}

function isHistory(value: unknown): value is StoredHistory {
  const conversations = (value as StoredHistory | null)?.conversations;
  return (
    Array.isArray(conversations) &&
    conversations.every((c) => c !== null && typeof c === 'object' && typeof c.id === 'string')
  );
}

const lastEditOf = (c: StoredConversation) => Math.max(c.updatedAt ?? 0, c.editedAt ?? 0);

/** Both layouts as one history: the new records' conversations, plus what an old tab
 *  wrote to the single record since (the newer copy of each), and both sides'
 *  deletions. Applying the deletions is the caller's merge, as ever. */
function combined(mine: StoredHistory, legacy: StoredHistory): StoredHistory {
  const byId = new Map(mine.conversations.map((c) => [c.id, c]));
  for (const other of legacy.conversations) {
    const held = byId.get(other.id);
    if (!held || lastEditOf(other) > lastEditOf(held)) byId.set(other.id, other);
  }
  const deleted = new Map<string, { id: string; at: number }>();
  for (const entry of [...(mine.deleted ?? []), ...(legacy.deleted ?? [])]) {
    if ((deleted.get(entry.id)?.at ?? -1) < entry.at) deleted.set(entry.id, entry);
  }
  return {
    ...mine,
    conversations: [...byId.values()],
    ...(deleted.size ? { deleted: [...deleted.values()] } : {}),
  };
}

/** The stored history as one value (undefined: nothing stored), from every record. */
function assemble(records: Map<string, unknown>): unknown {
  const index = records.get(INDEX_KEY) as { rest: object; order: string[] } | undefined;
  const legacy = records.get(LEGACY_KEY);
  if (!index) return legacy;
  const split = {
    ...index.rest,
    conversations: index.order
      .map((id) => records.get(CONVERSATION_PREFIX + id))
      .filter((c) => c !== undefined),
  } as StoredHistory;
  return isHistory(legacy) ? combined(split, legacy) : split;
}

/** Every record, read inside ``store``'s transaction, then handed to ``use``. */
function readRecords(store: IDBObjectStore, then: (records: Map<string, unknown>) => void) {
  const keys = store.getAllKeys();
  // Requests of one transaction finish in the order they were made.
  const values = store.getAll();
  values.onsuccess = () =>
    then(new Map(keys.result.map((key, i) => [String(key), values.result[i] as unknown])));
}

// Which conversation object this tab last wrote (or found stored as is) under each key,
// and the revision its index record was written with. While the stored index still
// carries that revision, nothing else wrote since (another tab, or an old one writing
// the single record, changes or bypasses it), so a conversation that is the very object
// written then is unchanged and isn't serialized twice to be compared: a save after a
// rating compared every conversation of the history as JSON.
let lastRevision: string | null = null;
const lastWritten = new Map<string, unknown>();

function newRevision(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

/** ``value`` written over ``records``: only the conversations that differ, and the
 *  records of those no longer in it removed. */
function put(store: IDBObjectStore, records: Map<string, unknown>, value: unknown): void {
  if (!isHistory(value)) {
    // Nothing this module can split: kept as it is, as the single record.
    store.clear();
    store.put(value, LEGACY_KEY);
    lastRevision = null;
    lastWritten.clear();
    return;
  }
  const index = records.get(INDEX_KEY) as { revision?: string } | undefined;
  const untouched =
    lastRevision !== null && index?.revision === lastRevision && !records.has(LEGACY_KEY);
  if (!untouched) lastWritten.clear();
  const { conversations, ...rest } = value;
  const wanted = new Set([INDEX_KEY]);
  for (const conversation of conversations) {
    const key = CONVERSATION_PREFIX + conversation.id;
    wanted.add(key);
    if (untouched && lastWritten.get(key) === conversation && records.has(key)) continue;
    const held = records.get(key);
    if (held === undefined || JSON.stringify(held) !== JSON.stringify(conversation)) {
      store.put(conversation, key);
    }
    lastWritten.set(key, conversation);
  }
  const revision = newRevision();
  store.put({ rest, order: conversations.map((c) => c.id), revision }, INDEX_KEY);
  for (const key of records.keys()) {
    if (!wanted.has(key)) {
      store.delete(key);
      lastWritten.delete(key);
    }
  }
  // Only once the transaction commits: an aborted one wrote nothing.
  store.transaction.addEventListener('complete', () => {
    lastRevision = revision;
  });
  store.transaction.addEventListener('abort', () => {
    lastRevision = null;
    lastWritten.clear();
  });
}

// Remembered across loads: Firefox asks the user, and one who dismissed the question
// must not be asked again at every visit.
const ASKED_TO_PERSIST_KEY = 'docrag-asked-persist';
let askedToPersist = false;

/** Once a history is saved, ask the browser (once) not to evict it when space runs
 *  short. It may refuse, or ask the user (Firefox). */
function askToPersist(): void {
  if (askedToPersist || readStored(ASKED_TO_PERSIST_KEY) !== null) return;
  askedToPersist = true;
  const storage = typeof navigator === 'undefined' ? undefined : navigator.storage;
  if (!storage?.persist || !storage.persisted) return;
  writeStored(ASKED_TO_PERSIST_KEY, 'yes');
  void storage
    .persisted()
    .then((persisted) => persisted || storage.persist())
    .catch(() => {});
}

export async function readChatStore(): Promise<ChatStoreRead> {
  if (!chatStoreAvailable()) return { status: 'empty' };
  try {
    const value = await withDb(
      (db) =>
        new Promise<unknown>((resolve, reject) => {
          const transaction = db.transaction(STORE, 'readonly');
          let found: unknown;
          readRecords(transaction.objectStore(STORE), (records) => {
            found = assemble(records);
          });
          transaction.oncomplete = () => resolve(found ?? null);
          transaction.onerror = () => reject(transaction.error);
          transaction.onabort = () => reject(transaction.error);
        }),
    );
    return value === null ? { status: 'empty' } : { status: 'data', value };
  } catch {
    return { status: 'failed' };
  }
}

/** The stored history, or null when there is none or it can't be read. */
export async function loadChatStore(): Promise<unknown> {
  const read = await readChatStore();
  return read.status === 'data' ? read.value : null;
}

function write(apply: (store: IDBObjectStore) => void): Promise<boolean> {
  return withDb(
    (db) =>
      new Promise<boolean>((resolve) => {
        const transaction = db.transaction(STORE, 'readwrite');
        apply(transaction.objectStore(STORE));
        transaction.oncomplete = () => resolve(true);
        transaction.onerror = () => resolve(false);
        transaction.onabort = () => resolve(false);
      }),
  );
}

/** Resolves true once the value is durably written, false when it couldn't be.
 *  With ``merge``, what is stored now is read and merged in the same transaction (no
 *  other tab can write in between): another tab's conversations this one never loaded
 *  are kept, not overwritten by this tab's copy. A merge that returns ``undefined``
 *  removes the stored history; one that throws writes nothing. */
export async function saveChatStore(
  value: unknown,
  merge?: (stored: unknown) => unknown,
): Promise<boolean> {
  if (!chatStoreAvailable()) return false;
  try {
    const saved = await write((store) => {
      readRecords(store, (records) => {
        const stored = assemble(records);
        let merged: unknown = value;
        if (merge && stored !== undefined) {
          try {
            merged = merge(stored);
          } catch {
            // Never this tab's copy over what is stored: that is the cross-tab loss the
            // merge exists to prevent. Nothing is written (false); the next save merges.
            store.transaction.abort();
            return;
          }
        }
        // ``undefined``: nothing worth keeping (see clearChatStore).
        if (merged === undefined) {
          store.clear();
          lastRevision = null;
          lastWritten.clear();
        } else put(store, records, merged);
      });
    });
    if (saved) askToPersist();
    return saved;
  } catch {
    return false;
  }
}

/** Remove the saved history (nothing worth keeping: one empty conversation). */
export async function clearChatStore(): Promise<boolean> {
  if (!chatStoreAvailable()) return false;
  lastRevision = null;
  lastWritten.clear();
  try {
    return await write((store) => store.clear());
  } catch {
    return false;
  }
}

/** Test seam: drop the cached connection (e.g. after swapping in a fresh fake). */
export function resetChatStoreConnection(): void {
  connection = null;
  askedToPersist = false;
  lastRevision = null;
  lastWritten.clear();
}
