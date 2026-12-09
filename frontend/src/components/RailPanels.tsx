import { lazy, Suspense, type ComponentProps } from 'react';
import type { RailPanel } from './IconRail';
import LazyChunkBoundary from './LazyChunkBoundary';
import { PanelLoading } from './SkeletonRows';

// The rail's panels, each loaded when first opened (nothing needs them before).
const SearchPanel = lazy(() => import('./SearchPanel'));
const TracesPanel = lazy(() => import('./TracesPanel'));
const SavedPanel = lazy(() => import('./SavedPanel'));
const CollectedPanel = lazy(() => import('./CollectedPanel'));
const ReviewPanel = lazy(() => import('./ReviewPanel'));
const FeedbackPanel = lazy(() => import('./FeedbackPanel'));
const UnansweredPanel = lazy(() => import('./UnansweredPanel'));

interface RailPanelsProps {
  rail: RailPanel;
  /** The search panel stays mounted once opened (its query and results kept). */
  searchOpened: boolean;
  /** Back to the conversations when a panel's code can't load. */
  onDismiss: () => void;
  search: ComponentProps<typeof SearchPanel>;
  traces: ComponentProps<typeof TracesPanel>;
  feedback: ComponentProps<typeof FeedbackPanel>;
  review: ComponentProps<typeof ReviewPanel>;
  saved: ComponentProps<typeof SavedPanel>;
  collected: ComponentProps<typeof CollectedPanel>;
  unanswered: ComponentProps<typeof UnansweredPanel>;
  /** The open list is being read again: its rows stay, marked busy. */
  refreshing?: boolean;
  /** The workspace shown: panels that hold its traces or questions start afresh in
   *  another (a score report or a re-check result stayed on screen across a switch). */
  workspace?: string;
}

/** The context panel's lazily loaded panels, moved out of App.tsx (pass 27). The search
 *  panel, which stays mounted, has a Suspense of its own: another panel loading can't
 *  hide it. A chunk that can't load (a tab left open across an upgrade) shows the
 *  reload notice instead of taking the page down. */
function RailPanels({
  rail,
  searchOpened,
  onDismiss,
  search,
  traces,
  feedback,
  review,
  saved,
  collected,
  unanswered,
  refreshing = false,
  workspace = '',
}: RailPanelsProps) {
  return (
    <LazyChunkBoundary onDismiss={onDismiss}>
      <Suspense fallback={<PanelLoading />}>
        {searchOpened && (
          <div className="app-kept-panel" hidden={rail !== 'search'}>
            <SearchPanel {...search} />
          </div>
        )}
      </Suspense>
      <Suspense fallback={<PanelLoading />}>
        <div className="app-rail-panel" aria-busy={refreshing || undefined} data-testid="rail-panel">
          {rail === 'traces' && <TracesPanel key={`traces-${workspace}`} {...traces} />}
          {rail === 'feedback' && <FeedbackPanel {...feedback} />}
          {rail === 'review' && <ReviewPanel {...review} />}
          {rail === 'saved' && <SavedPanel {...saved} />}
          {rail === 'collected' && <CollectedPanel {...collected} />}
          {rail === 'unanswered' && <UnansweredPanel key={`unanswered-${workspace}`} {...unanswered} />}
        </div>
      </Suspense>
    </LazyChunkBoundary>
  );
}

export default RailPanels;
