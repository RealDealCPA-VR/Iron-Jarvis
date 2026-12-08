/**
 * Next leaps 23-c — THE COUNCIL FROM BUILD › CODE, and asked in chat, on the
 * screen (components/council/CodeCouncil, CouncilCard, CouncilStartCard;
 * components/buildCode/BuildCodeView, CodeConversation; components/chat/
 * ApprovalCard; lib/council, lib/buildApp, lib/useChatStream), driven
 * through the REAL Build › Code view against a mocked lib/api:
 *
 *  - the session's ⋯ menu has "Ask the council…"; it opens the box (task,
 *    seats); "Show the card" asks THIS session's plan route and shows the
 *    SAME start card; Start sends ONLY the card's plan id, and the
 *    conversation draws the council where it was asked (one card per
 *    council, even when its line arrives twice);
 *  - the council's card reads its live attempt rows while it works, then the
 *    SAME result card; Keep goes through the Build › Code session's own
 *    route (thread, turn, attempt), never Chat › Code's;
 *  - not while the session's reply runs;
 *  - asked in chat, the approval card shows the start card in full (no
 *    buttons of its own: "Allow once" is the Start), decoded from the
 *    stream's `start_card`.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  gets: {} as Record<string, unknown>,
  getLog: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  postReply: {} as Record<string, unknown>,
}));

vi.mock("@/lib/api", () => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: FakeApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d),
    get: (path: string) => {
      H.getLog.push(path);
      const r = H.gets[path];
      const value = typeof r === "function" ? (r as () => unknown)() : r;
      if (value === undefined) return Promise.reject(new FakeApiError(`unmocked GET ${path}`, 404));
      return Promise.resolve(value);
    },
    post: (path: string, body?: unknown) => {
      H.posts.push({ path, body });
      return Promise.resolve(H.postReply[path] ?? {});
    },
    patch: () => Promise.resolve({}),
    put: () => Promise.resolve({}),
    del: () => Promise.resolve({ ok: true }),
  };
});
vi.mock("@/lib/useChatStream", async (orig) => ({
  ...(await orig<typeof import("@/lib/useChatStream")>()),
  streamSSE: async function* () {},
  useLiveText: (s: { text?: string }) => s?.text ?? "",
}));
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => <span /> }));
vi.mock("@/lib/useModels", () => ({ useModels: () => ({ models: [], usable: [], loading: false }) }));
// The Council… seat picker: its own tests pin it (council-card.test.tsx).
// Here one press picks Codex and a local model.
vi.mock("@/components/harness/HarnessTryOn", async (orig) => ({
  ...(await orig<typeof import("@/components/harness/HarnessTryOn")>()),
  TryOnControl: ({ onChange }: { onChange: (p: unknown[]) => void }) => (
    <button
      type="button"
      data-testid="pick-seats"
      onClick={() =>
        onChange([
          { provider: "", model: "", label: "Codex", tool: "codex" },
          { provider: "ollama", model: "glm-local", label: "glm-local" },
        ])
      }
    >
      Council…
    </button>
  ),
}));

import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { ASK_THE_COUNCIL, CodeCouncilCard } from "@/components/council/CodeCouncil";
import { CouncilStartCard } from "@/components/council/CouncilStartCard";
import { ApprovalCard, COUNCIL_CARD_WHY } from "@/components/chat/ApprovalCard";
import { decodeCodeEvent, foldConversation, type CodeEvent } from "@/lib/buildApp";
import { decodeCouncilPlan } from "@/lib/council";
import { decodeSSE } from "@/lib/useChatStream";

const SESSIONS = "/build/app/sessions";
const TOOLS = {
  harnesses: [
    {
      id: "codex",
      label: "Codex",
      installed: true,
      signed_in: true,
      version: "0.9",
      modes: [{ id: "auto", label: "Auto", dangerous: false }],
      hidden_modes: [],
      models: [],
      efforts: [],
      accounts: [],
      commands: [],
    },
  ],
};

const sess = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  harness: "codex",
  folder: "C:\\work\\shop",
  title: "Shop work",
  account: "",
  model: "",
  effort: "",
  mode: "auto",
  harness_session_id: "",
  created_at: "2026-12-01T09:00:00Z",
  updated_at: "2026-12-01T09:00:00Z",
  archived_at: null,
  last_error: "",
  ...over,
});

const PLAN = {
  plan_id: "plan_abc",
  title: "The council",
  task: "add a rate limit to the login route",
  lead: "The council will do this task 2 times: Codex on your plan (12% of this window used) and Jarvis on glm-local (Ollama), free.",
  seats: [
    { key: "tool:codex", label: "Codex", kind: "tool", where: "cloud", where_words: "cloud", cost: "plan",
      cost_words: "your plan", percent: 12 },
    { key: "ollama:glm-local", label: "glm-local (Ollama)", kind: "model", where: "local", where_words: "this PC",
      cost: "free", cost_words: "free", percent: null },
  ],
  usage_line: "About twice the usage of one reply.",
  check: { state: "run", command: "pytest -q", words: "Every attempt is checked the same way: Iron Jarvis runs `pytest -q` in its copy." },
  handoff_words: "Codex is given a summary of this session so far.",
};

const GIT = (name: string) => ({
  repo: "C:\work\shop", main: "C:\work\shop", checkout: "C:\work\shop",
  worktree: `C:\work\shop.ij-worktrees\${name}`, branch: `ij/${name}`, base: "main", base_commit: "abc123", name,
});

const CARD = {
  task: "add a rate limit to the login route", base: "main", base_commit: "abc123", adopt: false, council: true,
  in_folder: true, check: "pytest -q",
  items: [
    { id: "try1", kind: "tool", tool: "codex", session: "app_9", label: "Codex", provider: "codex-cli", model: "",
      cost: "plan", state: "done", why: "finished", words: "Finished", files: ["login.py"], ms: 40_000,
      usage: { input_tokens: 120, output_tokens: 30 }, git: GIT("try-codex"),
      proof: { tests: "passed", ran: 6, passed: 6, command: "pytest -q" } },
    { id: "try2", label: "glm-local", provider: "ollama", model: "glm-local", cost: "free", state: "done",
      why: "finished", words: "Finished", files: ["login.py"], ms: 30_000,
      usage: { input_tokens: 90, output_tokens: 20 }, git: GIT("try-glm"),
      proof: { tests: "failed", ran: 6, passed: 4, command: "pytest -q" } },
  ],
};

const COUNCIL_Q = (thread: string, turn: string) => `${SESSIONS}/a1/council?thread=${thread}&turn=${turn}`;

beforeEach(() => {
  H.getLog = [];
  H.posts = [];
  H.postReply = {};
  H.gets = {
    "/build/app/harnesses": TOOLS,
    [SESSIONS]: { sessions: [sess("a1")] },
    "/editor/options": { editors: [], preferred: "" },
    [`${SESSIONS}/a1`]: {
      session: sess("a1"),
      events: [
        { type: "user", text: "add a rate limit to the login route", turn: "t0", at: "2026-12-01T09:01:00Z" },
        { type: "text_done", item: "a0", text: "Added the limiter.", turn: "t0", at: "2026-12-01T09:02:00Z" },
      ],
      running: null,
      pending: [],
    },
  };
});

afterEach(() => cleanup());

describe("Ask the council… from a Build › Code session", () => {
  it("opens from the ⋯ menu, shows THIS session's start card, and Start draws the council in the conversation", async () => {
    H.postReply[`${SESSIONS}/a1/council/plan`] = PLAN;
    H.postReply[`${SESSIONS}/a1/council/start`] = { thread: "chat_host1", turn: "bt_1" };
    H.gets[COUNCIL_Q("chat_host1", "bt_1")] = {
      thread: "chat_host1", turn: "bt_1", running: true, card: null, archived: false, reviewing: null,
      attempts: [{ id: "try1", label: "Codex", state: "running" }, { id: "try2", label: "glm-local", state: "running" }],
    };
    render(<BuildCodeView initialSession="a1" onOpenedTerminal={() => {}} />);
    fireEvent.click(await screen.findByTestId("code-session-more"));
    const item = await screen.findByTestId("code-ask-council");
    expect(item.textContent).toBe(ASK_THE_COUNCIL);
    expect(item.getAttribute("role")).toBe("menuitem");
    expect(item).not.toBeDisabled();
    fireEvent.click(item);
    const box = await screen.findByTestId("code-council-ask");
    // No seats picked yet: no card can be asked for.
    expect(within(box).getByTestId("code-council-show")).toBeDisabled();
    fireEvent.click(within(box).getByTestId("pick-seats"));
    fireEvent.click(within(box).getByTestId("code-council-show"));
    // The plan route of THIS session (an empty task = the session's last message).
    await waitFor(() => expect(H.posts.map((p) => p.path)).toEqual([`${SESSIONS}/a1/council/plan`]));
    expect(H.posts[0].body).toEqual({ task: "", seats: [{ tool: "codex" }, { provider: "ollama", model: "glm-local" }] });
    const card = await screen.findByTestId("council-start-card");
    expect(within(card).getByTestId("council-start-lead")).toHaveTextContent("The council will do this task 2 times");
    expect(within(card).getAllByTestId("council-seat").map((s) => s.textContent)).toEqual([
      "Codexcloudyour plan · 12% of this window used",
      "glm-local (Ollama)this PCfree",
    ]);
    expect(within(card).getByTestId("council-handoff")).toHaveTextContent("given a summary of this session so far");
    // H-12: this door's card says the usage, in the daemon's words.
    expect(within(card).getByTestId("council-usage").textContent).toBe("About twice the usage of one reply.");
    // Nothing started until Start; Start sends only the card's plan id.
    fireEvent.click(within(card).getByTestId("council-start"));
    await waitFor(() => expect(H.posts.map((p) => p.path)).toContain(`${SESSIONS}/a1/council/start`));
    expect(H.posts.find((p) => p.path.endsWith("/council/start"))!.body).toEqual({ plan_id: "plan_abc" });
    // The box closes and the conversation draws the council where it was asked.
    await waitFor(() => expect(screen.queryByTestId("code-council-ask")).toBeNull());
    const council = await screen.findByTestId("code-council");
    expect(council.getAttribute("data-turn")).toBe("bt_1");
    await waitFor(() => expect(within(council).getAllByTestId("attempt-row")).toHaveLength(2));
    expect(within(council).getByTestId("code-council-working")).toHaveTextContent(
      "The council is working on: add a rate limit to the login route",
    );
    expect(H.getLog).toContain(COUNCIL_Q("chat_host1", "bt_1"));
  });

  it("the start card names the account each seat runs on (review 2)", () => {
    const plan = decodeCouncilPlan({
      ...PLAN,
      seats: [{ ...PLAN.seats[0], account_name: "Codex Team" }, PLAN.seats[1]],
    })!;
    render(<CouncilStartCard plan={plan} onStart={() => {}} onCancel={() => {}} />);
    const rows = screen.getAllByTestId("council-seat");
    expect(within(rows[0]).getByTestId("council-seat-account")).toHaveTextContent("account “Codex Team”");
    expect(within(rows[1]).queryByTestId("council-seat-account")).toBeNull();
  });

  it("reads at 390 px: the box and the start card have no fixed width", async () => {
    H.postReply[`${SESSIONS}/a1/council/plan`] = PLAN;
    render(<BuildCodeView initialSession="a1" onOpenedTerminal={() => {}} />);
    fireEvent.click(await screen.findByTestId("code-session-more"));
    fireEvent.click(await screen.findByTestId("code-ask-council"));
    const box = await screen.findByTestId("code-council-ask");
    fireEvent.click(within(box).getByTestId("pick-seats"));
    fireEvent.click(within(box).getByTestId("code-council-show"));
    const card = await screen.findByTestId("council-start-card");
    for (const el of [box, card, ...within(card).getAllByTestId("council-seat")]) {
      expect(el.className).not.toMatch(/(^|\s)(w|min-w)-\[\d+px\]/);
      expect(el.className).toMatch(/min-w-0/);
    }
  });

  it("is not offered while the session's reply runs", async () => {
    H.gets[`${SESSIONS}/a1`] = {
      ...(H.gets[`${SESSIONS}/a1`] as Record<string, unknown>),
      running: { turn_id: "t9" },
    };
    render(<BuildCodeView initialSession="a1" onOpenedTerminal={() => {}} />);
    fireEvent.click(await screen.findByTestId("code-session-more"));
    await waitFor(() => expect(screen.getByTestId("code-ask-council")).toBeDisabled());
  });

  it("a council line read back with the session draws ONE card, even when the line arrives twice", () => {
    const line = { type: "council", at: "2026-12-01T09:05:00Z", thread: "chat_host1", turn: "bt_1", task: "add a rate limit" };
    const ev = decodeCodeEvent(line) as CodeEvent;
    expect(ev).toEqual({ type: "council", at: "2026-12-01T09:05:00Z", thread: "chat_host1", turn: "bt_1", task: "add a rate limit" });
    // Ids only: a line with no thread or turn is no council.
    expect(decodeCodeEvent({ ...line, thread: "" })).toBeNull();
    expect(decodeCodeEvent({ ...line, turn: "" })).toBeNull();
    const conv = foldConversation([ev, decodeCodeEvent(line) as CodeEvent]);
    expect(conv.items.filter((it) => it.kind === "council")).toEqual([
      { kind: "council", key: expect.any(String), thread: "chat_host1", turn: "bt_1", task: "add a rate limit" },
    ]);
  });
});

describe("the council's card in a Build › Code conversation", () => {
  it("reads the live rows while it works, then the SAME result card; Keep goes through this session's own route", async () => {
    let reads = 0;
    H.gets[COUNCIL_Q("chat_host1", "bt_1")] = () => {
      reads += 1;
      return reads === 1
        ? { thread: "chat_host1", turn: "bt_1", running: true, card: null, archived: false, reviewing: null,
            attempts: [{ id: "try1", label: "Codex", state: "running" }] }
        : { thread: "chat_host1", turn: "bt_1", running: false, card: CARD, archived: false, attempts: [], reviewing: null };
    };
    H.postReply[`${SESSIONS}/a1/council/keep`] = { words: "Kept Codex's attempt: its result is in C:\\work\\shop, not committed yet." };
    render(<CodeCouncilCard sessionId="a1" thread="chat_host1" turn="bt_1" task="add a rate limit" readEveryMs={20} />);
    await waitFor(() => expect(screen.getAllByTestId("attempt-row")).toHaveLength(1));
    expect(screen.getByTestId("code-council-stop")).toBeInTheDocument();
    // The same card as Chat › Code's.
    const card = await screen.findByTestId("attempts-card");
    expect(card.getAttribute("data-council")).toBe("true");
    expect(screen.getByTestId("council-card-title")).toHaveTextContent("pytest -q");
    expect(screen.queryByTestId("code-council-working")).toBeNull();
    const keeps = screen.getAllByTestId("attempt-keep");
    fireEvent.click(keeps[0]);
    await waitFor(() => expect(H.posts.map((p) => p.path)).toEqual([`${SESSIONS}/a1/council/keep`]));
    expect(H.posts[0].body).toEqual({ thread: "chat_host1", turn_id: "bt_1", attempt: "try1" });
    // Never Chat › Code's own Keep route.
    expect(H.posts.some((p) => p.path.startsWith("/build/sessions/"))).toBe(false);
  });

  it("in the conversation, Keep waits while the session's reply runs, and not otherwise (review 3)", async () => {
    const line = { type: "council", at: "2026-12-01T09:05:00Z", thread: "chat_host1", turn: "bt_1", task: "add a rate limit" };
    const base = H.gets[`${SESSIONS}/a1`] as Record<string, unknown>;
    H.gets[COUNCIL_Q("chat_host1", "bt_1")] = {
      thread: "chat_host1", turn: "bt_1", running: false, card: CARD, archived: false, attempts: [], reviewing: null,
    };
    for (const running of [{ turn_id: "t9" }, null]) {
      H.gets[`${SESSIONS}/a1`] = { ...base, events: [...(base.events as unknown[]), line], running };
      const out = render(<BuildCodeView initialSession="a1" onOpenedTerminal={() => {}} />);
      const council = await screen.findByTestId("code-council");
      await within(council).findByTestId("attempts-card");
      // While it runs no Keep is offered at all; once it has ended, the
      // passing attempts' Keep is back.
      if (running) expect(within(council).queryAllByTestId("attempt-keep")).toHaveLength(0);
      else expect(within(council).getAllByTestId("attempt-keep").length).toBeGreaterThan(0);
      out.unmount();
    }
  });

  it("Keep waits while the session's own reply runs", async () => {
    H.gets[COUNCIL_Q("chat_host1", "bt_1")] = {
      thread: "chat_host1", turn: "bt_1", running: false, card: CARD, archived: false, attempts: [], reviewing: null,
    };
    const out = render(<CodeCouncilCard sessionId="a1" thread="chat_host1" turn="bt_1" task="t" sessionBusy />);
    await screen.findByTestId("attempts-card");
    expect(screen.queryAllByTestId("attempt-keep")).toHaveLength(0);
    out.unmount();
    // The control: the same card, the session free.
    render(<CodeCouncilCard sessionId="a1" thread="chat_host1" turn="bt_1" task="t" />);
    await screen.findByTestId("attempts-card");
    expect(screen.getAllByTestId("attempt-keep").length).toBeGreaterThan(0);
  });

  it("is read again only while the council works: a card that has ended, or a council cut off, is read once (review 2)", async () => {
    // Review 3: the read interval runs on a FAKE clock (only setInterval and
    // clearInterval: the screen's own waits keep their real timers), so
    // "fifteen intervals later" is fifteen intervals, never a sleep.
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    try {
      const ended = { thread: "chat_host1", turn: "bt_1", running: false, card: CARD, archived: false, attempts: [], reviewing: null };
      const cutOff = { ...ended, card: null };
      for (const [answer, shows] of [[ended, "attempts-card"], [cutOff, "code-council-working"]] as const) {
        let reads = 0;
        H.gets[COUNCIL_Q("chat_host1", "bt_1")] = () => {
          reads += 1;
          return answer;
        };
        const out = render(<CodeCouncilCard sessionId="a1" thread="chat_host1" turn="bt_1" task="t" readEveryMs={20} />);
        await screen.findByTestId(shows);
        if (answer.card === null) {
          await waitFor(() => expect(screen.getByTestId("code-council-working")).toHaveTextContent("Nothing was kept."));
        }
        expect(reads).toBe(1);
        // Fifteen read intervals later: still the one first read.
        await act(async () => {
          vi.advanceTimersByTime(15 * 20);
        });
        expect(reads).toBe(1);
        out.unmount();
      }
      // The control: a council that still works is read at every interval.
      let reads = 0;
      H.gets[COUNCIL_Q("chat_host1", "bt_1")] = () => {
        reads += 1;
        return { ...ended, running: true, card: null, attempts: [{ id: "try1", label: "Codex", state: "running" }] };
      };
      render(<CodeCouncilCard sessionId="a1" thread="chat_host1" turn="bt_1" task="t" readEveryMs={20} />);
      await screen.findByTestId("attempt-row");
      expect(reads).toBe(1);
      await act(async () => {
        vi.advanceTimersByTime(15 * 20);
      });
      expect(reads).toBe(16);
    } finally {
      vi.useRealTimers();
    }
  });

  it("a council cut off before its card was written says so, and nothing was kept", async () => {
    H.gets[COUNCIL_Q("chat_host1", "bt_1")] = {
      thread: "chat_host1", turn: "bt_1", running: false, card: null, archived: false, attempts: [], reviewing: null,
    };
    render(<CodeCouncilCard sessionId="a1" thread="chat_host1" turn="bt_1" task="t" readEveryMs={20} />);
    await waitFor(() =>
      expect(screen.getByTestId("code-council-working")).toHaveTextContent(
        "The council stopped before its card was written. Nothing was kept.",
      ),
    );
  });
});

describe("the council asked in chat", () => {
  const approval = {
    id: "apr_1",
    callId: "c0",
    tool: "council_start",
    args: { folder: "C:\\work\\shop", task: "add a rate limit to the login route", seats: ["Codex", "glm-local"] },
    onceOnly: true,
    onceReason: "once" as const,
    costNote: "The council's task: add a rate limit… (the whole card in words)",
    why: "The council's task: add a rate limit… (the whole card on one line)",
  };

  it("the approval card shows the start card in full, with no buttons of its own", () => {
    const plan = decodeCouncilPlan(PLAN)!;
    render(<ApprovalCard approval={{ ...approval, startCard: plan }} scope="chat" />);
    const card = screen.getByTestId("council-start-card");
    expect(within(card).getAllByTestId("council-seat")).toHaveLength(2);
    expect(within(card).getByTestId("council-usage")).toHaveTextContent("About twice the usage of one reply.");
    expect(within(card).getByTestId("council-check")).toHaveTextContent("pytest -q");
    // "Allow once" on the approval card is the Start.
    expect(within(card).queryByTestId("council-start")).toBeNull();
    expect(within(card).queryByTestId("council-cancel")).toBeNull();
    expect(screen.getByTestId("approval-why")).toHaveTextContent(COUNCIL_CARD_WHY);
    // The words are not said twice (the card holds them).
    expect(screen.queryByTestId("approval-cost")).toBeNull();
  });

  it("the stream's approval frame carries the start card, decoded; a card it cannot read is left out", () => {
    const frame = { id: "apr_1", call_id: "c0", tool: "council_start", args: {}, why: "w", start_card: PLAN };
    const ev = decodeSSE("approval", JSON.stringify(frame));
    expect(ev?.type).toBe("approval");
    const got = (ev as { start_card?: unknown }).start_card;
    expect(got).toEqual(decodeCouncilPlan(PLAN));
    expect((got as { seats: unknown[] }).seats).toHaveLength(2);
    // Junk, or no card at all: none (the words on the card still say it).
    for (const start_card of [{ title: "x" }, "a card", null]) {
      const junk = decodeSSE("approval", JSON.stringify({ ...frame, start_card }));
      expect((junk as { start_card?: unknown }).start_card).toBeUndefined();
    }
  });

  it("an approval with no start card is unchanged", () => {
    render(<ApprovalCard approval={approval} scope="chat" />);
    expect(screen.queryByTestId("council-start-card")).toBeNull();
    expect(screen.getByTestId("approval-cost")).toHaveTextContent("the whole card in words");
    expect(screen.getByTestId("approval-why")).toHaveTextContent("the whole card on one line");
  });

  it("after a reload (no start card) the card in words keeps one line per seat (review 4)", () => {
    const words = "The council will do this task 2 times.\n• Codex · on this PC\n• glm-local (Ollama) · on this PC";
    render(<ApprovalCard approval={{ ...approval, costNote: words }} scope="chat" />);
    const cost = screen.getByTestId("approval-cost");
    expect(cost.textContent).toBe(words);
    // The lines are drawn as lines, not run together into one paragraph.
    expect(cost.className.split(/\s+/)).toContain("whitespace-pre-line");
  });
});
