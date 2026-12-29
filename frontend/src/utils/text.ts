/** The first ``limit`` UTF-16 code units of ``text``, never ending inside a surrogate pair.
 *
 * `slice` counts code units, so a cut through an emoji (or any character outside the
 * BMP) left a lone high surrogate: not valid Unicode, and sent to the server as such. */
export function sliceWhole(text: string, limit: number): string {
  if (text.length <= limit) return text;
  const code = text.charCodeAt(limit - 1);
  const end = code >= 0xd800 && code <= 0xdbff ? limit - 1 : limit;
  return text.slice(0, Math.max(end, 0));
}

/** ``value`` as a request body, half an emoji in any of its text (a title kept from
 *  before cuts were whole, a pasted one) sent as "�": the server refuses it otherwise.
 *  ``JSON.stringify`` writes a whole pair as itself and only a lone half as ``\ud83d``. */
export function toJson(value: unknown): string {
  return JSON.stringify(value).replace(/\\\\|\\ud[89a-f][0-9a-f]{2}/g, (found) =>
    found === '\\\\' ? found : '\ufffd',
  );
}
