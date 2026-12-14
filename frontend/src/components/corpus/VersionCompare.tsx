import { useEffect, useMemo, useState } from 'react';
import { api, apiErrorMessage } from '../../api/client';
import type { DocumentVersionTextResponse } from '../../api/types';
import { sectionDiff } from '../../utils/textDiff';
import SkeletonRows from '../SkeletonRows';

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
    Promise.all([
      api.getDocumentVersionText(filename, version, controller.signal, workspace),
      api.getDocumentVersionText(filename, 'current', controller.signal, workspace),
    ])
      .then((pair) => setTexts(pair))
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
