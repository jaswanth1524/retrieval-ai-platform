import { useState } from 'react';
import { getWorkspace } from '../../api/client';
import type { DocumentJobAcceptedResponse, PublicConfigResponse } from '../../api/types';
import AnswerCache from './admin/AnswerCache';
import Backups, { CheckUploadedBackup } from './admin/Backups';
import Features from './admin/Features';
import {
  AuditLog,
  Consistency,
  MoveServer,
  NotifyTest,
  Rebuild,
  SettingsCheck,
} from './admin/Maintenance';
import WordList from './admin/WordList';
import WorkspaceSettings from './admin/WorkspaceSettings';

/** The full key's tools for this workspace: its own relevance settings, its cached
 *  answers, its scheduled backups and a consistency check. Loaded when opened. */
export default function AdminTools({
  config,
  onRestored,
}: {
  config?: PublicConfigResponse | null;
  /** A stored backup was restored: its documents' jobs, to follow as an upload's. */
  onRestored?: (jobs: DocumentJobAcceptedResponse[]) => void;
}) {
  const workspace = getWorkspace() || 'default';
  // Bumped when the workspace's settings are saved: the server empties its cached
  // answers then, and the count below is read again.
  const [cacheVersion, setCacheVersion] = useState(0);
  return (
    <div className="settings__admin" data-testid="settings-admin">
      <WorkspaceSettings workspace={workspace} onSaved={() => setCacheVersion((n) => n + 1)} />
      <WordList key={workspace} workspace={workspace} />
      <AnswerCache version={cacheVersion} />
      <Backups onRestored={onRestored} />
      <CheckUploadedBackup />
      {config && <Features config={config} />}
      <SettingsCheck />
      <Consistency />
      <Rebuild />
      <AuditLog />
      <NotifyTest />
      <MoveServer />
    </div>
  );
}
