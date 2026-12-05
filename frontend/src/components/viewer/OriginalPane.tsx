/** The document's original (a PDF) at the cited page, or why it isn't shown. */
export default function OriginalPane({
  filename,
  page,
  original,
}: {
  filename: string;
  page: number;
  original: { url: string | null; error: string | null } | null | undefined;
}) {
  return (
    <div className="document-viewer__pdf" data-testid="viewer-original">
      {original?.error && (
        <p className="document-viewer__error" role="alert">
          {original.error}
        </p>
      )}
      {!original?.error && !original?.url && (
        <p className="document-viewer__loading">Loading the original…</p>
      )}
      {original?.url && (
        <iframe
          className="document-viewer__pdf-frame"
          title={`${filename}, page ${page}`}
          src={`${original.url}#page=${page}`}
          data-testid="viewer-original-frame"
        />
      )}
    </div>
  );
}
