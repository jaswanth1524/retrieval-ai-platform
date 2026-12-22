import { describe, expect, it } from 'vitest';
import { sectionDiff } from '../../src/utils/textDiff';

describe('sectionDiff', () => {
  it('matches sections by heading and marks what changed, came and went', () => {
    const before = [
      { section: 'Leave', text: 'Ten days a year.' },
      { section: 'Travel', text: 'Economy only.' },
      { section: 'Old', text: 'Gone now.' },
    ];
    const after = [
      { section: 'Leave', text: 'Twelve days a year.' },
      { section: 'Travel', text: 'Economy only.' },
      { section: 'New', text: 'Fresh.' },
    ];
    const diff = sectionDiff(before, after);
    expect(diff.map((item) => [item.section, item.status])).toEqual([
      ['Leave', 'changed'],
      ['Travel', 'same'],
      ['New', 'added'],
      ['Old', 'removed'],
    ]);
    expect(diff[0].parts).toEqual([
      { kind: 'removed', text: 'Ten ' },
      { kind: 'added', text: 'Twelve ' },
      { kind: 'same', text: 'days a year.' },
    ]);
  });

  it('pairs repeated headings in order, and gives up word by word on a huge section', () => {
    const words = (letter: string) => Array.from({ length: 1600 }, (_, n) => `${letter}${n}`).join(' ');
    const diff = sectionDiff(
      [
        { section: 'Page', text: 'one' },
        { section: 'Page', text: words('w') },
      ],
      [
        { section: 'Page', text: 'one' },
        { section: 'Page', text: words('v') },
      ],
    );
    expect(diff.map((item) => item.status)).toEqual(['same', 'changed']);
    expect(diff[1].parts).toBeNull();
  });
});
