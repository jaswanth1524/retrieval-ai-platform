import { useState } from 'react';
import { parseUploadTags } from '../../utils/tags';
import { readZipOptions, writeZipOptions, type ZipOptions } from '../../utils/zipOptions';

/** The tags given to new uploads, typed as a comma-separated list; applied on blur or
 *  Enter, so a half-typed tag isn't sent with a drop made meanwhile. */
export function UploadTagsField({ tags, onChange }: { tags: string[]; onChange: (tags: string[]) => void }) {
  const [text, setText] = useState(tags.join(', '));
  const commit = () => {
    const parsed = parseUploadTags(text);
    setText(parsed.join(', '));
    onChange(parsed);
  };
  return (
    <label className="corpus-panel__upload-tags">
      <span>Tag uploads</span>
      <input
        value={text}
        onChange={(event) => setText(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === 'Enter') {
            event.preventDefault();
            commit();
          }
        }}
        placeholder="hr, policy"
        title="Tags given to each document uploaded or added from a URL (replacing its tags)"
        data-testid="upload-tags"
      />
    </label>
  );
}

/** How zips are uploaded (remembered in this browser): by path, and in the background. */
export function ZipOptionsField() {
  const [options, setOptions] = useState(readZipOptions);
  const change = (next: ZipOptions) => {
    setOptions(next);
    writeZipOptions(next);
  };
  return (
    <div className="corpus-panel__zip-options" role="group" aria-label="Zip uploads">
      <label title="Name each document by its folder path inside the zip (reports/2024/q1.pdf), so same-named files in different folders all come in">
        <input
          type="checkbox"
          checked={options.keepPaths}
          onChange={(event) => change({ ...options, keepPaths: event.target.checked })}
          data-testid="zip-keep-paths"
        />{' '}
        Zips: keep folder names
      </label>
      <label title="Queue every document in a zip as the indexing queue frees, instead of the first batch">
        <input
          type="checkbox"
          checked={options.background}
          onChange={(event) => change({ ...options, background: event.target.checked })}
          data-testid="zip-background"
        />{' '}
        Zips: import in the background
      </label>
    </div>
  );
}
