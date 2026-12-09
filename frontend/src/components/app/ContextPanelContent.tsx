import { lazy, Suspense, type ComponentProps } from 'react';
import ConversationList from '../ConversationList';
import WorkspaceBar from '../corpus/WorkspaceBar';
import ServerActivity from '../corpus/ServerActivity';
import LazyChunkBoundary from '../LazyChunkBoundary';
import RecentlyDeleted from '../RecentlyDeleted';
import { PanelLoading } from '../SkeletonRows';
import type { RailPanel } from '../IconRail';
import { loadCorpusPanel } from './corpusPanelLoader';

const CorpusPanel = lazy(loadCorpusPanel);

interface ContextPanelContentProps {
  rail: RailPanel;
  /** The corpus panel stays mounted once opened (hidden while another shows). */
  corpusOpened: boolean;
  /** Back to the conversations when the corpus panel's code can't load. */
  onDismiss: () => void;
  conversations: ComponentProps<typeof ConversationList>;
  trash: ComponentProps<typeof RecentlyDeleted>;
  /** Only with workspaces on. */
  workspaceBar: ComponentProps<typeof WorkspaceBar> | null;
  /** Only while the API answers. */
  activity: ComponentProps<typeof ServerActivity> | null;
  corpus: ComponentProps<typeof CorpusPanel>;
}

/** The context panel's conversations and corpus content, moved out of App.tsx (pass
 *  34); the rail's other panels are RailPanels. */
function ContextPanelContent({
  rail,
  corpusOpened,
  onDismiss,
  conversations,
  trash,
  workspaceBar,
  activity,
  corpus,
}: ContextPanelContentProps) {
  return (
    <>
      {rail === 'chat' && <ConversationList {...conversations} />}
      {rail === 'chat' && <RecentlyDeleted {...trash} />}
      {rail === 'corpus' && workspaceBar && <WorkspaceBar {...workspaceBar} />}
      {rail === 'corpus' && activity && (
        <ServerActivity key={`activity-${activity.workspace}`} {...activity} />
      )}
      {/* Its code is fetched after the first paint (loadCorpusPanel); the upload
          shortcut waits for its file input. */}
      <LazyChunkBoundary onDismiss={onDismiss}>
        <Suspense fallback={<PanelLoading />}>
          {corpusOpened && (
            <div className="app-kept-panel" hidden={rail !== 'corpus'}>
              {/* A fresh panel per workspace: a selection, a pending confirm or a bulk
                  action of the previous one can't act on this one's documents. */}
              <CorpusPanel key={corpus.workspace} {...corpus} />
            </div>
          )}
        </Suspense>
      </LazyChunkBoundary>
    </>
  );
}

export default ContextPanelContent;
