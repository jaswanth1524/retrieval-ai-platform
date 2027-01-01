import { describe, expect, it } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { asVersion } from '../../src/utils/answerVersions';
import { formatCost } from '../../src/utils/cost';
import { usageTotal } from '../../src/utils/deepLink';

describe('cost', () => {
  it('formats an estimated cost', () => {
    expect(formatCost(0.1234)).toBe('~$0.12');
    expect(formatCost(0.000213)).toBe('~$0.00021');
    expect(formatCost(0)).toBe('$0');
  });
});

const turn = (id: string, role: ChatTurn['role'], content: string, extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id,
  role,
  content,
  sources: [],
  timestamp: 1_700_000_000_000,
  timings: null,
  traceId: null,
  ...extra,
});

describe('usage', () => {
  it('usage adds up tokens and the cost of priced answers only', () => {
    expect(usageTotal([turn('a', 'assistant', 'x')])).toBeNull();
    expect(
      usageTotal([
        turn('a', 'assistant', 'x', { usage: { prompt: 10, completion: 5, costUsd: 0.01 } }),
        turn('b', 'assistant', 'y', { usage: { prompt: 1, completion: 1 } }),
      ]),
    ).toEqual({ tokens: 17, costUsd: 0.01 });
    expect(usageTotal([turn('b', 'assistant', 'y', { usage: { prompt: 1, completion: 1 } })])).toEqual({ tokens: 2 });
  });
});

function answer(id: string, extra: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id,
    role: 'assistant',
    content: 'Alpha [1].',
    sources: [],
    timings: null,
    traceId: null,
    timestamp: 1,
    ...extra,
  } as ChatTurn;
}

describe('usage totals', () => {
  it('count the answers Regenerate replaced', () => {
    const old = answer('a1', { usage: { prompt: 100, completion: 20, costUsd: 0.01 } });
    const current = answer('a2', {
      usage: { prompt: 50, completion: 10, costUsd: 0.005 },
      versions: [asVersion(old)],
    });
    expect(asVersion(old).usage).toEqual(old.usage);
    expect(usageTotal([current])).toEqual({ tokens: 180, costUsd: 0.015 });
  });
});
