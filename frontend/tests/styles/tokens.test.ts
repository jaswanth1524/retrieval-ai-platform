import { globSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

// The theme's small-text colours must stay readable: WCAG AA asks 4.5:1 for body text.
const css = readFileSync(resolve(__dirname, '../../src/styles/tokens.css'), 'utf8');

function block(selector: string): string {
  const start = css.indexOf(selector);
  return css.slice(start, css.indexOf('}', start));
}

function token(theme: string, name: string): string {
  const match = block(theme).match(new RegExp(`--${name}:\\s*([^;]+);`));
  if (!match) throw new Error(`--${name} not found`);
  return match[1].trim();
}

function srgb(value: string): number[] {
  if (value.startsWith('#')) {
    return [1, 3, 5].map((index) => parseInt(value.slice(index, index + 2), 16) / 255);
  }
  const [l, c, h] = value.match(/oklch\(([\d.]+)%\s+([\d.]+)\s+([\d.]+)\)/)!.slice(1).map(Number);
  const [L, a, b] = [l / 100, c * Math.cos((h * Math.PI) / 180), c * Math.sin((h * Math.PI) / 180)];
  const l3 = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m3 = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s3 = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  const linear = [
    4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3,
    -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3,
    -0.0041960863 * l3 - 0.7034186147 * m3 + 1.707614701 * s3,
  ];
  return linear.map((x) => Math.min(1, Math.max(0, x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055)));
}

function luminance(value: string): number {
  const [r, g, b] = srgb(value).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

describe('theme tokens', () => {
  for (const theme of [":root[data-theme='dark']", ":root[data-theme='light']"]) {
    // Every colour used for text, not only the quiet ones: light --accent was 4.2:1 on
    // --sunk before anything checked it.
    for (const text of ['dim', 'muted', 'warn', 'accent', 'bad', 'good', 'data']) {
      it(`--${text} is readable on every surface in ${theme}`, () => {
        for (const surface of ['paper', 'card', 'sunk']) {
          expect(contrast(token(theme, text), token(theme, surface))).toBeGreaterThanOrEqual(4.5);
        }
      });
    }
    it(`--rail-dim is readable on the rail and its panels in ${theme}`, () => {
      for (const surface of ['rail', 'rail-2']) {
        expect(contrast(token(theme, 'rail-dim'), token(theme, surface))).toBeGreaterThanOrEqual(4.5);
      }
    });
  }
});

// The colours above are checked against their surfaces as they are written. Opacity
// thins them out after that: a candidate left out of the answer was at 2.1:1.
describe('opacity', () => {
  const DISABLED = /:disabled|\[aria-disabled='true'\]/;
  // Drawn shapes with no text in them.
  const SHAPES = new Set(['.corpus-panel__bar-fill--waiting', '.skeleton-rows__bar--line']);

  it('never dims text, but for controls that can’t be used (which WCAG leaves out)', () => {
    const files = globSync('src/**/*.css', { cwd: resolve(__dirname, '../..') });
    expect(files.length).toBeGreaterThan(20);
    const dimmed: string[] = [];
    for (const file of files) {
      const rules = readFileSync(resolve(__dirname, '../..', file), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
      for (const [, selectors, body] of rules.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        const opacity = body.match(/(?<![-\w])opacity:\s*([\d.]+)(%?)/);
        const value = opacity ? Number(opacity[1]) / (opacity[2] ? 100 : 1) : 1;
        // 0 is not there at all (a fade's start, a button shown on hover).
        if (value === 0 || value >= 1) continue;
        for (const selector of selectors.split(',').map((each) => each.trim())) {
          if (!DISABLED.test(selector) && !SHAPES.has(selector)) dimmed.push(`${file}: ${selector}`);
        }
      }
    }
    expect(dimmed).toEqual([]);
  });
});
