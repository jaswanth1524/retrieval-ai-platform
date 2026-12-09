import { useStableHandler } from './useStableHandler';
import type { UseChatResult } from './useChat';
import type { ToastInput } from './useToasts';
import { MAX_CONVERSATIONS } from './chatPersistence';
import { MAX_IMPORT_FILE_BYTES, parseConversationFile } from '../appHelpers';

interface ConversationFileImportOptions {
  importConversation: UseChatResult['importConversation'];
  importConversations: UseChatResult['importConversations'];
  importPreview: UseChatResult['importPreview'];
  pushToast: (toast: ToastInput) => void;
  /** Something was imported: show the conversations. */
  onImported: () => void;
}

/** The "Import conversation" file: one conversation or an "Export all" file, read,
 *  checked against the history's room (offering to make room) and announced. */
export function useConversationFileImport({
  importConversation,
  importConversations,
  importPreview,
  pushToast,
  onImported,
}: ConversationFileImportOptions): (file: File) => Promise<void> {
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
    if (imported) onImported();
  };

  return useStableHandler(async (file: File) => {
    // Read whole and parsed on the main thread: a huge file froze the tab first.
    if (file.size > MAX_IMPORT_FILE_BYTES) {
      pushToast({
        tone: 'warn',
        title: 'That file is too large to import',
        body: `Conversation exports up to ${Math.round(MAX_IMPORT_FILE_BYTES / 1_000_000)} MB can be imported.`,
      });
      return;
    }
    let text: string;
    try {
      text = await file.text();
    } catch {
      // Moved or deleted since it was picked, or a cloud file not downloaded.
      pushToast({ tone: 'warn', title: 'Couldn’t import that file', body: 'It could not be read.' });
      return;
    }
    const parsed = parseConversationFile(text);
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
  });
}
