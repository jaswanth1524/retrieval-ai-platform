import type { CitationResponse } from '../../api/types';
import { usePreviewTrigger } from '../../hooks/usePreviewTrigger';
import { pageLabel } from '../../utils/pages';

/** An inline [n] marker: previews its source on hover or focus, opens it on click. */
export default function InlineCitation({
  number,
  source,
  onOpen,
  onHoverStart,
  onHoverEnd,
}: {
  number: number;
  source: CitationResponse;
  onOpen: () => void;
  onHoverStart: () => void;
  onHoverEnd?: () => void;
}) {
  const trigger = usePreviewTrigger({ onOpen, onHoverStart, onHoverEnd });
  return (
    <button
      type="button"
      className="chat-message__cite"
      {...trigger}
      aria-label={`Source ${number}: ${source.filename}, ${pageLabel(source.page, source.page_end).replace('p.', 'page ')}`}
      data-testid="inline-citation"
    >
      {number}
    </button>
  );
}
