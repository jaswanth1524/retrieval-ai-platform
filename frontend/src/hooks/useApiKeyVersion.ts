import { useSyncExternalStore } from 'react';
import { getApiKeyVersion, onApiKeyChange } from '../api/client';

/** The API key's version (``getApiKeyVersion``), re-rendering when the key is set: a
 *  dependency for data one key read that another may not see. */
export function useApiKeyVersion(): number {
  return useSyncExternalStore(onApiKeyChange, getApiKeyVersion, getApiKeyVersion);
}
