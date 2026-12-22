import { memo } from 'react';
import type { RefObject } from 'react';
import type { DocumentChunkResponse } from '../../api/types';
import { copyText } from '../../utils/clipboard';
import { MAX_QUESTION_CHARS } from '../../utils/limits';
import { pageLabel } from '../../utils/pages';
import MarkedText from '../MarkedText';
import FoundText from './FoundText';

export interface ViewerPassageProps {
  chunk: DocumentChunkResponse;
  filename: string;
  /** The workspace the passage is read in (another than the one in use: a quote saved
   *  from it is that one's). */
  workspace?: string;
  /** Scrolled to (the passage opened at), and its element's ref. */
  anchorRef?: RefObject<HTMLDivElement | null>;
  /** Marked as the cited passage. */
  isTarget: boolean;
  /** Find's current match is in this passage. */
  found: boolean;
  /** Find's matches in its text, and where the current one starts (null: not here). */
  ranges: Array<[number, number]> | undefined;
  current: number | null;
  /** The answer's quotes, marked when this is the cited passage. */
  highlights?: string[];
  /** The question being typed about this passage (null: its ask box is closed). */
  asking: string | null;
  onAskingChange: (question: string | null) => void;
  /** Escape closed the ask box (focus goes back to its button). */
  onAskClosed: () => void;
  copied: boolean;
  onCopied: (copied: boolean) => void;
  onAskAboutPassage?: (question: string, chunkId: string) => void;
  onFindSimilar?: (chunkId: string, label: string) => void;
  onCollect?: (chunk: DocumentChunkResponse) => void;
}

/** One passage of the viewer: where it is from, its actions (ask, copy, basket,
 *  similar), the ask box and its text. */
export default function ViewerPassage({
  chunk,
  filename,
  workspace,
  anchorRef,
  isTarget,
  found,
  ranges,
  current,
  highlights,
  asking,
  onAskingChange,
  onAskClosed,
  copied,
  onCopied,
  onAskAboutPassage,
  onFindSimilar,
  onCollect,
}: ViewerPassageProps) {
  const where = pageLabel(chunk.page, chunk.page_end);
  return (
    <div
      ref={anchorRef}
      className={`document-viewer__chunk${isTarget ? ' document-viewer__chunk--target' : ''}${
        found ? ' document-viewer__chunk--found' : ''
      }`}
      data-chunk-id={chunk.chunk_id}
      data-quote-filename={filename}
      // A passage read in another workspace: a quote saved from it is that one's.
      data-quote-workspace={workspace}
      data-quote-source={`${filename}, ${where}${chunk.section ? `, ${chunk.section}` : ''}`}
      // Focusable from script only: where focus goes when a load button goes.
      tabIndex={-1}
      data-testid="viewer-chunk"
    >
      <div className="document-viewer__chunk-meta mono">
        {where} &middot; {chunk.section}
        {onAskAboutPassage && asking === null && (
          <button
            type="button"
            className="document-viewer__ask"
            onClick={() => onAskingChange('')}
            aria-label={`Ask about this passage (${where})`}
            data-testid="viewer-ask"
          >
            Ask about this
          </button>
        )}
        <button
          type="button"
          className="document-viewer__ask"
          onClick={() =>
            void copyText(
              `${chunk.text.trim()}\n— ${filename}, ${where}` + (chunk.section ? `, ${chunk.section}` : ''),
            ).then(onCopied)
          }
          aria-label={`Copy this passage with where it comes from (${where})`}
          data-testid="viewer-copy-quote"
        >
          {copied ? 'Copied' : 'Copy with citation'}
        </button>
        {onCollect && (
          <button
            type="button"
            className="document-viewer__ask"
            onClick={() => onCollect(chunk)}
            aria-label={`Add this passage to the basket (${where})`}
            data-testid="viewer-collect"
          >
            Add to basket
          </button>
        )}
        {onFindSimilar && (
          <button
            type="button"
            className="document-viewer__ask"
            onClick={() => onFindSimilar(chunk.chunk_id, `${filename} ${where}`)}
            aria-label={`Passages like this one (${where})`}
            data-testid="viewer-similar"
          >
            Similar
          </button>
        )}
      </div>
      {onAskAboutPassage && asking !== null && (
        <form
          className="document-viewer__ask-form"
          onSubmit={(event) => {
            event.preventDefault();
            const question = asking.trim();
            if (!question) return;
            onAskAboutPassage(question, chunk.chunk_id);
            onAskingChange(null);
          }}
        >
          <input
            autoFocus
            value={asking}
            maxLength={MAX_QUESTION_CHARS}
            onChange={(event) => onAskingChange(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Escape') {
                event.stopPropagation();
                onAskClosed();
              }
            }}
            placeholder="Your question about this passage…"
            aria-label="Question about this passage"
            data-testid="viewer-ask-input"
          />
          <button type="submit" disabled={!asking.trim()} data-testid="viewer-ask-submit">
            Ask
          </button>
        </form>
      )}
      <ChunkText text={chunk.text} ranges={ranges} current={current} quotes={isTarget ? highlights : undefined} />
    </div>
  );
}

/** A passage's text: marked where Find matched it, or where the answer quoted it.
 *  Memoized: a keystroke in Find, an ask box opening or a copy redrew every loaded
 *  passage's text (up to 2000 of them). */
const ChunkText = memo(function ChunkText({
  text,
  ranges,
  current,
  quotes,
}: {
  text: string;
  ranges: Array<[number, number]> | undefined;
  current: number | null;
  quotes: string[] | undefined;
}) {
  return (
    <p className="document-viewer__chunk-text" dir="auto">
      {ranges ? (
        <FoundText text={text} ranges={ranges} current={current} />
      ) : quotes?.length ? (
        <MarkedText text={text} quotes={quotes} className="document-viewer__quote" testId="viewer-quote" />
      ) : (
        text
      )}
    </p>
  );
});
