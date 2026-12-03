/**
 * Next leaps 40-b (master plan R3.34, idea 40 "Rewind the day") — Undo under
 * the reply that made the change.
 *
 * Pinned here:
 *  - `replyTurnAsk`: a reply with its turn (and a continued reply's earlier
 *    turns) is asked about by turn; a reply whose record says no tool ran
 *    asks nothing; a reply the daemon wrote home is asked about;
 *  - `changedWords`: "Changed 3 things: 2 files, 1 setting";
 *  - `ReplyChanges` with an ask: ONE `GET /changes?turn_id=…&thread_id=…`
 *    once the reply is on screen, then ONE line; See them lists what cannot
 *    be undone FIRST, then each change with Before and after and its own
 *    Undo; Undo all is ONE confirmation that lists every change by name
 *    (D-40.1), what stays first, and its press sends exactly the listed
 *    changes to `POST /changes/undo`; the result names a change edited since;
 *  - a reply that changed nothing draws nothing; more than the daemon lists
 *    offers no Undo all;
 *  - an older reply (`stamped: false`) keeps the time window, asked with its
 *    own turns so another reply's changes are never shown under it;
 *  - `mergeContinuation` keeps the cut reply's turn;
 *  - on the chat page, a reply that ran a tool is asked about by its turn.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  class FakeStreamError extends FakeApiError {
    committed = false;
    offline = false;
    partial = "";
  }
  return {
    FakeApiError,
    FakeStreamError,
    api: {
      gets: [] as string[],
      posts: [] as { path: string; body: Record<string, unknown> }[],
      getResponses: {} as Record<string, unknown>,
      postResponses: {} as Record<string, unknown>,
      /** Answers every `GET /changes?…` (a function of the path, or a value). */
      changes: undefined as unknown,
    },
    stream: { extra: {} as Record<string, unknown> },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    H.api.gets.push(path);
    if (path.startsWith("/changes?") && H.api.changes !== undefined) {
      const c = H.api.changes;
      if (c instanceof Error) throw c;
      return typeof c === "function" ? (c as (p: string) => unknown)(path) : c;
    }
    const r = H.api.getResponses[path];
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 404);
    return r;
  },
  post: async (path: string, body: Record<string, unknown>) => {
    H.api.posts.push({ path, body });
    const r = H.api.postResponses[path];
    if (r instanceof Error) throw r;
    if (typeof r === "function") return (r as (b: Record<string, unknown>) => unknown)(body);
    return r ?? {};
  },
  put: async (path: string) => {
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t1", title: "t" };
  },
  del: async () => ({}),
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: H.FakeStreamError,
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    run: async (_body: Record<string, unknown>, onDelta: (d: string, f: string) => void) => {
      await new Promise<void>((r) => setTimeout(r, 0));
      onDelta("Noted.", "Noted.");
      return {
        reply: "Noted.",
        route: { requested: "", provider: "mock", model: "mock", reason: "default" },
        ...H.stream.extra,
      };
    },
    abort: () => {},
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));
vi.mock("@/lib/useRunStream", () => ({
  useRunStream: () => ({ text: "", tools: [], phase: null, active: false, start: () => {}, stop: () => {} }),
}));
vi.mock("@/lib/useDictation", () => ({
  useDictation: () => ({
    supported: false, reason: null, engine: null, listening: false, processing: false,
    transcript: "", interim: "", error: null, start: () => {}, stop: () => {}, reset: () => {},
  }),
}));
vi.mock("@/lib/useTTS", () => ({
  useTTS: () => ({
    supported: false, enabled: false, speaking: false, enable: () => {}, disable: () => {},
    toggle: () => {}, speak: () => {}, resetStream: () => {}, speakMore: () => {}, cancel: () => {},
  }),
}));
vi.mock("@/lib/useProviderHealth", () => ({
  useProviderHealth: () => ({ byProvider: {}, defaultProvider: "", loading: false, stale: false, refresh: () => {} }),
}));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import { ReplyChanges } from "@/components/chat/ReplyChanges";
import { CredentialCard } from "@/components/chat/ConfigCards";
import { EDITED_SINCE_LINE, STAYS_HEAD } from "@/components/chat/ReplyChangeLine";
import { mergeContinuation, type ContinuableMessage } from "@/lib/continueReply";
import type { SecretRequestCard } from "@/lib/configCards";
import {
  cardsRevision,
  changedWords,
  replyChangesKey,
  replyTurnAsk,
  replyTurnIds,
  resetTurnChanges,
  type ReplyTurnAsk,
} from "@/lib/turnChanges";
import ChatPage from "@/app/chat/page";

/* ------------------------------------------------------------- fixtures -- */

function row(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    at: "2026-12-02T15:00:00+00:00",
    hour: 15,
    clock: "3:00 pm",
    kind: "file",
    target: `${id}.txt`,
    what: `saved a file: ${id}.txt`,
    state: "can",
    why: "",
    has_before_after: true,
    session_id: "chat",
    ...over,
  };
}

/** The daemon's answer: newest first, in 40-a's shape. */
function turnAnswer(over: Record<string, unknown> = {}) {
  return {
    stamped: true,
    groups: [
      {
        source: { kind: "chat", name: "In chat", id: "chat", href: "/chat" },
        rows: [
          row("tool_c", { at: "2026-12-02T15:00:03+00:00", clock: "3:00 pm", kind: "setting", target: "the setting autonomy_dry_run", what: "changed the setting autonomy_dry_run" }),
          row("tool_b", { at: "2026-12-02T15:00:02+00:00", target: "plan.txt", what: "edited a file: plan.txt" }),
          row("tool_a", { at: "2026-12-02T15:00:01+00:00", target: "notes.txt", what: "saved a file: notes.txt" }),
        ],
      },
    ],
    cannot: [
      {
        id: "tool_sent", ids: ["tool_sent"], at: "2026-12-02T15:00:04+00:00", clock: "3:00 pm", first_clock: "3:00 pm",
        what: "sent a message", why: "it left this PC (a message sent)", count: 1, state: "cannot",
      },
    ],
    count: 3,
    can: 3,
    more: false,
    ...over,
  };
}

const ASK: ReplyTurnAsk = { turnIds: ["turn-1"], threadId: "chat-1" };
const T0 = Date.UTC(2026, 11, 2, 15, 0, 0);
const WINDOW = { since: T0, until: T0 + 9_000, paths: ["C:/work/plan.txt"] };
const changeGets = () => H.api.gets.filter((p) => p.startsWith("/changes?"));
const undoPosts = () => H.api.posts.filter((p) => p.path === "/changes/undo");
const windowPosts = () => H.api.posts.filter((p) => p.path === "/chat/changes");

type IOCallback = (entries: { isIntersecting: boolean; target: Element }[], io: unknown) => void;
const observers: FakeIO[] = [];
class FakeIO {
  els: Element[] = [];
  off = false;
  constructor(private cb: IOCallback) {
    observers.push(this);
  }
  observe(el: Element) {
    this.els.push(el);
  }
  unobserve() {}
  takeRecords() {
    return [];
  }
  disconnect() {
    this.off = true;
  }
  show() {
    if (this.off) return;
    this.cb(this.els.map((target) => ({ isIntersecting: true, target })), this);
  }
}
function showAll() {
  act(() => {
    for (const io of observers) io.show();
  });
}
class AutoIO extends FakeIO {
  observe(el: Element) {
    super.observe(el);
    queueMicrotask(() => this.show());
  }
}

beforeEach(() => {
  resetTurnChanges();
  observers.length = 0;
  H.api.gets.length = 0;
  H.api.posts.length = 0;
  H.api.changes = () => turnAnswer();
  H.stream.extra = {};
  for (const k of Object.keys(H.api.postResponses)) delete H.api.postResponses[k];
  H.api.postResponses["/changes/undo"] = (b: Record<string, unknown>) => ({
    reverted: (b.action_ids as string[]).map((id) => ({ id, target: `${id}.txt`, what: "", kind: "file", reason: "" })),
    skipped: [],
    words: `${(b.action_ids as string[]).length} changes put back.`,
  });
  vi.stubGlobal("IntersectionObserver", FakeIO);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

/* ------------------------------------------------------------ the ask -- */

describe("replyTurnAsk", () => {
  it("asks by the reply's turn when a tool ran, with its chat", () => {
    expect(replyTurnAsk({ turnId: "t9", toolsUsed: ["edit_file"] }, "chat-1")).toEqual({
      turnIds: ["t9"], threadId: "chat-1",
    });
    expect(replyTurnAsk({ turnId: "t9", documents: ["C:/a.txt"] }, null)).toEqual({ turnIds: ["t9"] });
  });

  it("a reply with no turn keeps its window; a reply that ran no tool asks nothing", () => {
    expect(replyTurnAsk({ toolsUsed: ["edit_file"] }, "chat-1")).toBeNull();
    expect(replyTurnAsk({ turnId: "t9" }, "chat-1")).toBeNull();
  });

  it("a reply still being written is not asked about: it is not done changing things", () => {
    expect(replyTurnAsk({ turnId: "t9", toolsUsed: ["edit_file"], steps: [{}] }, "chat-1", true)).toBeNull();
  });

  it("a reply the daemon wrote home carries no record of its steps, so it is asked about", () => {
    expect(replyTurnAsk({ turnId: "t9", savedBy: "daemon" }, "chat-1")).toEqual({ turnIds: ["t9"], threadId: "chat-1" });
  });

  it("a continued reply names each of its turns, the earliest first", () => {
    expect(replyTurnIds({ turnId: "t3", earlierTurnIds: ["t1", "t2", "t1"] })).toEqual(["t1", "t2", "t3"]);
    expect(replyTurnAsk({ turnId: "t3", earlierTurnIds: ["t1"] })).toEqual({ turnIds: ["t1", "t3"] });
  });
});

describe("changedWords", () => {
  it("says what changed in one line", () => {
    expect(changedWords([{ kind: "file" }, { kind: "setting" }, { kind: "file" }])).toBe(
      "Changed 3 things: 2 files, 1 setting",
    );
    expect(changedWords([{ kind: "file" }, { kind: "file" }])).toBe("Changed 2 files");
    expect(changedWords([{ kind: "memory" }])).toBe("Changed 1 memory note");
    expect(changedWords([{ kind: "record" }, { kind: "other" }])).toBe("Changed 2 things: 1 record, 1 other change");
    expect(changedWords([{ kind: "other" }])).toBe("Changed 1 thing");
    expect(changedWords([])).toBe("");
    expect(changedWords([{ kind: "file" }], true)).toBe("Changed more than 1 things");
  });
});

/* ------------------------------------------------------ the component -- */

describe("ReplyChanges by the reply's turn", () => {
  it("asks once the reply is on screen, by its turn and chat, then shows ONE line", async () => {
    render(<ReplyChanges turn={WINDOW} ask={ASK} />);
    await act(async () => {});
    expect(changeGets()).toHaveLength(0);
    showAll();
    await waitFor(() =>
      expect(screen.getByTestId("reply-change-words").textContent).toBe("Changed 3 things: 2 files, 1 setting"),
    );
    expect(changeGets()).toEqual(["/changes?turn_id=turn-1&thread_id=chat-1"]);
    expect(windowPosts()).toHaveLength(0);
    expect(screen.queryByTestId("changed-files-line")).toBeNull();
    expect(screen.getByTestId("reply-change-undo-all").textContent).toContain("Undo all");
  });

  it("a new chat's first save gives it an id after the reply: the reply is not asked about again", async () => {
    const { rerender } = render(<ReplyChanges turn={null} ask={{ turnIds: ["turn-1"] }} />);
    showAll();
    await waitFor(() => expect(screen.getByTestId("reply-change-words")).toBeTruthy());
    rerender(<ReplyChanges turn={null} ask={{ turnIds: ["turn-1"], threadId: "chat-new" }} />);
    showAll();
    await act(async () => {});
    expect(changeGets()).toEqual(["/changes?turn_id=turn-1"]);
    expect(screen.getByTestId("reply-change-words").textContent).toBe("Changed 3 things: 2 files, 1 setting");
  });

  it("See them lists what cannot be undone FIRST, then each change with Before and after and its own Undo", async () => {
    H.api.getResponses["/changes/tool_b/before-after"] = {
      id: "tool_b", kind: "file", what: "edited a file: plan.txt", note: "",
      items: [{ name: "plan.txt", text: true, diff: ["--- a/plan.txt", "+++ b/plan.txt", "-one", "+two"], cut: false,
        before: { exists: true }, now: { exists: true } }],
    };
    render(<ReplyChanges turn={null} ask={ASK} />);
    showAll();
    fireEvent.click(await screen.findByTestId("reply-change-see"));
    const list = screen.getByTestId("reply-change-list");
    const cannot = within(list).getByTestId("reply-change-cannot");
    const rows = within(list).getAllByTestId("reply-change-row");
    expect(cannot.compareDocumentPosition(rows[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(cannot.textContent).toContain("sent a message");
    expect(cannot.textContent).toContain("it left this PC");
    expect(within(cannot).queryByRole("button")).toBeNull();
    expect(rows.map((r) => r.textContent?.split("3:00")[0])).toEqual([
      "changed the setting autonomy_dry_run",
      "edited a file: plan.txt",
      "saved a file: notes.txt",
    ]);
    fireEvent.click(within(rows[1]).getByTestId("reply-change-open"));
    expect(await within(rows[1]).findByTestId("before-after-diff")).toBeTruthy();
    // One change's own Undo asks twice, then goes through the one Undo.
    fireEvent.click(within(rows[1]).getByTestId("reply-change-undo"));
    expect(undoPosts()).toHaveLength(0);
    expect(within(rows[1]).getByTestId("reply-change-undo").textContent).toContain("Confirm undo?");
    fireEvent.click(within(rows[1]).getByTestId("reply-change-undo"));
    await waitFor(() => expect(undoPosts()).toHaveLength(1));
    expect(undoPosts()[0].body).toEqual({ action_ids: ["tool_b"] });
  });

  it("Undo all is ONE confirmation that names every change, what stays first, and undoes exactly those", async () => {
    H.api.changes = () =>
      turnAnswer({
        groups: [
          {
            source: { kind: "chat", name: "In chat", id: "chat", href: "/chat" },
            rows: [
              row("tool_c", { at: "2026-12-02T15:00:03+00:00", kind: "setting", target: "the setting autonomy_dry_run" }),
              row("tool_b", { at: "2026-12-02T15:00:02+00:00", target: "plan.txt" }),
              row("tool_old", { at: "2026-12-02T15:00:01+00:00", target: "old.txt", state: "cannot",
                why: "no copy of how it was is kept any more" }),
              row("tool_done", { at: "2026-12-02T15:00:00+00:00", target: "done.txt", state: "undone", why: "already undone" }),
            ],
          },
        ],
        count: 4,
        can: 2,
      });
    render(<ReplyChanges turn={null} ask={ASK} />);
    showAll();
    expect((await screen.findByTestId("reply-change-words")).textContent).toBe("Changed 4 things: 3 files, 1 setting");
    expect(screen.getByTestId("reply-change-undone").textContent).toContain("1 undone");
    fireEvent.click(screen.getByTestId("reply-change-undo-all"));
    const dialog = await screen.findByTestId("reply-change-confirm");
    expect(within(dialog).getByRole("heading").textContent).toBe("Undo these 2 changes?");
    const stays = within(dialog).getByTestId("reply-change-confirm-stays");
    const list = within(dialog).getByTestId("reply-change-confirm-list");
    expect(stays.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(stays.textContent).toContain(STAYS_HEAD);
    expect(stays.textContent).toContain("sent a message (it left this PC (a message sent))");
    expect(stays.textContent).toContain("old.txt (no copy of how it was is kept any more)");
    // Every change that goes back, by name, newest first.
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent?.split(" · ")[0])).toEqual([
      "the setting autonomy_dry_run",
      "plan.txt",
    ]);
    expect(dialog.textContent).toContain("1 was already undone.");
    expect(dialog.textContent).toContain(EDITED_SINCE_LINE);
    // Cancel undoes nothing.
    fireEvent.click(within(dialog).getByTestId("reply-change-confirm-cancel"));
    expect(screen.queryByTestId("reply-change-confirm")).toBeNull();
    expect(undoPosts()).toHaveLength(0);
    // The press sends exactly what the confirmation listed.
    fireEvent.click(screen.getByTestId("reply-change-undo-all"));
    fireEvent.click(within(await screen.findByTestId("reply-change-confirm")).getByTestId("reply-change-confirm-go"));
    await waitFor(() => expect(undoPosts()).toHaveLength(1));
    expect(undoPosts()[0].body).toEqual({ action_ids: ["tool_c", "tool_b"] });
    await waitFor(() => expect(screen.getByTestId("reply-change-result").textContent).toBe("2 changes put back."));
    // The reply's changes are read again after the Undo.
    await waitFor(() => expect(changeGets()).toHaveLength(2));
  });

  it("a change edited again since is named in the result, and nothing is called done", async () => {
    H.api.postResponses["/changes/undo"] = () => ({
      reverted: [{ id: "tool_a", target: "notes.txt", what: "", kind: "file", reason: "" }],
      skipped: [{ id: "tool_b", target: "plan.txt", what: "", kind: "file",
        reason: "it was changed again since, and putting it back would lose that newer change" }],
      words: "1 file put back. Not put back: plan.txt (it was changed again since, and putting it back would lose that newer change).",
    });
    render(<ReplyChanges turn={null} ask={ASK} />);
    showAll();
    fireEvent.click(await screen.findByTestId("reply-change-undo-all"));
    fireEvent.click(within(await screen.findByTestId("reply-change-confirm")).getByTestId("reply-change-confirm-go"));
    const result = await screen.findByTestId("reply-change-result");
    expect(result.textContent).toContain("Not put back: plan.txt");
  });

  it("a failed Undo says nothing was undone", async () => {
    H.api.postResponses["/changes/undo"] = new H.FakeApiError("Iron Jarvis is not running", 0);
    render(<ReplyChanges turn={null} ask={ASK} />);
    showAll();
    fireEvent.click(await screen.findByTestId("reply-change-undo-all"));
    fireEvent.click(within(await screen.findByTestId("reply-change-confirm")).getByTestId("reply-change-confirm-go"));
    expect((await screen.findByTestId("reply-change-failed")).textContent).toContain("Nothing was undone");
    expect(screen.queryByTestId("reply-change-result")).toBeNull();
  });

  it("a reply that changed nothing draws nothing and never asks for a window", async () => {
    H.api.changes = () => ({ stamped: true, groups: [], cannot: [], count: 0, can: 0, more: false });
    render(<ReplyChanges turn={WINDOW} ask={ASK} />);
    showAll();
    await waitFor(() => expect(changeGets()).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByTestId("reply-change-line")).toBeNull();
    expect(screen.queryByTestId("changed-files-line")).toBeNull();
    expect(windowPosts()).toHaveLength(0);
  });

  it("more changes than the daemon lists: no Undo all, Your day instead", async () => {
    H.api.changes = () => turnAnswer({ more: true });
    render(<ReplyChanges turn={null} ask={ASK} />);
    showAll();
    expect((await screen.findByTestId("reply-change-words")).textContent).toBe("Changed more than 3 things");
    expect(screen.queryByTestId("reply-change-undo-all")).toBeNull();
    const more = screen.getByTestId("reply-change-more");
    expect(within(more).getByRole("link", { name: "Activity › Your day" }).getAttribute("href")).toBe("/activity?view=day");
  });

  it("all undone reads undone, with no Undo all", async () => {
    H.api.changes = () =>
      turnAnswer({
        groups: [{ source: { kind: "chat", name: "In chat", id: "chat" }, rows: [row("tool_a", { state: "undone" })] }],
        cannot: [],
      });
    render(<ReplyChanges turn={null} ask={ASK} />);
    showAll();
    expect((await screen.findByTestId("reply-change-undone")).textContent).toBe("· undone");
    expect(screen.queryByTestId("reply-change-undo-all")).toBeNull();
  });

  it("an OLDER reply (no stamp) keeps its window, asked with its own turns", async () => {
    H.api.changes = () => ({ stamped: false, groups: [], cannot: [], count: 0, can: 0, more: false });
    H.api.postResponses["/chat/changes"] = () => ({
      changes: [{ path: "C:/work/plan.txt", rel: "plan.txt", name: "plan.txt", status: "modified", added: 1,
        removed: 1, diff: "--- a/plan.txt\n+++ b/plan.txt\n-one\n+two", changed_since: false, undone: false }],
      files: 1, added: 1, removed: 1, truncated_files: false,
    });
    render(<ReplyChanges turn={WINDOW} ask={ASK} />);
    showAll();
    await waitFor(() => expect(screen.getByTestId("changed-files-line").textContent).toContain("1 file changed"));
    expect(windowPosts()).toHaveLength(1);
    expect(windowPosts()[0].body).toEqual({
      since: new Date(T0).toISOString(),
      until: new Date(T0 + 9_000).toISOString(),
      paths: ["C:/work/plan.txt"],
      turn_ids: ["turn-1"],
    });
    expect(screen.queryByTestId("reply-change-line")).toBeNull();
  });

  it("a reply with no turn keeps the window exactly as before", async () => {
    H.api.postResponses["/chat/changes"] = () => ({ changes: [], files: 0, added: 0, removed: 0, truncated_files: false });
    render(<ReplyChanges turn={WINDOW} />);
    showAll();
    await waitFor(() => expect(windowPosts()).toHaveLength(1));
    expect(windowPosts()[0].body).toEqual({
      since: new Date(T0).toISOString(),
      until: new Date(T0 + 9_000).toISOString(),
      paths: ["C:/work/plan.txt"],
    });
    expect(changeGets()).toHaveLength(0);
  });

  it("a failed ask draws nothing", async () => {
    H.api.changes = new H.FakeApiError("offline", 0);
    render(<ReplyChanges turn={WINDOW} ask={ASK} />);
    showAll();
    await waitFor(() => expect(changeGets()).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByTestId("reply-change-line")).toBeNull();
    expect(screen.queryByTestId("changed-files-line")).toBeNull();
  });
});

/* ------------------------------------------- a run delivered into chat -- */

describe("a run delivered into the chat", () => {
  it("is asked about by its session when it has no turn; a reply with its turn by its turn", () => {
    expect(replyTurnAsk({ fromSession: "sess-1" }, "chat-1")).toEqual({ turnIds: [], sessionId: "sess-1" });
    // The daemon's own key for a line it wrote (lib/chatReread).
    expect(replyTurnAsk({ sessionId: "sess-2" }, "chat-1")).toEqual({ turnIds: [], sessionId: "sess-2" });
    expect(replyTurnAsk({ turnId: "t9", fromSession: "sess-1", toolsUsed: ["edit_file"] }, "chat-1")).toEqual({
      turnIds: ["t9"], threadId: "chat-1",
    });
    expect(replyTurnAsk({ fromSession: "sess-1" }, "chat-1", true)).toBeNull();
    // Two runs' answers are kept apart.
    expect(replyChangesKey({ turnIds: [], sessionId: "sess-1" })).not.toBe(
      replyChangesKey({ turnIds: [], sessionId: "sess-2" }),
    );
  });

  it("asks GET /changes?session_id= and shows the run's line", async () => {
    render(<ReplyChanges turn={WINDOW} ask={{ turnIds: [], sessionId: "sess-1" }} />);
    showAll();
    await waitFor(() =>
      expect(screen.getByTestId("reply-change-words").textContent).toBe("Changed 3 things: 2 files, 1 setting"),
    );
    expect(changeGets()).toEqual(["/changes?session_id=sess-1"]);
    expect(windowPosts()).toHaveLength(0);
  });
});

/* ------------------------------------------- a key saved on its card -- */

const KEY_CARD: SecretRequestCard = {
  kind: "secret",
  name: "connection.openai",
  label: "API key for a model provider: openai",
  request_id: "seq_40b",
};

async function saveOnCard(reply?: { turnId?: string; threadId?: string | null }) {
  H.api.postResponses["/config/secret"] = { status: "stored", action_id: "tool_key" };
  const onSettle = vi.fn();
  render(<CredentialCard card={KEY_CARD} onSettle={onSettle} reply={reply} />);
  const field = screen.getByTestId("credential-card").querySelector("input") as HTMLInputElement;
  fireEvent.change(field, { target: { value: "plain-words-40b" } });
  fireEvent.click(screen.getByRole("button", { name: "Save securely" }));
  await waitFor(() => expect(onSettle).toHaveBeenCalled());
  return H.api.posts.filter((p) => p.path === "/config/secret").map((p) => p.body);
}

describe("a key saved on the card under a reply", () => {
  it("is sent with the reply's turn and chat (names only), so it is that reply's change", async () => {
    expect(await saveOnCard({ turnId: "turn-1", threadId: "chat-1" })).toEqual([
      { name: "connection.openai", value: "plain-words-40b", turn_id: "turn-1", thread_id: "chat-1" },
    ]);
  });

  it("a card under no reply's turn sends the value alone", async () => {
    expect(await saveOnCard()).toEqual([{ name: "connection.openai", value: "plain-words-40b" }]);
    cleanup();
    H.api.posts.length = 0;
    expect(await saveOnCard({ turnId: "turn-1", threadId: null })).toEqual([
      { name: "connection.openai", value: "plain-words-40b", turn_id: "turn-1" },
    ]);
  });

  it("the line is read again once a card under the reply did something", async () => {
    let n = 0;
    H.api.changes = () =>
      ++n === 1
        ? { stamped: true, groups: [], cannot: [], count: 0, can: 0, more: false }
        : turnAnswer({
            groups: [{ source: { kind: "chat", name: "In chat", id: "chat" }, rows: [
              row("tool_key", { kind: "setting", target: "connection.openai", what: "saved the key connection.openai" }),
            ] }],
            cannot: [], count: 1, can: 1,
          });
    const before = cardsRevision([KEY_CARD]);
    const { rerender } = render(<ReplyChanges turn={null} ask={ASK} revision={before} />);
    showAll();
    await waitFor(() => expect(changeGets()).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByTestId("reply-change-line")).toBeNull();
    const after = cardsRevision([{ ...KEY_CARD, saved: "stored" }]);
    expect(after).not.toBe(before);
    rerender(<ReplyChanges turn={null} ask={ASK} revision={after} />);
    await waitFor(() => expect(screen.getByTestId("reply-change-words").textContent).toBe("Changed 1 setting"));
    expect(changeGets()).toHaveLength(2);
    // The same revision again asks nothing more.
    rerender(<ReplyChanges turn={null} ask={ASK} revision={after} />);
    await act(async () => {});
    expect(changeGets()).toHaveLength(2);
  });
});

/* ------------------------------------------------------------ Continue -- */

describe("a continued reply keeps each of its turns", () => {
  it("the merged reply carries the cut reply's turn", () => {
    const merged = mergeContinuation<ContinuableMessage>([
      { role: "user", content: "write it" },
      { role: "assistant", content: "Part one", turnId: "t1", interrupted: true },
      { role: "user", content: "go on", continuation: true },
      { role: "assistant", content: "part two.", turnId: "t2" },
    ]);
    const last = merged[merged.length - 1];
    expect(last.turnId).toBe("t2");
    expect(last.earlierTurnIds).toEqual(["t1"]);
    expect(replyTurnIds(last)).toEqual(["t1", "t2"]);
    // A reply never continued carries none.
    const plain = mergeContinuation<ContinuableMessage>([
      { role: "user", content: "hi" },
      { role: "assistant", content: "Hello.", turnId: "t5" },
    ]);
    expect(plain[plain.length - 1].earlierTurnIds).toBeUndefined();
  });
});

/* ------------------------------------------------------------ the page -- */

function pageGets() {
  H.api.getResponses = {
    "/models": { models: [] },
    "/chat/personas": { personas: [] },
    "/chat/threads": { threads: [] },
    "/settings": { settings: {} },
    "/projects": { projects: [] },
    "/agents/mentionable": { agents: [] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": { actions: [] },
    "/chat/approvals/pending": { approvals: [] },
  };
}

describe("on the chat page", () => {
  beforeEach(() => {
    pageGets();
    window.history.replaceState({}, "", "/chat");
    window.localStorage.clear();
    window.sessionStorage.clear();
    Element.prototype.scrollIntoView = vi.fn();
    vi.stubGlobal("IntersectionObserver", AutoIO);
  });

  it("a reply that ran a tool is asked about BY ITS TURN and shows its line", async () => {
    H.stream.extra = { tools_used: ["edit_file", "config_set"] };
    render(<ChatPage />);
    const box = (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "fix the plan and turn on dry run" } });
    fireEvent.keyDown(box, { key: "Enter" });
    const text = await screen.findByText("Noted.");
    const reply = text.closest('[data-testid="reply"]') as HTMLElement;
    await waitFor(() =>
      expect(within(reply).getByTestId("reply-change-words").textContent).toBe("Changed 3 things: 2 files, 1 setting"),
    );
    // ONE ask for the reply, by the turn the page minted for it (the chat's
    // first save, after the reply, does not ask again).
    await act(async () => {});
    const asked = changeGets();
    expect(asked).toHaveLength(1);
    expect(asked[0]).toMatch(/^\/changes\?turn_id=chat-[^&]+/);
    expect(windowPosts()).toHaveLength(0);
  });

  it("a key saved on the reply's card carries the reply's turn, and the line is read again with it", async () => {
    let n = 0;
    H.api.changes = () =>
      ++n === 1
        ? { stamped: true, groups: [], cannot: [], count: 0, can: 0, more: false }
        : turnAnswer({
            groups: [{ source: { kind: "chat", name: "In chat", id: "chat" }, rows: [
              row("tool_key", { kind: "setting", target: "connection.openai", what: "saved the key connection.openai" }),
            ] }],
            cannot: [], count: 1, can: 1,
          });
    H.api.postResponses["/config/secret"] = { status: "stored", action_id: "tool_key" };
    H.stream.extra = { tools_used: ["config_secret"], configCards: [KEY_CARD] };
    render(<ChatPage />);
    const box = (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "connect my OpenAI" } });
    fireEvent.keyDown(box, { key: "Enter" });
    const form = await screen.findByTestId("credential-card");
    await waitFor(() => expect(changeGets()).toHaveLength(1));
    const turn = new URLSearchParams(changeGets()[0].split("?")[1]).get("turn_id");
    expect(turn).toMatch(/^chat-/);
    fireEvent.change(form.querySelector("input") as HTMLInputElement, { target: { value: "plain-words-40b" } });
    fireEvent.click(screen.getByRole("button", { name: "Save securely" }));
    await screen.findByTestId("credential-card-saved");
    const saved = H.api.posts.filter((p) => p.path === "/config/secret");
    expect(saved).toHaveLength(1);
    expect(saved[0].body.turn_id).toBe(turn);
    expect(saved[0].body.name).toBe("connection.openai");
    await waitFor(() => expect(screen.getByTestId("reply-change-words").textContent).toBe("Changed 1 setting"));
    expect(changeGets()).toHaveLength(2);
  });

  it("a reply that ran no tool asks nothing", async () => {
    render(<ChatPage />);
    const box = (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "just say hi" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await screen.findByText("Noted.");
    await act(async () => {});
    await act(async () => {});
    expect(changeGets()).toHaveLength(0);
    expect(screen.queryByTestId("reply-changes")).toBeNull();
  });
});
