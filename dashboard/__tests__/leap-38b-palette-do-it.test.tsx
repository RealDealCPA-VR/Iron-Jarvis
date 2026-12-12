/**
 * Next leaps 38-b (R4.41): Ctrl K does a simple request in the box.
 *
 * What must hold:
 *  - "Do it here" appears under "Ask Iron Jarvis" ONLY when the daemon says
 *    the words read as a change, only for exactly those words (an answer
 *    about older words never shows), never with the device's Auto tools off;
 *    a question gets the ask row alone;
 *  - the press keeps the box open and runs ONE stream turn there with the
 *    page as it is now; the change card and its Undo render in the box, the
 *    page is never left;
 *  - a reply with no card shows its first lines and "Continue in Chat",
 *    which opens the day's chat;
 *  - every press of a day goes to ONE "From search" chat on this device; a
 *    new day starts a new one; a save that meets a newer save reads again
 *    and keeps both;
 *  - Local only: a new chat starts as a new chat would; a kept Local only
 *    chat keeps every press on this PC; when a new chat would start Local
 *    only and the kept one is not, the press starts a new chat;
 *  - closing the box while the press works never stops it: the next Ctrl K
 *    shows it again; a finished press is put away with the box;
 *  - a question card waiting is never left unseen: no door closes the box
 *    while it waits (a click outside, an early Esc, Ctrl K), and one that
 *    arrives while the box is closed opens it again.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const routerMock = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => routerMock, usePathname: () => "/schedules" }));

const H = vi.hoisted(() => ({
  gets: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  puts: [] as { path: string; body: Record<string, unknown> }[],
  settings: {} as Record<string, unknown>,
  threads: {} as Record<string, Record<string, unknown>>,
  /** The daemon's answer per words. */
  change: new Set<string>(),
  /** Words whose answer waits until released. */
  held: new Map<string, () => void>(),
  /** PUTs to these chats answer 409 once. */
  conflictOnce: new Set<string>(),
  newId: "th_search_1",
}));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    API_BASE: "",
    ijToken: () => "",
    get: async (path: string) => {
      H.gets.push(path);
      if (path.startsWith("/chat/reads-as-change?q=")) {
        const q = decodeURIComponent(path.slice("/chat/reads-as-change?q=".length));
        const hold = H.held.get(q);
        if (hold) await new Promise<void>((r) => H.held.set(q, r));
        return { change: H.change.has(q) };
      }
      if (path.startsWith("/config/changes/")) return { action_id: "act_1", undone: false };
      if (path === "/settings") return { settings: H.settings };
      if (path.startsWith("/chat/threads/")) {
        const kept = H.threads[decodeURIComponent(path.slice(14))];
        if (kept) return kept;
        throw new ApiError("not found", 404);
      }
      return {};
    },
    post: async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      return { output: "undone" };
    },
    put: async (path: string, body: Record<string, unknown>) => {
      H.puts.push({ path, body });
      const id = decodeURIComponent(path.slice(14));
      if (H.conflictOnce.has(id)) {
        H.conflictOnce.delete(id);
        throw new ApiError("updated from another window", 409);
      }
      const real = id === "new" ? H.newId : id;
      H.threads[real] = {
        ...(H.threads[real] ?? { title: body.title, setup: body.setup ?? {}, surface: "chat", owner: "user" }),
        messages: body.messages,
        updated_at: `2026-12-11T10:00:0${H.puts.length % 10}`,
      };
      return { id: real };
    },
  };
});

const S = vi.hoisted(() => ({
  bodies: [] as Record<string, unknown>[],
  result: { reply: "Done." } as Record<string, unknown>,
  /** When set, run waits until released. */
  gate: null as null | { release: () => void },
  approval: null as null | Record<string, unknown>,
  aborted: 0,
  /** Each mounted stream re-renders on these (a card arriving later). */
  renders: new Set<() => void>(),
}));
vi.mock("@/lib/useChatStream", async () => {
  const React = await import("react");
  return {
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  StreamError: class StreamError extends Error {
    partial = "";
  },
  useChatStream: () => {
    const [, force] = React.useReducer((x: number) => x + 1, 0);
    React.useEffect(() => {
      S.renders.add(force);
      return () => {
        S.renders.delete(force);
      };
    }, []);
    return {
    streaming: false,
    text: "",
    tools: [],
    approval: S.approval,
    run: async (body: Record<string, unknown>) => {
      S.bodies.push(body);
      if (S.gate) await new Promise<void>((r) => (S.gate = { release: r }));
      return S.result;
    },
    abort: () => {
      S.aborted += 1;
    },
  };
  },
  };
});

/** A question card arrives (or goes) on the running stream. */
async function setApproval(a: null | Record<string, unknown>) {
  await act(async () => {
    S.approval = a;
    for (const f of [...S.renders]) f();
  });
}
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));
vi.mock("framer-motion", async () => {
  const { createElement, Fragment } = await import("react");
  const MOTION_ONLY = new Set(["initial", "animate", "exit", "transition", "variants", "layout", "layoutId"]);
  const tagFor = (tag: string) => (props: Record<string, unknown>) => {
    const rest: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(props)) if (!MOTION_ONLY.has(k)) rest[k] = v;
    return createElement(tag, rest);
  };
  // One component per tag (a new one per read would remount the box on every
  // render, which real framer-motion never does).
  const made = new Map<string, unknown>();
  const motion = new Proxy({} as Record<string, unknown>, {
    get: (_t, tag) => {
      const k = String(tag);
      if (!made.has(k)) made.set(k, tagFor(k));
      return made.get(k);
    },
  });
  return {
    m: motion,
    motion,
    AnimatePresence: ({ children }: { children?: unknown }) => createElement(Fragment, null, children as never),
  };
});

import { CommandPalette } from "@/components/CommandPalette";
import {
  CONTINUE_IN_CHAT_WORDS,
  DO_IT_HERE_WORDS,
  DO_MAX_CHARS,
  FROM_SEARCH_KEY,
  FROM_SEARCH_TITLE,
  dayKey,
  firstLines,
  mergeTurn,
  pickFromSearch,
} from "@/lib/paletteDo";
import { BESIDE_AUTO_TOOLS_KEY } from "@/lib/chatBeside";
import { LOCAL_ONLY_KEY } from "@/lib/localOnly";
import { RECORD_KEY_PREFIXES, __resetRecordChanged, useRecordChanged } from "@/lib/recordChanged";

const DASH = join(__dirname, "..");
// CI's Windows runners check out with CRLF: normalise at the reader.
const read = (p: string) => readFileSync(join(DASH, p), "utf-8").replace(/\r\n/g, "\n");

const CARD = {
  kind: "change",
  title: "Setting changed",
  key: "device.theme",
  label: "Theme",
  old: "Dark",
  new: "Light",
  change_id: "rec_1",
};

function Page() {
  return (
    <div id="main-content">
      <h1>Schedules</h1>
      <p>Monday backup | Every Monday at 9:00 | On</p>
      <input aria-label="name" defaultValue="TYPED-IN-A-BOX" />
    </div>
  );
}

/** A page that lists schedules reads them again on this. */
function SchedulesListener({ onHit }: { onHit: () => void }) {
  useRecordChanged(RECORD_KEY_PREFIXES.schedules, onHit);
  return null;
}

const box = () => screen.getByRole("combobox") as HTMLInputElement;

async function open() {
  await act(async () => {
    window.dispatchEvent(new Event("ij:open-palette"));
  });
}

async function type(words: string) {
  fireEvent.change(box(), { target: { value: words } });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 260));
  });
}

const doRow = () => screen.queryByText(DO_IT_HERE_WORDS);

async function press() {
  fireEvent.click(doRow()!);
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

async function escape() {
  await act(async () => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
  });
}

// H-19 (the retry-only red test, Release run 48787144254): the box loads the
// press's code only when pressed (`next/dynamic`, pinned below), so the FIRST
// press of this file also compiled and loaded PaletteDoIt and its graph
// (ConfigCards, Markdown, PaneAsk) inside the first `waitFor` for the card,
// whose budget is 1 s. Here that press took 883 ms against 332 ms for the
// next one; on a slower runner it ran out. The module is loaded once before
// any test, so every `waitFor` waits only for the thing it asserts.
beforeAll(async () => {
  await import("@/components/PaletteDoIt");
});

beforeEach(() => {
  window.localStorage.clear();
  __resetRecordChanged();
  H.gets = [];
  H.posts = [];
  H.puts = [];
  H.settings = {};
  H.threads = {};
  H.change = new Set(["turn on dark mode", "pause the backup schedule"]);
  H.held = new Map();
  H.conflictOnce = new Set();
  H.newId = "th_search_1";
  S.bodies = [];
  S.result = { reply: "Done." };
  S.gate = null;
  S.approval = null;
  S.aborted = 0;
  routerMock.push.mockReset();
  window.history.pushState({}, "", "/schedules");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.history.pushState({}, "", "/");
});

describe("the row", () => {
  it("appears under the ask row only for words that read as a change", async () => {
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    expect(H.gets).toContain("/chat/reads-as-change?q=turn%20on%20dark%20mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    const options = screen.getAllByRole("option");
    const ask = options.findIndex((o) => o.textContent?.includes("Ask Iron Jarvis"));
    const doAt = options.findIndex((o) => o.textContent?.includes(DO_IT_HERE_WORDS));
    expect(ask).toBeGreaterThanOrEqual(0);
    expect(doAt).toBe(ask + 1);
    expect(doAt).toBe(options.length - 1);
    // A question: the ask row alone.
    await type("what is my theme?");
    expect(H.gets).toContain("/chat/reads-as-change?q=what%20is%20my%20theme%3F");
    expect(doRow()).toBeNull();
    expect(screen.getByText(/Ask Iron Jarvis/)).toBeInTheDocument();
  });

  it("a yes for the words before is gone the moment the words change", async () => {
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    // New words, their own answer not in yet: no row on the old yes.
    fireEvent.change(box(), { target: { value: "turn on dark mode now" } });
    expect(doRow()).toBeNull();
  });

  it("a late answer about older words never changes the row", async () => {
    H.held.set("turn on dark mode", () => {});
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    // The box now holds other words, and their yes is in.
    await type("pause the backup schedule");
    await waitFor(() => expect(doRow()).not.toBeNull());
    // The older words' answer arrives last.
    await act(async () => {
      H.held.get("turn on dark mode")?.();
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(doRow()).not.toBeNull();
  });

  it("is never offered with the device's Auto tools off, nor for words too short or too long", async () => {
    window.localStorage.setItem(BESIDE_AUTO_TOOLS_KEY, "0");
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    expect(H.gets.some((g) => g.startsWith("/chat/reads-as-change"))).toBe(false);
    expect(doRow()).toBeNull();
    window.localStorage.removeItem(BESIDE_AUTO_TOOLS_KEY);
    const long = "turn on dark mode ".repeat(20);
    H.change.add(long.trim());
    await type(long);
    expect(H.gets.some((g) => g.startsWith("/chat/reads-as-change"))).toBe(false);
    await type("on");
    expect(H.gets.some((g) => g.startsWith("/chat/reads-as-change"))).toBe(false);
  });

  it("the box's bound is the daemon's", () => {
    const py = readFileSync(join(DASH, "..", "src", "iron_jarvis", "daemon", "chat_turn.py"), "utf-8");
    const m = py.match(/^READS_AS_CHANGE_CHARS = (\d+)$/m);
    expect(m).not.toBeNull();
    expect(Number(m![1])).toBe(DO_MAX_CHARS);
  });
});

describe("the press", () => {
  it("runs one turn in the box with the page; the card and its Undo stay there", async () => {
    S.result = { reply: "Dark mode is on.", configCards: [CARD] };
    render(
      <>
        <Page />
        <CommandPalette />
      </>,
    );
    await open();
    await type("turn on dark mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await waitFor(() => expect(screen.getByTestId("config-cards")).toBeInTheDocument());
    // In the box: the dialog holds the card and its Undo.
    const dialog = screen.getByRole("dialog");
    expect(dialog.contains(screen.getByTestId("config-cards"))).toBe(true);
    expect(dialog.contains(screen.getByText("Undo"))).toBe(true);
    expect(routerMock.push).not.toHaveBeenCalled();
    expect(S.bodies).toHaveLength(1);
    const body = S.bodies[0];
    expect(body.messages).toEqual([{ role: "user", content: "turn on dark mode" }]);
    const page = body.page_context as { path: string; text: string };
    expect(page.path).toBe("/schedules");
    expect(page.text).toContain("Monday backup");
    expect(page.text).not.toContain("TYPED-IN-A-BOX");
    expect(body.auto_tools).toBe(true);
    expect(typeof body.turn_id).toBe("string");
    // Its chat: "From search", the turn named into it once saved.
    const created = H.puts.find((p) => p.path === "/chat/threads/new");
    expect(created?.body.title).toBe(FROM_SEARCH_TITLE);
    await waitFor(() =>
      expect(H.posts.some((p) => p.path === `/chat/turns/${body.turn_id}/thread`)).toBe(true),
    );
    // Undo, pressed in the box, reverses it there.
    fireEvent.click(screen.getByText("Undo"));
    await waitFor(() => expect(H.posts.some((p) => p.path.includes("undo"))).toBe(true));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    // No way onward needed: the card is the answer.
    expect(screen.queryByText(CONTINUE_IN_CHAT_WORDS)).toBeNull();
  });

  it("the press reads the device's Auto tools itself: turned off after the row showed, the turn has none (H-19)", async () => {
    // MUTATION (red): send `autoTools: true` from PaletteDoIt's start()
    // -> the turn goes with auto_tools on. The row's own check cannot stop
    // it: the row was offered while Auto tools was on.
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    window.localStorage.setItem(BESIDE_AUTO_TOOLS_KEY, "0");
    await press();
    await waitFor(() => expect(S.bodies).toHaveLength(1));
    // Off is sent as no `auto_tools` at all (lib/chatBeside), never true.
    expect(S.bodies[0].auto_tools).toBeUndefined();
  });

  it("a change to a listed record makes the page behind read it again, and again on Undo", async () => {
    const reread = vi.fn();
    S.result = {
      reply: "Paused.",
      configCards: [{ ...CARD, title: "Schedule paused", key: "schedule.backup", label: "Schedule “backup”", change_id: "rec_7" }],
    };
    render(
      <>
        <SchedulesListener onHit={reread} />
        <CommandPalette />
      </>,
    );
    await open();
    await type("pause the backup schedule");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await waitFor(() => expect(reread).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByText("Undo"));
    await waitFor(() => expect(reread).toHaveBeenCalledTimes(2));
  });

  it("a question card takes the box", async () => {
    S.approval = { id: "ap_1", call_id: "c1", tool: "schedule_update", args: { name: "backup", enabled: false } };
    S.gate = { release: () => {} };
    render(<CommandPalette />);
    await open();
    await type("pause the backup schedule");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await waitFor(() => expect(screen.getByTestId("pane-ask")).toBeInTheDocument());
    expect(screen.getByRole("dialog").contains(screen.getByTestId("pane-ask"))).toBe(true);
    // Esc on the card answers it No (the chat page's rule) and the box stays.
    await act(async () => {
      await new Promise((r) => setTimeout(r, 450));
    });
    fireEvent.keyDown(screen.getByTestId("pane-ask"), { key: "Escape" });
    await waitFor(() =>
      expect(H.posts.some((p) => p.path === "/chat/approvals/ap_1" && (p.body as { decision?: string }).decision === "deny")).toBe(true),
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await act(async () => S.gate?.release());
  });

  it("a question card waiting keeps the box open: a click outside, an early Esc, Ctrl K", async () => {
    S.approval = { id: "ap_2", call_id: "c2", tool: "schedule_update", args: { name: "backup", enabled: false } };
    S.gate = { release: () => {} };
    render(<CommandPalette />);
    await open();
    await type("pause the backup schedule");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await waitFor(() => expect(screen.getByTestId("pane-ask")).toBeInTheDocument());
    // A click outside the box.
    fireEvent.click(screen.getByRole("dialog").parentElement!);
    expect(screen.getByRole("dialog").contains(screen.getByTestId("pane-ask"))).toBe(true);
    // Esc before the card arms its keys reaches the window.
    await escape();
    expect(screen.getByRole("dialog").contains(screen.getByTestId("pane-ask"))).toBe(true);
    // Ctrl K, which otherwise toggles the box shut.
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true }));
    });
    expect(screen.getByRole("dialog").contains(screen.getByTestId("pane-ask"))).toBe(true);
    // Nothing was answered for the user, nothing stopped.
    expect(H.posts.some((p) => p.path === "/chat/approvals/ap_2")).toBe(false);
    expect(S.aborted).toBe(0);
    // Answered: the box closes again as before.
    await setApproval(null);
    await escape();
    expect(screen.queryByRole("dialog")).toBeNull();
    await act(async () => S.gate?.release());
  });

  it("a question card that arrives while the box is closed opens it again", async () => {
    S.gate = { release: () => {} };
    render(<CommandPalette />);
    await open();
    await type("pause the backup schedule");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await waitFor(() => expect(screen.getByTestId("palette-do-stop")).toBeInTheDocument());
    // Closed while it works (it goes on).
    await escape();
    expect(screen.queryByRole("dialog")).toBeNull();
    await setApproval({ id: "ap_3", call_id: "c3", tool: "schedule_update", args: { name: "backup", enabled: false } });
    await waitFor(() => expect(screen.getByRole("dialog").contains(screen.getByTestId("pane-ask"))).toBe(true));
    expect(H.posts.some((p) => p.path === "/chat/approvals/ap_3")).toBe(false);
    await setApproval(null);
    await act(async () => S.gate?.release());
  });

  it("a reply with no card shows its first lines and Continue in Chat", async () => {
    S.result = { reply: "Which schedule did you mean?\nThere are two.\nA\nB\nC\nD" };
    render(<CommandPalette />);
    await open();
    await type("pause the backup schedule");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    const go = await screen.findByText(CONTINUE_IN_CHAT_WORDS);
    expect(screen.getByTestId("palette-do-reply").textContent).toContain("Which schedule did you mean?");
    expect(screen.getByTestId("palette-do-reply").textContent).not.toContain("D");
    fireEvent.click(go);
    expect(routerMock.push).toHaveBeenCalledWith("/chat?thread=th_search_1");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

describe("one From search chat a day", () => {
  async function pressFor(words: string) {
    render(<CommandPalette />);
    await open();
    await type(words);
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await screen.findByText(CONTINUE_IN_CHAT_WORDS);
    cleanup();
  }

  it("the second press of the day goes to the same chat, keeping what it holds", async () => {
    await pressFor("turn on dark mode");
    expect(JSON.parse(window.localStorage.getItem(FROM_SEARCH_KEY)!)).toEqual({
      id: "th_search_1",
      day: dayKey(new Date()),
    });
    // Something else was said there meanwhile (the chat page, the daemon).
    const held = H.threads.th_search_1.messages as unknown[];
    H.threads.th_search_1.messages = [...held, { role: "user", content: "said on the chat page" }];
    H.puts = [];
    await pressFor("pause the backup schedule");
    expect(S.bodies[1].thread_id).toBe("th_search_1");
    expect(H.puts.every((p) => p.path === "/chat/threads/th_search_1")).toBe(true);
    const last = H.puts.at(-1)!.body.messages as { content: string }[];
    expect(last.map((m) => m.content)).toEqual([
      "turn on dark mode",
      "Done.",
      "said on the chat page",
      "pause the backup schedule",
      "Done.",
    ]);
    expect(H.puts.at(-1)!.body.if_updated_at).toBeTruthy();
  });

  it("a save that meets a newer save reads again and keeps both", async () => {
    await pressFor("turn on dark mode");
    H.conflictOnce.add("th_search_1");
    H.puts = [];
    await pressFor("pause the backup schedule");
    await waitFor(() => expect(H.puts.length).toBeGreaterThanOrEqual(3));
    const last = H.puts.at(-1)!.body.messages as { content: string }[];
    expect(last.map((m) => m.content)).toEqual(["turn on dark mode", "Done.", "pause the backup schedule", "Done."]);
  });

  it("a new day starts a new chat", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 11, 10, 23, 50));
    await pressFor("turn on dark mode");
    vi.setSystemTime(new Date(2026, 11, 11, 0, 5));
    H.newId = "th_search_2";
    await pressFor("pause the backup schedule");
    expect(S.bodies[1].thread_id).toBeUndefined();
    expect(H.puts.filter((p) => p.path === "/chat/threads/new")).toHaveLength(2);
    expect(JSON.parse(window.localStorage.getItem(FROM_SEARCH_KEY)!)).toEqual({ id: "th_search_2", day: "2026-12-11" });
  });

  it("a chat deleted, archived or turned into something else is not used again", () => {
    const kept = { id: "th_1", day: "2026-12-11" };
    const ok = { surface: "chat", owner: "user", setup: {} };
    expect(pickFromSearch(kept, "2026-12-11", ok, false)).toEqual({ reuse: true, local: false });
    expect(pickFromSearch(kept, "2026-12-11", null, false).reuse).toBe(false);
    expect(pickFromSearch(kept, "2026-12-11", { ...ok, archived: true }, false).reuse).toBe(false);
    expect(pickFromSearch(kept, "2026-12-11", { ...ok, surface: "build" }, false).reuse).toBe(false);
    expect(pickFromSearch(kept, "2026-12-11", { ...ok, owner: "daemon" }, false).reuse).toBe(false);
    expect(pickFromSearch(kept, "2026-12-12", ok, false).reuse).toBe(false);
  });
});

describe("Local only", () => {
  it("a new chat starts Local only when Start new chats local only is on", async () => {
    H.settings = { chat_new_local_only: true };
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await screen.findByText(CONTINUE_IN_CHAT_WORDS);
    expect(S.bodies[0].local_only).toBe(true);
    expect(H.puts.find((p) => p.path === "/chat/threads/new")?.body.setup).toEqual({ local_only: true });
  });

  it("a new chat follows the user's last choice too", () => {
    expect(pickFromSearch(null, "2026-12-11", null, true)).toEqual({ reuse: false, local: true });
  });

  it("a kept Local only chat keeps the press on this PC; a kept one that is not is left when a new chat would be", async () => {
    const today = dayKey(new Date());
    window.localStorage.setItem(FROM_SEARCH_KEY, JSON.stringify({ id: "th_local", day: today }));
    H.threads.th_local = { messages: [], setup: { local_only: true }, surface: "chat", owner: "user", updated_at: "x" };
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await screen.findByText(CONTINUE_IN_CHAT_WORDS);
    expect(S.bodies[0].thread_id).toBe("th_local");
    expect(S.bodies[0].local_only).toBe(true);
    cleanup();
    // The kept chat is NOT Local only, and a new chat would be now.
    window.localStorage.setItem(FROM_SEARCH_KEY, JSON.stringify({ id: "th_open", day: today }));
    H.threads.th_open = { messages: [], setup: {}, surface: "chat", owner: "user", updated_at: "x" };
    window.localStorage.setItem(LOCAL_ONLY_KEY, "1");
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await screen.findByText(CONTINUE_IN_CHAT_WORDS);
    expect(S.bodies[1].thread_id).toBeUndefined();
    expect(S.bodies[1].local_only).toBe(true);
    expect(H.puts.some((p) => p.path === "/chat/threads/th_open")).toBe(false);
  });
});

describe("closing the box", () => {
  it("never stops a press that works; the next Ctrl K shows it; a finished one is put away", async () => {
    S.gate = { release: () => {} };
    S.result = { reply: "Dark mode is on.", configCards: [CARD] };
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await waitFor(() => expect(screen.getByTestId("palette-do-stop")).toBeInTheDocument());
    // The field is read-only while it works.
    expect(box().readOnly).toBe(true);
    // A click outside the box closes it; the press goes on.
    fireEvent.click(screen.getByRole("dialog").parentElement!);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(S.aborted).toBe(0);
    // Open and closed again with Esc while it still works: still going.
    await open();
    expect(screen.getByTestId("palette-do-stop")).toBeInTheDocument();
    await escape();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(S.aborted).toBe(0);
    // It finishes while the box is closed.
    await act(async () => {
      S.gate?.release();
      await new Promise((r) => setTimeout(r, 0));
    });
    await open();
    expect(box().value).toBe("turn on dark mode");
    expect(await screen.findByTestId("config-cards")).toBeInTheDocument();
    expect(S.bodies).toHaveLength(1);
    // Put away with the box once it is done.
    await escape();
    await open();
    expect(box().value).toBe("");
    expect(screen.queryByTestId("config-cards")).toBeNull();
  });

  it("typing again after a press goes back to searching", async () => {
    render(<CommandPalette />);
    await open();
    await type("turn on dark mode");
    await waitFor(() => expect(doRow()).not.toBeNull());
    await press();
    await screen.findByText(CONTINUE_IN_CHAT_WORDS);
    fireEvent.change(box(), { target: { value: "turn on dark mode!" } });
    expect(screen.queryByTestId("palette-do")).toBeNull();
    expect(screen.getByRole("listbox")).toBeInTheDocument();
  });
});

describe("the pure parts and the code", () => {
  it("first lines are at most four, cut with an ellipsis", () => {
    expect(firstLines("a\nb")).toBe("a\nb");
    expect(firstLines("1\n2\n3\n4\n5")).toBe("1\n2\n3\n4…");
    expect(firstLines("x".repeat(500)).length).toBe(400);
  });

  it("a merge keeps every other message and puts this press's at the end once", () => {
    const server = [
      { role: "user" as const, content: "q1", turnId: "t1" },
      { role: "assistant" as const, content: "written home", turnId: "t2" },
      { role: "user" as const, content: "q2", turnId: "t2" },
    ];
    const mine = [
      { role: "user" as const, content: "q2", turnId: "t2" },
      { role: "assistant" as const, content: "a2", turnId: "t2" },
    ];
    expect(mergeTurn(server, mine, "t2").map((m) => m.content)).toEqual(["q1", "q2", "a2"]);
  });

  it("the press's code loads only when pressed, and never on the server", () => {
    const palette = read("components/CommandPalette.tsx");
    expect(palette).toMatch(/dynamic\(\(\) => import\("@\/components\/PaletteDoIt"\), \{ ssr: false \}\)/);
    expect(palette).not.toMatch(/from "@\/lib\/useChatStream"/);
    expect(palette).not.toMatch(/from "@\/components\/chat\/ConfigCards"/);
  });
});
