import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLeaveGuard } from './hooks/useLeaveGuard';
import { useViewerTrail } from './hooks/useViewerTrail';
import { api, apiErrorMessage, getWorkspace } from './api/client';
import type {
  CitationResponse,
  DocumentChunkResponse,
  LlmProvider,
  PublicConfigResponse,
  QuestionOverrides,
} from './api/types';
import ChatHeader from './components/ChatHeader';
import type { ChatMode } from './components/ChatHeader';
import ChatThread from './components/ChatThread';
import type { FeedbackPayload } from './components/ChatMessage';
import Composer from './components/Composer';
import { NEW_CONVERSATION_DRAFT, pruneDrafts } from './utils/drafts';
import { QUESTION_INPUT_ID } from './utils/id';
import ContextPanel from './components/ContextPanel';
import ConversationList from './components/ConversationList';
import WorkspaceBar from './components/corpus/WorkspaceBar';
import IconRail from './components/IconRail';
import LazyChunkBoundary from './components/LazyChunkBoundary';
import Presence from './components/Presence';
import RailPanels from './components/RailPanels';
import { PanelLoading } from './components/SkeletonRows';
import { loadMarkdown } from './components/markdownLoader';
import type { RailPanel } from './components/IconRail';
import type { InspectorTab } from './components/Inspector';
import SourcePreview from './components/SourcePreview';
import ToastRow from './components/ToastRow';
import type { SearchRequestFromElsewhere } from './components/SearchPanel';
import { clearBasket, quotesToMarkdown, removeFromBasket, removeQuote } from './utils/collected';
import { downloadFile } from './utils/exportChat';
import { recallReading } from './utils/readingMemory';
import { MAX_CONVERSATIONS, MAX_PINNED_CONVERSATIONS } from './hooks/chatPersistence';
import { useChat, type SavedAnswer } from './hooks/useChat';
import { useScopePresets } from './hooks/useScopePresets';
import { useCollected } from './hooks/useCollected';
import { useConversationLifecycle } from './hooks/useConversationLifecycle';
import { useLinks, type SourceView } from './hooks/useLinks';
import { useShares } from './hooks/useShares';
import { turnsFromShare } from './utils/shares';
import { useConversationNavigation } from './hooks/useConversationNavigation';
import { useReviewQueue } from './hooks/useReviewQueue';
import { useSavedAnswerWatch } from './hooks/useSavedAnswerWatch';
import { useSavedVerdicts } from './hooks/useSavedVerdicts';
import { useOtherTabAnswering } from './hooks/useOtherTabAnswering';
import { useStableHandler } from './hooks/useStableHandler';
import { useCommands } from './hooks/useCommands';
import { useServerHealth } from './hooks/useServerHealth';
import ServerNotices from './components/ServerNotices';
import ServerActivity from './components/corpus/ServerActivity';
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
import { useWorkspaces } from './hooks/useWorkspaces';
import { useBackupActions } from './hooks/useBackupActions';
import { useInspectorVisibility } from './hooks/useInspectorVisibility';
import { useCorpus } from './hooks/useCorpus';
import { useResponsiveLayout } from './hooks/useResponsiveLayout';
import { useToasts } from './hooks/useToasts';
import { useWindowFileDrop } from './hooks/useWindowFileDrop';
import { NOTIFY_STORAGE_KEY, useBackgroundNotice } from './hooks/useBackgroundNotice';
import { sourceChange } from './utils/citationFreshness';
import { copyText } from './utils/clipboard';
import { usageTotal } from './utils/deepLink';
import { formatCost } from './utils/cost';
import { withCitationFootnotes } from './utils/exportChat';
import { folderPickNote, pickFolderFiles, unchangedNote, withoutUnchanged } from './utils/folderFiles';
import { initialProvider } from './utils/providers';
import { readStored, writeStored } from './utils/safeStorage';
import {
  acceptedExtensions,
  uploadExtensions,
  DEFAULT_MAX_UPLOAD_BYTES,
  validateUploads,
} from './utils/uploadValidation';
import { readTrash } from './utils/trash';
import { takeHistoryReminder } from './utils/historyBackup';
import { otherUsableProviders } from './utils/providers';
import RecentlyDeleted from './components/RecentlyDeleted';
import SelectionActions from './components/SelectionActions';
import VerifyDialog from './components/VerifyDialog';
import BatchDialog from './components/BatchDialog';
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
  MAX_IMPORT_FILE_BYTES,
  NO_SOURCES,
  PANEL_META,
  notFoundSourcesMessage,
  parseConversationFile,
} from './appHelpers';

// Dialogs and the inspector render only on demand, so they load on demand too: the
// first paint (thread + composer) no longer waits on their code.
// The corpus panel is its own chunk too, but fetched right after the first paint
// (App's effect below), not on first open: the upload shortcut clicks its file input.
const loadCorpusPanel = () => import('./components/CorpusPanel');
const CorpusPanel = lazy(loadCorpusPanel);
const CommandPalette = lazy(() => import('./components/CommandPalette'));
const DocumentViewer = lazy(() => import('./components/DocumentViewer'));
const Inspector = lazy(() => import('./components/Inspector'));
const SettingsModal = lazy(() => import('./components/SettingsModal'));
const SummaryDialog = lazy(() => import('./components/SummaryDialog'));
const ShortcutsDialog = lazy(() => import('./components/ShortcutsDialog'));
const SharedView = lazy(() => import('./components/SharedView'));

// The document viewer docked beside the conversation ("true"), kept per browser.
const VIEWER_DOCK_STORAGE_KEY = 'docrag-viewer-docked';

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
  const { quotes, setQuotes, basket, setBasket, keepQuote, collectPassages } =
    useCollected(pushToast);
  const [notifyOnAnswer, setNotifyOnAnswer] = useState(
    () => readStored(NOTIFY_STORAGE_KEY) === 'true',
  );
  const restoreInputRef = useRef<HTMLInputElement>(null);
  const { tooNarrowForInspector, roomyEnoughForInspector, panelCollapsed } = useResponsiveLayout();
  // The document viewer docked beside the conversation (wide windows, by choice; kept).
  const [viewerDockPreferred, setViewerDockPreferred] = useState(
    () => readStored(VIEWER_DOCK_STORAGE_KEY) === 'true',
  );
  const toggleViewerDock = useStableHandler(() => {
    setViewerDockPreferred((docked) => {
      writeStored(VIEWER_DOCK_STORAGE_KEY, docked ? null : 'true');
      return !docked;
    });
  });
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
  const { hoveredCitation, setHoveredCitation, handleCitationHover, handleCitationLeave } =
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
    trashedVersion,
    allConversationsJson,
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
  const otherTabAnswering = useOtherTabAnswering(
    activeConversationId,
    pending ? (streamingConversationId ?? null) : null,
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
  } = useAppBoot({
    refreshDocuments,
    onConfig: applyConfig,
    beforeListing: (signal) => dropRememberedIfGone(signal),
  });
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
  // Read by the link handler (an effect that outlives one render's handler).
  const chooseWorkspaceRef = useRef(chooseWorkspace);
  chooseWorkspaceRef.current = chooseWorkspace;
  // A named key limited to some workspaces (API_KEYS_FILE) that may not use the one in
  // use (the default, on a first visit) is moved to the first it may: every request
  // there would be refused.
  useEffect(() => {
    if (!workspacesEnabled || !keyWorkspaces || keyWorkspaces.length === 0) return;
    if (keyWorkspaces.includes(workspace || 'default')) return;
    const first = keyWorkspaces[0];
    chooseWorkspaceRef.current(first === 'default' ? '' : first);
  }, [workspacesEnabled, keyWorkspaces, workspace]);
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
      reindexMany: (filenames: string[]) => void handleReindexMany(filenames, workspace),
    }),
    [
      handleDeleteDocument,
      handleSetTags,
      handleRefreshFromUrl,
      handleSetRefreshInterval,
      handleRestoreVersion,
      handleReindex,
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
    chooseWorkspaceRef,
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

  // Files dropped anywhere outside the corpus panel's own dropzone upload directly
  // (that dropzone stages them for review instead).
  // A dropped folder: its documents only (one per name, at most MAX_FOLDER_FILES),
  // with a note of what was left out rather than one rejection per stray file.
  const uploadFolder = useStableHandler(async (files: File[]) => {
    const pick = pickFolderFiles(files, acceptedExtensions(config?.supported_extensions));
    const changed = await withoutUnchanged(pick.files, api.missingDocuments, uploadTags);
    pick.files = changed.files;
    const note = [folderPickNote(pick), unchangedNote(changed.unchanged)].filter(Boolean).join(' ') || null;
    const maxBytes = config?.max_upload_bytes ?? DEFAULT_MAX_UPLOAD_BYTES;
    const { accepted, rejected } = validateUploads(
      pick.files,
      maxBytes,
      acceptedExtensions(config?.supported_extensions),
    );
    if (note || rejected.length > 0) {
      pushToast({
        tone: 'warn',
        title: `${accepted.length} file${accepted.length === 1 ? '' : 's'} from the folder uploading`,
        body: [note, ...rejected.map((item) => item.message)].filter(Boolean).join(' '),
      });
    }
    if (accepted.length > 0) {
      showPanel('corpus');
      void handleUpload(accepted);
    }
  });
  const fileDragActive = useWindowFileDrop(apiReachable && !readOnly, (files) => {
    const { accepted, rejected } = validateUploads(
      files,
      config?.max_upload_bytes ?? DEFAULT_MAX_UPLOAD_BYTES,
      uploadExtensions(config?.supported_extensions),
    );
    if (rejected.length > 0) {
      pushToast({
        tone: 'warn',
        title: `${rejected.length} file${rejected.length === 1 ? '' : 's'} not uploaded`,
        body: rejected.map((item) => item.message).join(' '),
      });
    }
    if (accepted.length > 0) {
      showPanel('corpus');
      void handleUpload(accepted);
    }
  }, uploadFolder);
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
  const healthKey = `${servicesDown.join(',')}|${connectionLost}|${serverVersion ?? ''}`;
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
  const currentModelLabel = config
    ? selectedProvider === 'ollama'
      ? config.llm_model
      : selectedProvider === 'openai_compatible'
        ? config.openai_compatible_model || 'OpenAI-compatible'
        : selectedProvider === 'anthropic'
          ? config.anthropic_model || 'Anthropic'
          : config.openai_model
    : undefined;

  // ...or the passages a search finds for it, without asking the model again.
  const searchForPassages = useStableHandler((question: string) => {
    setSearchRequest({ query: question, id: Date.now() });
    setRail('search');
    if (panelCollapsed) setPanelDrawerOpen(true);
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
    setRail('search');
    if (panelCollapsed) setPanelDrawerOpen(true);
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

  // Now and then, a reminder that the history lives only in this browser (after the
  // full history loaded, once per session at most, and only when there is some to lose).
  const historyReminderCheckedRef = useRef(false);
  useEffect(() => {
    if (!historyReady || historyReminderCheckedRef.current) return;
    historyReminderCheckedRef.current = true;
    const count = conversations.filter((conversation) => conversation.turnCount > 0).length;
    if (!takeHistoryReminder(count)) return;
    pushToast({
      id: 'history-backup',
      tone: 'info',
      title: 'Your chat history is kept only in this browser',
      body: 'Clearing site data or switching devices loses it. Export a copy now and then.',
      action: { label: 'Export all', run: () => exportAllRef.current() },
    });
  }, [historyReady, conversations, pushToast]);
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
    void copyText(withCitationFootnotes(answer.content, answer.sources)).then(done);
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
  } = useScopePresets(workspace, indexedFilenames, corpusChecked && !listingFailed, setScope);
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
      sourceChange(filename, answeredAtMs, documents, corpusChecked && !listingFailed),
    [documents, corpusChecked, listingFailed],
  );
  const [savedVerdicts, noteVerdict] = useSavedVerdicts();
  // A document a saved answer cites uploaded again or deleted: those answers rechecked,
  // and the reader told when some no longer hold.
  useSavedAnswerWatch({
    answers: savedAnswers,
    documents,
    ready: corpusChecked && !listingFailed,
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
        action: { label: 'Open Saved', run: () => setRail('saved') },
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
      searchPassages: () => {
        setRail('search');
        if (panelCollapsed) setPanelDrawerOpen(true);
      },
      browseTraces: () => {
        setRail('traces');
        if (panelCollapsed) setPanelDrawerOpen(true);
      },
      showSavedAnswers: () => {
        setRail('saved');
        if (panelCollapsed) setPanelDrawerOpen(true);
      },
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
      showCollected: () => {
        setRail('collected');
        if (panelCollapsed) setPanelDrawerOpen(true);
      },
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
        summaryFilenames !== null,
      togglePalette: () => setPaletteOpen((prev) => !prev),
      closePalette: () => setPaletteOpen(false),
    },
  );

  // Imports ``items`` from ``file`` and says how it went; ``makeRoom`` removes older
  // conversations (to Recently deleted) so that every one fits.
  const finishImport = (items: Parameters<typeof importConversations>[0], fileName: string, makeRoom: boolean) => {
    const { imported: count, skipped, removed } = importConversations(items, { makeRoom });
    announceImport(count, skipped, removed, fileName);
  };

  const announceImport = (count: number, skipped: number, removed: number, fileName: string) => {
    const imported = count > 0;
    pushToast(
      skipped > 0
        ? {
            tone: 'warn',
            title: `${count} of ${count + skipped} conversations imported`,
            body:
              `History keeps ${MAX_CONVERSATIONS} conversations` +
              (removed > 0 ? `; ${removed} older ones were removed. ` : '. ') +
              'Delete some and import the file again for the rest.',
          }
        : removed > 0
          ? {
              tone: 'good',
              title: `${count} conversations imported`,
              body: `${removed} older conversation${removed === 1 ? ' was' : 's were'} removed to make room.`,
            }
        : imported
          ? {
              tone: 'good',
              title: count === 1 ? 'Conversation imported' : `${count} conversations imported`,
              body: fileName,
            }
          : {
              tone: 'bad',
              title: "Couldn't import that file",
              body: 'Choose a conversation exported as JSON from DocRAG.',
            },
    );
    if (imported) {
      setPinnedTraceId(null);
      setRail('chat');
    }
  };

  const handleImportFile = async (file: File) => {
    // Read whole and parsed on the main thread: a huge file froze the tab first.
    if (file.size > MAX_IMPORT_FILE_BYTES) {
      pushToast({
        tone: 'warn',
        title: 'That file is too large to import',
        body: `Conversation exports up to ${Math.round(MAX_IMPORT_FILE_BYTES / 1_000_000)} MB can be imported.`,
      });
      return;
    }
    const parsed = parseConversationFile(await file.text());
    if (parsed.kind === 'many') {
      const items = parsed.items;
      // Asked first: making room removes conversations (to Recently deleted). A toast
      // with both answers, not the browser's own confirm (unthemed, blocking, and its
      // OK/Cancel said nothing about which was which).
      const { valid, room, recoverable } = importPreview(items);
      if (valid > room) {
        const toRemove = valid - room;
        const kept =
          recoverable >= toRemove
            ? 'they go to Recently deleted'
            : recoverable > 0
              ? `${recoverable} of them go to Recently deleted, the rest are deleted for good`
              : 'Recently deleted is full: they are deleted for good';
        pushToast({
          tone: 'warn',
          sticky: true,
          title: `${valid} conversations, room for ${room}`,
          body:
            `History keeps ${MAX_CONVERSATIONS}. Make room removes up to ${toRemove} of the ` +
            'least recently used (never pinned ones, nor ones with saved answers; ' +
            `${kept}).`,
          action: { label: 'Make room', run: () => finishImport(items, file.name, true) },
          ...(room > 0
            ? { secondary: { label: `Import only ${room}`, run: () => finishImport(items, file.name, false) } }
            : {}),
        });
        return;
      }
      finishImport(items, file.name, false);
      return;
    }
    const one = parsed.kind === 'one' && importConversation(parsed.raw);
    announceImport(one ? 1 : 0, 0, 0, file.name);
  };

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
      if (inWorkspace !== (getWorkspace() ?? '')) chooseWorkspaceRef.current(inWorkspace);
      setSourceView({ filename, chunkId });
      setPanelDrawerOpen(false);
    },
  );
  // Stable: the memoized viewer re-renders only when what it shows changes.
  const collectViewedPassage = useStableHandler((chunk: DocumentChunkResponse) => {
    if (!sourceView) return;
    collectPassages([
      {
        chunkId: chunk.chunk_id,
        filename: sourceView.filename,
        page: chunk.page,
        pageEnd: chunk.page_end ?? null,
        section: chunk.section,
        snippet: chunk.text.replace(/\s+/g, ' ').slice(0, 200),
      },
    ]);
  });
  const [basketFocusKey, setBasketFocusKey] = useState(0);
  const askWithinSources = useStableHandler((sources: CitationResponse[]) => {
    collectPassages(
      sources.map((source) => ({
        chunkId: source.chunk_id,
        filename: source.filename,
        page: source.page,
        pageEnd: source.page_end ?? null,
        section: source.section,
        snippet: (source.text ?? '').replace(/\s+/g, ' ').slice(0, 200),
      })),
    );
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
  const askAboutBasket = useStableHandler((question: string, chunkIds: string[]) => {
    askAboutPassages(question, chunkIds);
  });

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
        badges={reviewCount > 0 ? { review: reviewCount } : undefined}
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
        {rail === 'chat' && (
          <ConversationList
            conversations={conversations}
            activeId={activeConversationId}
            onSwitch={switchConversationFromList}
            onRename={renameConversation}
            onDelete={deleteConversation}
            onDeleteMany={deleteConversations}
            onPin={pinConversation}
            onSetLabels={setLabels}
            onRenameLabel={renameLabel}
            onExportLabel={exportAllConversations}
            onSearch={searchConversations}
            streamingId={pending ? streamingConversationId : null}
            onVisibleOrder={noteListedOrder}
          />
        )}
        {rail === 'chat' && (
          <RecentlyDeleted
            version={trashVersion + trashedVersion}
            liveIds={liveConversationIds}
            onRestore={restoreFromTrash}
          />
        )}
        {rail === 'corpus' && workspacesEnabled && (
          <WorkspaceBar
            current={workspace}
            workspaces={workspaces}
            disabled={pending}
            readOnly={readOnly}
            onSwitch={chooseWorkspace}
            onCreate={createWorkspace}
            onDelete={deleteWorkspace}
            defaultAllowed={!keyWorkspaces || keyWorkspaces.includes('default')}
            canCreate={!keyWorkspaces}
          />
        )}
        {rail === 'corpus' && apiStatus === 'ok' && (
          <ServerActivity
            key={`activity-${workspace}`}
            workspace={workspace}
            followed={followedUploads}
            watchEnabled={Boolean(config?.watch_enabled)}
            canScan={!readOnly}
            onJobsFinished={relistAfterOtherJobs}
          />
        )}
        {/* Its code is fetched after the first paint (loadCorpusPanel); the upload
            shortcut waits for its file input. */}
        <LazyChunkBoundary onDismiss={() => setRail('chat')}>
        <Suspense fallback={<PanelLoading />}>
        {corpusOpened && (
          <div className="app-kept-panel" hidden={rail !== 'corpus'}>
            <CorpusPanel
              // A fresh panel per workspace: a selection, a pending confirm or a bulk
              // action of the previous one can't act on this one's documents.
              key={workspace}
              filenames={indexedFilenames}
              documents={documents}
              uploads={workspaceUploads}
              onUpload={handleUpload}
              uploadTags={uploadTags}
              onUploadTagsChange={readOnly ? undefined : setUploadTags}
              onDelete={here.deleteDocument}
              maxUploadBytes={config?.max_upload_bytes}
              supportedExtensions={config?.supported_extensions}
              // Only while this conversation's answer streams: an answer in another
              // conversation locked tagging, deleting and uploading for its minute or two.
              disabled={streamingHere}
              browseInputRef={corpusBrowseInputRef}
              onRetryUpload={handleRetryUpload}
              onDismissUpload={handleDismissUpload}
              onCancelUpload={readOnly ? undefined : handleCancelUpload}
              onReindex={config?.raw_documents_enabled && !readOnly ? here.reindex : undefined}
              onReindexMany={config?.raw_documents_enabled && !readOnly ? here.reindexMany : undefined}
              onReindexAllStale={
                config?.raw_documents_enabled && !readOnly ? handleReindexAllStale : undefined
              }
              onSetTags={readOnly ? undefined : here.setTags}
              readOnly={readOnly}
              onOpenOriginal={config?.raw_documents_enabled ? downloadOriginal : undefined}
              onRead={handleReadDocument}
              onUploadFromUrl={config?.url_ingest_enabled && !readOnly ? handleUploadFromUrl : undefined}
              onAddSitemap={config?.url_ingest_enabled && !readOnly ? handleAddSitemap : undefined}
              onAddArchiveUrl={config?.url_ingest_enabled && !readOnly ? handleAddArchiveUrl : undefined}
              canPreview={!readOnly}
              onSummarize={summarizeDocuments}
              onAskAbout={askAbout}
              summaryMaxDocuments={config?.summary_max_documents}
              onRefreshFromUrl={config?.url_ingest_enabled && !readOnly ? here.refresh : undefined}
              onSetRefreshInterval={readOnly ? undefined : here.setRefreshInterval}
              onRestoreVersion={
                config?.document_versions_enabled && !readOnly ? here.restoreVersion : undefined
              }
              workspace={workspace}
              summarizeDisabled={summarizeDisabled}
              findAnswersCiting={answersCitingHere}
              queryLogEnabled={Boolean(config?.query_log_enabled) && !readOnly}
              onOpenAnswer={switchConversationFromList}
            />
          </div>
        )}
        </Suspense>
        </LazyChunkBoundary>
        {/* Kept once opened, hidden while another panel shows: its query and results
            used to be lost on every switch to the corpus or traces and back. */}
        {/* The rail's panels load when first opened (RailPanels). */}
        <RailPanels
          rail={rail}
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
            onCollect: (results) =>
              collectPassages(
                results.map((result) => ({
                  chunkId: result.chunk_id,
                  filename: result.filename,
                  page: result.page,
                  pageEnd: result.page_end ?? null,
                  section: result.section,
                  snippet: result.text.replace(/\s+/g, ' ').slice(0, 200),
                })),
              ),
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
            onRemoveQuote: (id) => setQuotes(removeQuote(id)),
            onRemovePassages: (ids) => setBasket(removeFromBasket(ids)),
            onClearBasket: () => setBasket(clearBasket()),
            onAskAbout: askAboutBasket,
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
          }}
        />
      </ContextPanel>
      <main className="app-main">
        {apiStatus === 'error' ? (
          <div className="app-main__unreachable" role="alert">
            <p>
              Cannot reach the DocRAG API &mdash; trying again on its own. Start the API service
              if it isn&rsquo;t running.
            </p>
            <button type="button" onClick={retryBoot} data-testid="api-retry">
              Retry now
            </button>
          </div>
        ) : (
          <>
            <ServerNotices
              indexProblem={indexProblem}
              failedModels={failedModels}
              warmingModels={warmingModels}
              servicesDown={servicesDown}
              llmProvider={readiness?.llm_provider}
              updatedTo={updatedTo}
              workspacesEnabled={workspacesEnabled}
              onReload={reloadPage}
            />
            <ChatHeader
              key={activeConversationId ?? 'none'}
              onCopyLink={activeConversationId ? copyConversationLink : undefined}
              usageLabel={usageLabel}
              workspace={workspace}
              workspaces={workspacesEnabled ? workspaces : undefined}
              onSwitchWorkspace={workspacesEnabled ? chooseWorkspace : undefined}
              title={activeConversation?.title ?? 'New chat'}
              scopeLabel={currentScopeLabel}
              mode={mode}
              onSetMode={setMode}
              hasTurns={turns.length > 0}
              onClear={clear}
              onExport={exportMarkdown}
              disabled={streamingHere}
              onOpenPalette={openPalette}
              inspectorOpen={inspectorOpen}
              onToggleInspector={toggleInspector}
            />
            <ChatThread
              // Per conversation: "a new turn arrived" was judged by the turn count, so
              // switching to a conversation of the same length kept the last one's
              // scroll position and unpinned state.
              // (Prefixed: ChatHeader, a sibling, is keyed by the same id.)
              key={`thread-${activeConversationId ?? 'none'}`}
              turns={turns}
              pending={streamingHere}
              streamingTurnId={streamingHere ? continuingTurnId : null}
              busy={pending}
              stage={streamingHere ? stage : null}
              stageTiming={streamingHere ? stageTiming : null}
              answeringElsewhere={otherTabAnswering}
              onAskEverywhere={askEverywhere}
              onSearchPassages={searchForPassages}
              onToggleSaved={setTurnSaved}
              onCopyLink={copyLink}
              onShareLink={shareAnswer}
              onAskWithin={summarizeDisabled ? undefined : askWithinSources}
              onReformat={reformatAnswer}
              onContinue={continueAnswer}
              otherProviders={otherProviders}
              onUseVersion={restoreAnswerVersion}
              // Only once the listing is this conversation's workspace's (it switches
              // to it on opening): another's documents would all read "deleted".
              sourceChangeOf={
                conversationWorkspace === null || conversationWorkspace === workspace
                  ? sourceChangeOf
                  : undefined
              }
              engineerMode={mode === 'engineer'}
              currentModelLabel={currentModelLabel}
              onRetry={askQuestion}
              onRegenerate={regenerateQuestion}
              onAskFollowup={askQuestion}
              weakSupportBelow={
                config ? config.rerank_min_score + WEAK_SUPPORT_MARGIN : undefined
              }
              onEditQuestion={editQuestion}
              feedbackEnabled={config?.feedback_enabled}
              onFeedback={handleFeedback}
              onOpenSource={handleOpenSource}
              onCitationHover={handleCitationHover}
              onCitationLeave={handleCitationLeave}
              documentCount={indexedFilenames.length}
              documentsLoading={!corpusChecked}
              suggestions={suggestions}
              onSuggest={suggestQuestion}
              onUpload={readOnly ? undefined : startUpload}
              focusTurn={focusTurn}
            />
            {hoveredCitation && <SourcePreview citation={hoveredCitation} />}
          </>
        )}
        {/* Outside the branch above, at a fixed position among main's children: a toast
            pushed while the API is unreachable used to go nowhere, and the live regions
            remounted (and so were not announced) when it came back. */}
        <ToastRow
          toasts={toasts}
          onDismiss={dismissToast}
          onHold={holdToast}
          onRelease={releaseToast}
        />
        {apiStatus !== 'error' && (
          <Composer
            onSubmit={askQuestion}
            recallQuestion={[...turns].reverse().find((turn) => turn.role === 'user' && !turn.task)?.content}
            // Typing is fine while the app boots; only sending waits for it.
            disabled={apiStatus === 'unauthorized' || noDocs}
            sendHeld={booting || connectionLost || (pending && !streamingHere)}
            // The startup wait and a lost connection queue a send (it goes once the
            // server answers again, rather than failing into an error turn); waiting
            // for another conversation's answer to finish doesn't send this one later.
            sendQueueable={(booting || connectionLost) && !(pending && !streamingHere)}
            hint={
              composerHint ??
              (pending && !streamingHere
                ? streamingElsewhereHint
                : otherTabAnswering && !pending
                  ? 'Another tab is answering in this conversation; its answer shows here when it ends.'
                  : undefined)
            }
            pending={streamingHere}
            onCancel={cancel}
            scopeLabel={currentScopeLabel}
            indexedFilenames={indexedFilenames}
            selectedFilenames={selectedFilenames}
            onSelectedFilenamesChange={setSelectedFilenames}
            availableTags={availableTags}
            selectedTags={selectedTags}
            pageRange={pageRange}
            onPageRangeChange={setPageRange}
            uploadedAfter={scope.uploadedAfter}
            onUploadedAfterChange={setUploadedAfter}
            uploadedBefore={scope.uploadedBefore}
            onUploadedBeforeChange={setUploadedBefore}
            workspaceNames={config?.workspaces_enabled && workspaces.length > 0 ? ['', ...workspaces.filter(Boolean)] : undefined}
            currentWorkspace={workspace}
            spannedWorkspaces={scopeWorkspaces}
            onSpannedWorkspacesChange={setScopeWorkspaces}
            scopePresets={scopePresets}
            onApplyScopePreset={applyScopePreset}
            onSaveScopePreset={saveCurrentScope}
            onDeleteScopePreset={deleteScopePreset}
            onSelectedTagsChange={setSelectedTags}
            config={config}
            provider={selectedProvider}
            onProviderChange={changeProvider}
            providerLabel={currentModelLabel ?? selectedProvider}
            draftKey={activeConversationId ?? NEW_CONVERSATION_DRAFT}
            prefill={prefill}
            workspace={workspace}
          />
        )}
      </main>
      <LazyChunkBoundary
        onDismiss={() => {
          closeInspector();
          setPaletteOpen(false);
          setSettingsOpen(false);
          setSourceView(null);
        }}
      >
        <Suspense fallback={null}>
          <Presence when={inspectorOpen && apiStatus !== 'error' && !viewerDocked}>
            {() => (
            <Inspector
              engineerMode={mode === 'engineer'}
              tab={inspectorTab}
              onTabChange={setInspectorTab}
              onClose={closeInspector}
              sources={inspectedTurn?.sources ?? NO_SOURCES}
              traceId={inspectedTraceId ?? null}
              traceReady={inspectedTraceReady}
              onOpenSource={handleOpenSource}
              overlay={tooNarrowForInspector}
              sourcesEmptyMessage={notFoundSourcesMessage(inspectedTurn)}
            />
            )}
          </Presence>
          {/* Presence: each dialog fades out instead of vanishing. */}
          <Presence when={paletteOpen}>
            {() => <CommandPalette commands={commands} onClose={() => setPaletteOpen(false)} />}
          </Presence>
          <Presence when={shortcutsOpen}>
            {() => <ShortcutsDialog commands={commands} onClose={() => setShortcutsOpen(false)} />}
          </Presence>
          <Presence when={batchOpen}>
            {() => <BatchDialog filenames={selectedFilenames} onClose={() => setBatchOpen(false)} />}
          </Presence>
          <Presence when={verifyText !== null}>
            {() => (
              <VerifyDialog
                initialText={verifyText ?? ''}
                filenames={selectedFilenames}
                onClose={() => setVerifyText(null)}
                onOpenSource={(filename, chunkId, quotes) => {
                  setVerifyText(null);
                  handleOpenSource(filename, chunkId, quotes);
                }}
              />
            )}
          </Presence>
          {openShareId && (
            <SharedView
              shareId={openShareId}
              onClose={closeShare}
              onImport={(share) => {
                const { imported } = importConversations([
                  { raw: { turns: turnsFromShare(share) }, title: share.title },
                ]);
                pushToast(
                  imported > 0
                    ? { tone: 'good', title: 'Conversation imported', body: share.title }
                    : {
                        tone: 'warn',
                        title: 'Could not import it',
                        body: 'The history is full: delete a conversation and try again.',
                      },
                );
                return imported > 0;
              }}
            />
          )}
          <Presence when={summaryFilenames}>
            {(filenames) => (
              <SummaryDialog
                filenames={filenames}
                onRun={(instruction, pages) => runSummary(filenames, instruction, pages)}
                onClose={() => setSummaryFilenames(null)}
              />
            )}
          </Presence>
          <Presence when={settingsOpen ? config : null}>
            {(shownConfig) => (
            <SettingsModal
              config={shownConfig}
              serverVersion={serverVersion}
              readiness={readiness}
              showAdmin={access === 'full' || access === 'open'}
              keyName={keyName}
              keyWorkspaces={keyWorkspaces}
              onRestored={(jobs) => {
                // Followed as the backup download's restore is: progress cards in the
                // corpus panel, the listing refreshed as they finish.
                showPanel('corpus');
                void trackJobs(jobs).catch(noteAuthFailure);
              }}
              overrides={advancedOptions}
              onOverridesChange={updateAdvancedOptions}
              onClose={() => setSettingsOpen(false)}
              onSaved={() => {
                pushToast({ tone: 'good', title: 'Settings saved' });
                // A newly entered API key only takes effect on the next request; without
                // this refetch the "API key required" state and empty corpus stayed until
                // a manual reload.
                refreshDocuments().catch((err) => {
                  noteAuthFailure(err);
                });
                // A different key may unlock more (or less), workspaces included.
                void refreshAccess();
                if (workspacesEnabled) void reloadWorkspaces();
              }}
              disabled={pending}
              notifyOnAnswer={notifyOnAnswer}
              onNotifyOnAnswerChange={(value) => {
                setNotifyOnAnswer(value);
                writeStored(NOTIFY_STORAGE_KEY, value ? 'true' : null);
              }}
            />
            )}
          </Presence>
          <Presence when={sourceView}>
            {(shownView) => {
              const elsewhere = shownView.workspace !== undefined;
              return (
            <DocumentViewer
              filename={shownView.filename}
              chunkId={shownView.chunkId}
              resume={shownView.resume}
              highlights={shownView.highlights}
              workspace={shownView.workspace}
              onClose={closeSourceView}
              // A passage read in another workspace (an answer across workspaces): the
              // actions that act in the workspace in use would act on the wrong document.
              onAskAboutPassage={summarizeDisabled || elsewhere ? undefined : askAboutViewedPassage}
              onFindSimilar={elsewhere ? undefined : findSimilarPassages}
              onCopyLink={elsewhere ? undefined : copyPassageLink}
              onGoTo={goToViewedPassage}
              onCollect={elsewhere ? undefined : collectViewedPassage}
              onDownloadOriginal={
                !elsewhere && config?.raw_documents_enabled && documents[shownView.filename]?.reindexable
                  ? downloadViewedOriginal
                  : undefined
              }
              canPreviewOriginal={
                !elsewhere &&
                canPreviewOriginal(
                  shownView.filename,
                  Boolean(config?.raw_documents_enabled),
                  documents[shownView.filename],
                )
              }
              docked={viewerDocked}
              onToggleDock={roomyEnoughForInspector ? toggleViewerDock : undefined}
              onBack={viewerTrail.back}
              onForward={viewerTrail.forward}
            />
              );
            }}
          </Presence>
        </Suspense>
      </LazyChunkBoundary>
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
