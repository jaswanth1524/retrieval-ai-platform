import type { PublicConfigResponse } from '../api/types';

/** Every optional part of the server that GET /config reports as on or off. */
export type FeatureFlag = Extract<keyof PublicConfigResponse, `${string}_enabled`>;

export interface ServerFeature {
  flag: FeatureFlag;
  name: string;
  /** What it does, in one line. */
  does: string;
  /** What turning it on asks for or brings with it, when there is something to know. */
  needs?: string;
  /** The lines for the server's `.env`. */
  env: string[];
  /** Another feature it can't work without. */
  after?: FeatureFlag;
}

/** One entry per flag (tests/components/serverFeatures.test.tsx holds it to that). */
export const SERVER_FEATURES: readonly ServerFeature[] = [
  {
    flag: 'raw_documents_enabled',
    name: 'Original files kept',
    does: 'Re-indexing, viewing the original, and backups that can be restored.',
    needs: 'Disk space for a copy of each upload. Documents uploaded before have none.',
    env: ['RAW_DOCUMENT_DIR=./data/originals'],
  },
  {
    flag: 'document_versions_enabled',
    name: 'Earlier versions',
    does: 'Compare a replaced document with its earlier versions, or put one back.',
    needs: 'Kept originals.',
    env: ['RAW_DOCUMENT_VERSIONS=3'],
    after: 'raw_documents_enabled',
  },
  {
    flag: 'workspaces_enabled',
    name: 'Workspaces',
    does: 'Separate sets of documents on one server.',
    env: ['WORKSPACES_ENABLED=true'],
  },
  {
    flag: 'url_ingest_enabled',
    name: 'Documents from a URL',
    does: 'Add a web page, a sitemap or a file by its address.',
    needs: 'The server fetches the address itself; public addresses only.',
    env: ['URL_INGEST_ENABLED=true'],
  },
  {
    flag: 'watch_enabled',
    name: 'Watched folder',
    does: 'Files put in a folder on the server are indexed on their own.',
    needs: 'A folder the server can read (in Docker, one mounted into the container).',
    env: ['WATCH_DIR=/path/to/folder'],
  },
  {
    flag: 'extraction_enabled',
    name: 'Extract fields',
    does: 'The same fields read out of each of several documents, as a table.',
    needs: 'At least one model call per document.',
    env: ['EXTRACTION_ENABLED=true'],
  },
  {
    flag: 'registers_enabled',
    name: 'Registers',
    does: 'An extraction kept as a table and read again when its documents change.',
    needs: 'Extract fields. A few model calls for each new or changed document.',
    env: ['REGISTER_STORE_PATH=./data/registers.db'],
    after: 'extraction_enabled',
  },
  {
    flag: 'scheduled_questions_enabled',
    name: 'Scheduled questions',
    does: 'A question asked again on its own, saying when the answer changes.',
    env: ['SCHEDULED_QUESTIONS_ENABLED=true'],
  },
  {
    flag: 'shares_enabled',
    name: 'Shared links',
    does: 'An answer opened by link by anyone whose key may use the workspace.',
    env: ['SHARES_ENABLED=true'],
  },
  {
    flag: 'chat_history_enabled',
    name: 'Conversations on the server',
    does: 'Conversations found again on another device.',
    needs: 'A key or sign-in per person: with one shared key, or none, everyone sees the same history.',
    env: ['CHAT_HISTORY_ENABLED=true'],
  },
  {
    flag: 'feedback_enabled',
    name: 'Ratings',
    does: 'Thumbs up and down under an answer, listed under Feedback.',
    env: ['FEEDBACK_ENABLED=true'],
  },
  {
    flag: 'query_log_enabled',
    name: 'Question log',
    does: 'The questions the documents didn’t answer.',
    needs: 'It keeps what people type.',
    env: ['QUERY_LOG_ENABLED=true'],
  },
];

/** The lines that turn ``feature`` on, with those of what it needs when that is off too. */
export function linesFor(feature: ServerFeature, config: PublicConfigResponse): string[] {
  const needed = SERVER_FEATURES.find((other) => other.flag === feature.after);
  return [...(needed && !config[needed.flag] ? needed.env : []), ...feature.env];
}
