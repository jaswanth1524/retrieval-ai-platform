/** The server's API, as the app uses it: `api` with every call, and what goes with them.
 *  The calls live in a module per area beside this one; import them from here. */
import { adminApi } from './admin';
import { chatsApi } from './chats';
import { documentsApi } from './documents';
import { jobsApi } from './jobs';
import { questionsApi } from './questions';
import { workspacesApi } from './workspaces';

export { ApiClientError } from './errors';
export type { ContentPage } from './documents';
export { flaggedFrom, narrowingBody, questionRequestBody } from './questions';
export type { FlaggedSentence, QuestionStreamHandlers } from './questions';
export {
  forgetListing,
  getApiKey,
  getApiKeyVersion,
  getWorkspace,
  onApiKeyChange,
  onWorkspaceMissing,
  rememberListing,
  setApiKey,
  setWorkspace,
} from './session';
export {
  UPLOAD_PROGRESS_MIN_BYTES,
  apiErrorMessage,
  documentPath,
  extractErrorDetail,
  uploadTimeoutMs,
} from './transport';

export const api = {
  ...adminApi,
  ...chatsApi,
  ...documentsApi,
  ...jobsApi,
  ...questionsApi,
  ...workspacesApi,
};
