/**
 * 24-b (R4.12) — ACT FROM THE BOARD (components/kanban/CodingBoard,
 * CodingCard, CodingBoardActs; lib/kanban.codingDropAction,
 * lib/codingBoardActs; the daemon's routes/board_act.py).
 *
 *  - the drop rule: any card onto Queued is `queue_tonight`, a card from Ready
 *    to review onto Merged is `land`, nothing else does anything;
 *  - a drag (pointer, touch and keyboard all end in the board's one
 *    onDragEnd) and the card's Move to… menu (opened and chosen with the
 *    keyboard alone) reach the SAME act: "Do this tonight?" reads what tonight
 *    would do, and Queue it posts the card as `from`; Merged reads the merge
 *    card, and Merge it posts exactly the preview's id;
 *  - a drop between other lanes reads nothing and posts nothing;
 *  - one main button per lane (Needs you: Answer; Ready to review: Merge);
 *    Stop is in Move to… while it works, and goes to the route of what runs
 *    (a Chat › Code reply, a night task, a Build › Code reply); Escape
 *    closes the menu;
 *  - a merge refused because something changed shows the words and the NEW
 *    preview, and Merge it then sends the new preview's id;
 *  - a project's page shows the coding cards of its folders, and nothing
 *    while it has none;
 *  - on screen: Merged, never landed.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    body?: unknown;
    constructor(message: string, status = 0, _c = false, body?: unknown) {
      super(message);
      this.status = status;
      this.body = body;
    }
  }
  return {
    ApiError,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    board: null as unknown,
    /** When set, POST /board/coding/merge is refused with it (a 409). */
    mergeRefusal: null as unknown,
  };
});

const dnd = vi.hoisted(() => ({ props: null as null | Record<string, unknown> }));

vi.mock("@dnd-kit/core", async (orig) => {
  const real = (await orig()) as typeof import("@dnd-kit/core");
  return {
    ...real,
    DndContext: (props: React.ComponentProps<typeof real.DndContext>) => {
      dnd.props = props as unknown as Record<string, unknown>;
      return React.createElement(real.DndContext, props);
    },
  };
});

function tonightLook(card: string) {
  return {
    card, refused: "", kind: "continue", continues: true, folder: "D:\\code\\shop", folder_name: "shop",
    words: "Carry on with: Fix the cart", branch: "ij/fix-cart",
    sentence: "It carries on in this session tonight, on its own branch ij/fix-cart.",
    when: "It runs on its own between 11:00 PM and 6:00 AM, and nothing is merged.",
    from: { kind: "code", id: card.split(":")[1] },
  };
}

function mergeLook(card: string) {
  return {
    card, title: "Add CSV export", emergency_stop: false, merges: [],
    landing: {
      id: "lp_one", folder: "D:\\code\\shop", folder_key: "d:/code/shop", folder_name: "shop", base: "main",
      into: "main in D:\\code\\shop", command: "npm test", command_words: "Tests run after it: `npm test`",
      ready: 1, green: 1, total: 1, blocked: "", button: "Merge it", left: [], merged: [], settles: {},
      steps: [{
        task_id: card, title: "Add CSV export", branch: "ij/csv", ready: true,
        commits: [{ sha: "abc1234", subject: "Add CSV export" }], commit_count: 1,
        files: [{ path: "export.py", status: "created", added: 12, removed: 0 }], file_count: 1,
        added: 12, removed: 0, clash: [], clash_words: "", settle_id: "",
      }],
    },
  };
}

vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.gets.push(p);
    if (p === "/board/coding" || p.startsWith("/board/coding?")) return Promise.resolve(api.board);
    if (p.startsWith("/board/coding/tonight?card=")) {
      return Promise.resolve(tonightLook(decodeURIComponent(p.split("card=")[1])));
    }
    if (p.startsWith("/board/coding/merge?card=")) {
      return Promise.resolve(mergeLook(decodeURIComponent(p.split("card=")[1])));
    }
    if (p.startsWith("/build/night/land/")) {
      return Promise.resolve({ id: "m1", state: "merged", steps: [], merged: 1, words: "Merged 1: main moved from a1b2c3d to e4f5a6b." });
    }
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: (p: string, body: unknown) => {
    api.posts.push({ path: p, body });
    if (p === "/board/coding/merge") {
      if (api.mergeRefusal) return Promise.reject(api.mergeRefusal);
      return Promise.resolve({ merge: { id: "m1", state: "running", steps: [], merged: 0, words: "" } });
    }
    return Promise.resolve({});
  },
  del: () => Promise.resolve({}),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import { CodingBoard } from "@/components/kanban/CodingBoard";
import { codingDropAction } from "@/lib/kanban";
import { mainButton, moveChoices } from "@/lib/codingBoardActs";
import type { CodingCardView } from "@/lib/codingBoard";

const NEEDS: CodingCardView = {
  id: "code:chat_1", kind: "code", lane: "needs_you", title: "Fix the cart", tool: "jarvis",
  folder: "D:\\code\\shop", folder_name: "shop", branch: "ij/fix-cart", pr: null, check: "",
  why: "Its tests failed.", at: "2026-12-06T11:00:00Z", thread_id: "chat_1",
  tonight: true, merge: false, stop: "",
};
const READY: CodingCardView = {
  id: "tool:app_1", kind: "tool", lane: "ready", title: "Add CSV export", tool: "codex",
  folder: "D:\\code\\shop", folder_name: "shop", branch: "ij/csv", pr: null, check: "14 of 14 passed",
  why: "Its tests passed. Not merged yet.", at: "2026-12-06T10:00:00Z", session_id: "app_1",
  tonight: true, merge: true, stop: "",
};
const WORKING: CodingCardView = {
  id: "code:chat_3", kind: "code", lane: "working", title: "Rename the module", tool: "jarvis",
  folder: "D:\\code\\shop", folder_name: "shop", branch: "", pr: null, check: "",
  why: "Working on it.", at: "2026-12-06T12:00:00Z", thread_id: "chat_3",
  tonight: true, merge: false, stop: "turn", turn_id: "turn_9",
};

function boardData(cards: CodingCardView[] = [NEEDS, READY, WORKING]) {
  const counts: Record<string, number> = { queued: 0, working: 0, needs_you: 0, ready: 0, merged: 0 };
  for (const c of cards) counts[c.lane] += 1;
  return { cards, parents: {}, counts, truncated: false };
}

function lookCalls() {
  return api.gets.filter((p) => p.startsWith("/board/coding/tonight") || p.startsWith("/board/coding/merge"));
}

beforeEach(() => {
  api.gets = [];
  api.posts = [];
  api.board = boardData();
  api.mergeRefusal = null;
  dnd.props = null;
});
afterEach(() => cleanup());

describe("the drop rule", () => {
  it("to Queued queues tonight, Ready to review to Merged merges, nothing else does anything", () => {
    expect(codingDropAction("needs_you", "queued")).toBe("queue_tonight");
    expect(codingDropAction("ready", "queued")).toBe("queue_tonight");
    expect(codingDropAction("merged", "queued")).toBe("queue_tonight");
    expect(codingDropAction("ready", "merged")).toBe("land");
    expect(codingDropAction("needs_you", "merged")).toBeNull();
    expect(codingDropAction("working", "merged")).toBeNull();
    expect(codingDropAction("needs_you", "ready")).toBeNull();
    expect(codingDropAction("ready", "working")).toBeNull();
    expect(codingDropAction("queued", "queued")).toBeNull();
    // A card that cannot says so.
    expect(codingDropAction("needs_you", "queued", { tonight: false })).toBeNull();
    expect(codingDropAction("ready", "merged", { merge: false })).toBeNull();
  });

  it("one main button per lane, the rest in Move to…", () => {
    expect(mainButton(NEEDS)).toEqual({ label: "Answer", act: "open" });
    expect(mainButton(READY)).toEqual({ label: "Merge", act: "land" });
    expect(mainButton(WORKING)).toBeNull();
    expect(moveChoices(NEEDS).map((c) => c.label)).toEqual(["Queued", "Open a pull request"]);
    expect(moveChoices(READY).map((c) => c.label)).toEqual(["Queued", "Merged", "Open a pull request"]);
    expect(moveChoices(WORKING).map((c) => c.label)).toEqual(["Queued", "Stop"]);
    expect(moveChoices({ ...NEEDS, tonight: false }).map((c) => c.label)).toEqual(["Open a pull request"]);
  });
});

async function dropOn(card: CodingCardView, to: string) {
  await waitFor(() => expect(dnd.props).not.toBeNull());
  const onDragEnd = dnd.props!.onDragEnd as (e: unknown) => void;
  act(() => onDragEnd({ active: { id: card.id, data: { current: { lane: card.lane, card } } }, over: { id: to } }));
}

describe("the drag and the Move to… menu reach the same act", () => {
  it("a drag onto Queued opens Do this tonight?, and Queue it puts the card on Tonight's list", async () => {
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    // The pointer, touch and keyboard drags all end in this one handler.
    const sensors = (dnd.props!.sensors as { sensor: { name?: string } }[]).map((s) => s.sensor.name);
    expect(sensors).toEqual(expect.arrayContaining(["KeyboardSensor", "PointerSensor", "TouchSensor"]));
    await dropOn(NEEDS, "queued");
    const card = await screen.findByTestId("coding-tonight-card");
    expect(within(card).getByRole("heading", { name: "Do this tonight?" })).toBeInTheDocument();
    expect(await within(card).findByTestId("coding-tonight-sentence")).toHaveTextContent(
      "It carries on in this session tonight, on its own branch ij/fix-cart.",
    );
    expect(lookCalls()).toEqual(["/board/coding/tonight?card=code%3Achat_1"]);
    expect(api.posts).toEqual([]);
    fireEvent.click(within(card).getByTestId("coding-tonight-confirm"));
    await waitFor(() => expect(api.posts).toEqual([{ path: "/build/night", body: { from: { kind: "code", id: "chat_1" } } }]));
    expect(await screen.findByTestId("coding-board-note")).toHaveTextContent("On Tonight's list.");
  });

  it("the Move to… menu, with the keyboard alone, reaches the same Do this tonight? and the same press", async () => {
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    const move = screen.getByTestId("coding-move-code:chat_1");
    expect(move).toHaveTextContent("Move to…");
    move.focus();
    fireEvent.keyDown(move, { key: "Enter" });
    fireEvent.click(move); // a button's Enter is its click
    const menu = await screen.findByRole("menu", { name: "Move to…" });
    const first = within(menu).getAllByRole("menuitem")[0];
    await waitFor(() => expect(document.activeElement).toBe(first));
    expect(first).toHaveTextContent("Queued");
    fireEvent.keyDown(menu, { key: "ArrowDown" });
    expect(document.activeElement).toHaveTextContent("Open a pull request");
    fireEvent.keyDown(menu, { key: "ArrowUp" });
    expect(document.activeElement).toBe(first);
    fireEvent.click(first);
    const card = await screen.findByTestId("coding-tonight-card");
    expect(lookCalls()).toEqual(["/board/coding/tonight?card=code%3Achat_1"]);
    fireEvent.click(await within(card).findByTestId("coding-tonight-confirm"));
    await waitFor(() => expect(api.posts).toEqual([{ path: "/build/night", body: { from: { kind: "code", id: "chat_1" } } }]));
  });

  it("a drag from Ready to review onto Merged, and the card's Merge, open the same merge card; Merge it sends its id", async () => {
    render(<CodingBoard />);
    await screen.findByText("Add CSV export");
    await dropOn(READY, "merged");
    const card = await screen.findByTestId("coding-merge-card");
    expect(within(card).getByRole("heading", { name: "Merge Add CSV export?" })).toBeInTheDocument();
    expect(await within(card).findByText("export.py")).toBeInTheDocument();
    expect(within(card).getByText(/Into/)).toHaveTextContent("Into main in D:\\code\\shop");
    expect(api.posts).toEqual([]);
    fireEvent.click(within(card).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByTestId("coding-merge-card")).toBeNull());

    fireEvent.click(screen.getByTestId("coding-main-tool:app_1"));
    const again = await screen.findByTestId("coding-merge-card");
    expect(lookCalls()).toEqual([
      "/board/coding/merge?card=tool%3Aapp_1",
      "/board/coding/merge?card=tool%3Aapp_1",
    ]);
    fireEvent.click(await within(again).findByTestId("merge-confirm"));
    await waitFor(() =>
      expect(api.posts).toEqual([{ path: "/board/coding/merge", body: { card: "tool:app_1", preview_id: "lp_one" } }]),
    );
    expect(await within(again).findByTestId("coding-merge-running")).toBeInTheDocument();
    // Never the retired words.
    expect(document.body.textContent).not.toMatch(/Landed|\bland\b|\bgreen\b/i);
  });

  it("a drop between other lanes reads nothing and posts nothing", async () => {
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    await dropOn(NEEDS, "merged");
    await dropOn(NEEDS, "ready");
    await dropOn(READY, "working");
    await dropOn(WORKING, "needs_you");
    await dropOn({ ...NEEDS, tonight: false }, "queued");
    expect(lookCalls()).toEqual([]);
    expect(api.posts).toEqual([]);
    expect(screen.queryByTestId("coding-tonight-card")).toBeNull();
    expect(screen.queryByTestId("coding-merge-card")).toBeNull();
  });

  it("Stop, in Move to… while it works, stops that reply", async () => {
    render(<CodingBoard />);
    await screen.findByText("Rename the module");
    fireEvent.click(screen.getByTestId("coding-move-code:chat_3"));
    fireEvent.click(await screen.findByTestId("coding-move-stop"));
    await waitFor(() => expect(api.posts).toEqual([{ path: "/chat/turns/turn_9/stop", body: {} }]));
  });

  it("Stop goes to the route of what runs: a night task's cancel, a Build › Code reply's interrupt", async () => {
    const night: CodingCardView = {
      id: "night:nt_1", kind: "night", lane: "working", title: "Tidy the docs", tool: "jarvis",
      folder: "D:\\code\\shop", folder_name: "shop", branch: "", pr: null, check: "",
      why: "Working on it.", at: "2026-12-06T12:00:00Z", task_id: "nt_1",
      tonight: false, merge: false, stop: "night",
    };
    const tool: CodingCardView = {
      id: "tool:app_7", kind: "tool", lane: "working", title: "Speed up search", tool: "codex",
      folder: "D:\\code\\shop", folder_name: "shop", branch: "", pr: null, check: "",
      why: "Working on it.", at: "2026-12-06T12:00:00Z", session_id: "app_7",
      tonight: true, merge: false, stop: "tool",
    };
    api.board = boardData([night, tool]);
    render(<CodingBoard />);
    await screen.findByText("Tidy the docs");
    fireEvent.click(screen.getByTestId("coding-move-night:nt_1"));
    fireEvent.click(await screen.findByTestId("coding-move-stop"));
    await waitFor(() => expect(api.posts).toEqual([{ path: "/build/night/nt_1/cancel", body: {} }]));
    fireEvent.click(screen.getByTestId("coding-move-tool:app_7"));
    fireEvent.click(await screen.findByTestId("coding-move-stop"));
    await waitFor(() =>
      expect(api.posts).toEqual([
        { path: "/build/night/nt_1/cancel", body: {} },
        { path: "/build/app/sessions/app_7/interrupt", body: {} },
      ]),
    );
  });

  it("Escape closes the Move to… menu and chooses nothing", async () => {
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    fireEvent.click(screen.getByTestId("coding-move-code:chat_1"));
    const menu = await screen.findByRole("menu", { name: "Move to…" });
    fireEvent.keyDown(menu, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu", { name: "Move to…" })).toBeNull());
    expect(lookCalls()).toEqual([]);
    expect(api.posts).toEqual([]);
  });

  it("a merge refused because something changed shows the words and the NEW preview, and Merge it then sends the new id", async () => {
    render(<CodingBoard />);
    await screen.findByText("Add CSV export");
    fireEvent.click(screen.getByTestId("coding-main-tool:app_1"));
    const card = await screen.findByTestId("coding-merge-card");
    expect(await within(card).findByText("export.py")).toBeInTheDocument();
    const fresh = mergeLook("tool:app_1");
    fresh.landing.id = "lp_two";
    fresh.landing.steps[0].files = [{ path: "import.py", status: "created", added: 3, removed: 0 }];
    const words = "Something changed since you looked (a branch or main moved), so nothing was merged. Look again.";
    api.mergeRefusal = new api.ApiError(words, 409, false, { detail: words, preview: fresh });
    fireEvent.click(within(card).getByTestId("merge-confirm"));
    expect(await within(card).findByTestId("coding-merge-problem")).toHaveTextContent(words);
    expect(await within(card).findByText("import.py")).toBeInTheDocument();
    expect(within(card).queryByText("export.py")).toBeNull();
    api.mergeRefusal = null;
    fireEvent.click(within(card).getByTestId("merge-confirm"));
    await waitFor(() =>
      expect(api.posts).toEqual([
        { path: "/board/coding/merge", body: { card: "tool:app_1", preview_id: "lp_one" } },
        { path: "/board/coding/merge", body: { card: "tool:app_1", preview_id: "lp_two" } },
      ]),
    );
  });

  it("Answer opens the session", async () => {
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    const answer = screen.getByTestId("coding-main-code:chat_1");
    expect(answer).toHaveTextContent("Answer");
    expect(answer.getAttribute("href")).toContain("session=chat_1");
  });
});

describe("a project's page", () => {
  it("reads only the project's coding cards, and shows nothing while it has none", async () => {
    api.board = boardData([]);
    const view = render(<CodingBoard projectId="p1" embedded />);
    await waitFor(() => expect(api.gets).toContain("/board/coding?project_id=p1"));
    expect(view.container.textContent).toBe("");
    cleanup();
    api.board = boardData([NEEDS]);
    render(<CodingBoard projectId="p1" embedded />);
    expect(await screen.findByText("Fix the cart")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "Coding" })).toBeInTheDocument();
  });
});
