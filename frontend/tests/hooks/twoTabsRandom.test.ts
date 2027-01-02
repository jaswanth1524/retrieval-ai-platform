import { describe, expect, it } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import {
  type ChatStorageV2,
  type Conversation,
  mergeConversations,
  nextEdit,
  parseConversations,
  parseDeleted,
  settleRun,
} from '../../src/hooks/chatPersistence';
import { compactForStorage } from '../../src/hooks/chat/persist';
import { type TabRun, holdCopies, withHeld } from '../../src/hooks/chat/tabMerge';
import { withStoredConversations } from '../../src/hooks/useChatPersistence';
import { mergeRegenerated, withoutRegenerateAttempt } from '../../src/utils/answerVersions';

/* Two and three tabs on one conversation, played with the app's own merging: every tab
   hears of the others' saves late and in its own time (localStorage's events, and the
   IndexedDB announcement it reads the store on), as useChatPersistence does. */

const turn = (id: string, role: ChatTurn['role'], content: string): ChatTurn => ({
  id,
  role,
  content,
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: null,
});

function randomFrom(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296;
  };
}

const copyOf = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

interface Asking {
  question: ChatTurn;
  answerId: string;
  replaces?: string;
  since: number;
}

class Browser {
  now = 1_000_000;
  store: ChatStorageV2 | undefined;
  tabs: Tab[] = [];
}

class Tab {
  runs = new Map<string, TabRun>();
  streaming: Asking | null = null;
  heard: (string | null)[] = []; // a localStorage payload, or null: "the store changed"
  unsaved = false;
  name: string;
  browser: Browser;
  state: ChatStorageV2;
  constructor(name: string, browser: Browser, state: ChatStorageV2) {
    this.name = name;
    this.browser = browser;
    this.state = state;
  }
  get streamingId() {
    return this.streaming ? 'c' : null;
  }
  get chat(): Conversation | undefined {
    return this.state.conversations.find((each) => each.id === 'c');
  }
  change(update: (chat: Conversation) => Conversation) {
    this.state = {
      ...this.state,
      conversations: this.state.conversations.map((each) => (each.id === 'c' ? update(each) : each)),
    };
  }
  tell(message: string | null) {
    for (const tab of this.browser.tabs) if (tab !== this) tab.heard.push(message);
  }
  toLocalStorage(state: ChatStorageV2) {
    const conversations = state.conversations.map((each) => compactForStorage(each, 100));
    this.tell(JSON.stringify({ ...state, conversations }));
  }
  save() {
    this.toLocalStorage(this.state);
    this.unsaved = true;
  }
  toStore(state = this.state) {
    this.browser.store = copyOf(
      this.browser.store
        ? (withStoredConversations(state, this.browser.store, this.streamingId, this.runs) as ChatStorageV2)
        : state,
    );
    this.unsaved = false;
    this.tell(null);
  }
  /** What a tab hidden, or left, mid-answer writes. */
  snapshot() {
    const { streaming } = this;
    if (!streaming) return;
    const run = this.runs.get('c')!;
    const state = {
      ...this.state,
      conversations: this.state.conversations.map((each) => {
        if (each.id !== 'c') return each;
        const turns = streaming.replaces
          ? withoutRegenerateAttempt(each.turns, streaming.answerId, streaming.question.content)
          : each.turns.map((one) => (one.id === streaming.answerId ? { ...one, stopped: true } : one));
        return withHeld({ ...each, turns }, run.held, run);
      }),
    };
    this.toLocalStorage(state);
    this.toStore(state);
  }
  hear() {
    const message = this.heard.shift();
    if (message === undefined) return;
    const payload: unknown = message === null ? copyOf(this.browser.store) : JSON.parse(message);
    const incoming = parseConversations(payload)?.filter((each) => each.turns.length > 0 || message !== null);
    holdCopies(this.runs, this.streamingId, incoming ?? []);
    const before = this.state;
    this.state = mergeConversations(
      before,
      incoming ?? [],
      false,
      parseDeleted(payload),
      this.browser.now,
      this.streamingId,
      this.runs,
    );
    if (this.state !== before && !this.streaming) this.save();
  }
  ask(asking: Omit<Asking, 'since'>) {
    const start = this.chat!;
    const wrote = this.runs.get('c')?.wrote ?? new Set<string>();
    wrote.add(asking.question.id).add(asking.answerId);
    this.runs.set('c', { start, wrote, held: [], endedAt: null });
    this.streaming = { ...asking, since: this.browser.now };
    this.change((chat) => ({
      ...chat,
      turns: [...chat.turns, asking.question],
      updatedAt: nextEdit(chat, this.browser.now),
    }));
  }
  text(content: string) {
    const { answerId } = this.streaming!;
    this.change((chat) => ({
      ...chat,
      turns: chat.turns.some((one) => one.id === answerId)
        ? chat.turns.map((one) => (one.id === answerId ? { ...one, content: one.content + content } : one))
        : [...chat.turns, turn(answerId, 'assistant', content)],
    }));
  }
  end(how: 'done' | 'stopped' | 'failed') {
    const { question, answerId, replaces, since } = this.streaming!;
    const { now } = this.browser;
    if (how === 'done') this.text(' and the rest.');
    this.change((chat) => {
      let { turns } = chat;
      if (replaces) {
        turns =
          how === 'done'
            ? mergeRegenerated(turns, replaces, answerId)
            : withoutRegenerateAttempt(turns, answerId, question.content);
      } else if (how === 'stopped') {
        turns = turns.map((one) => (one.id === answerId ? { ...one, stopped: true } : one));
      } else if (how === 'failed') {
        turns = [...turns, turn(`${answerId}-error`, 'error', 'Something went wrong.')];
        this.runs.get('c')!.wrote.add(`${answerId}-error`);
      }
      return { ...chat, turns, updatedAt: nextEdit(chat, now) };
    });
    this.streaming = null;
    const run = this.runs.get('c')!;
    run.endedAt = now;
    const { held } = run;
    run.held = [];
    this.state = settleRun(this.state, 'c', run, held, since, `kept-${question.id}`, now);
    this.save();
  }
  clear() {
    this.runs.delete('c');
    this.change((chat) => {
      const at = nextEdit(chat, this.browser.now);
      return { ...chat, turns: [], title: 'New chat', updatedAt: at, editedAt: at, clearedAt: at };
    });
    this.save();
  }
  star(id: string) {
    this.change((chat) => ({
      ...chat,
      turns: chat.turns.map((one) => (one.id === id ? { ...one, saved: true } : one)),
      editedAt: nextEdit(chat, this.browser.now),
    }));
    if (!this.streaming) this.save();
  }
}

interface Options {
  /** Every save heard before the next thing happens, as between two tabs on screen;
   *  otherwise in each tab's own time. */
  prompt?: boolean;
  clears?: boolean;
}

interface Played {
  tabs: Tab[];
  browser: Browser;
  /** The questions that must be there: asked, and not in the conversation when a tab
   *  that had heard of them cleared it. */
  asked: string[];
  stars: Set<string>;
  finished: Map<string, string>;
}

function play(seed: number, tabCount: number, startTurns: number, options: Options = {}): Played {
  const random = randomFrom(seed);
  const browser = new Browser();
  const turns = Array.from({ length: startTurns }, (_, index) =>
    turn(`t${index}`, index % 2 ? 'assistant' : 'user', `Turn ${index}`),
  );
  const chat: Conversation = { id: 'c', title: 'Chat', createdAt: 1, updatedAt: 1, turns };
  const state: ChatStorageV2 = { version: 2, activeConversationId: 'c', conversations: [chat] };
  browser.store = copyOf(state);
  browser.tabs = Array.from({ length: tabCount }, (_, index) => new Tab(`tab${index}`, browser, copyOf(state)));
  let asked: string[] = [];
  const stars = new Set<string>();
  const finished = new Map<string, string>();
  let count = 0;
  const step = (tab: Tab, mayAsk: boolean) => {
    browser.now += Math.floor(random() * 40); // several in one millisecond, too
    const pick = random();
    if (pick < 0.35) return tab.hear();
    if (pick < 0.45 && tab.unsaved && !tab.streaming) return tab.toStore();
    if (pick < 0.52) return tab.snapshot();
    if (tab.streaming) {
      if (pick < 0.7) return tab.text('Some text');
      const { question, answerId, replaces } = tab.streaming;
      const how = pick < 0.94 ? 'done' : pick < 0.97 ? 'stopped' : 'failed';
      tab.end(how);
      if (how === 'done' && !replaces) finished.set(question.content, answerId);
      return undefined;
    }
    if (!mayAsk) return undefined;
    if (options.clears && pick > 0.97) {
      const live = browser.tabs.flatMap((each) => (each.streaming ? [each.streaming.question.content] : []));
      asked = asked.filter((question) => live.includes(question));
      for (const question of finished.keys()) finished.delete(question);
      return tab.clear();
    }
    count += 1;
    const id = `${tab.name}-${count}`;
    if (pick < 0.62) {
      const answers = tab.chat!.turns.filter((one, index) => one.role === 'assistant' && index < startTurns);
      const one = answers[Math.floor(random() * answers.length)];
      if (!one || one.previousIds) return undefined;
      stars.add(one.id);
      return tab.star(one.id);
    }
    const last = tab.chat!.turns.at(-1);
    if (!options.clears && pick < 0.7 && last?.role === 'assistant' && !last.previousIds && !last.stopped && startTurns > 0) {
      const before = tab.chat!.turns.at(-2)!;
      tab.ask({ question: turn(`${id}-q`, 'user', before.content), answerId: `${id}-a`, replaces: last.id });
      return undefined;
    }
    asked.push(`Question ${id}`);
    return tab.ask({ question: turn(`${id}-q`, 'user', `Question ${id}`), answerId: `${id}-a` });
  };
  for (let index = 0; index < 60; index += 1) {
    step(browser.tabs[Math.floor(random() * tabCount)], index < 45);
    if (!options.prompt) continue;
    for (const tab of browser.tabs) while (tab.heard.length > 0) tab.hear();
  }
  // Every answer ends, and every tab hears the rest.
  for (const tab of browser.tabs) {
    if (!tab.streaming) continue;
    browser.now += 5;
    const { question, answerId, replaces } = tab.streaming;
    tab.end('done');
    if (!replaces) finished.set(question.content, answerId);
  }
  for (let round = 0; round < 30; round += 1) {
    for (const tab of browser.tabs) {
      while (tab.heard.length > 0) tab.hear();
      if (tab.unsaved) tab.toStore();
    }
  }
  return { tabs: browser.tabs, browser, asked, stars, finished };
}

const questionsOf = (chat: Conversation) =>
  chat.turns.filter((one) => one.role === 'user').map((one) => one.content);

function expectWhole(chat: Conversation, finished: Map<string, string>, label: string) {
  expect(new Set(chat.turns.map((one) => one.id)).size, label).toBe(chat.turns.length);
  for (const [content, answerId] of finished) {
    const at = chat.turns.findIndex((one) => one.id === answerId || one.previousIds?.includes(answerId));
    expect(chat.turns[at]?.content, `${label} ${content}`).toContain('and the rest.');
    expect(chat.turns[at].stopped, label).toBeUndefined();
    expect(chat.turns[at - 1].content, label).toBe(content); // under its own question
  }
}

const copiesIn = ({ tabs, browser }: Played) => [
  ...tabs.map((tab) => tab.chat!),
  browser.store!.conversations[0],
];

describe('tabs asking in one conversation at once', () => {
  for (const tabCount of [2, 3]) {
    for (const startTurns of [0, 6, 130]) {
      const plays = startTurns > 100 ? 60 : 300;
      it(`${tabCount} tabs, from ${startTurns} turns: every question once, every answer whole`, () => {
        for (let seed = 1; seed <= plays * 2; seed += 1) {
          const prompt = seed > plays;
          const played = play(seed, tabCount, startTurns, { prompt });
          const before = Array.from({ length: startTurns / 2 }, (_, index) => `Turn ${index * 2}`);
          for (const chat of copiesIn(played)) {
            const label = `seed ${seed}`;
            expect(questionsOf(chat).sort(), label).toEqual([...before, ...played.asked].sort());
            // What was there before stays first, as it was.
            expect(questionsOf(chat).slice(0, before.length), label).toEqual(before);
            expectWhole(chat, played.finished, label);
            if (!prompt) continue;
            // A star set in one tab while another answers stays.
            for (const id of played.stars) {
              const answer = chat.turns.find((one) => one.id === id || one.previousIds?.includes(id));
              expect(answer?.saved, label).toBe(true);
            }
          }
        }
      }, 60_000);

      it(`${tabCount} tabs, from ${startTurns} turns: cleared stays cleared, but for what was being asked`, () => {
        for (let seed = 1; seed <= plays; seed += 1) {
          const played = play(seed, tabCount, startTurns, { prompt: true, clears: true });
          for (const chat of copiesIn(played)) {
            const own = questionsOf(chat).filter((question) => question.startsWith('Question'));
            expect(own.sort(), `seed ${seed}`).toEqual([...played.asked].sort());
            expectWhole(chat, played.finished, `seed ${seed}`);
          }
        }
      }, 60_000);
    }
  }
});
