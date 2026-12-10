import { useEffect, useMemo, useRef } from 'react';
import { singleKeyShortcutsOn } from '../utils/shortcuts';
import type { ChatMode } from '../components/ChatHeader';
import type { Command } from '../components/CommandPalette';
import { isShortcutModifier } from '../utils/platform';
import type { ConversationSummary } from './chatPersistence';
import { modalDialogOpen } from '../utils/openDialog';

/** What the command list shows: labels that flip, commands that can't run right now. */
export interface CommandState {
  /** An answer is streaming into the open conversation (which can't be cleared). */
  pending: boolean;
  /** /config has answered (Settings needs it). */
  configLoaded: boolean;
  inspectorOpen: boolean;
  mode: ChatMode;
  theme: 'dark' | 'light';
  hasTurns: boolean;
  conversations: ConversationSummary[];
  activeConversationId: string | null;
  /** The read-only key: no backup or restore. */
  readOnly: boolean;
  restoring: boolean;
  exportingBackup: boolean;
  /** The documents the conversation's scope names: one can be summarized, two compared. */
  scopedFilenames?: string[];
  /** An answer is streaming anywhere: a summary would have to wait for it. */
  answerInFlight?: boolean;
  /** Summaries can't be asked at all right now (booting, the key was refused). */
  summarizeDisabled?: boolean;
  /** Indexed documents, offered as "Read:" and "Summarize:" entries. */
  documents?: string[];
  /** The open conversation has a finished answer to copy. */
  hasAnswer?: boolean;
  /** SHARES_ENABLED: the conversation can be shared by link. */
  sharing?: boolean;
}

// Past this many documents the palette lists none of them: two entries each would bury
// the commands, and the corpus panel's filter is the way through a corpus that size.
export const PALETTE_MAX_DOCUMENTS = 300;

// Why a command is greyed out, said beside it.
const NO_TURNS = 'This conversation has no messages yet';
const NO_ANSWER = 'No answer here yet';
const WAIT_FOR_ANSWER = 'Wait for the answer being written';
const NO_SUMMARIES = 'Not available until the server is ready (or with this key)';

/** What the commands do. Read when a command runs, so they needn't be stable. */
export interface CommandActions {
  newConversation: () => void;
  upload: () => void;
  openSettings: () => void;
  toggleInspector: () => void;
  setMode: (mode: ChatMode) => void;
  toggleTheme: () => void;
  exportMarkdown: () => void;
  exportJson: () => void;
  browseTraces: () => void;
  showSavedAnswers: () => void;
  exportSavedAnswers: () => void;
  searchPassages: () => void;
  restoreBackup: () => void;
  downloadBackup: () => void;
  importConversation: () => void;
  clear: () => void;
  switchConversation: (id: string) => void;
  pinConversation: (id: string, pinned: boolean) => void;
  summarize?: (filenames: string[]) => void;
  readDocument?: (filename: string) => void;
  copyLastAnswer?: () => void;
  exportAllConversations?: () => void;
  /** Share the open conversation by link (SHARES_ENABLED). */
  shareConversation?: () => void;
  /** The open conversation as one self-contained HTML page. */
  exportHtml?: () => void;
  printConversation?: () => void;
  /** The next (1) or previous (-1) conversation in the list. */
  cycleConversation?: (step: 1 | -1) => void;
  showShortcuts?: () => void;
  /** Move to the next (1) or previous (-1) answer in the thread. */
  moveBetweenAnswers?: (step: 1 | -1) => void;
  /** Every source the conversation's answers cite, as CSV. */
  exportCitedSources?: () => void;
  /** Ask a list of questions in the background. */
  askBatch?: () => void;
  /** Check a text's sentences against the documents. */
  checkText?: () => void;
  /** The collected quotes and passages panel. */
  showCollected?: () => void;
  /** Regenerate, continue or rate the focused answer, else the latest one. */
  pressAnswerAction?: (action: 'regenerate' | 'continue' | 'up' | 'down') => void;
  /** Open source ``number`` (1-9) of the focused answer, else the latest one. */
  openAnswerSource?: (number: number) => void;
}

interface PaletteControls {
  /** Settings or the document viewer is open: no palette or shortcut on top of it. */
  otherDialogOpen: boolean;
  togglePalette: () => void;
  closePalette: () => void;
}

/** The command palette's list, with every ⌘ shortcut it advertises bound to the same
 *  command — dispatched from the list itself, so what the palette shows and what is
 *  bound can't drift apart. */
export function useCommands(
  state: CommandState,
  actions: CommandActions,
  palette: PaletteControls,
): Command[] {
  const actionsRef = useRef(actions);
  actionsRef.current = actions;
  const paletteRef = useRef(palette);
  paletteRef.current = palette;

  const {
    pending,
    configLoaded,
    inspectorOpen,
    mode,
    theme,
    hasTurns,
    conversations,
    activeConversationId,
    readOnly,
    restoring,
    exportingBackup,
    scopedFilenames,
    answerInFlight = false,
    summarizeDisabled = false,
    documents,
    hasAnswer = false,
    sharing = false,
  } = state;

  const commands = useMemo<Command[]>(() => {
    const run = actionsRef;
    const activeConversation = conversations.find((c) => c.id === activeConversationId);
    return [
      {
        id: 'new-conversation',
        glyph: '＋',
        label: 'New conversation',
        // Not ⌘N: browsers reserve it (new window) and never deliver it to the page.
        shortcut: '⌘⇧O',
        run: () => run.current.newConversation(),
      },
      // Not offered to the read-only key: the server refuses its uploads (403).
      ...(readOnly
        ? []
        : [
            {
              id: 'upload',
              glyph: '↑',
              label: 'Upload a document',
              shortcut: '⌘U',
              run: () => run.current.upload(),
            },
          ]),
      {
        id: 'settings',
        glyph: '⚙',
        label: 'Open settings',
        shortcut: '⌘,',
        run: () => run.current.openSettings(),
        disabled: !configLoaded,
        disabledReason: 'Still connecting to the server',
      },
      {
        id: 'toggle-inspector',
        glyph: '◧',
        label: inspectorOpen ? 'Hide inspector' : 'Show inspector',
        // Not ⌘⇧I or ⌘⌥I: the browsers' developer tools.
        shortcut: '⌘\\',
        run: () => run.current.toggleInspector(),
      },
      {
        id: 'shortcuts',
        glyph: '⌨',
        label: 'Keyboard shortcuts',
        shortcut: '?',
        run: () => run.current.showShortcuts?.(),
      },
      {
        id: 'ask-batch',
        glyph: '☰',
        label: 'Ask a batch of questions',
        disabled: summarizeDisabled,
        disabledReason: NO_SUMMARIES,
        run: () => run.current.askBatch?.(),
      },
      {
        id: 'check-text',
        glyph: '✓',
        label: 'Check text against the documents',
        run: () => run.current.checkText?.(),
      },
      {
        id: 'toggle-mode',
        glyph: '◑',
        label: mode === 'engineer' ? 'Switch to Reader mode' : 'Switch to Engineer mode',
        run: () => run.current.setMode(mode === 'engineer' ? 'reader' : 'engineer'),
      },
      {
        id: 'toggle-theme',
        glyph: theme === 'dark' ? '☀' : '☾',
        label: theme === 'dark' ? 'Use light theme' : 'Use dark theme',
        shortcut: '⌘J',
        run: () => run.current.toggleTheme(),
      },
      {
        id: 'export',
        glyph: '⇩',
        label: 'Export conversation as Markdown',
        run: () => run.current.exportMarkdown(),
        disabled: !hasTurns,
        disabledReason: NO_TURNS,
      },
      {
        id: 'export-html',
        glyph: '⇩',
        label: 'Export conversation as a web page (HTML)',
        run: () => run.current.exportHtml?.(),
        disabled: !hasTurns,
        disabledReason: NO_TURNS,
      },
      {
        id: 'export-json',
        glyph: '⇩',
        label: 'Export conversation as JSON',
        run: () => run.current.exportJson(),
        disabled: !hasTurns,
        disabledReason: NO_TURNS,
      },
      {
        id: 'export-sources',
        glyph: '⇩',
        label: 'Export cited sources (CSV)',
        run: () => run.current.exportCitedSources?.(),
        disabled: !hasAnswer,
        disabledReason: NO_ANSWER,
      },
      {
        id: 'print',
        glyph: '⎙',
        label: 'Print conversation',
        run: () => run.current.printConversation?.(),
        disabled: !hasTurns,
        disabledReason: NO_TURNS,
      },
      ...(sharing
        ? [
            {
              id: 'share-conversation',
              glyph: '↗',
              label: 'Share this conversation by link',
              run: () => run.current.shareConversation?.(),
              disabled: !hasAnswer,
              disabledReason: NO_ANSWER,
            },
          ]
        : []),
      {
        id: 'export-all',
        glyph: '⇩',
        label: 'Export all conversations (JSON)',
        run: () => run.current.exportAllConversations?.(),
        disabled: conversations.every((conversation) => conversation.turnCount === 0),
        disabledReason: 'No conversation has any messages yet',
      },
      {
        id: 'copy-answer',
        glyph: '⧉',
        label: 'Copy the last answer',
        run: () => run.current.copyLastAnswer?.(),
        disabled: !hasAnswer,
        disabledReason: NO_ANSWER,
      },
      ...(scopedFilenames?.length === 1 || scopedFilenames?.length === 2
        ? [
            {
              id: 'summarize-scope',
              glyph: '∑',
              label:
                scopedFilenames.length === 1
                  ? `Summarize ${scopedFilenames[0]}`
                  : `Compare ${scopedFilenames[0]} and ${scopedFilenames[1]}`,
              run: () => run.current.summarize?.(scopedFilenames),
              disabled: answerInFlight || summarizeDisabled,
              disabledReason: summarizeDisabled ? NO_SUMMARIES : WAIT_FOR_ANSWER,
            },
          ]
        : []),
      {
        id: 'search-passages',
        glyph: '⌕',
        label: 'Search passages',
        shortcut: '⌘⇧F',
        run: () => run.current.searchPassages(),
      },
      {
        id: 'traces',
        glyph: '◔',
        label: 'Browse traces',
        run: () => run.current.browseTraces(),
      },
      {
        id: 'saved-answers',
        glyph: '☆',
        label: 'Saved answers',
        run: () => run.current.showSavedAnswers(),
      },
      {
        id: 'export-saved-answers',
        glyph: '↓',
        label: 'Export saved answers (Markdown)',
        run: () => run.current.exportSavedAnswers(),
      },
      ...(readOnly
        ? []
        : [
            {
              id: 'restore-backup',
              glyph: '⇧',
              label: 'Restore documents from a backup (zip)',
              run: () => run.current.restoreBackup(),
              disabled: restoring,
              disabledReason: 'A restore is already running',
            },
            {
              id: 'export-corpus',
              glyph: '⇩',
              // While one downloads, the same command cancels it: the server streams one
              // export at a time, so a stalled one otherwise blocked the next for good.
              label: exportingBackup
                ? 'Cancel the backup download'
                : 'Download a backup of all documents (zip)',
              run: () => run.current.downloadBackup(),
            },
          ]),
      {
        id: 'import-json',
        glyph: '⇧',
        label: 'Import a conversation (JSON export)',
        run: () => run.current.importConversation(),
      },
      ...(activeConversation && hasTurns
        ? [
            {
              id: 'pin-conversation',
              glyph: activeConversation.pinned ? '☆' : '★',
              label: activeConversation.pinned ? 'Unpin this conversation' : 'Pin this conversation',
              run: () =>
                run.current.pinConversation(activeConversation.id, !activeConversation.pinned),
            },
          ]
        : []),
      {
        id: 'clear',
        glyph: '✕',
        label: 'Clear this conversation',
        run: () => run.current.clear(),
        disabled: pending || !hasTurns,
        disabledReason: pending ? WAIT_FOR_ANSWER : NO_TURNS,
      },
      ...(documents && documents.length <= PALETTE_MAX_DOCUMENTS
        ? documents.flatMap((filename) => [
            {
              id: `read-${filename}`,
              glyph: '☰',
              label: `Read: ${filename}`,
              run: () => run.current.readDocument?.(filename),
            },
            {
              id: `summarize-${filename}`,
              glyph: '∑',
              label: `Summarize: ${filename}`,
              run: () => run.current.summarize?.([filename]),
              disabled: answerInFlight || summarizeDisabled,
              disabledReason: summarizeDisabled ? NO_SUMMARIES : WAIT_FOR_ANSWER,
            },
          ])
        : []),
      // Every saved conversation, so the palette doubles as conversation search.
      ...conversations
        .filter((conversation) => conversation.id !== activeConversationId)
        .map((conversation) => ({
          id: `conversation-${conversation.id}`,
          glyph: '☰',
          label: `Open: ${conversation.title}`,
          run: () => run.current.switchConversation(conversation.id),
        })),
    ];
  }, [
    pending,
    configLoaded,
    inspectorOpen,
    mode,
    theme,
    hasTurns,
    conversations,
    activeConversationId,
    readOnly,
    restoring,
    exportingBackup,
    scopedFilenames,
    answerInFlight,
    summarizeDisabled,
    documents,
    hasAnswer,
    sharing,
  ]);

  // Read at keypress time so the listener is registered once.
  const commandsRef = useRef(commands);
  commandsRef.current = commands;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!isShortcutModifier(event) && !event.ctrlKey && !event.metaKey && !event.altKey) {
        plainKey(event);
        return;
      }
      if (!isShortcutModifier(event) || event.altKey) return;
      // A held key repeats: ⌘J flickered the theme, ⌘K opened and closed the palette.
      if (event.repeat) return;
      // Never stack a second dialog over Settings or the document viewer.
      if (paletteRef.current.otherDialogOpen) return;
      const key = shortcutKey(event);
      if (key === 'K' && !event.shiftKey) {
        event.preventDefault();
        paletteRef.current.togglePalette();
        return;
      }
      // Same notation the palette displays ("⌘U", "⌘⇧O").
      const combo = `⌘${event.shiftKey ? '⇧' : ''}${key}`;
      const command = commandsRef.current.find((candidate) => candidate.shortcut === combo);
      if (!command || command.disabled) return;
      event.preventDefault();
      paletteRef.current.closePalette();
      command.run();
    };
    // Keys with no modifier, only while nothing editable has focus (they are text there):
    // ? the shortcut list, ] and [ the next and previous conversation, j and k the next
    // and previous answer, 1-9 a source of the focused answer.
    const plainKey = (event: KeyboardEvent) => {
      if (event.repeat || paletteRef.current.otherDialogOpen) return;
      if (!singleKeyShortcutsOn()) return;
      if (isEditable(event.target)) return;
      if (modalDialogOpen()) return;
      const actions = actionsRef.current;
      if (event.key === '?') {
        event.preventDefault();
        actions.showShortcuts?.();
      } else if (event.key === ']' || event.key === '[') {
        event.preventDefault();
        actions.cycleConversation?.(event.key === ']' ? 1 : -1);
      } else if ((event.key === 'j' || event.key === 'k') && !event.shiftKey) {
        event.preventDefault();
        actions.moveBetweenAnswers?.(event.key === 'j' ? 1 : -1);
      } else if (PANEL_KEYS[event.key] && !event.shiftKey) {
        event.preventDefault();
        if (event.key === 't') actions.browseTraces();
        else if (event.key === 's') actions.showSavedAnswers();
        else actions.showCollected?.();
      } else if (ANSWER_KEYS[event.key] && actions.pressAnswerAction) {
        event.preventDefault();
        actions.pressAnswerAction(ANSWER_KEYS[event.key]);
      } else if (/^[1-9]$/.test(event.key) && actions.openAnswerSource) {
        event.preventDefault();
        actions.openAnswerSource(Number(event.key));
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, []);

  return commands;
}

function isEditable(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable ||
    target.tagName === 'INPUT' ||
    target.tagName === 'TEXTAREA' ||
    target.tagName === 'SELECT'
  );
}

/** Keys that work with no modifier (outside text fields), for the shortcut list. */
const PANEL_KEYS: Record<string, true> = { t: true, s: true, b: true };
const ANSWER_KEYS: Record<string, 'regenerate' | 'continue' | 'up' | 'down'> = {
  r: 'regenerate',
  c: 'continue',
  '+': 'up',
  '=': 'up',
  '-': 'down',
};

export const PLAIN_KEYS: Array<[keys: string, what: string]> = [
  ['/', 'Type a question'],
  ['?', 'This list'],
  [']  [', 'Next / previous conversation'],
  ['j  k', 'Next / previous answer'],
  ['1 – 9', "Open that source of the focused (or latest) answer"],
  ['r', 'Regenerate the focused (or latest) answer'],
  ['c', 'Continue an answer that was cut off'],
  ['+  -', 'Rate the focused (or latest) answer up / down'],
  ['t  s  b', 'Traces / Saved answers / Collected'],
  ['Esc', 'Stop the answer, or close a dialog'],
];

/** The letter a shortcut names: on a Russian, Greek or Hebrew layout Ctrl+K gives "л",
 *  so the physical key (``code``: "KeyK") is read instead of a non-Latin letter. */
export function shortcutKey(event: Pick<KeyboardEvent, 'key' | 'code'>): string {
  if (event.key.length !== 1) return event.key;
  if (event.key.charCodeAt(0) > 127) {
    const physical = /^(?:Key([A-Z])|Digit([0-9]))$/.exec(event.code ?? '');
    if (physical) return physical[1] ?? physical[2];
  }
  return event.key.toUpperCase();
}
