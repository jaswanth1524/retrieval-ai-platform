import { memo, useEffect, useId } from 'react';
import type { KeyboardEvent } from 'react';
import type { CitationResponse } from '../api/types';
import { useDialog } from '../hooks/useDialog';
import { useTrace } from '../hooks/useTrace';
import RetrievalTab from './inspector/RetrievalTab';
import SourcesTab from './inspector/SourcesTab';
import TraceTab from './inspector/TraceTab';
import './Inspector.css';
import Icon from './Icon';

export type InspectorTab = 'sources' | 'retrieval' | 'trace';

/** Reader mode is deliberately Sources-only: Retrieval and Trace exist to debug
 *  retrieval, which is not what a Reader-mode user is doing. */
const READER_TABS: InspectorTab[] = ['sources'];
const ENGINEER_TABS: InspectorTab[] = ['sources', 'retrieval', 'trace'];

interface InspectorProps {
  engineerMode: boolean;
  tab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
  onClose: () => void;
  /** Sources of the turn being inspected; empty before the first answer. */
  sources: CitationResponse[];
  /** Trace id of the turn being inspected, or null when none was recorded. */
  traceId: string | null;
  /** False while the inspected turn is still streaming — see useTrace's docstring for
   *  why fetching before this flips true reliably 404s. Defaults true: a trace pinned
   *  from the trace browser is always for an already-completed turn. */
  traceReady?: boolean;
  /** The workspace the inspected trace was recorded in ('' = the default); the one in
   *  use when absent. */
  traceWorkspace?: string;
  onOpenSource?: (
    filename: string,
    chunkId: string,
    highlights?: string[],
    workspace?: string | null,
  ) => void;
  /** Too narrow for a fourth column: show as a drawer over the chat instead. */
  overlay?: boolean;
  /** Why the inspected answer has no sources, when it is finished and has none. */
  sourcesEmptyMessage?: string;
}

function Inspector({
  engineerMode,
  tab,
  onTabChange,
  onClose,
  sources,
  traceId,
  traceReady = true,
  traceWorkspace,
  onOpenSource,
  overlay = false,
  sourcesEmptyMessage,
}: InspectorProps) {
  const tabs = engineerMode ? ENGINEER_TABS : READER_TABS;
  const state = useTrace(traceId, traceReady, traceWorkspace);
  const panelRef = useDialog<HTMLElement>(overlay, onClose);
  const idPrefix = useId();
  const tabId = (name: InspectorTab) => `${idPrefix}-tab-${name}`;
  const panelId = `${idPrefix}-panel`;

  // Leaving Engineer mode with Retrieval or Trace open would strand the panel on a tab
  // its own tab bar no longer offers.
  useEffect(() => {
    if (!tabs.includes(tab)) onTabChange('sources');
  }, [tabs, tab, onTabChange]);

  const activeTab = tabs.includes(tab) ? tab : 'sources';

  const renderBody = () => {
    if (activeTab === 'sources') {
      return (
        <SourcesTab
          sources={sources}
          candidates={state.status === 'ready' ? state.trace.candidates : undefined}
          onOpenSource={onOpenSource}
          emptyMessage={sourcesEmptyMessage}
        />
      );
    }
    // Retrieval and Trace are trace-backed, so they share its loading/absent states.
    if (state.status === 'pending') {
      return (
        <p className="inspector__empty" data-testid="inspector-trace-pending">
          {state.reason}
        </p>
      );
    }
    if (state.status === 'loading') {
      return <p className="inspector__empty">Loading trace…</p>;
    }
    if (state.status === 'unavailable') {
      return (
        <p className="inspector__empty" data-testid="inspector-trace-unavailable">
          {state.reason}
        </p>
      );
    }
    if (state.status === 'error') {
      return (
        <div className="inspector__empty inspector__empty--error" role="alert">
          <p>{state.message}</p>
          <button
            type="button"
            className="inspector__retry"
            onClick={state.retry}
            data-testid="inspector-trace-retry"
          >
            Retry
          </button>
        </div>
      );
    }
    return activeTab === 'retrieval' ? (
      <RetrievalTab trace={state.trace} onOpenSource={onOpenSource} />
    ) : (
      <TraceTab trace={state.trace} />
    );
  };

  // WAI-ARIA tabs: one tab stop for the whole tablist, arrows move between tabs.
  const handleTabKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    const index = tabs.indexOf(activeTab);
    let next: InspectorTab | undefined;
    if (event.key === 'ArrowRight') next = tabs[(index + 1) % tabs.length];
    else if (event.key === 'ArrowLeft') next = tabs[(index - 1 + tabs.length) % tabs.length];
    else if (event.key === 'Home') next = tabs[0];
    else if (event.key === 'End') next = tabs[tabs.length - 1];
    if (!next) return;
    event.preventDefault();
    onTabChange(next);
    document.getElementById(tabId(next))?.focus();
  };

  return (
    <>
      {overlay && (
        <div className="drawer-backdrop" onClick={onClose} data-testid="inspector-backdrop" />
      )}
      <aside
        ref={panelRef}
        className={`inspector${overlay ? ' inspector--overlay' : ''}`}
        data-testid="inspector"
        aria-label="Inspector"
        {...(overlay ? { role: 'dialog', 'aria-modal': true, 'data-drawer': '' } : {})}
      >
        <div className="inspector__tabs">
          {/* Close sits outside the tab list: inside it, it counted as one of the tabs. */}
          <div className="inspector__tablist" role="tablist" aria-label="Inspector views">
            {tabs.map((name) => (
              <button
                key={name}
                id={tabId(name)}
                type="button"
                role="tab"
                aria-selected={activeTab === name}
                aria-controls={panelId}
                tabIndex={activeTab === name ? 0 : -1}
                className={`inspector__tab${activeTab === name ? ' inspector__tab--active' : ''}`}
                onClick={() => onTabChange(name)}
                onKeyDown={handleTabKey}
                data-testid={`inspector-tab-${name}`}
              >
                {name}
              </button>
            ))}
          </div>
          <span className="inspector__tab-spacer" />
          <button
            type="button"
            className="inspector__close"
            onClick={onClose}
            aria-label="Close inspector"
            data-testid="inspector-close"
          >
            <Icon name="close" size={14} />
          </button>
        </div>
        <div
          className="inspector__body"
          role="tabpanel"
          id={panelId}
          aria-labelledby={tabId(activeTab)}
        >
          {renderBody()}
        </div>
      </aside>
    </>
  );
}

// Memoized: App re-renders on every streamed frame, and none of this depends on it.
export default memo(Inspector);
