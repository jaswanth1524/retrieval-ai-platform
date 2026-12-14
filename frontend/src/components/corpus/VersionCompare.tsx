import { useEffect, useMemo, useState } from 'react';
import { ApiClientError, api, apiErrorMessage } from '../../api/client';
import type { DocumentVersionTextResponse } from '../../api/types';
import { sectionDiff } from '../../utils/textDiff';
import SkeletonRows from '../SkeletonRows';

/** Times a busy parse (429) is waited out before the compare says it failed. */
const MAX_BUSY_RETRIES = 3;

interface VersionCompareProps {
  filename: string;
  /** The earlier version compared with the original indexed now. */
  version: string;
  workspace?: string;
}

/** What changed between an earlier version of a document and the one indexed now,
 *  section by section: removed words struck through, added ones marked. Sections that
 *  didn't change are counted, not shown. */
export default function VersionCompare({ filename, version, workspace }: VersionCompareProps) {
  const [texts, setTexts] = useState<[DocumentVersionTextResponse, DocumentVersionTextResponse] | null>(
    null,
  );
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setTexts(null);
    setError(null);
    // One after the other, each retried while the server's parse slots are busy (a
    // 429; it has two, shared with upload previews): asked at once, the two texts took
    // both slots, and anything else parsing failed the compare.
    const read = async (which: string): Promise<DocumentVersionTextResponse> => {
      for (let attempt = 0; ; attempt += 1) {
        try {
          return await api.getDocumentVersionText(filename, which, controller.signal, workspace);
        } catch (err) {
          if (!(err instanceof ApiClientError) || err.statusCode !== 429 || attempt >= MAX_BUSY_RETRIES) {
            throw err;
          }
          const seconds = Math.min(err.retryAfterSeconds ?? 2, 10);
          await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
          if (controller.signal.aborted) throw err;
        }
      }
    };
    (async () => [await read(version), await read('current')] as const)()
      .then((pair) => setTexts([pair[0], pair[1]]))
      .catch((err) => {
        if (!controller.signal.aborted) setError(apiErrorMessage(err, 'Could not compare the versions.'));
      });
    return () => controller.abort();
  }, [filename, version, workspace]);

  const diff = useMemo(
    () => (texts ? sectionDiff(texts[0].sections, texts[1].sections) : null),
    [texts],
  );

  if (error) return <p role="alert">{error}</p>;
  if (diff === null || texts === null) return <SkeletonRows rows={3} />;
  const changed = diff.filter((item) => item.status !== 'same');
  const unchanged = diff.length - changed.length;
  return (
    <div className="corpus-panel__compare" data-testid="corpus-version-compare">
      <p>
        {changed.length === 0
          ? 'No differences in the text.'
          : `${changed.length} section${changed.length === 1 ? '' : 's'} changed` +
            (unchanged ? `, ${unchanged} the same.` : '.')}
        {(texts[0].truncated || texts[1].truncated) && ' Only the start of a long document is compared.'}
      </p>
      {changed.map((item, index) => (
        <section key={`${item.section}-${index}`}>
          <h4>
            {item.section || 'Untitled section'}
            {item.status !== 'changed' && <span> ({item.status})</span>}
          </h4>
          {item.parts === null ? (
            <p>This section is too long to compare word by word: it was rewritten.</p>
          ) : (
            <p className="corpus-panel__diff" dir="auto">
              {item.parts.map((part, at) =>
                part.kind === 'same' ? (
                  <span key={at}>{part.text}</span>
                ) : part.kind === 'removed' ? (
                  <del key={at}>{part.text}</del>
                ) : (
                  <ins key={at}>{part.text}</ins>
                ),
              )}
            </p>
          )}
        </section>
      ))}
    </div>
  );
}
