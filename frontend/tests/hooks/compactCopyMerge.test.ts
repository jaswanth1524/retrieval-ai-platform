import { beforeEach, describe, expect, it } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import {
  CHAT_STORAGE_FALLBACK_TURNS,
  CHAT_STORAGE_MAX_TURNS,
  type ChatStorageV2,
  type Conversation,
  compactForStorage,
  mergeConversations,
} from '../../src/hooks/chatPersistence';

/** ``pairs`` questions, each with an answer citing one passage (text and a quote). */
function chat(pairs: number, overrides: Partial<Conversation> = {}): Conversation {
  const turns: ChatTurn[] = [];
  for (let index = 0; index < pairs; index += 1) {
    const base = { timestamp: index + 1, timings: null, traceId: null };
    turns.push({ ...base, id: `q${index}`, role: 'user', content: `Question ${index}`, sources: [] });
    turns.push({
      ...base,
      id: `a${index}`,
      role: 'assistant',
      content: `Answer ${index}`,
      sources: [
        {
          source_number: 1,
          filename: 'guide.md',
          page: 1,
          section: 'Intro',
          chunk_id: `c${index}`,
          text: `Passage ${index}`,
          spans: [{ quote: `Passage ${index}`, start: 0, end: 5 }],
        },
      ],
    } as ChatTurn);
  }
  return { id: 'c1', title: 'Long', createdAt: 1, updatedAt: 10, turns, ...overrides };
}

const storage = (conversation: Conversation): ChatStorageV2 => ({
  version: 2,
  activeConversationId: conversation.id,
  conversations: [conversation],
});
const saving = (conversation: Conversation, ...ids: string[]): Conversation => ({
  ...conversation,
  turns: conversation.turns.map((turn) => (ids.includes(turn.id) ? { ...turn, saved: true } : turn)),
});
const withText = (conversation: Conversation) =>
  conversation.turns.filter((turn) => turn.sources[0]?.text).length;
const ids = (conversation: Conversation) => conversation.turns.map((turn) => turn.id);

/** localStorage's copy of ``conversation`` as written, edited later than the full one. */
const compact = (conversation: Conversation, cap = CHAT_STORAGE_MAX_TURNS): Conversation => ({
  ...compactForStorage(conversation, cap),
  editedAt: 50,
});
/** What a load makes of localStorage's copy (this tab's) and IndexedDB's. */
const load = (local: Conversation, stored: Conversation, streaming: string | null = null) =>
  mergeConversations(storage(local), [stored], true, undefined, 60, streaming).conversations[0];
/** What a tab holding ``mine`` makes of the copy another tab wrote to localStorage. */
const hear = (mine: Conversation, theirs: Conversation) =>
  mergeConversations(storage(mine), [theirs], false, undefined, 60).conversations[0];

describe('loading a newer compact copy', () => {
  it('puts back the turns and passage text it dropped, keeping its own edit', () => {
    const full = chat(75);
    const local = { ...compact(full), title: 'Renamed' };
    expect(local.turns).toHaveLength(CHAT_STORAGE_MAX_TURNS);

    const loaded = load(local, full);

    expect(loaded.title).toBe('Renamed');
    expect(ids(loaded)).toEqual(ids(full));
    expect(withText(loaded)).toBe(75);
    expect(loaded.turns[21].sources[0].spans).toHaveLength(1);
  });

  it('puts passage text back in a conversation that was never cut', () => {
    const full = chat(20);
    expect(withText(compact(full))).toBe(3);
    expect(withText(load(compact(full), full))).toBe(20);
  });

  it('keeps an answer unsaved, and a conversation cleared, since the full copy was stored', () => {
    const full = saving(chat(75), 'a3');
    const unsaved = load(compact(chat(75)), full);
    expect(unsaved.turns).toHaveLength(150);
    expect(unsaved.turns.filter((turn) => turn.saved)).toEqual([]);

    expect(load({ ...full, turns: [], editedAt: 50 }, full).turns).toEqual([]);
  });

  it('leaves the conversation being answered alone, and changes nothing when nothing was dropped', () => {
    const full = chat(75);
    const local = compact(full);
    expect(load(local, full, 'c1')).toBe(local);
    const whole = { ...chat(4), editedAt: 50 };
    const held = storage(whole);
    expect(mergeConversations(held, [chat(4)], true, undefined, 60)).toBe(held);
  });
});

describe('a cut copy that also carries saved answers', () => {
  it('keeps the turns between the saved answer and the last ones', () => {
    const mine = saving(chat(75), 'a3');
    const theirs = compact(mine);
    expect(theirs.turns).toHaveLength(CHAT_STORAGE_MAX_TURNS + 2);

    const merged = hear(mine, theirs);

    expect(ids(merged)).toEqual(ids(mine));
    expect(merged.turns.filter((turn) => turn.saved).map((turn) => turn.id)).toEqual(['a3']);
    expect(withText(merged)).toBe(75);
  });

  it('counts a question kept only for the saved answer that opens the last turns', () => {
    // 151 turns: the cut falls between a question and its saved answer.
    const long = chat(76);
    const mine = saving({ ...long, turns: long.turns.slice(0, -1) }, 'a25');
    const theirs = compact(mine);
    expect(theirs.turns).toHaveLength(CHAT_STORAGE_MAX_TURNS + 1);
    expect(ids(theirs).slice(0, 2)).toEqual(['q25', 'a25']);

    expect(ids(hear(mine, theirs))).toEqual(ids(mine));
  });

  it('works for the shorter copy written when storage is full', () => {
    const mine = saving(chat(40), 'a1', 'a5');
    const theirs = compact(mine, CHAT_STORAGE_FALLBACK_TURNS);
    expect(theirs.turns).toHaveLength(CHAT_STORAGE_FALLBACK_TURNS + 4);
    expect(ids(hear(mine, theirs))).toEqual(ids(mine));
  });

  it('takes marks set and taken off in the other tab on the older turns', () => {
    const mine = saving(chat(75), 'a3', 'a8');
    // There: a3 unsaved, a8 given a note, a9 newly saved.
    const other = saving(chat(75), 'a8', 'a9');
    other.turns = other.turns.map((turn) => (turn.id === 'a8' ? { ...turn, note: 'Mine' } : turn));

    const merged = hear(mine, compact(other));

    expect(merged.turns).toHaveLength(150);
    expect(merged.turns.filter((turn) => turn.saved).map((turn) => turn.id)).toEqual(['a8', 'a9']);
    expect(merged.turns.find((turn) => turn.id === 'a8')?.note).toBe('Mine');
  });

  it('takes a whole copy as it is: one that is not cut loses nothing', () => {
    const mine = saving(chat(75), 'a3');
    const theirs = { ...chat(51), editedAt: 50 };
    expect(ids(hear(mine, theirs))).toEqual(ids(theirs));
  });
});

const turn = (id: string): ChatTurn => ({
  id,
  role: 'user',
  content: id,
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: null,
});

describe('a shortened copy and another tab’s full one', () => {
  const chat = (turns: ChatTurn[], updatedAt: number): Conversation => ({
    id: 'c1',
    title: 'Long',
    createdAt: 1,
    updatedAt,
    turns,
  });

  beforeEach(() => {
    localStorage.clear();
  });

  it("puts back the turns this tab's shortened copy dropped, from another tab's full one", () => {
    const all = Array.from({ length: 150 }, (_, index) => turn(`t${index}`));
    const mine = storage(chat(all.slice(-100), 9));

    const merged = mergeConversations(mine, [chat(all, 5)]);

    expect(merged.conversations[0].turns).toHaveLength(150);
    expect(merged.conversations[0].updatedAt).toBe(9);
    // Not while an answer is streaming into it here.
    expect(mergeConversations(mine, [chat(all, 5)], false, undefined, 10, 'c1')).toBe(mine);
  });
});
