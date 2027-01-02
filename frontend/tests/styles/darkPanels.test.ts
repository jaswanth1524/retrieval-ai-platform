import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

// The rail and the side panels are dark in both themes; the light theme's text colours
// were taken for its light page, and read at 1.0-3.1:1 on them.
const read = (path: string) =>
  readFileSync(resolve(__dirname, '../../src', path), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const css = read('styles/tokens.css');

interface Rule {
  selector: string;
  body: Record<string, string>;
}
function rules(source: string): Rule[] {
  return [...source.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((match) => ({
    selector: match[1].trim().replace(/\s+/g, ' '),
    body: Object.fromEntries(
      match[2]
        .split(';')
        .map((line) => line.split(/:(.*)/s).map((part) => part.trim()))
        .filter(([name]) => name),
    ),
  }));
}

const LIGHT = ":root[data-theme='light']";
const DARK = ":root[data-theme='dark']";
const tokenRules = rules(css);
const merged = (match: (selector: string) => boolean): Record<string, string> =>
  Object.assign({}, ...tokenRules.filter((rule) => match(rule.selector)).map((rule) => rule.body));
const shared = merged((selector) => selector === ':root');
const light = { ...shared, ...merged((selector) => selector === LIGHT) };
const dark = { ...shared, ...merged((selector) => selector === `:root, ${DARK}`) };
const inPanel = merged(
  (selector) => selector.startsWith(LIGHT) && selector.includes('.context-panel') && selector.includes('.icon-rail'),
);
const pageRule = tokenRules.find(
  (rule) => rule.selector.startsWith(LIGHT) && rule.selector.includes('.conversation-list__search'),
);

/** ``name`` as computed: an alias on :root is resolved there, with the page's values. */
function value(name: string, ...scopes: Record<string, string>[]): string {
  for (const [index, scope] of scopes.entries()) {
    const found = scope[name];
    if (found === undefined) continue;
    const alias = found.match(/^var\((--[\w-]+)\)$/);
    return alias ? value(alias[1], ...scopes.slice(index)) : found;
  }
  throw new Error(`${name} not found`);
}

type Colour = [number, number, number, number];
function colour(text: string): Colour {
  if (text.startsWith('#')) {
    const [r, g, b] = [1, 3, 5].map((index) => parseInt(text.slice(index, index + 2), 16) / 255);
    return [r, g, b, 1];
  }
  const rgba = text.match(/^rgba\((\d+), (\d+), (\d+), ([\d.]+)\)$/);
  if (rgba) return [+rgba[1] / 255, +rgba[2] / 255, +rgba[3] / 255, +rgba[4]];
  const [l, c, h, alpha] = text
    .match(/^oklch\(([\d.]+)%\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.]+))?\)$/)!
    .slice(1)
    .map(Number);
  const [L, a, b] = [l / 100, c * Math.cos((h * Math.PI) / 180), c * Math.sin((h * Math.PI) / 180)];
  const l3 = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m3 = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s3 = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  const [r, g, blue] = [
    4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3,
    -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3,
    -0.0041960863 * l3 - 0.7034186147 * m3 + 1.707614701 * s3,
  ].map((x) => Math.min(1, Math.max(0, x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055)));
  return [r, g, blue, Number.isNaN(alpha) ? 1 : alpha];
}
/** ``top`` painted on ``under`` (opaque). */
const over = (top: Colour, under: Colour): Colour => [
  ...([0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])) as [number, number, number]),
  1,
];
function luminance([r, g, b]: Colour): number {
  const [x, y, z] = [r, g, b].map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * x + 0.7152 * y + 0.0722 * z;
}
function contrast(text: Colour, surface: Colour): number {
  const [hi, lo] = [luminance(over(text, surface)), luminance(surface)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const panelToken = (name: string) => colour(value(name, inPanel, light));
const surfaces: Record<string, Colour> = Object.fromEntries(
  ['--rail', '--rail-2'].flatMap((name) => {
    const base = panelToken(name);
    // Cards, hovered rows and the open one are tints over the panel.
    return [
      [name, base],
      ...['--rail-raised', '--rail-hover', '--rail-active'].map((tint) => [
        `${tint} on ${name}`,
        over(panelToken(tint), base),
      ]),
    ];
  }),
);

describe('light theme: text in the dark side panels', () => {
  for (const text of ['--dim', '--rail-dim', '--rail-text', '--accent', '--good', '--warn', '--bad']) {
    it(`${text} is readable on the panel, its cards and its rows`, () => {
      for (const [name, surface] of Object.entries(surfaces)) {
        // The open conversation's row says nothing in red: its delete confirm has a tint
        // of its own (--rail-hover).
        if (text === '--bad' && name.startsWith('--rail-active')) continue;
        expect(contrast(panelToken(text), surface), name).toBeGreaterThanOrEqual(4.5);
      }
    });
  }

  it('the text on an accent button, and an accent tag, are readable', () => {
    expect(contrast(panelToken('--accent-ink'), panelToken('--accent'))).toBeGreaterThanOrEqual(4.5);
    // The badge's text sits on the warning colour.
    expect(contrast(panelToken('--accent-ink'), panelToken('--warn'))).toBeGreaterThanOrEqual(4.5);
    const tag = over(panelToken('--accent-soft'), surfaces['--rail-raised on --rail-2']);
    expect(contrast(panelToken('--accent'), tag)).toBeGreaterThanOrEqual(4.5);
  });

  it('a name, label or note being typed is readable in its field', () => {
    for (const [file, selector] of [
      ['ConversationList', '.conversation-list__edit'],
      ['UnansweredPanel', '.saved-panel__note-form textarea'],
    ]) {
      const { body } = rules(read(`components/${file}.css`)).find((rule) => rule.selector === selector)!;
      const text = colour(value('it', { it: body.color }, inPanel, light));
      const field = over(colour(value('it', { it: body.background }, inPanel, light)), panelToken('--rail-2'));
      expect(contrast(text, field), selector).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('the picked label is readable', () => {
    const { body } = rules(read('components/ConversationList.css')).find(
      (rule) => rule.selector === ".conversation-list__label[aria-pressed='true']",
    )!;
    const text = colour(value('it', { it: body.color }, inPanel, light));
    expect(contrast(text, panelToken('--rail-2'))).toBeGreaterThanOrEqual(4.5);
  });
});

describe('light theme: light fields inside the dark panels', () => {
  const PANEL_FILES = [
    'ConversationList',
    'CorpusPanel',
    'FeedbackPanel',
    'TracesPanel',
    'SearchPanel',
    'UnansweredPanel',
    'ContextPanel',
    'IconRail',
    'LazyChunkBoundary',
  ];
  const PAGE_TOKENS = ['--dim', '--accent', '--good', '--warn', '--bad', '--accent-ink', '--accent-soft'];

  it('every one of them keeps the page’s text colours', () => {
    const lightOnes = PANEL_FILES.flatMap((file) => rules(read(`components/${file}.css`)))
      .filter((rule) => /var\(--(card|paper)\)/.test(rule.body.background ?? ''))
      .map((rule) => rule.selector);
    expect(lightOnes.length).toBeGreaterThanOrEqual(9);
    const listed = pageRule?.selector.match(/:is\((.*)\)$/)?.[1].split(',').map((part) => part.trim());
    expect(listed?.sort()).toEqual(lightOnes.sort());
  });

  it('and they are readable there', () => {
    const inField = { ...inPanel, ...pageRule?.body };
    for (const name of PAGE_TOKENS) {
      expect(value(name, pageRule?.body ?? {}, light), name).toBe(value(name, light));
      if (name.startsWith('--accent-')) continue;
      for (const surface of ['--paper', '--card']) {
        expect(
          contrast(colour(value(name, pageRule?.body ?? {}, light)), colour(value(surface, inField, light))),
          `${name} on ${surface}`,
        ).toBeGreaterThanOrEqual(4.5);
      }
    }
  });
});

it('the dark theme’s panels take the page’s colours as they are', () => {
  expect(tokenRules.filter((rule) => rule.selector.includes('.context-panel')).map((rule) => rule.selector)).toEqual([
    `${LIGHT} :is(.icon-rail, .context-panel)`,
  ]);
  // The light rule's values are the dark theme's own, so both read alike.
  for (const name of ['--accent', '--accent-ink', '--accent-soft', '--good', '--warn', '--bad']) {
    expect(inPanel[name]).toBe(dark[name]);
  }
});
