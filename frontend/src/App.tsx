import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLeaveGuard } from './hooks/useLeaveGuard';
import { useViewerTrail } from './hooks/useViewerTrail';
import { api, apiErrorMessage, getWorkspace, onApiKeyChange } from './api/client';
import type {
  CitationResponse,
  DocumentChunkResponse,
  LlmProvider,
  PublicConfigResponse,
  QuestionOverrides,
  SearchResultResponse,
} from './api/types';
import type { ChatMode } from './components/ChatHeader';
import type { FeedbackPayload } from './components/ChatMessage';
import { addAnswerNote } from './utils/answerNote';
import { NEW_CONVERSATION_DRAFT, pruneDrafts } from './utils/drafts';
import { QUESTION_INPUT_ID } from './utils/id';
import ContextPanel from './components/ContextPanel';
import IconRail from './components/IconRail';
import AppDialogs from './components/app/AppDialogs';
import ChatMain from './components/app/ChatMain';
import ContextPanelContent from './components/app/ContextPanelContent';
import { loadCorpusPanel } from './components/app/corpusPanelLoader';
import RailPanels from './components/RailPanels';
import { loadMarkdown } from './components/markdownLoader';
import type { RailPanel } from './components/IconRail';
import type { InspectorTab } from './components/Inspector';
import type { ScheduleDraft } from './components/settings/ScheduledQuestions';
import type { SearchRequestFromElsewhere } from './components/SearchPanel';
import { basketPassage, quotesToMarkdown } from './utils/collected';
import { downloadFile } from './utils/exportChat';
import { recallReading } from './utils/readingMemory';
import { MAX_CONVERSATIONS, MAX_PINNED_CONVERSATIONS } from './hooks/chatPersistence';
import { useChat, type SavedAnswer } from './hooks/useChat';
import { useScopePresets } from './hooks/useScopePresets';
import { useCollected } from './hooks/useCollected';
import { useLastJobs } from './hooks/useLastJobs';
import { useConversationLifecycle } from './hooks/useConversationLifecycle';
import { useLinks, type SourceView } from './hooks/useLinks';
import { useShares } from './hooks/useShares';
import { turnsFromShare } from './utils/shares';
import { useConversationNavigation } from './hooks/useConversationNavigation';
import { useReviewQueue } from './hooks/useReviewQueue';
import { useSavedAnswerWatch } from './hooks/useSavedAnswerWatch';
import { useSavedVerdicts } from './hooks/useSavedVerdicts';
import { useOtherTabAnswers } from './hooks/useOtherTabAnswering';
import { useStableHandler } from './hooks/useStableHandler';
import { useCommands } from './hooks/useCommands';
import { useServerHealth } from './hooks/useServerHealth';
import {
  EMPTY_CORPUS_POLL_MS,
  WATCHED_CORPUS_POLL_MS,
  useCorpusAutoRefresh,
} from './hooks/useCorpusAutoRefresh';
import { useAskActions } from './hooks/useAskActions';
import { useCitationPreview } from './hooks/useCitationPreview';
import { useConversationExports } from './hooks/useConversationExports';
import { useConversationScope } from './hooks/useConversationScope';
import { useInspectorTarget } from './hooks/useInspectorTarget';
import { useRailLists } from './hooks/useRailLists';
import { useThemePreference } from './hooks/useThemePreference';
import { useAppBoot } from './hooks/useAppBoot';
import { useServerHistory } from './hooks/useServerHistory';
import { useWorkspaces } from './hooks/useWorkspaces';
import { useBackupActions } from './hooks/useBackupActions';
import { useConversationFileImport } from './hooks/useConversationFileImport';
import { useInspectorVisibility } from './hooks/useInspectorVisibility';
import { useCorpus } from './hooks/useCorpus';
import { useResponsiveLayout } from './hooks/useResponsiveLayout';
import { useToasts } from './hooks/useToasts';
import { useDroppedUploads } from './hooks/useDroppedUploads';
import { useViewerDock } from './hooks/useViewerDock';
import { NOTIFY_STORAGE_KEY, useBackgroundNotice } from './hooks/useBackgroundNotice';
import { sourceChange } from './utils/citationFreshness';
import { copyText } from './utils/clipboard';
import { usageTotal } from './utils/deepLink';
import { formatCost } from './utils/cost';
import { withCitationFootnotes } from './utils/exportChat';
import { initialProvider } from './utils/providers';
import { readStored, writeStored } from './utils/safeStorage';
import { readTrash } from './utils/trash';
import { takeHistoryReminder } from './utils/historyBackup';
import { modelLabelOf, otherUsableProviders } from './utils/providers';
import SelectionActions from './components/SelectionActions';
import { sliceWhole } from './utils/text';
import {
  ADVANCED_OPTIONS_STORAGE_KEY,
  MODE_STORAGE_KEY,
  PROVIDER_STORAGE_KEY,
  loadPersistedOverrides,
  clampOverrides,
  loadPersistedMode,
  WEAK_SUPPORT_MARGIN,
  canPreviewOriginal,
  hiddenPanels,
  NO_SOURCES,
  PANEL_META,
  notFoundSourcesMessage,
} from './appHelpers';

// Dialogs and the inspector render only on demand, so they load on demand too: the
// first paint (thread + composer) no longer waits on their code.
// The corpus panel is its own chunk too, but fetched right after the first paint
// (App's effect below), not on first open: the upload shortcut clicks its file input.


function App() {
  const [selectedProvider, setSelectedProvider] = useState<LlmProvider>('ollama');
  const [advancedOptions, setAdvancedOptions] = useState<QuestionOverrides>(loadPersistedOverrides);
  const { theme, toggleTheme } = useThemePreference();
  const [mode, setModeState] = useState<ChatMode>(loadPersistedMode);
  const [rail, setRail] = useState<RailPanel>('chat');
  const [searchOpened, setSearchOpened] = useState(false);
  if (rail === 'search' && !searchOpened) setSearchOpened(true);
  // Kept once opened, like Search: files staged for upload, a selection and the filter
  // were lost on every switch to another panel and back.
  const [corpusOpened, setCorpusOpened] = useState(false);
  if (rail === 'corpus' && !corpusOpened) setCorpusOpened(true);
  // The corpus panel's code, fetched once the page has painted (see loadCorpusPanel).
  useEffect(() => {
    const timer = window.setTimeout(() => void loadCorpusPanel().catch(() => undefined), 0);
    return () => window.clearTimeout(timer);
  }, []);
  const [searchResetKey, setSearchResetKey] = useState(0);
  // A search started from elsewhere (a "not found" answer's "Search the passages").
  const [searchRequest, setSearchRequest] = useState<SearchRequestFromElsewhere | null>(null);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>('sources');
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const {
    toasts,
    push: pushToast,
    dismiss: dismissToast,
    hold: holdToast,
    release: releaseToast,
  } = useToasts();
  // Quotes and the passage basket, kept in this browser and followed across tabs.
  const { quotes, basket, keepQuote, collectPassages, deleteQuote, removePassages, emptyBasket } =
    useCollected(pushToast);
  const [notifyOnAnswer, setNotifyOnAnswer] = useState(
    () => readStored(NOTIFY_STORAGE_KEY) === 'true',
  );
  const restoreInputRef = useRef<HTMLInputElement>(null);
  const { tooNarrowForInspector, roomyEnoughForInspector, panelCollapsed } = useResponsiveLayout();
  // The document viewer docked beside the conversation (wide windows, by choice; kept).
  const { dockPreferred: viewerDockPreferred, toggleDock: toggleViewerDock } = useViewerDock();
  // Reopening on a new turn should follow the conversation again rather than resurface
  // whatever trace row was last clicked.
  const { inspectorOpen, showInspector, closeInspector, toggleInspector } = useInspectorVisibility(
    tooNarrowForInspector,
    roomyEnoughForInspector,
    () => setPinnedTraceId(null),
  );
  // Narrow screens only: whether the context panel's drawer is showing. On wider screens
  // the panel is a grid column and this is ignored.
  const [panelDrawerOpen, setPanelDrawerOpen] = useState(false);
  // Show a rail panel, opening the drawer it is in on a narrow screen: setting the rail
  // alone left dropped files' progress, rejections and Retry in a closed drawer.
  const showPanel = useStableHandler((panel: RailPanel) => {
    setRail(panel);
    if (panelCollapsed) setPanelDrawerOpen(true);
  });
  const { hoveredCitationStore, setHoveredCitation, handleCitationHover, handleCitationLeave } =
    useCitationPreview();
  // Source document viewer: which document/chunk a clicked citation opens (null = closed).
  // chunkId null: opened from the corpus panel's Read, at the document's first passage.
  // highlights: the passages a citation rests on, marked in the cited chunk.
  const [sourceView, setSourceView] = useState<SourceView | null>(null);
  const viewerDocked = sourceView !== null && viewerDockPreferred && roomyEnoughForInspector;
  const corpusBrowseInputRef = useRef<HTMLInputElement>(null);
  const {
    turns,
    pending,
    streamingConversationId,
    answeringTurnId,
    continuingTurnId,
    lastOutcome: lastRunOutcome,
    askedTurns,
    stage,
    stageTiming,
    ask,
    cancel,
    clear: clearTurns,
    conversations,
    savedAnswers,
    answersCiting,
    answersIn,
    activeConversationId,
    newConversation: createConversation,
    switchConversation: selectConversation,
    renameConversation,
    deleteConversation: removeConversation,
    restoreConversation,
    setPinned,
    setLabels,
    renameLabel,
    searchConversations,
    persistError,
    persistPartial,
    setTurnFeedback,
    setSourceIrrelevant,
    setTurnSaved,
    setTurnNote,
    restoreAnswerVersion,
    setTurnReviewed,
    scope,
    conversationWorkspace,
    setScope,
    pruneScopes,
    removeFromScopes,
    editAndResend,
    importConversation,
    importConversations,
    importPreview,
    historyReady,
    readyToAsk,
    trashedVersion,
    allConversationsJson,
    historyPort,
  } = useChat();
  // A deleted conversation's unsent draft goes with it, whichever tab deleted it. After
  // the composer has saved it on the switch away, hence an effect on the list. Not
  // before the full history has loaded: a conversation only IndexedDB holds would
  // look deleted, and lose its draft.
  useEffect(() => {
    if (!historyReady) return;
    // Recently deleted ones keep theirs: Undo or Restore brings the conversation back
    // with what was being typed in it.
    pruneDrafts(
      new Set([
        ...conversations.map((conversation) => conversation.id),
        ...readTrash().map((entry) => entry.conversation.id),
      ]),
    );
  }, [conversations, historyReady, trashedVersion]);
  // At the cap, starting another conversation drops the least recently used unpinned
  // one. Said once a session, when the history first fills, rather than not at all.
  const capNoticeShownRef = useRef(false);
  useEffect(() => {
    if (!historyReady || capNoticeShownRef.current) return;
    if (conversations.length < MAX_CONVERSATIONS) return;
    capNoticeShownRef.current = true;
    pushToast({
      tone: 'warn',
      title: `History is full (${MAX_CONVERSATIONS} conversations)`,
      body: 'Each new conversation now replaces the least recently used one that isn’t pinned. Pin or export the ones to keep.',
    });
  }, [conversations.length, historyReady, pushToast]);
  // An answer can stream into one conversation while another is open. The open one shows
  // its progress (and offers Stop) only when it is the one being answered.
  const streamingHere = pending && streamingConversationId === activeConversationId;
  // Another tab of this browser answering in the conversation shown here (its answer
  // lands here when that tab saves it): asking now as well wrote two answers onto it.
  const otherTabAnswers = useOtherTabAnswers(
    activeConversationId,
    pending ? (streamingConversationId ?? null) : null,
    pending ? answeringTurnId : null,
  );
  // Which turn the inspector is describing (see useInspectorTarget).
  const { setPinnedTraceId, inspectedTurn, inspectedTraceId, inspectedTraceReady } =
    useInspectorTarget(turns, streamingHere);
  const {
    uploads,
    indexedFilenames,
    documents,
    availableTags,
    chunkTotal,
    refreshDocuments,
    handleUpload,
    uploadTags,
    setUploadTags,
    handleRetryUpload,
    handleDismissUpload,
    handleCancelUpload,
    handleReindex,
    handleRename,
    handleRefreshFromUrl,
    handleSetRefreshInterval,
    handleRestoreVersion,
    handleUploadFromUrl,
    handleAddSitemap,
    handleAddArchiveUrl,
    handleReindexMany,
    handleReindexAllStale,
    handleDeleteDocument,
    handleSetTags,
    trackJobs,
    resetForWorkspace,
  } = useCorpus({
    onAuthFailure: (err) => noteAuthFailure(err),
    onAuthRestored: () => noteAuthRestored(),
    pushToast,
    pruneScopes,
    removeFromScopes,
  });

  // The server's config, key and reachability; the corpus's first listing.
  const applyConfig = (configResult: PublicConfigResponse) => {
    setAdvancedOptions((prev) => {
      const clamped = clampOverrides(prev, configResult);
      const changed =
        clamped.rerankTopK !== prev.rerankTopK ||
        clamped.maxContextChunks !== prev.maxContextChunks ||
        clamped.llmTemperature !== prev.llmTemperature;
      if (!changed) return prev;
      writeStored(ADVANCED_OPTIONS_STORAGE_KEY, JSON.stringify(clamped));
      return clamped;
    });
    // A provider picked earlier in this browser wins while it can answer; otherwise
    // the server's default, then any other that can (never stuck on an Ollama that
    // is down while OpenAI is configured). The remembered choice stays stored.
    const startOn = initialProvider(readStored(PROVIDER_STORAGE_KEY), configResult);
    if (startOn) setSelectedProvider(startOn);
  };
  const {
    apiStatus,
    corpusChecked,
    listingFailed,
    corpusListed,
    config,
    access,
    keyName,
    keyWorkspaces,
    noteAuthFailure,
    noteAuthRestored,
    refreshAccess,
    relistCorpus,
    refreshConfig,
    retryBoot,
    notListed,
  } = useAppBoot({
    refreshDocuments,
    onConfig: applyConfig,
    beforeListing: (signal) => dropRememberedIfGone(signal),
  });
  const serverHistory = useServerHistory(
    Boolean(config?.chat_history_enabled),
    historyPort.storage,
    pending,
    historyPort,
  );
  const readOnly = access === 'read';
  const workspacesEnabled = Boolean(config?.workspaces_enabled);
  const {
    workspace,
    workspaces,
    workspacesLoaded,
    dropRememberedIfGone,
    reloadWorkspaces,
    chooseWorkspace,
    createWorkspace,
    deleteWorkspace,
  } = useWorkspaces({
    enabled: workspacesEnabled,
    apiStatus,
    conversationWorkspace,
    activeConversationId,
    defaultAllowed: !keyWorkspaces || keyWorkspaces.includes('default'),
    newConversation: () => newConversation(),
    relistCorpus,
    noteAuthFailure,
    pushToast,
    // Nothing of the previous workspace stays on screen to act on: its corpus (and the
    // panel's selection, keyed below), a viewer of its file, its search results.
    onSwitched: () => {
      resetForWorkspace();
      // A trace pinned in the inspector belongs to the previous workspace.
      setPinnedTraceId(null);
      setSourceView(null);
      setSearchResetKey((key) => key + 1);
    },
  });
  // Search results found under one API key stay off screen under the next.
  const refreshForKey = useStableHandler(() => {
    refreshDocuments().catch((err) => {
      noteAuthFailure(err);
    });
    // A different key may unlock more (or less), workspaces included.
    void refreshAccess();
    if (workspacesEnabled) void reloadWorkspaces();
  });
  useEffect(
    () =>
      onApiKeyChange((elsewhere) => {
        setSearchResetKey((key) => key + 1);
        // Set in this tab, Settings asks for these once it has saved everything.
        if (elsewhere) refreshForKey();
      }),
    [refreshForKey],
  );
  // Read by the key-workspace effect below (it outlives one render's handler).
  const chooseWorkspaceRef = useRef(chooseWorkspace);
  chooseWorkspaceRef.current = chooseWorkspace;
  // A named key limited to some workspaces (API_KEYS_FILE) that may not use the one in
  // use (the default, on a first visit) is moved to the first it may: every request
  // there would be refused.
  // Only to one that exists: a key naming a deleted workspace was sent there, 404ed
  // back to the default, and sent there again, over and over.
  useEffect(() => {
    if (!workspacesEnabled || !keyWorkspaces || keyWorkspaces.length === 0) return;
    if (keyWorkspaces.includes(workspace || 'default')) return;
    if (!workspacesLoaded) return;
    const first = keyWorkspaces.find((name) => name === 'default' || workspaces.includes(name));
    if (first === undefined) return;
    chooseWorkspaceRef.current(first === 'default' ? '' : first);
  }, [workspacesEnabled, keyWorkspaces, workspace, workspacesLoaded, workspaces]);
  // The corpus panel's changes go to the workspace it was showing when they started: a
  // bulk delete or tag loop keeps these for its whole run (the panel is keyed by
  // workspace), so a switch halfway doesn't send the rest to the next workspace.
  const here = useMemo(
    () => ({
      deleteDocument: (filename: string) => handleDeleteDocument(filename, workspace),
      setTags: (filename: string, tags: string[]) => handleSetTags(filename, tags, workspace),
      refresh: (filename: string) => void handleRefreshFromUrl(filename, workspace),
      setRefreshInterval: (filename: string, minutes: number | null) =>
        void handleSetRefreshInterval(filename, minutes, workspace),
      restoreVersion: (filename: string, version: string) =>
        void handleRestoreVersion(filename, version, workspace),
      reindex: (filename: string) => void handleReindex(filename, workspace),
      rename: (filename: string, newName: string) => void handleRename(filename, newName, workspace),
      reindexMany: (filenames: string[]) => void handleReindexMany(filenames, workspace),
    }),
    [
      handleDeleteDocument,
      handleSetTags,
      handleRefreshFromUrl,
      handleSetRefreshInterval,
      handleRestoreVersion,
      handleReindex,
      handleRename,
      handleReindexMany,
      workspace,
    ],
  );
  // Each upload card is shown in its own workspace: one still indexing (or failed) in
  // another keeps going there, and is back on the way back.
  const workspaceUploads = useMemo(
    () => uploads.filter((item) => (item.workspace ?? '') === workspace),
    [uploads, workspace],
  );
  // This tab's own uploads in flight: the activity list shows only the rest.
  const followedKey = workspaceUploads
    .filter((item) => item.status === 'uploading')
    .map((item) => item.filename)
    .join('\n');
  const followedUploads = useMemo(
    () => new Set(followedKey ? followedKey.split('\n') : []),
    [followedKey],
  );
  const relistAfterOtherJobs = useStableHandler(() => {
    void refreshDocuments().catch(noteAuthFailure);
  });
  const { exportingBackup, restoring, downloadBackup, restoreBackup, downloadOriginal } =
    useBackupActions({
      pushToast,
      dismissToast,
      noteAuthFailure,
      onRestoreQueued: async (jobs, restoredTo) => {
        showPanel('corpus');
        await trackJobs(jobs, restoredTo);
      },
    });
  // The search scope belongs to the active conversation (see useChat).
  const {
    selectedFilenames,
    selectedTags,
    setSelectedFilenames,
    setSelectedTags,
    pageRange,
    setPageRange,
    setUploadedAfter,
    setUploadedBefore,
    scopePages,
    scopeFilenames,
    currentScopeLabel,
    scopeWorkspaces,
    setScopeWorkspaces,
  } = useConversationScope(scope, setScope, indexedFilenames);
  // "Also search" naming a workspace that is gone (deleted, or this key lost it) made
  // every question in the conversation a 404: it is dropped once the list is known.
  useEffect(() => {
    // Once the list is known — an empty one too: the last other workspace gone leaves
    // "Also search" with no section to untick it in.
    // Workspaces turned off on the server: none to span (every question would be a 400).
    const off = config !== null && config !== undefined && !config.workspaces_enabled;
    if (!scopeWorkspaces || !(workspacesLoaded || off)) return;
    const known = new Set(['default', ...(off ? [] : workspaces)]);
    const kept = scopeWorkspaces.filter((name) => known.has(name));
    if (kept.length !== scopeWorkspaces.length) setScopeWorkspaces(kept.length > 1 ? kept : []);
  }, [scopeWorkspaces, workspaces, workspacesLoaded, config, setScopeWorkspaces]);

  // New, open, delete (with Undo and Recently deleted) and restore a conversation.
  const {
    clear,
    newConversation,
    switchConversation,
    trashVersion,
    restoreFromTrash,
    liveConversationIds,
    deleteConversation,
    deleteConversations,
    focusTurn,
    switchConversationFromList,
  } = useConversationLifecycle({
    conversations,
    clearTurns,
    createConversation,
    selectConversation,
    removeConversation,
    restoreConversation,
    setPinnedTraceId,
    setHoveredCitation,
    setPanelDrawerOpen,
    pushToast,
  });
  // "Ask again" from Saved answers or Needs review: the conversation is opened, then
  // the question asked again in place once it is the open one (the answer it replaces
  // stays as an earlier version, with its word diff).
  const [askAgainPending, setAskAgainPending] = useState<SavedAnswer | null>(null);
  const { copyPassageLink, copyLink } = useLinks({
    historyReady,
    serverReady: apiStatus === 'ok',
    conversations,
    activeConversationId,
    workspace,
    sourceView,
    setSourceView,
    setPanelDrawerOpen,
    switchConversationFromList,
    pushToast,
  });
  // The header's copy-link: one function per conversation, not one per render (the
  // memoized header re-rendered on every streamed flush).
  const copyConversationLink = useCallback(() => copyLink(), [copyLink]);
  const { openShareId, closeShare, shareAnswer, shareConversation } = useShares({
    enabled: Boolean(config?.shares_enabled),
    turns,
    conversationTitle: conversations.find((c) => c.id === activeConversationId)?.title ?? 'New chat',
    pushToast,
    onAuthFailure: noteAuthFailure,
  });
  const usage = usageTotal(turns);
  const usageLabel = usage
    ? `${usage.tokens.toLocaleString()} tokens${usage.costUsd !== undefined ? ` · ${formatCost(usage.costUsd)}` : ''}`
    : null;
  const pinConversation = useCallback(
    (id: string, pinned: boolean) => {
      if (!setPinned(id, pinned)) {
        pushToast({
          tone: 'warn',
          title: 'Too many pinned conversations',
          body: `Unpin one first — at most ${MAX_PINNED_CONVERSATIONS} stay pinned.`,
        });
      }
    },
    [setPinned, pushToast],
  );

  const updateAdvancedOptions = (next: QuestionOverrides) => {
    setAdvancedOptions(next);
    writeStored(ADVANCED_OPTIONS_STORAGE_KEY, JSON.stringify(next));
  };

  const setMode = useCallback((next: ChatMode) => {
    setModeState(next);
    writeStored(MODE_STORAGE_KEY, next);
  }, []);

  // The markdown renderer is its own chunk; fetch it once the first paint is done, so
  // it is there before the first answer is.
  useEffect(() => {
    const preload = () => void loadMarkdown();
    if (typeof window.requestIdleCallback === 'function') {
      const handle = window.requestIdleCallback(preload, { timeout: 2000 });
      return () => window.cancelIdleCallback(handle);
    }
    const timer = setTimeout(preload, 200);
    return () => clearTimeout(timer);
  }, []);

  const {
    feedbackItems,
    feedbackError,
    loadFeedback,
    unanswered,
    unansweredError,
    loadUnanswered,
    traces,
    tracesError,
    loadTraces,
    traceAnswerFilter,
    setTraceAnswerFilter,
    railRefreshing,
  } = useRailLists(rail, workspace, noteAuthFailure);

  // The feedback panel needs feedback on and the full key (GET /feedback is operator data).
  const feedbackPanelAvailable = Boolean(config?.feedback_enabled) && !readOnly;
  useEffect(() => {
    if (rail === 'feedback' && !feedbackPanelAvailable) setRail('chat');
  }, [rail, feedbackPanelAvailable]);

  // Likewise the questions the documents didn't answer (QUERY_LOG_ENABLED, full key).
  const unansweredPanelAvailable = Boolean(config?.query_log_enabled) && !readOnly;
  useEffect(() => {
    if (rail === 'unanswered' && !unansweredPanelAvailable) setRail('chat');
  }, [rail, unansweredPanelAvailable]);
  const hiddenRailPanels = useMemo(
    () => hiddenPanels(feedbackPanelAvailable, unansweredPanelAvailable),
    [feedbackPanelAvailable, unansweredPanelAvailable],
  );

  // A trace row is a debugging artifact, so opening one implies Engineer mode — the
  // Trace tab does not exist in Reader and the click would otherwise appear to do
  // nothing. Pins the inspector to that trace rather than the newest turn.
  const handleSelectTrace = useStableHandler((traceId: string) => {
    setPinnedTraceId(traceId);
    setMode('engineer');
    setInspectorTab('trace');
    // An explicit request to see the inspector: it outranks the width rule the same way
    // a manual toggle does.
    showInspector();
    // On a narrow screen the inspector opens as a drawer; the panel drawer the trace was
    // picked from would otherwise sit on top of it.
    setPanelDrawerOpen(false);
  });

  // Widening past the breakpoint turns the drawer back into a column; forget that it was
  // open so narrowing again later doesn't pop it up unasked.
  useEffect(() => {
    if (!panelCollapsed) setPanelDrawerOpen(false);
  }, [panelCollapsed]);

  // Rail click: on narrow screens it also opens the drawer, and clicking the panel that
  // is already showing closes it again (the rail is the drawer's toggle).
  const handleRailSelect = useStableHandler((panel: RailPanel) => {
    if (panelCollapsed) setPanelDrawerOpen((open) => !(open && panel === rail));
    setRail(panel);
  });

  const apiReachable = apiStatus === 'ok';

  const fileDragActive = useDroppedUploads({
    enabled: apiReachable && !readOnly,
    config,
    uploadTags,
    onUpload: handleUpload,
    showPanel,
    pushToast,
  });
  const booted = apiStatus === 'ok' || apiStatus === 'unauthorized';
  const {
    connectionLost,
    version: serverVersion,
    updatedTo,
    indexProblem,
    failedModels,
    warmingModels,
    servicesDown,
    readiness,
  } = useServerHealth(booted);
  // What /config reports can change under a running tab: Ollama coming up after boot,
  // a server restarted with other settings. Read again when the services' state, the
  // connection or the server's version changes (not on the first report: boot read it).
  const healthKey = `${servicesDown.join(',')}|${connectionLost}|${updatedTo ?? serverVersion ?? ''}`;
  const lastHealthKey = useRef<string | null>(null);
  useEffect(() => {
    if (!booted) return;
    const previous = lastHealthKey.current;
    lastHealthKey.current = healthKey;
    if (previous !== null && previous !== healthKey && !connectionLost) void refreshConfig();
  }, [booted, healthKey, connectionLost, refreshConfig]);
  useCorpusAutoRefresh(
    corpusChecked && apiStatus === 'ok',
    connectionLost,
    useStableHandler(() => refreshDocuments().catch(noteAuthFailure)),
    indexedFilenames.length === 0
      ? EMPTY_CORPUS_POLL_MS
      : config?.watch_enabled
        ? WATCHED_CORPUS_POLL_MS
        : null,
  );

  const reloadPage = useStableHandler(() => window.location.reload());
  const noDocs = corpusChecked && !listingFailed && indexedFilenames.length === 0;
  const booting = apiStatus === 'checking' || !corpusChecked;
  // Auth takes precedence over noDocs: when the corpus list 401s, "no documents" is a
  // symptom, and telling the user to upload one would send them at a call that 401s too.
  const composerHint =
    apiStatus === 'unauthorized'
      ? 'This server requires an API key — add one in Settings.'
      : connectionLost
        ? 'Can’t reach the server right now — checking again every few seconds. A question sent now goes once it is back.'
        : listingFailed
          ? 'Couldn’t load the document list — retrying. You can still ask.'
          : noDocs
            ? 'Upload a document to start.'
            : booting
              ? 'Connecting…'
              : !readyToAsk
                ? 'Loading your conversations…'
                : undefined;
  const activeConversation = conversations.find((c) => c.id === activeConversationId);
  const streamingTitle = conversations.find((c) => c.id === streamingConversationId)?.title;
  const streamingElsewhereHint = `Still answering in “${streamingTitle ?? 'another conversation'}” — you can type, and send once it finishes.`;
  // From the conversation asked in, which needn't be the one open by the time it ends.
  const lastQuestion = [...askedTurns].reverse().find((turn) => turn.role === 'user')?.content;
  const lastTurn = askedTurns[askedTurns.length - 1];
  // A question stopped before the server sent anything leaves no answer turn at all: the
  // question itself is the last turn, and it read as "Answer ready".
  // The run's own word first: a stopped or failed Continue or Regenerate leaves the
  // earlier answer as the last turn, which read as "answered".
  const lastOutcome =
    lastRunOutcome ??
    (lastTurn?.role === 'error'
      ? 'failed'
      : lastTurn?.stopped || lastTurn?.role === 'user'
        ? 'stopped'
        : 'answered');
  useBackgroundNotice(pending, notifyOnAnswer, lastQuestion, lastOutcome);
  // An answer being written goes with the page: leaving or reloading asks first.
  useLeaveGuard(pending);
  // The selected provider's model. Each answer records the one it was asked of
  // (ChatTurn.model); this labels answers saved before that, and the composer.
  // What an answer can be asked again of (Reformat → "Ask …"): one array per change of
  // config or provider, so the memoized messages don't re-render per frame.
  const otherProviders = useMemo(
    // A read-only key may ask questions, of any usable model.
    () => (config ? otherUsableProviders(selectedProvider, config) : []),
    [config, selectedProvider],
  );
  const currentModelLabel = config ? modelLabelOf(selectedProvider, config) : undefined;

  // ...or the passages a search finds for it, without asking the model again.
  const searchForPassages = useStableHandler((question: string) => {
    setSearchRequest({ query: question, id: Date.now() });
    showPanel('search');
  });
  // Text selected in an answer or in the viewer: the viewer covers the whole window,
  // so it is closed first — the question box and the Search panel are behind it.
  const askAboutSelection = useStableHandler((text: string) => {
    setSourceView(null);
    suggestQuestion(text);
  });
  const searchForSelection = useStableHandler((text: string) => {
    setSourceView(null);
    searchForPassages(text);
  });
  // ...or the passages most like one the viewer shows ("more like this").
  const findSimilarPassages = useStableHandler((chunkId: string, label: string) => {
    setSourceView(null);
    setSearchRequest({ like: { chunkId, label }, id: Date.now() });
    showPanel('search');
  });
  // Like the composer's Send: not before the app has booted, nor with a refused key —
  // and not while any answer streams (one question at a time; it would be ignored).
  const summarizeDisabled = booting || apiStatus === 'unauthorized' || pending;
  const {
    askQuestion,
    regenerateQuestion,
    reformatAnswer,
    continueAnswer,
    askEverywhere,
    askAboutPassages,
    askAboutViewedPassage,
    summaryFilenames,
    setSummaryFilenames,
    summarizeDocuments,
    runSummary,
    askAbout,
    editQuestion,
  } = useAskActions(
    {
      provider: selectedProvider,
      overrides: advancedOptions,
      scopeFilenames,
      selectedTags,
      scopePages,
      scopeWorkspaces,
      modelLabel: currentModelLabel,
    },
    {
      ask,
      editAndResend,
      setScope,
      pushToast,
      panelCollapsed,
      setPanelDrawerOpen,
      closeSourceView: () => setSourceView(null),
      setPinnedTraceId,
      summarizeDisabled,
    },
  );

  // Same reasoning as askQuestion above — passed to both ChatThread and Inspector.
  const handleOpenSource = useCallback(
    (filename: string, chunkId: string, highlights?: string[], workspace?: string | null) =>
      setSourceView({
        filename,
        chunkId,
        highlights,
        // Only another workspace than the one in use is kept: the viewer reads there.
        ...(typeof workspace === 'string' && workspace !== getWorkspace() ? { workspace } : {}),
      }),
    [],
  );
  // The viewer's contents and "go to page": the same document, at another passage.
  const goToViewedPassage = useCallback(
    (chunkId: string) =>
      setSourceView((current) =>
        current ? { filename: current.filename, chunkId, workspace: current.workspace } : current,
      ),
    [],
  );
  const handleReadDocument = useCallback((filename: string) => {
    // Where the reader left it last time, else the top.
    const place = recallReading(getWorkspace() ?? '', filename);
    setSourceView({ filename, chunkId: place, ...(place ? { resume: true } : {}) });
    // On a narrow screen the panel is a drawer over the viewer's opener.
    setPanelDrawerOpen(false);
  }, []);
  const activeConversationIdRef = useRef(activeConversationId);
  activeConversationIdRef.current = activeConversationId;
  // Shown at once (ChatMessage's feedbackGiven); taken back if it couldn't be sent, so
  // the buttons don't claim a rating the server never recorded and it can be retried.
  const handleFeedback = useCallback((payload: FeedbackPayload) => {
    const citation = payload.citationSourceNumber;
    // The conversation rated in: a failed send is taken back there, even after a switch.
    const conversationId = activeConversationIdRef.current ?? undefined;
    // One source rated, or the whole answer: each kept on the turn so it isn't sent twice.
    const mark = (on: boolean) =>
      citation !== undefined
        ? setSourceIrrelevant(payload.turnId, citation, on, conversationId)
        : setTurnFeedback(payload.turnId, on ? payload.rating : undefined, conversationId);
    mark(true);
    void api
      .submitFeedback({
        trace_id: payload.traceId,
        question: payload.question,
        answer_excerpt: sliceWhole(payload.answerExcerpt, 2000),
        cited_filenames: payload.citedFilenames,
        rating: payload.rating,
        citation_source_number: citation ?? null,
        kind: payload.kind,
      })
      .catch((err) => {
        mark(false);
        if (noteAuthFailure(err)) return;
        pushToast({
          tone: 'warn',
          title: "Couldn't send your rating",
          body: apiErrorMessage(err, 'Try again in a moment.'),
        });
      });
    // noteAuthFailure only calls state setters; pushToast is stable.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setTurnFeedback, setSourceIrrelevant, pushToast]);

  // Persistence problems arrive as state flags, not events, so they are surfaced with
  // stable ids — a re-render must refresh the same notice rather than stack duplicates.
  useEffect(() => {
    if (persistError) {
      pushToast({
        id: 'persist-error',
        tone: 'bad',
        title: "Chat history couldn't be saved",
        body: "Storage may be full — this session won't be here after a reload.",
        sticky: true,
      });
    } else if (persistPartial) {
      pushToast({
        id: 'persist-partial',
        tone: 'warn',
        title: 'Chat history was only partly saved',
        body: 'Browser storage is full or unavailable. Export anything you need to keep.',
        sticky: true,
      });
    }
    // Sticky, so they must be withdrawn once a later save fully succeeds.
    if (!persistError) dismissToast('persist-error');
    if (!persistPartial) dismissToast('persist-partial');
  }, [persistError, persistPartial, pushToast, dismissToast]);

  // Once per browser and key: may the chats already here go to the server?
  const { question: historyQuestion, choose: chooseHistory } = serverHistory;
  useEffect(() => {
    if (!historyQuestion) {
      dismissToast('server-history');
      return;
    }
    const { count, shared } = historyQuestion;
    pushToast({
      id: 'server-history',
      tone: 'info',
      title: shared ? 'Keep your chats on this server too?' : `Keep ${count === 1 ? 'the chat' : `the ${count} chats`} in this browser on the server too?`,
      body: shared
        ? 'Everyone who uses this server would see them, and you would see theirs. You can change this in Settings.'
        : 'They then open on any device that uses your key. You can change this in Settings.',
      sticky: true,
      action: { label: 'Keep them', run: () => chooseHistory('all') },
      secondary: shared
        ? { label: 'This browser only', run: () => chooseHistory('off') }
        : { label: 'Only new ones', run: () => chooseHistory('new') },
    });
  }, [historyQuestion, chooseHistory, pushToast, dismissToast]);

  // Now and then, a reminder that the history lives only in this browser (after the
  // full history loaded, once per session at most, and only when there is some to lose).
  const historyReminderCheckedRef = useRef(false);
  useEffect(() => {
    if (!historyReady || !config || historyReminderCheckedRef.current) return;
    historyReminderCheckedRef.current = true;
    // Not where the server keeps them too.
    if (config.chat_history_enabled) return;
    const count = conversations.filter((conversation) => conversation.turnCount > 0).length;
    if (!takeHistoryReminder(count)) return;
    pushToast({
      id: 'history-backup',
      tone: 'info',
      title: 'Your chat history is kept only in this browser',
      body: 'Clearing site data or switching devices loses it. Export a copy now and then.',
      action: { label: 'Export all', run: () => exportAllRef.current() },
    });
  }, [historyReady, config, conversations, pushToast]);
  const exportAllRef = useRef<() => void>(() => undefined);

  const {
    exportMarkdown,
    exportHtml,
    exportJson,
    exportTraces,
    exportingTraces,
    exportAllConversations,
    exportSavedAnswers,
    exportCitedSources,
  } = useConversationExports(
    turns,
    activeConversation?.title,
    savedAnswers,
    allConversationsJson,
    pushToast,
    noteAuthFailure,
    conversationWorkspace ?? workspace,
  );
  exportAllRef.current = () => exportAllConversations();
  // The print stylesheet (global.css) leaves only the conversation on the page.
  const printConversation = useStableHandler(() => window.print());

  const copyLastAnswer = useStableHandler(() => {
    const answer = [...turns].reverse().find((turn) => turn.role === 'assistant' && turn.content);
    if (!answer) return;
    const done = (ok: boolean) =>
      pushToast(
        ok
          ? { tone: 'good', title: 'Answer copied' }
          : { tone: 'warn', title: "Couldn't copy", body: 'Use the copy button on the answer.' },
      );
    // As the answer's own Copy button does: with its sources as footnotes (the [n]
    // markers dangled), and on plain HTTP too.
    void copyText(withCitationFootnotes(answer.content, answer.sources, answer.registerNote)).then(done);
  });
  const { noteListedOrder, cycleConversation, openAnswerSource, moveBetweenAnswers, pressAnswerAction } =
    useConversationNavigation({
      rail,
      conversations,
      activeConversationId,
      switchConversation,
      turns,
      handleOpenSource,
    });
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  // "Check text against the documents": the text it opens with (null: closed).
  const [verifyText, setVerifyText] = useState<string | null>(null);
  const [batchOpen, setBatchOpen] = useState(false);
  // The documents the extraction dialog reads (null: closed; none: the last one's results).
  const [extracting, setExtracting] = useState<string[] | null>(null);
  const extractingOpen = extracting !== null;
  // The dialog opened the viewer at a value's passage: hidden (kept) until it closes.
  const [extractionAway, setExtractionAway] = useState(false);
  useEffect(() => {
    if (sourceView === null) setExtractionAway(false);
  }, [sourceView]);
  const {
    lastBatch,
    lastExtraction,
    started: jobStarted,
    seen: jobSeen,
    forget: forgetJob,
  } = useLastJobs({
    workspace,
    open: useMemo(() => ({ batch: batchOpen, extraction: extractingOpen }), [batchOpen, extractingOpen]),
    push: pushToast,
    dismiss: dismissToast,
    show: (kind) => {
      setPaletteOpen(false);
      if (kind === 'batch') setBatchOpen(true);
      else setExtracting([]);
    },
  });
  const openLastExtraction = useStableHandler(() => setExtracting([]));
  // The registers dialog, at one of them when an extraction was just kept.
  const [registers, setRegisters] = useState<{ id?: string } | null>(null);
  const openRegisters = useStableHandler(() => setRegisters({}));
  const unsaveAnswer = useCallback(
    (conversationId: string, turnId: string) => setTurnSaved(turnId, false, conversationId),
    [setTurnSaved],
  );
  const openPalette = useCallback(() => setPaletteOpen(true), []);
  // Settings needs /config to render. Opened before it arrived, the flag sat set with
  // nothing shown — every ⌘ shortcut then thought a dialog was open — and the modal
  // popped up by itself once the config came in.
  const configLoaded = config !== null;
  const openSettings = useCallback(() => {
    if (configLoaded) setSettingsOpen(true);
  }, [configLoaded]);
  // "Ask this on a schedule": Settings opens at that form, with the question in it and the
  // documents the conversation is scoped to.
  const [scheduleFrom, setScheduleFrom] = useState<ScheduleDraft | null>(null);
  const fullAccess = access === 'full' || access === 'open';
  const canSchedule = fullAccess && Boolean(config?.scheduled_questions_enabled);
  const scheduleQuestion = useStableHandler((question: string) => {
    setScheduleFrom({
      question,
      filenames: scope.filenames,
      tags: scope.tags,
      alsoNarrowed: scopePages !== undefined,
    });
    openSettings();
  });
  const closePanelDrawer = useCallback(() => setPanelDrawerOpen(false), []);
  const changeProvider = useCallback((provider: LlmProvider) => {
    setSelectedProvider(provider);
    writeStored(PROVIDER_STORAGE_KEY, provider);
  }, []);
  const importInputRef = useRef<HTMLInputElement>(null);

  const startUpload = useStableHandler(() => {
    // On a narrow screen the panel is a closed drawer: the picked files were staged
    // out of sight, still waiting on an Upload click nobody could see.
    showPanel('corpus');
    // The panel has to render before its hidden file input can be clicked: the next
    // frame once its code is in, a few frames later if it is still arriving (the
    // browser lets a picker open for a few seconds after the key press).
    const asked = performance.now();
    const clickWhenReady = () => {
      const input = corpusBrowseInputRef.current;
      if (input) input.click();
      else if (performance.now() - asked < 2000) requestAnimationFrame(clickWhenReady);
    };
    requestAnimationFrame(clickWhenReady);
  });
  // Example questions for an empty conversation: about the newest documents, which the
  // user most likely means to ask about. A click puts one in the composer to edit.
  const {
    presets: scopePresets,
    savePreset: saveScopePreset,
    deletePreset: deleteScopePreset,
    applyPreset: applyScopePreset,
  } = useScopePresets(workspace, indexedFilenames, corpusListed, setScope, pushToast);
  const saveCurrentScope = useCallback(
    (name: string) => saveScopePreset(name, scope),
    [saveScopePreset, scope],
  );
  // The card lists answers from this workspace's conversations only.
  const answersCitingHere = useCallback(
    (filename: string) => answersCiting(filename, workspace),
    [answersCiting, workspace],
  );
  // A cited document deleted or uploaded again after the answer: flagged on its card.
  const sourceChangeOf = useCallback(
    (filename: string, answeredAtMs: number) =>
      sourceChange(filename, answeredAtMs, documents, corpusListed),
    [documents, corpusListed],
  );
  const [savedVerdicts, noteVerdict] = useSavedVerdicts();
  // A document a saved answer cites uploaded again or deleted: those answers rechecked,
  // and the reader told when some no longer hold.
  useSavedAnswerWatch({
    answers: savedAnswers,
    documents,
    ready: corpusListed,
    workspace,
    onChecked: noteVerdict,
    onNoLongerHold: (count, filenames, unchecked) =>
      pushToast({
        id: `saved-watch-${filenames.join(',')}`,
        tone: 'warn',
        title: `${count} saved answer${count === 1 ? '' : 's'} may no longer hold`,
        body: `Rechecked after ${filenames.slice(0, 3).join(', ')}${filenames.length > 3 ? '…' : ''} changed.${
          unchecked ? ` ${unchecked} more citing ${filenames.length === 1 ? 'it' : 'them'} weren’t checked.` : ''
        }`,
        action: { label: 'Open Saved', run: () => showPanel('saved') },
      }),
  });
  const { markReviewed, reviewAnswers, reviewCount } = useReviewQueue({
    rail,
    workspace,
    pending,
    conversations,
    answersIn,
    setTurnReviewed,
    sourceChangeOf,
  });
  const suggestions = useMemo(() => {
    const newest = [...indexedFilenames]
      .sort((a, b) => (documents[b]?.uploadedAt ?? 0) - (documents[a]?.uploadedAt ?? 0))
      .slice(0, 3);
    return newest.map((filename) => `What are the key points of ${filename}?`);
  }, [indexedFilenames, documents]);
  const [prefill, setPrefill] = useState<{ text: string; nonce: number } | null>(null);
  const suggestQuestion = useCallback(
    (text: string) => setPrefill((prev) => ({ text, nonce: (prev?.nonce ?? 0) + 1 })),
    [],
  );
  // From the Unanswered panel: into the composer (not sent — usually a document has to
  // be added first), on narrow screens closing the drawer it was picked in.
  // The list shows the new document before the answer says it is there.
  const addMissingAnswer = useStableHandler(async (question: string, answer: string) => {
    const added = await addAnswerNote(question, answer, workspace);
    await refreshDocuments().catch(noteAuthFailure);
    return added;
  });
  const askUnansweredAgain = useStableHandler((question: string) => {
    suggestQuestion(question);
    if (panelCollapsed) setPanelDrawerOpen(false);
  });

  const commands = useCommands(
    {
      pending: streamingHere,
      configLoaded: config !== null,
      inspectorOpen,
      mode,
      theme,
      hasTurns: turns.length > 0,
      conversations,
      activeConversationId,
      readOnly,
      restoring,
      exportingBackup,
      scopedFilenames: selectedFilenames,
      answerInFlight: pending,
      summarizeDisabled,
      documents: indexedFilenames,
      hasAnswer: turns.some((turn) => turn.role === 'assistant' && turn.content !== ''),
      sharing: Boolean(shareConversation),
    },
    {
      newConversation: () => {
        setRail('chat');
        newConversation();
      },
      upload: startUpload,
      openSettings,
      toggleInspector,
      setMode,
      toggleTheme,
      pinConversation,
      exportMarkdown,
      exportJson,
      exportHtml,
      printConversation,
      searchPassages: () => showPanel('search'),
      browseTraces: () => showPanel('traces'),
      showSavedAnswers: () => showPanel('saved'),
      exportSavedAnswers,
      restoreBackup: () => restoreInputRef.current?.click(),
      downloadBackup,
      importConversation: () => importInputRef.current?.click(),
      clear,
      switchConversation,
      summarize: summarizeDocuments,
      readDocument: handleReadDocument,
      copyLastAnswer,
      exportAllConversations,
      shareConversation,
      cycleConversation,
      moveBetweenAnswers,
      pressAnswerAction,
      askBatch: () => {
        setPaletteOpen(false);
        setBatchOpen(true);
      },
      checkText: () => {
        setPaletteOpen(false);
        setVerifyText('');
      },
      showCollected: () => showPanel('collected'),
      exportCitedSources,
      openAnswerSource,
      showShortcuts: () => {
        setPaletteOpen(false);
        setShortcutsOpen(true);
      },
    },
    {
      // A docked viewer is no dialog: it sits beside the thread, and the keys go on
      // working (they all stopped while a document was docked).
      otherDialogOpen:
        settingsOpen ||
        (sourceView !== null && !viewerDocked) ||
        shortcutsOpen ||
        verifyText !== null ||
        batchOpen ||
        ((extractingOpen || registers !== null) && !extractionAway) ||
        summaryFilenames !== null,
      togglePalette: () => setPaletteOpen((prev) => !prev),
      closePalette: () => setPaletteOpen(false),
    },
  );

  const handleImportFile = useConversationFileImport({
    importConversation,
    importConversations,
    importPreview,
    pushToast,
    onImported: () => {
      setPinnedTraceId(null);
      setRail('chat');
    },
  });

  // Stable, so the memoized viewer isn't re-rendered (every passage of a long document)
  // on each frame of an answer streaming meanwhile.
  const closeSourceView = useStableHandler(() => setSourceView(null));
  // Back and forward through the passages opened in the viewer.
  const viewerTrail = useViewerTrail(sourceView, setSourceView);
  const downloadViewedOriginal = useStableHandler(() => {
    if (sourceView) downloadOriginal(sourceView.filename);
  });

  const handlePanelAction = useStableHandler(() => {
    if (rail === 'chat') {
      newConversation();
      setPanelDrawerOpen(false);
    } else if (rail === 'corpus') {
      if (readOnly) void refreshDocuments().catch(noteAuthFailure);
      else corpusBrowseInputRef.current?.click();
    }
    else if (rail === 'search') setSearchResetKey((key) => key + 1);
    else if (rail === 'feedback') loadFeedback();
    else if (rail === 'unanswered') loadUnanswered();
    else if (rail === 'saved') exportSavedAnswers();
    else if (rail === 'collected') {
      downloadFile(
        `quotes-${new Date().toISOString().slice(0, 10)}.md`,
        'text/markdown',
        quotesToMarkdown(quotes, window.location),
      );
    }
    // Its "changed since" flags come from the corpus listing: read it again.
    else if (rail === 'review') void refreshDocuments().catch(noteAuthFailure);
    else loadTraces();
  });

  const openCollected = useStableHandler(
    (filename: string, chunkId: string | null, inWorkspace: string) => {
      // Read where it was collected, as a citation from another workspace is: switching
      // to it started a new conversation (and could, mid-answer) just to show a passage.
      setSourceView({
        filename,
        chunkId,
        ...(inWorkspace !== (getWorkspace() ?? '') ? { workspace: inWorkspace } : {}),
      });
      setPanelDrawerOpen(false);
    },
  );
  // Stable: the memoized viewer re-renders only when what it shows changes.
  const collectViewedPassage = useStableHandler((chunk: DocumentChunkResponse) => {
    if (!sourceView) return;
    collectPassages([basketPassage(sourceView.filename, chunk)]);
  });
  const [basketFocusKey, setBasketFocusKey] = useState(0);
  const askWithinSources = useStableHandler((sources: CitationResponse[]) => {
    collectPassages(sources.map((source) => basketPassage(source.filename, source)));
    showPanel('collected');
    setBasketFocusKey((key) => key + 1);
  });
  const askSavedAgain = useStableHandler((item: SavedAnswer) => {
    if (streamingConversationId !== null) {
      pushToast({ tone: 'warn', title: 'An answer is still being written', body: 'Ask again once it is done.' });
      return;
    }
    switchConversationFromList(item.conversationId, item.turn.id);
    setAskAgainPending(item);
  });
  useEffect(() => {
    if (!askAgainPending || activeConversationId !== askAgainPending.conversationId) return;
    const item = askAgainPending;
    setAskAgainPending(null);
    if (item.question) {
      void regenerateQuestion(item.question, undefined, item.narrowing, item.turn.id);
    }
  }, [askAgainPending, activeConversationId, regenerateQuestion]);
  // Stable, so the Collected panel (memo) isn't drawn again on every streamed commit.
  const askAboutBasket = useStableHandler((question: string, chunkIds: string[]) => {
    askAboutPassages(question, chunkIds);
  });
  // Stable props for the memoized panels: an inline arrow, object or array re-rendered
  // them on every streaming flush (20 a second) while an answer came in.
  const collectSearchResults = useStableHandler((results: SearchResultResponse[]) =>
    collectPassages(results.map((result) => basketPassage(result.filename, result))),
  );
  const railBadges = useMemo(
    () => (reviewCount > 0 ? { review: reviewCount } : undefined),
    [reviewCount],
  );
  const composerWorkspaceNames = useMemo(
    () =>
      config?.workspaces_enabled && workspaces.length > 0
        ? ['', ...workspaces.filter(Boolean)]
        : undefined,
    [config?.workspaces_enabled, workspaces],
  );
  const recallQuestion = useMemo(() => {
    for (let index = turns.length - 1; index >= 0; index -= 1) {
      const turn = turns[index];
      if (turn.role === 'user' && !turn.task) return turn.content;
    }
    return undefined;
  }, [turns]);

  // Handlers of the dialogs (AppDialogs).
  const importShare = (share: Parameters<typeof turnsFromShare>[0]) => {
    const filedIn = share.workspace === 'default' ? '' : share.workspace;
    const { imported } = importConversations([
      {
        raw: { turns: turnsFromShare(share) },
        title: share.title,
        // Filed where it was shared from: its citations, Retry and follow-ups go there.
        workspace: filedIn,
      },
    ]);
    pushToast(
      imported > 0
        ? {
            tone: 'good',
            title: 'Conversation imported',
            // Said when it isn't the workspace in use: it is listed (and opens) there.
            body:
              filedIn === (getWorkspace() ?? '')
                ? share.title
                : `${share.title} — filed under the ${filedIn || 'default'} workspace`,
          }
        : {
            tone: 'warn',
            title: 'Could not import it',
            body: 'The history is full: delete a conversation and try again.',
          },
    );
    return imported > 0;
  };
  // Followed as the backup download's restore is: progress cards in the corpus panel,
  // the listing refreshed as they finish.
  const followRestoredJobs = (jobs: Parameters<typeof trackJobs>[0]) => {
    showPanel('corpus');
    void trackJobs(jobs).catch(noteAuthFailure);
  };
  const settingsSaved = () => {
    pushToast({ tone: 'good', title: 'Settings saved' });
    // A newly entered API key only takes effect on the next request; without this
    // refetch the "API key required" state and empty corpus stayed until a manual reload.
    refreshForKey();
  };
  const changeNotifyOnAnswer = (value: boolean) => {
    setNotifyOnAnswer(value);
    writeStored(NOTIFY_STORAGE_KEY, value ? 'true' : null);
  };
  const viewerProps = (shownView: NonNullable<typeof sourceView>) => {
    // A passage read in another workspace (an answer across workspaces): the actions
    // that act in the workspace in use would act on the wrong document.
    const elsewhere = shownView.workspace !== undefined;
    return {
      filename: shownView.filename,
      chunkId: shownView.chunkId,
      resume: shownView.resume,
      highlights: shownView.highlights,
      workspace: shownView.workspace,
      onClose: closeSourceView,
      onAskAboutPassage: summarizeDisabled || elsewhere ? undefined : askAboutViewedPassage,
      onFindSimilar: elsewhere ? undefined : findSimilarPassages,
      onCopyLink: elsewhere ? undefined : copyPassageLink,
      onGoTo: goToViewedPassage,
      onCollect: elsewhere ? undefined : collectViewedPassage,
      onDownloadOriginal:
        !elsewhere && config?.raw_documents_enabled && documents[shownView.filename]?.reindexable
          ? downloadViewedOriginal
          : undefined,
      canPreviewOriginal:
        !elsewhere &&
        canPreviewOriginal(
          shownView.filename,
          Boolean(config?.raw_documents_enabled),
          documents[shownView.filename],
        ),
      docked: viewerDocked,
      onToggleDock: roomyEnoughForInspector ? toggleViewerDock : undefined,
      onBack: viewerTrail.back,
      onForward: viewerTrail.forward,
    };
  };

  return (
    <div className={viewerDocked ? 'app-shell app-shell--viewer-docked' : 'app-shell'}>
      {/* First stop for Tab: past the rail and the whole context panel to the question. */}
      <a
        className="app-skip-link"
        href={`#${QUESTION_INPUT_ID}`}
        onClick={(event) => {
          event.preventDefault();
          document.getElementById(QUESTION_INPUT_ID)?.focus();
        }}
      >
        Skip to question
      </a>
      {fileDragActive && (
        <div className="app-drop-overlay" data-testid="app-drop-overlay">
          <p>Drop to upload</p>
        </div>
      )}
      <input
        ref={importInputRef}
        type="file"
        accept=".json,application/json"
        hidden
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) void handleImportFile(file);
        }}
        data-testid="import-conversation-input"
      />
      <input
        ref={restoreInputRef}
        type="file"
        accept=".zip,application/zip"
        hidden
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) void restoreBackup(file);
        }}
        data-testid="restore-backup-input"
      />
      <IconRail
        active={rail}
        onSelect={handleRailSelect}
        theme={theme}
        onToggleTheme={toggleTheme}
        onOpenSettings={openSettings}
        settingsAvailable={configLoaded}
        hidden={hiddenRailPanels}
        badges={railBadges}
        drawer={panelCollapsed}
        drawerOpen={panelDrawerOpen}
      />
      <ContextPanel
        title={PANEL_META[rail].title}
        actionLabel={rail === 'corpus' && readOnly ? 'Refresh' : PANEL_META[rail].actionLabel}
        onAction={handlePanelAction}
        apiStatus={connectionLost && booted ? 'error' : apiStatus}
        chunkTotal={chunkTotal}
        drawer={panelCollapsed}
        drawerOpen={panelDrawerOpen}
        onCloseDrawer={closePanelDrawer}
      >
        <ContextPanelContent
          rail={rail}
          corpusOpened={corpusOpened}
          onDismiss={() => setRail('chat')}
          conversations={{
            conversations,
            activeId: activeConversationId,
            onSwitch: switchConversationFromList,
            onRename: renameConversation,
            onDelete: deleteConversation,
            onDeleteMany: deleteConversations,
            onPin: pinConversation,
            onSetLabels: setLabels,
            onRenameLabel: renameLabel,
            onExportLabel: exportAllConversations,
            onSearch: searchConversations,
            streamingId: pending ? streamingConversationId : null,
            onVisibleOrder: noteListedOrder,
          }}
          trash={{
            version: trashVersion + trashedVersion,
            liveIds: liveConversationIds,
            onRestore: restoreFromTrash,
          }}
          workspaceBar={
            workspacesEnabled
              ? {
                  current: workspace,
                  workspaces,
                  disabled: pending,
                  readOnly,
                  onSwitch: chooseWorkspace,
                  onCreate: createWorkspace,
                  onDelete: deleteWorkspace,
                  defaultAllowed: !keyWorkspaces || keyWorkspaces.includes('default'),
                  canCreate: !keyWorkspaces,
                }
              : null
          }
          activity={
            apiStatus === 'ok'
              ? {
                  workspace,
                  followed: followedUploads,
                  watchEnabled: Boolean(config?.watch_enabled),
                  canScan: !readOnly,
                  onJobsFinished: relistAfterOtherJobs,
                }
              : null
          }
          corpus={{
            filenames: indexedFilenames,
            documents,
            uploads: workspaceUploads,
            onUpload: handleUpload,
            uploadTags,
            onUploadTagsChange: readOnly ? undefined : setUploadTags,
            onDelete: here.deleteDocument,
            maxUploadBytes: config?.max_upload_bytes,
            supportedExtensions: config?.supported_extensions,
            // Only while this conversation's answer streams: an answer in another
            // conversation locked tagging, deleting and uploading for its minute or two.
            disabled: streamingHere,
            browseInputRef: corpusBrowseInputRef,
            onRetryUpload: handleRetryUpload,
            onDismissUpload: handleDismissUpload,
            onCancelUpload: readOnly ? undefined : handleCancelUpload,
            onReindex: config?.raw_documents_enabled && !readOnly ? here.reindex : undefined,
            onRename: config?.raw_documents_enabled && !readOnly ? here.rename : undefined,
            onReindexMany: config?.raw_documents_enabled && !readOnly ? here.reindexMany : undefined,
            onReindexAllStale:
              config?.raw_documents_enabled && !readOnly ? handleReindexAllStale : undefined,
            onSetTags: readOnly ? undefined : here.setTags,
            readOnly,
            onOpenOriginal: config?.raw_documents_enabled ? downloadOriginal : undefined,
            onRead: handleReadDocument,
            onUploadFromUrl: config?.url_ingest_enabled && !readOnly ? handleUploadFromUrl : undefined,
            onAddSitemap: config?.url_ingest_enabled && !readOnly ? handleAddSitemap : undefined,
            onAddArchiveUrl: config?.url_ingest_enabled && !readOnly ? handleAddArchiveUrl : undefined,
            canPreview: !readOnly,
            onSummarize: summarizeDocuments,
            onAskAbout: askAbout,
            summaryMaxDocuments: config?.summary_max_documents,
            onExtract: config?.extraction_enabled ? setExtracting : undefined,
            onOpenLastExtraction:
              config?.extraction_enabled && lastExtraction ? openLastExtraction : undefined,
            onOpenRegisters: config?.registers_enabled ? openRegisters : undefined,
            onRefreshFromUrl: config?.url_ingest_enabled && !readOnly ? here.refresh : undefined,
            onSetRefreshInterval: readOnly ? undefined : here.setRefreshInterval,
            onRestoreVersion:
              config?.document_versions_enabled && !readOnly ? here.restoreVersion : undefined,
            workspace,
            summarizeDisabled,
            findAnswersCiting: answersCitingHere,
            queryLogEnabled: Boolean(config?.query_log_enabled) && !readOnly,
            onOpenAnswer: switchConversationFromList,
          }}
        />
        {/* Kept once opened, hidden while another panel shows: its query and results
            used to be lost on every switch to the corpus or traces and back. */}
        {/* The rail's panels load when first opened (RailPanels). */}
        <RailPanels
          workspace={workspace}
          rail={rail}
          refreshing={railRefreshing}
          searchOpened={searchOpened}
          onDismiss={() => setRail('chat')}
          search={{
            filenames: selectedFilenames,
            tags: selectedTags,
            narrowing: scopePages,
            availableTags,
            onOpenSource: handleOpenSource,
            resetKey: searchResetKey,
            request: searchRequest,
            onAuthFailure: noteAuthFailure,
            onAskAboutPassages: askAboutPassages,
            askDisabled: summarizeDisabled,
            onCollect: collectSearchResults,
          }}
          traces={{
            traces,
            error: tracesError,
            onRetry: loadTraces,
            onSelect: handleSelectTrace,
            answerFilter: traceAnswerFilter,
            onAnswerFilter: setTraceAnswerFilter,
            onExport: readOnly ? undefined : exportTraces,
            exporting: exportingTraces,
            canApplySuggestion: !readOnly,
            feedbackEnabled: Boolean(config?.feedback_enabled),
          }}
          feedback={{
            feedback: feedbackItems,
            error: feedbackError,
            onRetry: loadFeedback,
            onSelectTrace: handleSelectTrace,
          }}
          review={{
            answers: reviewAnswers,
            onOpen: switchConversationFromList,
            sourceChangeOf,
            // Kept in this browser: nothing a read-only key is refused.
            onMarkReviewed: markReviewed,
            onAskAgain: summarizeDisabled ? undefined : askSavedAgain,
          }}
          saved={{
            answers: savedAnswers,
            onOpen: switchConversationFromList,
            onUnsave: unsaveAnswer,
            onSetNote: setTurnNote,
            onAskAgain: summarizeDisabled ? undefined : askSavedAgain,
            sourceChangeOf,
            workspace,
            verdicts: savedVerdicts,
          }}
          collected={{
            quotes,
            basket,
            workspace,
            onOpenPassage: openCollected,
            onRemoveQuote: deleteQuote,
            onRemovePassages: removePassages,
            onClearBasket: emptyBasket,
            onAskAbout: askAboutBasket,
            askDisabled: summarizeDisabled,
            onScopeTo: askAbout,
            focusQuestionKey: basketFocusKey,
          }}
          unanswered={{
            questions: unanswered,
            error: unansweredError,
            onRetry: loadUnanswered,
            onAsk: askUnansweredAgain,
            onSearch: searchForPassages,
            onSelectTrace: handleSelectTrace,
            onAddAnswer: readOnly ? undefined : addMissingAnswer,
            workspace,
          }}
        />
      </ContextPanel>
      <ChatMain
        unreachable={apiStatus === 'error' ? { onRetry: retryBoot } : null}
        conversationKey={activeConversationId ?? 'none'}
        notices={{
          indexProblem,
          failedModels,
          warmingModels,
          servicesDown,
          llmProvider: readiness?.llm_provider,
          missingModel: readiness?.llm_model_missing ?? null,
          notListed,
          updatedTo,
          lostIndexes: apiStatus === 'ok' && !readOnly ? readiness?.lost_indexes : undefined,
          workspacesEnabled,
          onReload: reloadPage,
        }}
        header={{
          onCopyLink: activeConversationId ? copyConversationLink : undefined,
          usageLabel,
          workspace,
          workspaces: workspacesEnabled ? workspaces : undefined,
          onSwitchWorkspace: workspacesEnabled ? chooseWorkspace : undefined,
          workspaceDisabled: pending,
          defaultAllowed: !keyWorkspaces || keyWorkspaces.includes('default'),
          title: activeConversation?.title ?? 'New chat',
          scopeLabel: currentScopeLabel,
          mode,
          onSetMode: setMode,
          hasTurns: turns.length > 0,
          onClear: clear,
          onExport: exportMarkdown,
          disabled: streamingHere,
          onOpenPalette: openPalette,
          inspectorOpen,
          onToggleInspector: toggleInspector,
        }}
        thread={{
          turns,
          pending: streamingHere,
          streamingTurnId: streamingHere ? continuingTurnId : null,
          busy: pending,
          stage: streamingHere ? stage : null,
          stageTiming: streamingHere ? stageTiming : null,
          answeringElsewhere: otherTabAnswers.answering,
          answeringElsewhereTurnIds: otherTabAnswers.unknownTurn ? undefined : otherTabAnswers.turnIds,
          onAskEverywhere: askEverywhere,
          onSearchPassages: searchForPassages,
          onAddAnswer: readOnly ? undefined : addMissingAnswer,
          onToggleSaved: setTurnSaved,
          onCopyLink: copyLink,
          onShareLink: shareAnswer,
          onAskWithin: summarizeDisabled ? undefined : askWithinSources,
          onSchedule: canSchedule ? scheduleQuestion : undefined,
          onReformat: reformatAnswer,
          onContinue: continueAnswer,
          otherProviders,
          onUseVersion: restoreAnswerVersion,
          // Only once the listing is this conversation's workspace's (it switches
          // to it on opening): another's documents would all read "deleted".
          sourceChangeOf:
            conversationWorkspace === null || conversationWorkspace === workspace
              ? sourceChangeOf
              : undefined,
          engineerMode: mode === 'engineer',
          currentModelLabel,
          onRetry: askQuestion,
          onRegenerate: regenerateQuestion,
          onAskFollowup: askQuestion,
          weakSupportBelow: config ? config.rerank_min_score + WEAK_SUPPORT_MARGIN : undefined,
          onEditQuestion: editQuestion,
          feedbackEnabled: config?.feedback_enabled,
          onFeedback: handleFeedback,
          onOpenSource: handleOpenSource,
          onCitationHover: handleCitationHover,
          onCitationLeave: handleCitationLeave,
          documentCount: indexedFilenames.length,
          documentsLoading: !corpusChecked,
          suggestions,
          onSuggest: suggestQuestion,
          onUpload: readOnly ? undefined : startUpload,
          focusTurn,
        }}
        hoveredSource={{ store: hoveredCitationStore }}
        toasts={{
          toasts,
          onDismiss: dismissToast,
          onHold: holdToast,
          onRelease: releaseToast,
        }}
        composer={{
          onSubmit: askQuestion,
          recallQuestion,
          // Typing is fine while the app boots; only sending waits for it.
          disabled: apiStatus === 'unauthorized' || noDocs,
          sendHeld: booting || !readyToAsk || connectionLost || (pending && !streamingHere),
          // The startup wait and a lost connection queue a send (it goes once the
          // server answers again, rather than failing into an error turn); waiting
          // for another conversation's answer to finish doesn't send this one later.
          sendQueueable: (booting || !readyToAsk || connectionLost) && !(pending && !streamingHere),
          hint:
            composerHint ??
            (pending && !streamingHere
              ? streamingElsewhereHint
              : otherTabAnswers.answering && !pending
                ? 'Another tab is answering in this conversation; its answer shows here when it ends.'
                : undefined),
          pending: streamingHere,
          onCancel: cancel,
          scopeLabel: currentScopeLabel,
          indexedFilenames,
          selectedFilenames,
          onSelectedFilenamesChange: setSelectedFilenames,
          availableTags,
          selectedTags,
          pageRange,
          onPageRangeChange: setPageRange,
          uploadedAfter: scope.uploadedAfter,
          onUploadedAfterChange: setUploadedAfter,
          uploadedBefore: scope.uploadedBefore,
          onUploadedBeforeChange: setUploadedBefore,
          workspaceNames: composerWorkspaceNames,
          currentWorkspace: workspace,
          spannedWorkspaces: scopeWorkspaces,
          onSpannedWorkspacesChange: setScopeWorkspaces,
          scopePresets,
          onApplyScopePreset: applyScopePreset,
          onSaveScopePreset: saveCurrentScope,
          onDeleteScopePreset: deleteScopePreset,
          onSelectedTagsChange: setSelectedTags,
          config,
          provider: selectedProvider,
          onProviderChange: changeProvider,
          providerLabel: currentModelLabel ?? selectedProvider,
          draftKey: activeConversationId ?? NEW_CONVERSATION_DRAFT,
          prefill,
          workspace,
        }}
      />
      <AppDialogs
        onChunkError={() => {
          // All of them: the boundary doesn't say whose code is missing, and one left
          // open drew the notice again, its shortcuts held off by a dialog nobody saw.
          closeInspector();
          setPaletteOpen(false);
          setSettingsOpen(false);
          setSourceView(null);
          setShortcutsOpen(false);
          setBatchOpen(false);
          setExtracting(null);
          setRegisters(null);
          setVerifyText(null);
          setSummaryFilenames(null);
          closeShare();
        }}
        inspector={
          inspectorOpen &&
          apiStatus !== 'error' &&
          !viewerDocked && {
            engineerMode: mode === 'engineer',
            tab: inspectorTab,
            onTabChange: setInspectorTab,
            onClose: closeInspector,
            sources: inspectedTurn?.sources ?? NO_SOURCES,
            traceId: inspectedTraceId ?? null,
            traceReady: inspectedTraceReady,
            // A turn of this conversation was traced where it was asked; a trace pinned
            // from the trace browser, in the workspace that lists it.
            traceWorkspace: inspectedTurn ? (conversationWorkspace ?? workspace) : workspace,
            onOpenSource: handleOpenSource,
            overlay: tooNarrowForInspector,
            sourcesEmptyMessage: notFoundSourcesMessage(inspectedTurn),
          }
        }
        palette={paletteOpen && { commands, onClose: () => setPaletteOpen(false) }}
        shortcuts={shortcutsOpen && { commands, onClose: () => setShortcutsOpen(false) }}
        batch={
          batchOpen && {
            filenames: selectedFilenames,
            onClose: () => setBatchOpen(false),
            resumeBatchId: lastBatch,
            onStarted: (id: string | null, startedIn?: string) => {
              if (id) jobStarted('batch', id, startedIn ?? workspace);
              else if (lastBatch) forgetJob('batch', lastBatch);
            },
            onEnded: (id: string) => jobSeen('batch', id),
            workspace,
          }
        }
        extraction={
          extracting && {
            filenames: extracting,
            onClose: () => setExtracting(null),
            resumeId: lastExtraction,
            onStarted: (id: string | null, startedIn?: string) => {
              if (id) jobStarted('extraction', id, startedIn ?? workspace);
              else if (lastExtraction) forgetJob('extraction', lastExtraction);
            },
            onEnded: (id: string) => jobSeen('extraction', id),
            workspace,
            onOpenSource: (filename, chunkId, highlights, where) => {
              setExtractionAway(true);
              handleOpenSource(filename, chunkId, highlights, where);
            },
            hidden: extractionAway && sourceView !== null,
            onKept:
              config?.registers_enabled && !readOnly
                ? (id: string) => {
                    setExtracting(null);
                    setRegisters({ id });
                  }
                : undefined,
          }
        }
        registers={
          registers && {
            openId: registers.id,
            workspace,
            readOnly,
            onClose: () => setRegisters(null),
            onOpenSource: (filename, chunkId, highlights, where) => {
              setExtractionAway(true);
              handleOpenSource(filename, chunkId, highlights, where);
            },
            hidden: extractionAway && sourceView !== null,
          }
        }
        verify={
          verifyText !== null && {
            initialText: verifyText,
            filenames: selectedFilenames,
            onClose: () => setVerifyText(null),
            workspace,
            onOpenSource: (filename, chunkId, quotes) => {
              setVerifyText(null);
              handleOpenSource(filename, chunkId, quotes);
            },
          }
        }
        share={openShareId ? { shareId: openShareId, onClose: closeShare, onImport: importShare } : null}
        summary={
          summaryFilenames && {
            filenames: summaryFilenames,
            onRun: (instruction, pages) => runSummary(summaryFilenames, instruction, pages),
            onClose: () => setSummaryFilenames(null),
            workspace,
          }
        }
        settings={
          settingsOpen &&
          config && {
            config,
            serverVersion,
            readiness,
            showAdmin: fullAccess,
            scheduleFrom,
            keyName,
            keyWorkspaces,
            serverHistory,
            onRestored: followRestoredJobs,
            overrides: advancedOptions,
            onOverridesChange: updateAdvancedOptions,
            onClose: () => {
              setSettingsOpen(false);
              setScheduleFrom(null);
            },
            onSaved: settingsSaved,
            disabled: pending,
            notifyOnAnswer,
            onNotifyOnAnswerChange: changeNotifyOnAnswer,
          }
        }
        viewer={sourceView && viewerProps(sourceView)}
      />
      <SelectionActions
        onAsk={askAboutSelection}
        onSearch={searchForSelection}
        onSave={keepQuote}
        onCheck={setVerifyText}
      />
    </div>
  );
}

export default App;
