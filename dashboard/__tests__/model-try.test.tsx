/**
 * Next leaps 43-d (R4.16): try a model on your last five questions.
 *
 *  - The card shows each question, then the answer the chat got and the
 *    tried model's answer side by side (stacked at 390 px: `grid-cols-1`,
 *    two columns only from `md:`), each with its time and tokens, "not
 *    known" when they are not.
 *  - It says the model was asked without tools, and that nothing was changed.
 *  - While it asks: its progress and Stop. Once answered: "Use this model",
 *    on the chat page an event the page picks the model from ("Picked" ONLY
 *    when the page took it), elsewhere (Chat beside too) a link to that chat
 *    with the model picked.
 *  - It reads the try again on ITS events only, and once when the events
 *    socket comes back after a drop while it asks (a restarted daemon: gone).
 *  - A time measured under 0.05 s says "under 0.1 s", never "not known".
 *  - A server not in the model menu says why Try it is not there, with the
 *    daemon's one step and, when that step is on Connections, its door.
 *  - A try no longer kept (404) says so and nothing more: no spinner, no
 *    Stop, never "Asking"; an unreadable first read claims no state either.
 *  - A question that had files attached says they were not sent.
 *  - Model servers › Models › Installed: "Try it" only on a server that is in
 *    the model menu; its picker asks which chat, and its Try it starts the
 *    try on that chat with {node, model}. Not now sends nothing.
 *  - A chat card of kind "try" is kept only when well formed.
 *
 * The REAL components; only the transport and the event socket are mocked.
 */

import type { ReactNode } from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

type Ev = { id: string; type: string; payload: Record<string, unknown>; session_id: null; ts: string };

const hooks = vi.hoisted(() => ({
  ApiError: class extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  },
  /** A read of the try that fails with this status (0: it does not). */
  readFails: 0,
  gets: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  tries: {} as Record<string, unknown>,
  library: {} as Record<string, unknown>,
  threads: [] as { id: string; title: string }[],
  events: [] as Ev[],
  /** The events socket's state, as the real hook reports it. */
  connected: true,
}));

vi.mock("@/lib/api", () => ({
  ApiError: hooks.ApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => null,
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn((path: string) => {
    hooks.gets.push(path);
    const m = /^\/chat\/try-model\/([^/]+)$/.exec(path);
    if (m && hooks.readFails === 404)
      return Promise.reject(new hooks.ApiError("That try is no longer kept (Iron Jarvis keeps the newest 20, until it restarts). Try it again.", 404));
    if (m && hooks.readFails) return Promise.reject(new hooks.ApiError("Iron Jarvis is not answering.", hooks.readFails));
    if (m) return Promise.resolve({ try: hooks.tries[decodeURIComponent(m[1])] });
    if (path.startsWith("/chat/threads?")) return Promise.resolve({ threads: hooks.threads });
    if (path.startsWith("/fleet/library")) return Promise.resolve(hooks.library);
    if (path === "/fleet/downloads") return Promise.resolve({ downloads: [] });
    return Promise.resolve({});
  }),
  post: vi.fn((path: string, body?: unknown) => {
    hooks.posts.push({ path, body });
    const stop = /^\/chat\/try-model\/([^/]+)\/stop$/.exec(path);
    if (stop) {
      const t = hooks.tries[stop[1]] as Record<string, unknown>;
      // The daemon's words for a Stop with two answered (its third asked).
      return Promise.resolve({ try: { ...t, state: "stopped", words: REAL.stopped_while_asking.words } });
    }
    const start = /^\/chat\/threads\/([^/]+)\/try-model$/.exec(path);
    if (start) {
      const t = { ...tryOf("asking", 0), id: "try-new", thread_id: start[1] };
      hooks.tries["try-new"] = t;
      return Promise.resolve({ try: t });
    }
    return Promise.resolve({ ok: true });
  }),
  put: vi.fn(() => Promise.resolve({})),
  patch: vi.fn(() => Promise.resolve({})),
  del: vi.fn(() => Promise.resolve({})),
}));
// Filters by `types` as the real hook does (it subscribes to those only).
vi.mock("@/lib/useEvents", () => ({
  useEvents: (_limit?: number, opts?: { types?: readonly string[] }) => ({
    events: opts?.types ? hooks.events.filter((e) => opts.types!.includes(e.type)) : hooks.events,
    connected: hooks.connected,
  }),
}));
vi.mock("next/link", () => ({
  default: ({ children, href, ...rest }: { children: ReactNode; href: string } & Record<string, unknown>) => (
    <a href={href} {...(rest as Record<string, never>)}>
      {children}
    </a>
  ),
}));

import { ModelTryCard } from "@/components/fleet/ModelTryCard";
import { ModelLibrary } from "@/components/fleet/ModelLibrary";
import { ConfigCards } from "@/components/chat/ConfigCards";
import { decodeConfigCards, type ConfigCard } from "@/lib/configCards";
import { USE_MODEL_EVENT, takeModelPick } from "@/lib/modelTry";

const QUESTIONS = ["What is 2 + 2?", "Name a blue fruit.", "<b>bold?</b>", "Say hi.", "Count to three."];

/** Two tries as the REAL daemon sends them (written by
 *  tests/test_next_leaps_43d_try.py::test_the_cards_words_are_the_daemons_own):
 *  one that asked all five, and one stopped while its third question was with
 *  the model. The words below are the daemon's, never the test's own. */
type Real = { words: string; nothing_changed_words: string; tools_off_words: string } & Record<string, unknown>;
const REAL = JSON.parse(
  readFileSync(join(process.cwd(), "__tests__", "fixtures", "model-try-43d.json"), "utf-8"),
) as { done: Real; stopped_while_asking: Real };

/** A try as GET /chat/try-model/{id} returns it: `done` answered so far. */
function tryOf(state: "asking" | "done" | "stopped" | "failed", done: number) {
  return {
    id: "try1",
    thread_id: "t1",
    chat_title: "Small questions",
    model: "qwen3:8b",
    name: "Qwen3 8B",
    server: "Ollama on this PC",
    choice: "ollama::qwen3:8b",
    by: "page",
    local_only: false,
    state,
    done,
    total: 5,
    words: state === "done" ? REAL.done.words : "",
    tools_off_words: REAL.done.tools_off_words,
    nothing_changed_words: REAL.done.nothing_changed_words,
    items: QUESTIONS.map((q, i) => ({
      question: q,
      attached: i === 1,
      // While it asks, the question after the answered ones is with the model.
      asked: state === "asking" ? i <= done : i < done,
      old: { text: `Old answer ${i + 1}`, seconds: i === 4 ? null : 3.5, tokens: i === 4 ? null : 43 + i, by: "Sonnet 4.6" },
      new: i < done ? { text: `New answer ${i + 1}`, seconds: 2.5, tokens: 30 + i } : null,
    })),
  };
}

const START = { id: "try1", thread_id: "t1", name: "Qwen3 8B", server: "Ollama on this PC", choice: "ollama::qwen3:8b", total: 5 };
const tryReads = () => hooks.gets.filter((g) => g.startsWith("/chat/try-model/")).length;

const ACTS = { load: true, unload: true, remove: true, why: "" };
const SERVER = {
  id: "box",
  label: "Ollama on this PC",
  kind: "ollama",
  this_pc: true,
  downloads: true,
  download_why: "",
  actions: ACTS,
  in_menu: true,
  menu_step: "",
};
function installed(id: string, name: string) {
  return {
    id,
    name,
    size_bytes: 5_200_000_000,
    size_words: "5.2 GB",
    loaded: false,
    context: null,
    room_words: "",
    memory_words: "",
    can_load: true,
    can_unload: false,
    can_remove: true,
  };
}
function libraryWith(server: Record<string, unknown>) {
  return {
    servers: [server],
    server,
    summary: "This PC has 64 GB of memory.",
    models: [],
    search: { words: "", models: [], why: "" },
    checked: "2026-11-22",
    installed_why: "",
    installed_models: [installed("qwen3:8b", "Qwen3 8B")],
  };
}

beforeEach(() => {
  hooks.readFails = 0;
  hooks.connected = true;
  hooks.gets.length = 0;
  hooks.posts.length = 0;
  hooks.events = [];
  hooks.tries = { try1: tryOf("done", 5) };
  hooks.threads = [
    { id: "t1", title: "Small questions" },
    { id: "t2", title: "Trip plan" },
  ];
  hooks.library = libraryWith(SERVER);
});
afterEach(() => cleanup());

describe("the try's card", () => {
  it("shows each question with the answer you got beside the new one, each with time and tokens", async () => {
    render(<ModelTryCard start={START} />);
    await screen.findByTestId("model-try-card-item-4");
    for (let i = 0; i < 5; i += 1) {
      const item = screen.getByTestId(`model-try-card-item-${i}`);
      expect(item.textContent).toContain(QUESTIONS[i]);
      // The two answers stack at 390 px and sit side by side from md up.
      const pair = screen.getByTestId(`model-try-card-pair-${i}`);
      expect(pair.className.split(/\s+/)).toEqual(expect.arrayContaining(["grid", "grid-cols-1", "md:grid-cols-2"]));
      expect(pair.className.split(/\s+/)).not.toContain("grid-cols-2");
      const old = screen.getByTestId(`model-try-card-old-${i}`);
      expect(old.textContent).toContain(`Old answer ${i + 1}`);
      expect(old.textContent).toContain("The answer you got (Sonnet 4.6)");
      const neu = screen.getByTestId(`model-try-card-new-${i}`);
      expect(neu.textContent).toContain(`New answer ${i + 1}`);
      expect(neu.textContent).toContain(`2.5 s · ${30 + i} tokens`);
    }
    // The chat's answer comes first (it stacks on top at 390 px).
    const pair0 = screen.getByTestId("model-try-card-pair-0");
    expect(pair0.firstElementChild?.getAttribute("data-testid")).toBe("model-try-card-old-0");
    expect(screen.getByTestId("model-try-card-old-0").textContent).toContain("3.5 s · 43 tokens");
    // Not known is said, never guessed.
    expect(screen.getByTestId("model-try-card-old-4").textContent).toContain("time not known · tokens not known");
    // A question is text, never markup.
    expect(screen.getByTestId("model-try-card-item-2").querySelector("b")).toBeNull();
    expect(screen.getByTestId("model-try-card-tools-off").textContent).toMatch(/^Answers only: Qwen3 8B was asked without tools/);
    // What the try did, in the past: true on any card, mounted again or not.
    expect(screen.getByTestId("model-try-card-nothing-changed").textContent).toBe(
      "Trying it changed nothing: not this chat, not its model, not your settings.",
    );
    expect(screen.getByTestId("model-try-card-progress").textContent).toBe("Asked 5 of your questions.");
    expect(screen.queryByTestId("model-try-card-stop")).toBeNull();
  });

  it("away from the chat, Use this model opens that chat with the model picked", async () => {
    render(<ModelTryCard start={START} />);
    const use = await screen.findByTestId("model-try-card-use");
    expect(use.tagName).toBe("A");
    expect(use.getAttribute("href")).toBe("/chat?thread=t1&use_model=ollama%3A%3Aqwen3%3A8b");
    expect(use.textContent).toBe("Use this model");
  });

  it("in the chat, Use this model asks the chat page to pick it, once, and says Picked when the page took it", async () => {
    const heard: unknown[] = [];
    // The chat page's side: it takes the pick (marks the event handled).
    const on = (e: Event) => heard.push(takeModelPick(e));
    window.addEventListener(USE_MODEL_EVENT, on);
    try {
      render(<ModelTryCard start={START} inChat />);
      const use = await screen.findByTestId("model-try-card-use");
      expect(use.tagName).toBe("BUTTON");
      expect(screen.getByTestId("model-try-card-nothing-changed")).toBeTruthy();
      fireEvent.click(use);
      expect(heard).toEqual([{ thread: "t1", choice: "ollama::qwen3:8b" }]);
      expect(use.textContent).toBe("Picked for this chat");
      expect((use as HTMLButtonElement).disabled).toBe(true);
      // The chat's model changed by that press: "nothing was changed" goes.
      expect(screen.queryByTestId("model-try-card-nothing-changed")).toBeNull();
      fireEvent.click(use);
      expect(heard).toHaveLength(1);
      // Nothing was sent to the daemon: the chat page's own pick saves it.
      expect(hooks.posts).toEqual([]);
    } finally {
      window.removeEventListener(USE_MODEL_EVENT, on);
    }
  });

  it("with the daemon's own words: the try's 'changed nothing' line is said once, and nowhere on the card once the chat picked the model", async () => {
    const on = (e: Event) => void takeModelPick(e);
    window.addEventListener(USE_MODEL_EVENT, on);
    try {
      for (const real of [REAL.done, REAL.stopped_while_asking]) {
        hooks.tries.try1 = real;
        render(<ModelTryCard start={START} inChat />);
        const use = await screen.findByTestId("model-try-card-use");
        const card = screen.getByTestId("model-try-card");
        expect(screen.getByTestId("model-try-card-progress").textContent).toBe(real.words);
        expect(card.textContent!.split(real.nothing_changed_words).length - 1).toBe(1);
        expect(card.textContent).not.toContain("Nothing was changed");
        fireEvent.click(use);
        expect(use.textContent).toBe("Picked for this chat");
        // The chat's model changed by that press: the card says Picked instead.
        expect(card.textContent).not.toContain(real.nothing_changed_words);
        expect(card.textContent).not.toContain("changed nothing");
        cleanup();
      }
    } finally {
      window.removeEventListener(USE_MODEL_EVENT, on);
    }
  });

  // Review (43-d, round 4): "Picked" and the line followed only this card's
  // own press, so a card mounted again (the chat opened again, a reload)
  // offered Use this model and the line over a pick already made. On the
  // chat page they follow the chat's model as the page holds it.
  const QWEN = "ollama::qwen3:8b";
  it("mounted again in a chat that now answers with the tried model: Picked for this chat, and no 'changed nothing' line", async () => {
    const heard: unknown[] = [];
    const on = (e: Event) => heard.push(takeModelPick(e));
    window.addEventListener(USE_MODEL_EVENT, on);
    try {
      // The reviewer's path: pick, then the card mounts again.
      render(<ModelTryCard start={START} inChat chatModel={{ thread: "t1", choice: "claude-cli::sonnet" }} />);
      expect(await screen.findByTestId("model-try-card-nothing-changed")).toBeTruthy();
      cleanup();
      render(<ModelTryCard start={START} inChat chatModel={{ thread: "t1", choice: QWEN }} />);
      const use = await screen.findByTestId("model-try-card-use");
      expect(use.textContent).toBe("Picked for this chat");
      expect((use as HTMLButtonElement).disabled).toBe(true);
      expect(screen.queryByTestId("model-try-card-nothing-changed")).toBeNull();
      expect(screen.getByTestId("model-try-card").textContent).not.toContain("changed nothing");
      fireEvent.click(use);
      expect(heard).toEqual([]);
    } finally {
      window.removeEventListener(USE_MODEL_EVENT, on);
    }
  });

  it("after the pick, another model picked for the chat: Use this model again, and the line comes back", async () => {
    const on = (e: Event) => void takeModelPick(e);
    window.addEventListener(USE_MODEL_EVENT, on);
    try {
      const { rerender } = render(<ModelTryCard start={START} inChat chatModel={{ thread: "t1", choice: "claude-cli::sonnet" }} />);
      const use = await screen.findByTestId("model-try-card-use");
      fireEvent.click(use);
      // The page picks it: its chat's model is now the tried one.
      rerender(<ModelTryCard start={START} inChat chatModel={{ thread: "t1", choice: QWEN }} />);
      expect(use.textContent).toBe("Picked for this chat");
      expect(screen.queryByTestId("model-try-card-nothing-changed")).toBeNull();
      // Then the model menu picks another one: "Picked" would be untrue now.
      rerender(<ModelTryCard start={START} inChat chatModel={{ thread: "t1", choice: "claude-cli::sonnet" }} />);
      expect(use.textContent).toBe("Use this model");
      expect((use as HTMLButtonElement).disabled).toBe(false);
      expect(screen.getByTestId("model-try-card-nothing-changed").textContent).toBe(REAL.done.nothing_changed_words);
    } finally {
      window.removeEventListener(USE_MODEL_EVENT, on);
    }
  });

  it("another chat answering with that model is not this try's chat: never Picked", async () => {
    render(<ModelTryCard start={START} inChat chatModel={{ thread: "t2", choice: QWEN }} />);
    const use = await screen.findByTestId("model-try-card-use");
    expect(use.textContent).toBe("Use this model");
    expect(screen.getByTestId("model-try-card-nothing-changed")).toBeTruthy();
  });

  it("a Stop while a question was with the model: the words count answers, and that question says it was asked", async () => {
    hooks.tries.try1 = REAL.stopped_while_asking;
    render(<ModelTryCard start={START} />);
    const progress = screen.getByTestId("model-try-card-progress");
    await waitFor(() => expect(progress.textContent).toBe("Stopped. 2 of 5 were answered."));
    expect(screen.getByTestId("model-try-card-new-0").textContent).toContain("new answer 1");
    expect(screen.getByTestId("model-try-card-new-1").textContent).toContain("new answer 2");
    // The third WAS sent: never "Not asked".
    const third = screen.getByTestId("model-try-card-new-2").textContent;
    expect(third).toContain("Asked, then stopped before it answered.");
    expect(third).not.toContain("Not asked");
    for (const i of [3, 4]) expect(screen.getByTestId(`model-try-card-new-${i}`).textContent).toContain("Not asked.");
  });

  it("while it asks: its progress and Stop, and no Use this model yet", async () => {
    hooks.tries.try1 = tryOf("asking", 2);
    render(<ModelTryCard start={START} />);
    await waitFor(() =>
      expect(screen.getByTestId("model-try-card-progress").textContent).toBe("Asking Qwen3 8B: 2 of 5 answered."),
    );
    expect(screen.getByTestId("model-try-card-new-2").textContent).toContain("Waiting for its answer");
    expect(screen.queryByTestId("model-try-card-use")).toBeNull();
    fireEvent.click(screen.getByTestId("model-try-card-stop"));
    await waitFor(() => expect(screen.queryByTestId("model-try-card-stop")).toBeNull());
    expect(hooks.posts).toEqual([{ path: "/chat/try-model/try1/stop", body: {} }]);
    expect(screen.getByTestId("model-try-card-progress").textContent).toBe("Stopped. 2 of 5 were answered.");
    // The third was with the model when Stop came: asked, never "Not asked".
    expect(screen.getByTestId("model-try-card-new-2").textContent).toBe(`Qwen3 8BAsked, then stopped before it answered.`);
    expect(screen.getByTestId("model-try-card-new-3").textContent).toContain("Not asked.");
    // Two were answered before Stop: those can still be used.
    expect(screen.getByTestId("model-try-card-use")).toBeTruthy();
  });

  it("a try where nothing was answered offers no Use this model and says why each did not come", async () => {
    const failed = tryOf("failed", 0);
    failed.words = "Qwen3 8B did not answer: the server refused the connection.";
    failed.items[0].new = { text: "", seconds: null, tokens: null, error: "Qwen3 8B did not answer." } as never;
    hooks.tries.try1 = failed;
    render(<ModelTryCard start={START} />);
    expect((await screen.findByTestId("model-try-card-new-0")).textContent).toContain("Qwen3 8B did not answer.");
    expect(screen.getByTestId("model-try-card-new-1").textContent).toContain("Not asked.");
    expect(screen.queryByTestId("model-try-card-use")).toBeNull();
  });

  it("reads the try again on its own events, and not on another try's", async () => {
    hooks.tries.try1 = tryOf("asking", 1);
    const { rerender } = render(<ModelTryCard start={START} />);
    await waitFor(() => expect(tryReads()).toBe(1));
    hooks.events = [
      { id: "e1", type: "model.try.progress", payload: { id: "other", done: 1 }, session_id: null, ts: "2026-12-07T10:00:00Z" },
    ];
    rerender(<ModelTryCard start={START} />);
    hooks.tries.try1 = tryOf("asking", 2);
    hooks.events = [
      { id: "e2", type: "model.try.progress", payload: { id: "try1", done: 2 }, session_id: null, ts: "2026-12-07T10:00:01Z" },
      ...hooks.events,
    ];
    rerender(<ModelTryCard start={START} />);
    // Waits for the read its OWN event brought (it alone says 2 of 5), then
    // counts: a read on the other try's event would make three.
    await waitFor(() =>
      expect(screen.getByTestId("model-try-card-progress").textContent).toBe("Asking Qwen3 8B: 2 of 5 answered."),
    );
    expect(tryReads()).toBe(2);
  });

  it("in the chat with nothing that takes the pick, never says Picked: the press becomes the link to that chat", async () => {
    render(<ModelTryCard start={START} inChat />);
    fireEvent.click(await screen.findByTestId("model-try-card-use"));
    expect(screen.queryByText("Picked for this chat")).toBeNull();
    const use = await screen.findByTestId("model-try-card-use");
    expect(use.tagName).toBe("A");
    expect(use.getAttribute("href")).toBe("/chat?thread=t1&use_model=ollama%3A%3Aqwen3%3A8b");
    expect(hooks.posts).toEqual([]);
  });

  it("a try no longer kept says so, and nothing more: no spinner, no Stop, never Asking", async () => {
    hooks.readFails = 404;
    render(<ModelTryCard start={START} />);
    const progress = screen.getByTestId("model-try-card-progress");
    await waitFor(() =>
      expect(progress.textContent).toBe(
        "That try is no longer kept (Iron Jarvis keeps the newest 20, until it restarts). Try it again.",
      ),
    );
    expect(screen.getByTestId("model-try-card").querySelector(".animate-spin")).toBeNull();
    expect(screen.queryByTestId("model-try-card-stop")).toBeNull();
    expect(screen.getByTestId("model-try-card").textContent).not.toContain("Asking");
    expect(screen.queryByTestId("model-try-card-use")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("a try that answered, then is no longer kept, drops what it showed instead of claiming it still asks", async () => {
    hooks.tries.try1 = tryOf("asking", 2);
    const { rerender } = render(<ModelTryCard start={START} />);
    await screen.findByTestId("model-try-card-stop");
    hooks.readFails = 404;
    hooks.events = [
      { id: "e3", type: "model.try.progress", payload: { id: "try1", done: 3 }, session_id: null, ts: "2026-12-07T10:00:02Z" },
    ];
    rerender(<ModelTryCard start={START} />);
    await waitFor(() => expect(screen.getByTestId("model-try-card-progress").textContent).toContain("no longer kept"));
    expect(screen.queryByTestId("model-try-card-stop")).toBeNull();
    expect(screen.queryByTestId("model-try-card-item-0")).toBeNull();
    expect(screen.getByTestId("model-try-card").querySelector(".animate-spin")).toBeNull();
  });

  it("a first read that fails claims no state: the error, no spinner, no Stop", async () => {
    hooks.readFails = 503;
    render(<ModelTryCard start={START} />);
    expect((await screen.findByRole("alert")).textContent).toBe("Iron Jarvis is not answering.");
    expect(screen.getByTestId("model-try-card").querySelector(".animate-spin")).toBeNull();
    expect(screen.queryByTestId("model-try-card-stop")).toBeNull();
    expect(screen.getByTestId("model-try-card-progress").textContent).toBe("");
  });

  it("says beside a question that the files attached to it were not sent", async () => {
    render(<ModelTryCard start={START} />);
    expect((await screen.findByTestId("model-try-card-attached-1")).textContent).toBe(
      "Files attached to this question were not sent to Qwen3 8B: it got the words only.",
    );
    expect(screen.queryByTestId("model-try-card-attached-0")).toBeNull();
  });

  it("a time measured under 0.05 s says under 0.1 s, never time not known", async () => {
    const quick = tryOf("done", 5);
    quick.items[0].new = { text: "New answer 1", seconds: 0, tokens: 30 };
    quick.items[0].old = { ...quick.items[0].old, seconds: 0 };
    hooks.tries.try1 = quick;
    render(<ModelTryCard start={START} />);
    expect((await screen.findByTestId("model-try-card-new-0")).textContent).toContain("under 0.1 s · 30 tokens");
    expect(screen.getByTestId("model-try-card-old-0").textContent).toContain("under 0.1 s · 43 tokens");
    // Not known stays not known.
    expect(screen.getByTestId("model-try-card-old-4").textContent).toContain("time not known");
  });

  it("when the events socket comes back while it asks, reads the try once (a restarted daemon: gone)", async () => {
    hooks.tries.try1 = tryOf("asking", 2);
    hooks.connected = false;
    const { rerender } = render(<ModelTryCard start={START} />);
    await screen.findByTestId("model-try-card-stop");
    expect(tryReads()).toBe(1);
    // The first connection: the mount's read covers it, no second read.
    hooks.connected = true;
    rerender(<ModelTryCard start={START} />);
    expect(tryReads()).toBe(1);
    // The daemon restarts mid-try: the socket drops, then comes back, and no
    // event for this try will ever come.
    hooks.connected = false;
    rerender(<ModelTryCard start={START} />);
    hooks.readFails = 404;
    hooks.connected = true;
    rerender(<ModelTryCard start={START} />);
    await waitFor(() => expect(screen.getByTestId("model-try-card-progress").textContent).toContain("no longer kept"));
    expect(tryReads()).toBe(2);
    expect(screen.queryByTestId("model-try-card-stop")).toBeNull();
    expect(screen.getByTestId("model-try-card").querySelector(".animate-spin")).toBeNull();
  });

  it("a socket that comes back after the try ended reads nothing more", async () => {
    const { rerender } = render(<ModelTryCard start={START} />);
    await screen.findByTestId("model-try-card-use");
    expect(tryReads()).toBe(1);
    hooks.connected = false;
    rerender(<ModelTryCard start={START} />);
    hooks.connected = true;
    rerender(<ModelTryCard start={START} />);
    expect(screen.getByTestId("model-try-card-use")).toBeTruthy();
    expect(tryReads()).toBe(1);
  });
});

describe("a try card under a reply", () => {
  const CARD = { kind: "try", ...START, model: "qwen3:8b" } as ConfigCard;

  it("outside the chat page (Chat beside) links to the chat and never says Picked", async () => {
    // A listener that would take the pick, as on the chat page: never reached.
    const heard: unknown[] = [];
    const on = (e: Event) => heard.push(takeModelPick(e));
    window.addEventListener(USE_MODEL_EVENT, on);
    try {
      render(<ConfigCards cards={[CARD]} onSettle={() => {}} />);
      const use = await screen.findByTestId("model-try-card-use");
      expect(use.tagName).toBe("A");
      expect(use.getAttribute("href")).toBe("/chat?thread=t1&use_model=ollama%3A%3Aqwen3%3A8b");
      use.addEventListener("click", (e) => e.preventDefault()); // jsdom cannot follow a link
      fireEvent.click(use);
      expect(heard).toEqual([]);
      expect(screen.queryByText("Picked for this chat")).toBeNull();
    } finally {
      window.removeEventListener(USE_MODEL_EVENT, on);
    }
  });

  it("on the chat page, the press is the page's pick, and Picked once the page took it", async () => {
    const heard: unknown[] = [];
    const on = (e: Event) => heard.push(takeModelPick(e));
    window.addEventListener(USE_MODEL_EVENT, on);
    try {
      render(<ConfigCards cards={[CARD]} onSettle={() => {}} pickModelHere />);
      const use = await screen.findByTestId("model-try-card-use");
      expect(use.tagName).toBe("BUTTON");
      fireEvent.click(use);
      expect(heard).toEqual([{ thread: "t1", choice: "ollama::qwen3:8b" }]);
      expect(use.textContent).toBe("Picked for this chat");
    } finally {
      window.removeEventListener(USE_MODEL_EVENT, on);
    }
  });

  it("on the chat page, the chat's own model reaches the card; anywhere else it is not the card's to say", async () => {
    const chatModel = { thread: "t1", choice: "ollama::qwen3:8b" };
    render(<ConfigCards cards={[CARD]} onSettle={() => {}} pickModelHere chatModel={chatModel} />);
    expect((await screen.findByTestId("model-try-card-use")).textContent).toBe("Picked for this chat");
    expect(screen.queryByTestId("model-try-card-nothing-changed")).toBeNull();
    cleanup();
    render(<ConfigCards cards={[CARD]} onSettle={() => {}} chatModel={chatModel} />);
    const use = await screen.findByTestId("model-try-card-use");
    expect(use.tagName).toBe("A");
    expect(use.textContent).toBe("Use this model");
    // The try's line is about the try, so it is true here too.
    expect(screen.getByTestId("model-try-card-nothing-changed").textContent).toBe(REAL.done.nothing_changed_words);
  });
});

describe("Model servers › Models › Installed › Try it", () => {
  it("is offered only on a server that is in the model menu", async () => {
    hooks.library = libraryWith({ ...SERVER, in_menu: false, menu_step: "Add it under Model servers first." });
    render(<ModelLibrary />);
    await screen.findByTestId("installed-row-qwen3:8b");
    expect(screen.queryByTestId("installed-try-qwen3:8b")).toBeNull();
    cleanup();
    hooks.library = libraryWith(SERVER);
    render(<ModelLibrary />);
    expect(await screen.findByTestId("installed-try-qwen3:8b")).toBeTruthy();
    // In the menu: no line about it.
    expect(screen.queryByTestId("installed-not-in-menu")).toBeNull();
  });

  it("on a server not in the model menu, says why Try it is not there, with the one step and its page", async () => {
    // Ollama on this PC, not connected yet: the daemon's own step.
    const step = "Connect Ollama on Connections to have it in the model menu.";
    hooks.library = libraryWith({ ...SERVER, id: "ollama", in_menu: false, menu_step: step });
    render(<ModelLibrary />);
    const line = await screen.findByTestId("installed-not-in-menu");
    expect(screen.queryByTestId("installed-try-qwen3:8b")).toBeNull();
    expect(line.textContent).toBe(
      `Ollama on this PC is not in the model menu yet, so Try it is not offered for its models. ${step} Open Connections`,
    );
    expect(within(line).getByTestId("installed-not-in-menu-door").getAttribute("href")).toBe("/connections");
    cleanup();
    // A saved server that is not in the menu, with no step named: the reason
    // still, and no door to a page that would not do it.
    hooks.library = libraryWith({ ...SERVER, label: "Ollama box", in_menu: false, menu_step: "" });
    render(<ModelLibrary />);
    const bare = await screen.findByTestId("installed-not-in-menu");
    expect(bare.textContent).toBe("Ollama box is not in the model menu yet, so Try it is not offered for its models.");
    expect(within(bare).queryByTestId("installed-not-in-menu-door")).toBeNull();
  });

  it("asks which chat, then tries the model on that chat's questions and shows the card", async () => {
    render(<ModelLibrary />);
    fireEvent.click(await screen.findByTestId("installed-try-qwen3:8b"));
    const pick = await screen.findByTestId("installed-try-pick-qwen3:8b");
    expect(pick.textContent).toContain("Nothing is changed.");
    expect(hooks.gets).toContain("/chat/threads?limit=8");
    const select = within(pick).getByTestId("installed-try-chat-qwen3:8b") as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.textContent)).toEqual(["Small questions", "Trip plan"]);
    expect(hooks.posts).toEqual([]);
    fireEvent.change(select, { target: { value: "t2" } });
    fireEvent.click(within(pick).getByTestId("installed-try-start-qwen3:8b"));
    await waitFor(() =>
      expect(hooks.posts).toEqual([{ path: "/chat/threads/t2/try-model", body: { node: "box", model: "qwen3:8b" } }]),
    );
    const card = await screen.findByTestId("installed-try-card-qwen3:8b");
    expect(card.textContent).toContain("Qwen3 8B on Ollama on this PC");
    expect(screen.queryByTestId("installed-try-pick-qwen3:8b")).toBeNull();
  });

  it("Not now sends nothing", async () => {
    render(<ModelLibrary />);
    fireEvent.click(await screen.findByTestId("installed-try-qwen3:8b"));
    fireEvent.click(await screen.findByTestId("installed-try-not-now-qwen3:8b"));
    expect(screen.queryByTestId("installed-try-pick-qwen3:8b")).toBeNull();
    expect(hooks.posts).toEqual([]);
  });

  it("with no chats yet it says so and offers no Try it press", async () => {
    hooks.threads = [];
    render(<ModelLibrary />);
    fireEvent.click(await screen.findByTestId("installed-try-qwen3:8b"));
    const pick = await screen.findByTestId("installed-try-pick-qwen3:8b");
    expect(pick.textContent).toContain("You have no chats yet.");
    expect(within(pick).queryByTestId("installed-try-start-qwen3:8b")).toBeNull();
  });
});

describe("a chat's try card", () => {
  it("is kept when well formed and dropped when not", () => {
    const good = { kind: "try", id: "try1", thread_id: "t1", model: "qwen3:8b", name: "Qwen3 8B", server: "Ollama on this PC", choice: "ollama::qwen3:8b", total: 9 };
    expect(decodeConfigCards([good])).toEqual([{ ...good, total: 5 }]);
    expect(decodeConfigCards([{ ...good, id: "../x" }])).toEqual([]);
    expect(decodeConfigCards([{ ...good, thread_id: "" }])).toEqual([]);
    expect(decodeConfigCards([{ ...good, choice: "qwen3:8b" }])).toEqual([]);
  });
});
