import { describe, expect, it } from 'vitest';
import { cleanLabels } from '../../src/hooks/chatPersistence';
import { dateGroup, listedConversations } from '../../src/utils/conversationList';
import type { ConversationSummary } from '../../src/hooks/useChat';

describe('the conversation list', () => {
  const summary = (id: string, extra: Partial<ConversationSummary> = {}): ConversationSummary => ({
    id,
    title: id,
    updatedAt: 0,
    turnCount: 1,
    ...extra,
  });

  it('lists pinned first, and filters by saved answers and workspace', () => {
    const conversations = [
      summary('a'),
      summary('b', { pinned: true }),
      summary('c', { savedCount: 2, workspace: 'legal' }),
    ];
    expect(listedConversations(conversations, 'all', '*').map((c) => c.id)).toEqual(['b', 'a', 'c']);
    expect(listedConversations(conversations, 'saved', '*').map((c) => c.id)).toEqual(['c']);
    expect(listedConversations(conversations, 'all', '').map((c) => c.id)).toEqual(['b', 'a']);
  });

  it('groups by day', () => {
    const now = new Date(2026, 9, 24, 15).getTime();
    expect(dateGroup(new Date(2026, 9, 24, 1).getTime(), now)).toBe('Today');
    expect(dateGroup(new Date(2026, 9, 23, 23).getTime(), now)).toBe('Yesterday');
    expect(dateGroup(new Date(2026, 9, 20).getTime(), now)).toBe('This week');
    expect(dateGroup(new Date(2026, 8, 1).getTime(), now)).toBe('Earlier');
  });
});

describe('labels', () => {
  it('labels are cleaned, capped and filter the list', () => {
    expect(cleanLabels([' HR ', 'hr', 'audit  2026', 7, '', 'a'.repeat(40), 'x', 'y', 'z'])).toEqual([
      'HR',
      'audit 2026',
      'a'.repeat(24),
      'x',
      'y',
    ]);
    const list = [
      { id: '1', title: 'a', updatedAt: 1, turnCount: 1, labels: ['HR'] },
      { id: '2', title: 'b', updatedAt: 2, turnCount: 1 },
    ];
    expect(listedConversations(list, 'all', '*', 'hr').map((c) => c.id)).toEqual(['1']);
    expect(listedConversations(list, 'all', '*').map((c) => c.id)).toEqual(['1', '2']);
  });
});
