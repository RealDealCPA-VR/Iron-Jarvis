/**
 * v1.799.0 — Contextual Swarm / Hive Visualizer UI tests.
 *
 * Covers:
 * - Pure data layer: decodeSwarmSnapshot, mergeSwarmIncrement, eventsHaveSwarm,
 *   swarmStateAt timeline scrubbing, hiveLayout zero-overlap geometry
 * - SwarmPane UI: all 4 sub-tabs (Graph Hive + Mentions, Overview, Board, Members),
 *   scrubber stepping + playback + Live snap, Expand/Dock overlay + Esc close,
 *   incremental ?after= polling and zero polling when hidden
 * - Contextual guardrails: CodePanes & BuildCodeView render ZERO Swarm UI for
 *   regular sessions, and show header pill + Swarm tab when has_swarm or a
 *   swarm tool event is present.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  gets: {} as Record<string, unknown>,
  calls: [] as string[],
}));

vi.mock("@/lib/api", () => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError: FakeApiError,
    get: (path: string) => {
      H.calls.push(path);
      const r = H.gets[path];
      if (r === undefined) return Promise.reject(new FakeApiError(`unmocked GET ${path}`, 404));
      const val = typeof r === "function" ? (r as (p: string) => unknown)(path) : r;
      if (val instanceof Error) return Promise.reject(val);
      return Promise.resolve(val);
    },
    post: () => Promise.resolve({}),
    put: () => Promise.resolve({}),
    patch: () => Promise.resolve({}),
    del: () => Promise.resolve({}),
    ijToken: () => "",
    API_BASE: "http://127.0.0.1:8787",
  };
});

vi.mock("@/lib/useChatStream", () => ({
  streamSSE: async function* () {},
  useLiveText: (s: { text?: string }) => s?.text ?? "",
}));

vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => null }));

vi.mock("@/lib/buildWatching", () => ({
  LOOKING_BEAT_MS: 60_000,
  noteLooking: () => {},
  stopLooking: () => {},
}));

vi.mock("@/components/RemoteChip", () => ({
  RemoteChip: ({ testId }: { testId?: string }) => <span data-testid={testId ?? "remote-chip"} />,
}));

import {
  decodeSwarmSnapshot,
  eventsHaveSwarm,
  hiveLayout,
  memberPositionsInHex,
  mergeSwarmIncrement,
  swarmStateAt,
  tokenizeSwarmMentions,
} from "@/lib/buildSwarm";
import {
  decodeCodeSession,
  decodeCodeSessionView,
  decodeCodingTools,
  type CodeEvent,
} from "@/lib/buildApp";
import { SWARM_LIVE_POLL_MS, SwarmPane } from "@/components/buildCode/SwarmPane";
import { Modal } from "@/components/Modal";
import { CODE_PANE_TABS, CodePanes } from "@/components/buildCode/CodePanes";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";

const SAMPLE_RAW_SWARM = {
  active: true,
  source: "antigravity",
  title: "Milestone 2 Swarm",
  live: true,
  goal: {
    title: "Ship Swarm Visualizer",
    line: "Build backend endpoint and Hive UI with zero visual regressions.",
  },
  threads: [
    {
      id: "backend",
      title: "Backend API",
      goal: "Expose /swarm snapshot endpoint",
      tasks: ["be-doer", "be-reviewer"],
    },
    {
      id: "frontend",
      title: "Frontend Hive",
      goal: "Render honeycomb graph and timeline scrubber",
      tasks: ["fe-doer"],
    },
  ],
  members: [
    {
      name: "coordinator",
      role: "coordinator",
      harness: "antigravity",
      model: "gemini-3.1-pro",
      state: "waiting",
      killed: false,
      task: "Coordinate Milestone 2",
      last_read_seq: 4,
      last_post_seq: 1,
      last_post_time: "2026-12-24 14:00:00",
    },
    {
      name: "be-doer",
      role: "worker",
      harness: "claude-code",
      model: "claude-sonnet-5",
      state: "waiting",
      killed: false,
      task: "Implement swarm_view.py",
      last_read_seq: 4,
      last_post_seq: 2,
      last_post_time: "2026-12-24 14:05:10",
    },
    {
      name: "be-reviewer",
      role: "worker",
      harness: "pi",
      model: "gpt-5.4",
      state: "working",
      killed: false,
      task: "Review backend diff",
      last_read_seq: 4,
      last_post_seq: 3,
      last_post_time: "2026-12-24 14:07:22",
    },
    {
      name: "fe-doer",
      role: "worker",
      harness: "antigravity",
      model: "gemini-3.1-pro",
      state: "working",
      killed: false,
      task: "Build SwarmPane.tsx",
      last_read_seq: 4,
      last_post_seq: 4,
      last_post_time: "2026-12-24 14:09:45",
    },
  ],
  messages: [
    {
      seq: 1,
      agent: "coordinator",
      text: "@be-doer @fe-doer Start Milestone 2 implementation.",
      mentions: ["be-doer", "fe-doer"],
      time: "2026-12-24 14:00:00",
      done: false,
    },
    {
      seq: 2,
      agent: "be-doer",
      text: "@be-reviewer [done] Backend /swarm route ready for review.",
      mentions: ["be-reviewer"],
      time: "2026-12-24 14:05:10",
      done: true,
    },
    {
      seq: 3,
      agent: "be-reviewer",
      text: "@coordinator [done] Backend review green (18/18 passed).",
      mentions: ["coordinator"],
      time: "2026-12-24 14:07:22",
      done: true,
    },
    {
      seq: 4,
      agent: "fe-doer",
      text: "@coordinator Wiring Hive SVG scrubber and Mentions graph now.",
      mentions: ["coordinator"],
      time: "2026-12-24 14:09:45",
      done: false,
    },
  ],
  head: 4,
  truncated: false,
  updated_at: 1735050000,
};

const RAW_TOOLS = {
  harnesses: [
    {
      id: "antigravity",
      label: "Antigravity",
      installed: true,
      signed_in: true,
      own_sign_in: true,
      modes: [{ id: "own", label: "Antigravity's own rules", dangerous: false, about: "" }],
      hidden_modes: [],
      models: [{ id: "gemini-3.1-pro", label: "Gemini 3.1 Pro" }],
      efforts: ["low", "high"],
      accounts: [],
      commands: [],
    },
  ],
};

function makeRawSession(over: Record<string, unknown> = {}) {
  return {
    id: "app_swarm_1",
    harness: "antigravity",
    folder: "C:\\work\\repo",
    title: "Swarm Session",
    account: "",
    model: "gemini-3.1-pro",
    effort: "high",
    mode: "own",
    harness_session_id: "fa0048f0-6480-4831-bb4d-767c9955dc6a",
    created_at: "2026-12-24T14:00:00Z",
    updated_at: "2026-12-24T14:09:45Z",
    archived_at: null,
    last_error: "",
    ...over,
  };
}

beforeEach(() => {
  window.localStorage.clear();
  H.calls = [];
  H.gets = {
    "/build/app/harnesses": RAW_TOOLS,
    "/build/app/sessions": { sessions: [makeRawSession()] },
    "/build/app/sessions/app_swarm_1/changes": { source: "git", words: "Changes", changes: [], files: 0 },
    "/build/app/sessions/app_swarm_1/usage": {
      harness: "antigravity",
      account: null,
      seen: null,
      totals: { replies: 0, input: 0, output: 0, cache_read: 0, cost_usd: null, list_price: false, cost_reported_by: "" },
    },
    "/build/app/sessions/app_swarm_1/overview": {
      folder: "C:\\work\\repo",
      folder_exists: true,
      git: { repo: true, branch: "main", detached: false },
      rules: [],
      tool_running: false,
      programs: [],
    },
    "/build/app/sessions/app_swarm_1/swarm": SAMPLE_RAW_SWARM,
    "/build/app/disk?folder=C%3A%5Cwork%5Crepo": { sessions: [] },
    "/editor/options": { editors: [], preferred: "" },
    "/peers": { peers: [] },
  };
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

// ── 1. Pure helpers: decoding, merging, event detection, timeline, layout ───

describe("lib/buildSwarm pure logic", () => {
  it("decodeSwarmSnapshot decodes valid snapshots, deduplicates/sorts messages, and rejects non-objects", () => {
    expect(decodeSwarmSnapshot(null)).toBeNull();
    expect(decodeSwarmSnapshot("bad")).toBeNull();

    const snap = decodeSwarmSnapshot({
      ...SAMPLE_RAW_SWARM,
      messages: [
        SAMPLE_RAW_SWARM.messages[2],
        SAMPLE_RAW_SWARM.messages[0],
        { ...SAMPLE_RAW_SWARM.messages[0], text: "Updated seq 1" },
        { seq: -1, agent: "bad", text: "skip" },
      ],
    })!;
    expect(snap.active).toBe(true);
    expect(snap.source).toBe("antigravity");
    expect(snap.title).toBe("Milestone 2 Swarm");
    expect(snap.goal?.title).toBe("Ship Swarm Visualizer");
    expect(snap.threads).toHaveLength(2);
    expect(snap.members).toHaveLength(4);
    expect(snap.messages.map((m) => m.seq)).toEqual([1, 3]);
    expect(snap.messages[0].text).toBe("Updated seq 1");
    expect(snap.head).toBe(4);
  });

  it("mergeSwarmIncrement merges ?after= incremental messages cleanly without duplicates and resets on new swarm", () => {
    const base = decodeSwarmSnapshot(SAMPLE_RAW_SWARM)!;
    const inc = decodeSwarmSnapshot({
      ...SAMPLE_RAW_SWARM,
      live: false,
      messages: [
        SAMPLE_RAW_SWARM.messages[3], // overlapping seq 4
        {
          seq: 5,
          agent: "fe-doer",
          text: "@coordinator [done] Frontend Hive complete.",
          mentions: ["coordinator"],
          time: "2026-12-24 14:12:00",
          done: true,
        },
      ],
      head: 5,
    })!;

    const merged = mergeSwarmIncrement(base, inc);
    expect(merged.messages.map((m) => m.seq)).toEqual([1, 2, 3, 4, 5]);
    expect(merged.head).toBe(5);
    expect(merged.live).toBe(false);

    // Empty incremental tick keeps prior messages intact.
    const emptyTick = decodeSwarmSnapshot({ ...SAMPLE_RAW_SWARM, messages: [], head: 5, live: false })!;
    const stillMerged = mergeSwarmIncrement(merged, emptyTick);
    expect(stillMerged.messages.map((m) => m.seq)).toEqual([1, 2, 3, 4, 5]);

    // Backwards head resets to the new swarm cleanly.
    const restarted = decodeSwarmSnapshot({
      ...SAMPLE_RAW_SWARM,
      title: "Fresh Swarm",
      messages: [{ seq: 1, agent: "coordinator", text: "New run", mentions: [], time: "15:00:00", done: false }],
      head: 1,
    })!;
    const afterReset = mergeSwarmIncrement(merged, restarted);
    expect(afterReset.title).toBe("Fresh Swarm");
    expect(afterReset.messages.map((m) => m.seq)).toEqual([1]);
  });

  it("decodeCodeSession / decodeCodeSessionView decode optional has_swarm and eventsHaveSwarm detects swarm tool calls only", () => {
    const plain = decodeCodeSession(makeRawSession())!;
    expect(plain.hasSwarm).toBeUndefined();

    const flagged = decodeCodeSession(makeRawSession({ has_swarm: true }))!;
    expect(flagged.hasSwarm).toBe(true);

    const fromView = decodeCodeSessionView({
      session: makeRawSession(),
      events: [],
      running: false,
      pending: [],
      has_swarm: true,
    })!;
    expect(fromView.session.hasSwarm).toBe(true);

    const regularEvents: CodeEvent[] = [
      {
        type: "tool",
        at: "t1",
        item: "i1",
        kind: "read",
        name: "read_file",
        title: "Read CLAUDE.md",
        input: "",
        status: "done",
        output: "",
        path: "CLAUDE.md",
        line: null,
        diff: "",
      },
      {
        type: "tool",
        at: "t2",
        item: "i2",
        kind: "command",
        name: "Bash",
        title: "Run tests",
        input: "",
        status: "done",
        output: "",
        path: "",
        line: null,
        diff: "",
      },
    ];
    expect(eventsHaveSwarm(regularEvents)).toBe(false);

    const swarmEvents: CodeEvent[] = [
      ...regularEvents,
      {
        type: "tool",
        at: "t3",
        item: "i3",
        kind: "other",
        name: "default_api:swarm",
        title: "Add worker",
        input: "",
        status: "done",
        output: "",
        path: "",
        line: null,
        diff: "",
      },
    ];
    expect(eventsHaveSwarm(swarmEvents)).toBe(true);
  });

  it("swarmStateAt reconstructs member states, thread counts, and active/waiting edges across timeline scrub points", () => {
    const snap = decodeSwarmSnapshot(SAMPLE_RAW_SWARM)!;

    // Step #1: coordinator dispatched be-doer and fe-doer; nobody done yet.
    const at1 = swarmStateAt(snap, 1);
    expect(at1.atHead).toBe(false);
    expect(at1.activeMessage?.seq).toBe(1);
    expect(at1.doneTasks).toBe(0);
    expect(at1.totalTasks).toBe(3);
    expect(at1.memberStates["be-doer"]).toBe("working");
    expect(at1.memberStates["fe-doer"]).toBe("working");
    expect(at1.activeEdges.map((e) => `${e.from}->${e.to}`)).toEqual([
      "coordinator->be-doer",
      "coordinator->fe-doer",
    ]);

    // Step #2: be-doer posted [done] and handed off to be-reviewer.
    const at2 = swarmStateAt(snap, 2);
    expect(at2.memberStates["be-doer"]).toBe("done");
    expect(at2.memberStates["be-reviewer"]).toBe("working");
    expect(at2.threads.find((t) => t.id === "backend")?.doneCount).toBe(1);
    expect(at2.threads.find((t) => t.id === "backend")?.allDone).toBe(false);
    expect(at2.activeEdges.map((e) => `${e.from}->${e.to}`)).toEqual(["be-doer->be-reviewer"]);
    // Coordinator is still waiting on fe-doer from #1.
    expect(at2.waitingEdges.some((e) => e.from === "coordinator" && e.to === "fe-doer")).toBe(true);

    // Step #3: be-reviewer posted [done] -> Backend thread is 2/2 allDone!
    const at3 = swarmStateAt(snap, 3);
    expect(at3.threads.find((t) => t.id === "backend")?.doneCount).toBe(2);
    expect(at3.threads.find((t) => t.id === "backend")?.allDone).toBe(true);
    expect(at3.doneTasks).toBe(2);

    // Step #4 (head): combines live roster + completed markers.
    const at4 = swarmStateAt(snap, 4);
    expect(at4.atHead).toBe(true);
    expect(at4.memberStates["be-doer"]).toBe("done");
    // be-reviewer is "working" in live roster -> respected at head.
    expect(at4.memberStates["be-reviewer"]).toBe("working");
    expect(at4.memberStates["fe-doer"]).toBe("working");
    expect(at4.mentionEdges.length).toBeGreaterThanOrEqual(4);
  });

  it("hiveLayout places Coordinator at (0,0) and guarantees zero overlap for 1..10 threads", () => {
    const radius = 84;
    const gap = 14;
    const minAllowedDist = Math.sqrt(3) * radius;

    for (const count of [1, 2, 3, 4, 5, 6, 10]) {
      const threads = Array.from({ length: count }, (_, i) => ({ id: `t${i + 1}` }));
      const layout = hiveLayout(threads, { radius, gap });
      expect(layout.coordinator.cx).toBe(0);
      expect(layout.coordinator.cy).toBe(0);
      expect(layout.threads).toHaveLength(count);
      expect(layout.viewBox.width).toBeGreaterThan(0);
      expect(layout.viewBox.height).toBeGreaterThan(0);

      // Pairwise non-overlap across every hexagon (coordinator + all thread hexes).
      for (let i = 0; i < layout.all.length; i += 1) {
        for (let j = i + 1; j < layout.all.length; j += 1) {
          const a = layout.all[i];
          const b = layout.all[j];
          const d = Math.hypot(a.cx - b.cx, a.cy - b.cy);
          expect(d, `overlap in count=${count} between ${a.id} and ${b.id}`).toBeGreaterThanOrEqual(minAllowedDist - 0.5);
        }
      }
    }

    // Member positions fit cleanly inside the thread hex.
    const pts = memberPositionsInHex(100, 50, 84, 4);
    expect(pts).toHaveLength(4);
    for (const p of pts) {
      expect(Math.hypot(p.x - 100, p.y - 50)).toBeLessThan(84);
    }
  });

  it("swarmStateAt re-activates previously-done members on explicit multi-round [done] handoffs while keeping @all inert for done members", () => {
    const multiRound = decodeSwarmSnapshot({
      ...SAMPLE_RAW_SWARM,
      threads: [{ id: "fe", title: "Frontend", goal: "Build & review", tasks: ["fe-doer", "fe-reviewer"] }],
      members: [
        { name: "coordinator", role: "coordinator", harness: "antigravity", model: "", state: "waiting", killed: false, task: "", last_read_seq: 5, last_post_seq: 1, last_post_time: "" },
        { name: "fe-doer", role: "worker", harness: "antigravity", model: "", state: "waiting", killed: false, task: "", last_read_seq: 5, last_post_seq: 4, last_post_time: "" },
        { name: "fe-reviewer", role: "worker", harness: "claude-code", model: "", state: "waiting", killed: false, task: "", last_read_seq: 5, last_post_seq: 3, last_post_time: "" },
      ],
      messages: [
        { seq: 1, agent: "coordinator", text: "@fe-doer start", mentions: ["fe-doer"], time: "14:00:00", done: false },
        { seq: 2, agent: "fe-doer", text: "@fe-reviewer [done] round 1", mentions: ["fe-reviewer"], time: "14:01:00", done: true },
        { seq: 3, agent: "fe-reviewer", text: "@fe-doer [done] round 1 feedback", mentions: ["fe-doer"], time: "14:02:00", done: true },
        { seq: 4, agent: "fe-doer", text: "@fe-reviewer [done] round 2 fixed", mentions: ["fe-reviewer"], time: "14:03:00", done: true },
        { seq: 5, agent: "coordinator", text: "@all status check", mentions: ["all"], time: "14:04:00", done: false },
      ],
      head: 5,
    })!;

    // At #3: fe-reviewer posted [done] and explicitly handed back to fe-doer -> fe-doer is working again!
    const at3 = swarmStateAt(multiRound, 3);
    expect(at3.memberStates["fe-reviewer"]).toBe("done");
    expect(at3.memberStates["fe-doer"]).toBe("working");
    expect(at3.threads[0].doneCount).toBe(1);

    // At #4: fe-doer posted [done] and explicitly handed back to fe-reviewer -> fe-reviewer is working again (not stuck done)!
    const at4 = swarmStateAt(multiRound, 4);
    expect(at4.memberStates["fe-doer"]).toBe("done");
    expect(at4.memberStates["fe-reviewer"]).toBe("working");
    expect(at4.threads[0].doneCount).toBe(1);
    expect(at4.threads[0].allDone).toBe(false);

    // At #5 (head): @all broadcast does NOT undo fe-doer's done status.
    const at5 = swarmStateAt(multiRound, 5);
    expect(at5.memberStates["fe-doer"]).toBe("done");
  });

  it("tokenizeSwarmMentions ignores emails, URLs, and scoped packages while highlighting real @mentions", () => {
    const tokens = tokenizeSwarmMentions(
      "Notify @fe-reviewer and (@be-doer,@coordinator): contact user@example.com, a+b@foo.io, https://example.com/@handle, npm:@scope/pkg, or @types/react.",
    );
    const mentions = tokens.filter((t) => t.mention).map((t) => t.text);
    expect(mentions).toEqual(["@fe-reviewer", "@be-doer", "@coordinator"]);
  });
});

// ── 2. SwarmPane component tests ────────────────────────────────────────────

describe("SwarmPane UI", () => {
  it("renders all 4 sub-tabs: Graph (Hive + Mentions), Overview, Board (filterable), and Members", async () => {
    render(<SwarmPane sessionId="app_swarm_1" visible />);

    // Default tab is Graph -> Hive SVG shines immediately.
    const hive = await screen.findByTestId("swarm-hive-svg");
    expect(screen.getByTestId("swarm-title").textContent).toBe("Milestone 2 Swarm");
    expect(screen.getByTestId("swarm-status-badge").textContent).toContain("Live");
    expect(within(hive).getByTestId("swarm-hex-coordinator")).toBeInTheDocument();
    expect(within(hive).getByTestId("swarm-hex-backend")).toBeInTheDocument();
    expect(within(hive).getByTestId("swarm-hex-frontend")).toBeInTheDocument();
    // ToolMark brand marks render for known harnesses (claude-code, pi, antigravity).
    expect(hive.querySelector('[data-tool-mark="claude-code"]')).not.toBeNull();
    expect(hive.querySelector('[data-tool-mark="pi"]')).not.toBeNull();
    expect(hive.querySelector('[data-tool-mark="antigravity"]')).not.toBeNull();
    // Active message card shows #4.
    expect(screen.getByTestId("swarm-active-message").textContent).toContain("#4");
    expect(screen.getByTestId("swarm-active-message").textContent).toContain("fe-doer");
    expect(screen.getByTestId("swarm-legend")).toBeInTheDocument();

    // Switch Graph mode to Mentions.
    fireEvent.click(screen.getByTestId("swarm-graph-mode-mentions"));
    const mentions = screen.getByTestId("swarm-mentions-svg");
    expect(within(mentions).getByTestId("swarm-mention-node-coordinator")).toBeInTheDocument();
    expect(within(mentions).getByTestId("swarm-mention-node-fe-doer")).toBeInTheDocument();
    expect(mentions.querySelectorAll('[data-testid="swarm-edge-active"]').length).toBeGreaterThan(0);

    // Overview sub-tab: Goal card + thread progress cards.
    fireEvent.click(screen.getByTestId("swarm-subtab-overview"));
    const goalCard = screen.getByTestId("swarm-goal-card");
    expect(goalCard.textContent).toContain("Ship Swarm Visualizer");
    expect(goalCard.textContent).toContain("Build backend endpoint and Hive UI");
    expect(screen.getByTestId("swarm-overview-thread-backend").textContent).toContain("Backend API");
    expect(screen.getByTestId("swarm-overview-thread-frontend").textContent).toContain("Frontend Hive");

    // Board sub-tab: message stream + @mention pills + [done] badge + member filter.
    fireEvent.click(screen.getByTestId("swarm-subtab-board"));
    const board = screen.getByTestId("swarm-board-list");
    expect(within(board).getByTestId("swarm-msg-1")).toBeInTheDocument();
    expect(within(board).getByTestId("swarm-msg-done-2")).toBeInTheDocument();
    expect(within(board).getAllByTestId("swarm-mention-pill").length).toBeGreaterThan(0);

    fireEvent.click(screen.getByTestId("swarm-filter-be-reviewer"));
    expect(within(screen.getByTestId("swarm-board-list")).queryByTestId("swarm-msg-1")).toBeNull();
    expect(within(screen.getByTestId("swarm-board-list")).getByTestId("swarm-msg-2")).toBeInTheDocument();
    expect(within(screen.getByTestId("swarm-board-list")).getByTestId("swarm-msg-3")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("swarm-filter-all"));
    expect(within(screen.getByTestId("swarm-board-list")).getByTestId("swarm-msg-1")).toBeInTheDocument();

    // Members sub-tab: roster with ToolMark, role, model, state, task, last post.
    fireEvent.click(screen.getByTestId("swarm-subtab-members"));
    const beRow = screen.getByTestId("swarm-member-row-be-doer");
    expect(beRow.textContent).toContain("Worker");
    expect(beRow.textContent).toContain("claude-sonnet-5");
    expect(beRow.textContent).toContain("Implement swarm_view.py");
    expect(beRow.textContent).toContain("Last post #2");
    expect(beRow.querySelector('[data-tool-mark="claude-code"]')).not.toBeNull();
    expect(screen.getByTestId("swarm-member-state-be-doer").textContent).toBe("Done");
  });

  it("supports timeline stepping, scrubber slider, playback, and Live snap", async () => {
    render(<SwarmPane sessionId="app_swarm_1" visible />);
    await screen.findByTestId("swarm-hive-svg");

    // Initially snapped to head (#4).
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("4 of 4 · #4");
    expect(screen.getByTestId("swarm-jump-live").getAttribute("aria-pressed")).toBe("true");

    // Step to first message (|<).
    fireEvent.click(screen.getByTestId("swarm-step-first"));
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("1 of 4 · #1");
    expect(screen.getByTestId("swarm-active-message").textContent).toContain("Start Milestone 2 implementation.");
    expect(screen.getByTestId("swarm-coordinator-progress").textContent).toBe("0 of 3 done");
    expect(screen.getByTestId("swarm-jump-live").getAttribute("aria-pressed")).toBe("false");

    // Step forward (>) to #2 and #3.
    fireEvent.click(screen.getByTestId("swarm-step-next"));
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("2 of 4 · #2");
    expect(screen.getByTestId("swarm-thread-count-backend").textContent).toBe("1/2 done");

    // Scrub slider directly to index 2 (#3).
    fireEvent.change(screen.getByTestId("swarm-scrubber"), { target: { value: "2" } });
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("3 of 4 · #3");
    expect(screen.getByTestId("swarm-thread-count-backend").textContent).toBe("2/2 done");

    // Speed toggle cycles 1x -> 2x.
    expect(screen.getByTestId("swarm-play-speed").textContent).toBe("1x");
    fireEvent.click(screen.getByTestId("swarm-play-speed"));
    expect(screen.getByTestId("swarm-play-speed").textContent).toBe("2x");

    // Live button snaps right back to #4 head.
    fireEvent.click(screen.getByTestId("swarm-jump-live"));
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("4 of 4 · #4");
    expect(screen.getByTestId("swarm-jump-live").getAttribute("aria-pressed")).toBe("true");
  });

  it("plays through timeline messages automatically at 2x speed and stops cleanly at head", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<SwarmPane sessionId="app_swarm_1" visible />);
    await screen.findByTestId("swarm-hive-svg");

    fireEvent.click(screen.getByTestId("swarm-play-speed")); // 2x (600ms)
    fireEvent.click(screen.getByTestId("swarm-play-toggle")); // restarts from #1 because at head
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("1 of 4 · #1");

    await act(async () => {
      vi.advanceTimersByTime(650);
    });
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("2 of 4 · #2");

    await act(async () => {
      vi.advanceTimersByTime(1_300);
    });
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("4 of 4 · #4");
    expect(screen.getByTestId("swarm-jump-live").getAttribute("aria-pressed")).toBe("true");
  });

  it("toggles Expand / Dock overlay and closes on Escape", async () => {
    render(<SwarmPane sessionId="app_swarm_1" visible />);
    await screen.findByTestId("swarm-hive-svg");

    fireEvent.click(screen.getByTestId("swarm-expand-toggle"));
    expect(screen.getByTestId("swarm-expanded-overlay")).toBeInTheDocument();
    expect(screen.getByTestId("swarm-docked-placeholder")).toBeInTheDocument();
    expect(within(screen.getByTestId("swarm-expanded-overlay")).getByTestId("swarm-hive-svg")).toBeInTheDocument();

    // Pressing Escape docks it back.
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("swarm-expanded-overlay")).toBeNull();
    expect(screen.getByTestId("swarm-hive-svg")).toBeInTheDocument();

    // Re-expand and dock via button click.
    fireEvent.click(screen.getByTestId("swarm-expand-toggle"));
    expect(screen.getByTestId("swarm-expanded-overlay")).toBeInTheDocument();
    fireEvent.click(within(screen.getByTestId("swarm-expanded-overlay")).getByTestId("swarm-expand-toggle"));
    expect(screen.queryByTestId("swarm-expanded-overlay")).toBeNull();
  });

  it("expanded overlay locks body scroll, yields Escape to stacked top-most modals, and restores focus on close", async () => {
    const closeTop = vi.fn();
    const { rerender } = render(<SwarmPane sessionId="app_swarm_1" visible />);
    await screen.findByTestId("swarm-hive-svg");

    const expandBtn = screen.getByTestId("swarm-expand-toggle");
    expandBtn.focus();
    fireEvent.click(expandBtn);
    expect(screen.getByTestId("swarm-expanded-overlay")).toBeInTheDocument();
    expect(document.body.style.overflow).toBe("hidden");

    // Mount a second <Modal> on top -> Escape closes only the top Modal, leaving Swarm open.
    rerender(
      <>
        <SwarmPane sessionId="app_swarm_1" visible />
        <Modal label="Top dialog" onClose={closeTop}>
          <button type="button">Inside top</button>
        </Modal>
      </>,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(closeTop).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("swarm-expanded-overlay")).toBeInTheDocument();

    // Unmount top modal -> Swarm is top-most -> Escape docks it and restores body scroll + opener focus.
    rerender(<SwarmPane sessionId="app_swarm_1" visible />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("swarm-expanded-overlay")).toBeNull();
    expect(document.body.style.overflow).toBe("");
    expect(document.activeElement).toBe(screen.getByTestId("swarm-expand-toggle"));
  });

  it("does not highlight emails or npm:@scope packages as mention pills in rendered Board posts", async () => {
    H.gets["/build/app/sessions/app_swarm_1/swarm"] = {
      ...SAMPLE_RAW_SWARM,
      messages: [
        {
          seq: 1,
          agent: "coordinator",
          text: "@fe-doer email user@example.com and check npm:@scope/pkg + @types/react",
          mentions: ["fe-doer"],
          time: "2026-12-24 14:00:00",
          done: false,
        },
      ],
      head: 1,
    };
    render(<SwarmPane sessionId="app_swarm_1" visible />);
    await screen.findByTestId("swarm-hive-svg");
    const activeCard = screen.getByTestId("swarm-active-message");
    const pills = within(activeCard).getAllByTestId("swarm-mention-pill");
    expect(pills.map((el) => el.textContent)).toEqual(["@fe-doer"]);
  });

  it("keeps playback interval steady across live polls and pauses when switching off Graph sub-tab", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    H.gets["/build/app/sessions/app_swarm_1/swarm?after=4"] = {
      ...SAMPLE_RAW_SWARM,
      messages: [
        {
          seq: 5,
          agent: "fe-doer",
          text: "@coordinator live poll message",
          mentions: ["coordinator"],
          time: "2026-12-24 14:15:00",
          done: false,
        },
      ],
      head: 5,
      live: true,
    };

    render(<SwarmPane sessionId="app_swarm_1" visible />);
    await screen.findByTestId("swarm-hive-svg");

    // Start 1x playback (1200ms per step) from #1.
    fireEvent.click(screen.getByTestId("swarm-play-toggle"));
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("1 of 4 · #1");

    // Advance 2550ms -> live poll fires at 2500ms (updating messages to 5), AND playback still reached #3 cleanly!
    await act(async () => {
      vi.advanceTimersByTime(2_550);
    });
    await waitFor(() => expect(H.calls).toContain("/build/app/sessions/app_swarm_1/swarm?after=4"));
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("3 of 5 · #3");

    // Switching away from Graph sub-tab pauses playback immediately.
    fireEvent.click(screen.getByTestId("swarm-subtab-overview"));
    fireEvent.click(screen.getByTestId("swarm-subtab-graph"));
    expect(screen.getByTestId("swarm-play-toggle").getAttribute("aria-label")).toBe("Play timeline");
  });

  it("polls incrementally via ?after=<head> while visible and makes zero requests when visible is false", async () => {
    // Hidden mount -> zero fetches!
    const hiddenView = render(<SwarmPane sessionId="app_swarm_1" visible={false} />);
    expect(H.calls.filter((c) => c.includes("/swarm"))).toHaveLength(0);
    hiddenView.unmount();

    vi.useFakeTimers({ shouldAdvanceTime: true });
    H.gets["/build/app/sessions/app_swarm_1/swarm?after=4"] = {
      ...SAMPLE_RAW_SWARM,
      messages: [
        {
          seq: 5,
          agent: "fe-doer",
          text: "@coordinator [done] All UI checks passed.",
          mentions: ["coordinator"],
          time: "2026-12-24 14:15:00",
          done: true,
        },
      ],
      head: 5,
      live: false,
    };

    render(<SwarmPane sessionId="app_swarm_1" visible />);
    await screen.findByTestId("swarm-hive-svg");
    expect(H.calls).toContain("/build/app/sessions/app_swarm_1/swarm");

    await act(async () => {
      vi.advanceTimersByTime(SWARM_LIVE_POLL_MS + 50);
    });
    await waitFor(() => expect(H.calls).toContain("/build/app/sessions/app_swarm_1/swarm?after=4"));
    await waitFor(() => expect(screen.getByTestId("swarm-step-readout").textContent).toContain("5 of 5 · #5"));
    expect(screen.getByTestId("swarm-status-badge").textContent).toContain("Settled");
  });
});

// ── 3. Contextual Guardrail: CodePanes + BuildCodeView ──────────────────────

describe("Contextual Swarm visibility guardrail", () => {
  it("CodePanes renders ZERO Swarm tab when hasSwarm is false (preserving the exact 5 icon tabs)", () => {
    const session = decodeCodeSession(makeRawSession())!;
    const tools = decodeCodingTools(RAW_TOOLS);
    render(<CodePanes session={session} tools={tools} events={[]} running={false} hasSwarm={false} />);

    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(CODE_PANE_TABS.map((t) => t.label));
    expect(tabs).toHaveLength(5);
    expect(screen.queryByTestId("code-pane-tab-swarm")).toBeNull();
    expect(H.calls.some((c) => c.includes("/swarm"))).toBe(false);
  });

  it("CodePanes shows contextual Swarm tab ONLY when hasSwarm is true and mounts SwarmPane only while selected", async () => {
    const session = decodeCodeSession(makeRawSession({ has_swarm: true }))!;
    const tools = decodeCodingTools(RAW_TOOLS);
    render(<CodePanes session={session} tools={tools} events={[]} running={false} hasSwarm />);

    // 6th tab present, but SwarmPane not mounted while on Changes -> zero /swarm calls!
    const swarmTab = screen.getByTestId("code-pane-tab-swarm");
    expect(swarmTab).toBeInTheDocument();
    expect(H.calls.some((c) => c.includes("/swarm"))).toBe(false);

    // Click Swarm tab -> mounts SwarmPane and renders Hive.
    fireEvent.click(swarmTab);
    await screen.findByTestId("swarm-hive-svg");
    expect(H.calls).toContain("/build/app/sessions/app_swarm_1/swarm");

    // Switch back to Changes -> SwarmPane unmounts cleanly.
    fireEvent.click(screen.getByTestId("code-pane-tab-changes"));
    expect(screen.queryByTestId("swarm-pane")).toBeNull();
  });

  it("BuildCodeView hides Swarm pill & tab for regular sessions and opens Swarm in 1 click when has_swarm is true", async () => {
    // 1) Regular session: ZERO Swarm pill, ZERO Swarm tab.
    H.gets["/build/app/sessions/app_swarm_1"] = {
      session: makeRawSession(),
      events: [{ type: "user", at: "t1", text: "Fix bug" }],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
    };
    const plainView = render(<BuildCodeView initialSession="app_swarm_1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-session");
    expect(screen.queryByTestId("code-session-swarm-pill")).toBeNull();
    expect(screen.queryByTestId("code-pane-tab-swarm")).toBeNull();
    plainView.unmount();

    // 2) Swarm session (`has_swarm: true`): shows header pill and opens Swarm tab in 1 click!
    H.gets["/build/app/sessions/app_swarm_1"] = {
      session: makeRawSession({ has_swarm: true }),
      events: [{ type: "user", at: "t1", text: "/swarm build it" }],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
    };
    render(<BuildCodeView initialSession="app_swarm_1" onOpenedTerminal={() => {}} />);
    const pill = await screen.findByTestId("code-session-swarm-pill");
    expect(pill.textContent).toContain("Swarm");
    expect(screen.getByTestId("code-pane-tab-swarm")).toBeInTheDocument();

    fireEvent.click(pill);
    await screen.findByTestId("swarm-hive-svg");
  });

  it("BuildCodeView also reveals Swarm pill and tab when a swarm tool event occurred even without has_swarm flag", async () => {
    H.gets["/build/app/sessions/app_swarm_1"] = {
      session: makeRawSession(),
      events: [
        { type: "user", at: "t1", text: "/swarm go" },
        {
          type: "tool",
          at: "t2",
          item: "swarm_call_1",
          kind: "other",
          name: "swarm",
          title: "Spawn workers",
          input: "",
          status: "done",
          output: "",
          path: "",
          line: null,
          diff: "",
        },
      ],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
    };
    render(<BuildCodeView initialSession="app_swarm_1" onOpenedTerminal={() => {}} />);
    const pill = await screen.findByTestId("code-session-swarm-pill");
    expect(pill).toBeInTheDocument();
    expect(screen.getByTestId("code-pane-tab-swarm")).toBeInTheDocument();

    fireEvent.click(pill);
    await screen.findByTestId("swarm-hive-svg");
  });

  it("BuildCodeView parked with active={false} hides expanded Swarm overlay and pauses /swarm polling", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    H.gets["/build/app/sessions/app_swarm_1"] = {
      session: makeRawSession({ has_swarm: true }),
      events: [{ type: "user", at: "t1", text: "/swarm go" }],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
    };
    H.gets["/build/app/sessions/app_swarm_1/swarm?after=4"] = {
      ...SAMPLE_RAW_SWARM,
      messages: [],
      head: 4,
      live: true,
    };

    const view = render(<BuildCodeView active initialSession="app_swarm_1" onOpenedTerminal={() => {}} />);
    const pill = await screen.findByTestId("code-session-swarm-pill");
    fireEvent.click(pill);
    await screen.findByTestId("swarm-hive-svg");

    // Expand Swarm overlay while active.
    fireEvent.click(screen.getByTestId("swarm-expand-toggle"));
    expect(screen.getByTestId("swarm-expanded-overlay")).toBeInTheDocument();

    // Park Build › Code behind Terminal (`active={false}`): portal disappears & polling stops!
    const swarmCallsBeforePark = H.calls.filter((c) => c.includes("/swarm")).length;
    view.rerender(<BuildCodeView active={false} initialSession="app_swarm_1" onOpenedTerminal={() => {}} />);
    expect(screen.queryByTestId("swarm-expanded-overlay")).toBeNull();

    await act(async () => {
      vi.advanceTimersByTime(SWARM_LIVE_POLL_MS * 4);
    });
    expect(H.calls.filter((c) => c.includes("/swarm")).length).toBe(swarmCallsBeforePark);
  });
});
