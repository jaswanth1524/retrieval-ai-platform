import type { ComponentProps } from 'react';
import ChatHeader from '../ChatHeader';
import ChatThread from '../ChatThread';
import Composer from '../Composer';
import HoveredSourcePreview from '../HoveredSourcePreview';
import ServerNotices from '../ServerNotices';
import ToastRow from '../ToastRow';

interface ChatMainProps {
  /** The API can't be reached: a notice and its Retry replace the conversation. */
  unreachable: { onRetry: () => void } | null;
  /** The open conversation's id (keys the header and thread per conversation). */
  conversationKey: string;
  notices: ComponentProps<typeof ServerNotices>;
  header: ComponentProps<typeof ChatHeader>;
  thread: ComponentProps<typeof ChatThread>;
  hoveredSource: ComponentProps<typeof HoveredSourcePreview>;
  toasts: ComponentProps<typeof ToastRow>;
  composer: ComponentProps<typeof Composer>;
}

/** The page's main column: notices, the conversation and the question box. Moved out
 *  of App.tsx (pass 34). */
function ChatMain({
  unreachable,
  conversationKey,
  notices,
  header,
  thread,
  hoveredSource,
  toasts,
  composer,
}: ChatMainProps) {
  return (
    <main className="app-main">
      {unreachable ? (
        <div className="app-main__unreachable" role="alert">
          <p>
            Cannot reach the DocRAG API &mdash; trying again on its own. Start the API service if
            it isn&rsquo;t running.
          </p>
          <button type="button" onClick={unreachable.onRetry} data-testid="api-retry">
            Retry now
          </button>
        </div>
      ) : (
        <>
          <ServerNotices {...notices} />
          <ChatHeader key={conversationKey} {...header} />
          {/* Per conversation: "a new turn arrived" was judged by the turn count, so
              switching to a conversation of the same length kept the last one's scroll
              position and unpinned state. (Prefixed: ChatHeader, a sibling, is keyed by
              the same id.) */}
          <ChatThread key={`thread-${conversationKey}`} {...thread} />
          <HoveredSourcePreview {...hoveredSource} />
        </>
      )}
      {/* Outside the branch above, at a fixed position among main's children: a toast
          pushed while the API is unreachable used to go nowhere, and the live regions
          remounted (and so were not announced) when it came back. */}
      <ToastRow {...toasts} />
      {!unreachable && <Composer {...composer} />}
    </main>
  );
}

export default ChatMain;
