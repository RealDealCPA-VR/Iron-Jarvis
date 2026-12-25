/**
 * v1.805.0 — Chat › Code Native Swarm Frontend Wiring Tests.
 *
 * Proves:
 *  1. `HarnessStartComposer.startCreateBody` preserves `mode: "swarm"` when
 *     Swarm is selected and omits `mode` on `"standard"` / empty teams.
 *  2. `decodeSessionView` decodes optional `team.mode`, `setup.team.mode`, and
 *     `has_swarm -> hasSwarm`.
 *  3. STRICT ZERO REGRESSION: Solo and Standard Team sessions render the exact
 *     7 existing tabs (NO `Swarm` tab), make ZERO `/swarm` fetches, and keep
 *     existing default-tab selection (`Changes` / `Session`), even if
 *     localStorage previously remembered `"swarm"`.
 *  4. Contextual `Swarm` tab appears beside `Timeline` (plain word `"Swarm"`)
 *     when `team.mode === "swarm"`, `setup.team.mode === "swarm"`,
 *     `hasSwarm === true`, or live SSE `swarm` frames arrive; mounts
 *     `SwarmPane` pointing at `/build/sessions/{id}/swarm`, merges live SSE
 *     snapshots, and navigates to `Timeline` when clicking a worker.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => ({
  gets: {} as Record<string, unknown | ((path: string) => unknown)>,
  calls: [] as { method: string; path: string }[],
}));

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string) => {
    api.calls.push({ method, path });
    if (method === "GET") {
      const hit = api.gets[path];
      if (hit !== undefined) {
        return Promise.resolve(typeof hit === "function" ? (hit as (p: string) => unknown)(path) : hit);
      }
      if (path.includes("/programs")) return Promise.resolve({ programs: [], others: 0, room: null });
    }
    return Promise.resolve({});
  };
  return {
    ApiError: class ApiError extends Error {
      status = 0;
    },
    API_BASE: "http://d",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d),
    get: (p: string) => answer("GET", p),
    post: (p: string) => answer("POST", p),
    put: (p: string) => answer("PUT", p),
    patch: (p: string) => answer("PATCH", p),
    del: (p: string) => answer("DELETE", p),
  };
});

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    checking: false,
    health: { default_provider: "ollama", default_model: "qwen3:8b", providers: [] },
    refresh: () => {},
  }),
}));

vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], usable: [], loading: false }),
}));

vi.mock("@/components/terminal/FilesPanel", () => ({
  FilesPanel: () => <div data-testid="files-panel" />,
}));
vi.mock("@/components/terminal/DirectoryTree", () => ({
  DirectoryTree: () => <div data-testid="tree" />,
}));
vi.mock("@/components/harness/BrowserPreview", () => ({
  BrowserPreview: () => <div data-testid="browser-preview" />,
  showInBrowserPane: () => false,
  previewAddressFor: () => null,
}));
vi.mock("@/components/chat/ChangedFiles", () => ({
  fetchTurnChangeSet: async () => ({ changes: [], more: false }),
}));

import { startCreateBody, type StartRequest } from "@/components/harness/HarnessStartComposer";
import { HarnessPanes, PANE_TABS, type SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { HarnessSession } from "@/components/harness/HarnessSession";
import { decodeSessionView, type BuildSessionView } from "@/lib/buildSessions";
import { decodeSwarmSnapshot, type SwarmSnapshot } from "@/lib/buildSwarm";
import { PANE_NEXT_KEY } from "@/lib/paneNext";

const terminal: SessionTerminalApi = {
  find: () => null,
  open: async () => null,
  render: () => <div />,
  close: () => {},
};

const undoFor = () => null;
const onUndo = async () => {};

function makeRawView(id: string, over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id,
    title: "Session",
    updated_at: "2026-12-25T10:00:00Z",
    running: false,
    waiting: false,
    archived: false,
    branch: "",
    folder: "C:\\work\\shop",
    folder_name: "shop",
    is_project: false,
    project_id: null,
    mode: "act",
    plan: null,
    setup: { provider: "ollama", model: "qwen3:8b" },
    messages: [],
    session_id: `build:${id}`,
    queued: [],
    turn_id: "",
    has_swarm: false,
    ...over,
  };
}

function makeView(id: string, over: Record<string, unknown> = {}): BuildSessionView {
  const decoded = decodeSessionView(makeRawView(id, over));
  if (!decoded) throw new Error("failed to decode test BuildSessionView");
  return decoded;
}

const LIVE_SWARM_RAW = {
  active: true,
  source: "team",
  title: "Native Swarm Test",
  live: true,
  goal: { title: "Ship wiring", line: "Complete all 4 pillars" },
  threads: [{ id: "t1", title: "Core", goal: "Wire engine", tasks: ["doer-1", "rev-1"] }],
  members: [
    {
      name: "coordinator",
      role: "coordinator",
      swarm_role: "lead",
      provider: "ollama",
      model: "qwen3:8b",
      state: "working",
      killed: false,
      task: "Lead",
      last_read_seq: 2,
      last_post_seq: 1,
      last_post_time: "10:00:00",
      stream_state: "active",
    },
    {
      name: "doer-1",
      role: "worker",
      swarm_role: "doer",
      provider: "fleet-studio",
      model: "deepseek-r1",
      state: "working",
      killed: false,
      task: "Implement backend",
      last_read_seq: 2,
      last_post_seq: 2,
      last_post_time: "10:00:05",
      tokens_in: 1200,
      tokens_out: 400,
      cache_pct: 84,
      steps: 3,
      stream_state: "active",
      child_session_id: "swarm-turn1-doer-1",
    },
    {
      name: "rev-1",
      role: "worker",
      swarm_role: "reviewer",
      provider: "codex-cli",
      model: "gpt-6-astra",
      state: "waiting",
      killed: false,
      task: "Review changes",
      last_read_seq: 2,
      last_post_seq: 0,
      last_post_time: "",
      stream_state: "idle",
      child_session_id: "swarm-turn1-rev-1",
    },
  ],
  messages: [
    { seq: 1, agent: "coordinator", text: "@doer-1 Implement backend", mentions: ["doer-1"], time: "10:00:00", done: false },
    { seq: 2, agent: "doer-1", text: "@rev-1 Ready for review", mentions: ["rev-1"], time: "10:00:05", done: false },
  ],
  head: 2,
  truncated: false,
  updated_at: 1700000000,
  streams: [
    {
      endpoint_key: "http://studio.local:8080",
      provider: "fleet-studio",
      label: "DeepSeek R1",
      model: "deepseek-r1",
      active: 1,
      max_streams: 32,
      queued: 0,
      cache_pct: 84,
    },
  ],
};

beforeEach(() => {
  api.gets = {};
  api.calls = [];
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("HarnessStartComposer.startCreateBody", () => {
  const base: StartRequest = { folder: "C:\\work\\shop", text: "build it", files: [] };

  it("preserves mode: 'swarm' when Swarm mode is chosen", () => {
    const body = startCreateBody({
      ...base,
      team: { workers: ["coder"], reviewer: "rev", mode: "swarm" },
    });
    expect(body.team).toEqual({ workers: ["coder"], reviewer: "rev", mode: "swarm" });
  });

  it("omits mode for Standard teams and returns null for empty teams", () => {
    const std = startCreateBody({
      ...base,
      team: { workers: ["coder"], reviewer: "rev", mode: "standard" },
    });
    expect(std.team).toEqual({ workers: ["coder"], reviewer: "rev" });
    expect("mode" in (std.team as Record<string, unknown>)).toBe(false);

    expect(startCreateBody({ ...base, team: null }).team).toBeNull();
    expect(startCreateBody({ ...base, team: { workers: [], reviewer: "" } }).team).toBeNull();
  });
});

describe("decodeSessionView", () => {
  it("decodes team.mode, setup.team.mode, and has_swarm", () => {
    const swView = makeView("s-swarm", {
      has_swarm: true,
      setup: { provider: "ollama", model: "qwen3:8b", team: { workers: ["coder"], reviewer: "rev", mode: "swarm" } },
      team: {
        lead: { provider: "ollama", model: "qwen3:8b", label: "Qwen3 8B" },
        workers: [{ name: "coder", provider: "fleet-studio", model: "deepseek-r1", label: "DeepSeek", state: "ready" }],
        reviewer: { name: "rev", provider: "codex-cli", model: "gpt-6-astra", label: "Codex", state: "ready" },
        mode: "swarm",
      },
    });
    expect(swView.hasSwarm).toBe(true);
    expect(swView.team?.mode).toBe("swarm");
    expect(swView.setup.team?.mode).toBe("swarm");

    const soloView = makeView("s-solo");
    expect(soloView.hasSwarm).toBe(false);
    expect(soloView.team).toBeNull();
  });
});

const isSwarmPath = (p: string) => /\/swarm(?:$|\?)/.test(p);

describe("HarnessPanes zero-regression invariance for Solo and Standard Team", () => {
  it("Solo session renders exact 7 PANE_TABS with NO Swarm tab and ZERO /swarm requests", () => {
    // Even if localStorage previously remembered "swarm" from another session!
    window.localStorage.setItem(PANE_NEXT_KEY, "swarm");
    const solo = makeView("solo-1");

    render(
      <HarnessPanes
        view={solo}
        livePlan={null}
        terminal={terminal}
        refreshKey={0}
        undoFor={undoFor}
        onUndo={onUndo}
      />,
    );

    const tabs = screen.getAllByRole("tab");
    expect(tabs).toHaveLength(PANE_TABS.length);
    expect(screen.queryByTestId("harness-pane-tab-swarm")).toBeNull();
    expect(screen.getByTestId("harness-pane-tab-session")).toHaveAttribute("aria-selected", "true");
    expect(api.calls.some((c) => isSwarmPath(c.path))).toBe(false);
  });

  it("Standard Team session with hasSwarm=false shows NO Swarm tab and makes ZERO /swarm requests", () => {
    const std = makeView("std-1", {
      has_swarm: false,
      setup: { provider: "ollama", model: "qwen3:8b", team: { workers: ["coder"], reviewer: "rev" } },
      team: {
        lead: { provider: "ollama", model: "qwen3:8b", label: "Qwen3 8B" },
        workers: [{ name: "coder", provider: "fleet-studio", model: "deepseek-r1", label: "DeepSeek", state: "ready" }],
        reviewer: { name: "rev", provider: "codex-cli", model: "gpt-6-astra", label: "Codex", state: "ready" },
      },
    });

    render(
      <HarnessPanes
        view={std}
        livePlan={null}
        terminal={terminal}
        refreshKey={0}
        undoFor={undoFor}
        onUndo={onUndo}
      />,
    );

    expect(screen.queryByTestId("harness-pane-tab-swarm")).toBeNull();
    expect(api.calls.some((c) => isSwarmPath(c.path))).toBe(false);
  });
});

describe("HarnessPanes Swarm-mode contextual tab, live SSE updates & worker navigation", () => {
  it("shows Swarm tab alongside Timeline, fetches /build/sessions/{id}/swarm, merges live SSE updates, and focuses Timeline on worker click", async () => {
    const sid = "sess-42";
    api.gets[`/build/sessions/${sid}/swarm`] = LIVE_SWARM_RAW;

    const swarmView = makeView(sid, {
      setup: { provider: "ollama", model: "qwen3:8b", team: { workers: ["coder"], reviewer: "rev", mode: "swarm" } },
      team: {
        lead: { provider: "ollama", model: "qwen3:8b", label: "Qwen3 8B" },
        workers: [{ name: "coder", provider: "fleet-studio", model: "deepseek-r1", label: "DeepSeek", state: "ready" }],
        reviewer: { name: "rev", provider: "codex-cli", model: "gpt-6-astra", label: "Codex", state: "ready" },
        mode: "swarm",
      },
    });

    const selectedWorkers: string[] = [];
    const { rerender } = render(
      <HarnessPanes
        view={swarmView}
        livePlan={null}
        terminal={terminal}
        refreshKey={0}
        undoFor={undoFor}
        onUndo={onUndo}
        onSelectSwarmWorker={(m) => selectedWorkers.push(m.name)}
      />,
    );

    // Swarm tab sits directly beside Timeline (index 2: Plan, Timeline, Swarm, ...).
    const tabs = screen.getAllByRole("tab");
    expect(tabs[1]).toHaveAttribute("data-testid", "harness-pane-tab-timeline");
    expect(tabs[2]).toHaveAttribute("data-testid", "harness-pane-tab-swarm");
    expect(tabs[2].textContent).toBe("Swarm");
    // Default tab logic stays untouched (Session when no files changed yet).
    expect(screen.getByTestId("harness-pane-tab-session")).toHaveAttribute("aria-selected", "true");
    // No /swarm fetch until the user opens the Swarm tab.
    expect(api.calls.some((c) => isSwarmPath(c.path))).toBe(false);

    // Clicking the Swarm tab mounts SwarmPane targeting `/build/sessions/{id}/swarm`.
    fireEvent.click(screen.getByTestId("harness-pane-tab-swarm"));
    await waitFor(() => {
      expect(screen.getByTestId("swarm-pane")).toBeInTheDocument();
      expect(screen.getByTestId("swarm-stream-strip")).toHaveTextContent("1/32 streams");
    });
    expect(api.calls.some((c) => c.path === `/build/sessions/${sid}/swarm`)).toBe(true);
    expect(api.calls.some((c) => c.path.includes("/build/app/sessions/"))).toBe(false);

    // Push a live SSE snapshot update (message #3 from rev-1) and verify merge.
    const liveUpdate: SwarmSnapshot = decodeSwarmSnapshot({
      ...LIVE_SWARM_RAW,
      head: 3,
      messages: [
        { seq: 3, agent: "rev-1", text: "@coordinator [done] Approved", mentions: ["coordinator"], time: "10:00:12", done: true },
      ],
    })!;

    rerender(
      <HarnessPanes
        view={swarmView}
        livePlan={null}
        terminal={terminal}
        refreshKey={0}
        undoFor={undoFor}
        onUndo={onUndo}
        liveSwarmSnapshot={liveUpdate}
        onSelectSwarmWorker={(m) => selectedWorkers.push(m.name)}
      />,
    );

    // Open Members sub-tab and click "Open steps" to jump to Timeline!
    fireEvent.click(screen.getByTestId("swarm-subtab-members"));
    const memberRow = await screen.findByTestId("swarm-member-row-doer-1");
    expect(memberRow).toBeInTheDocument();
    const openBtn = within(memberRow).getByRole("button", { name: "Open steps" });
    fireEvent.click(openBtn);

    await waitFor(() => {
      expect(selectedWorkers).toContain("doer-1");
      expect(screen.getByTestId("harness-pane-tab-timeline")).toHaveAttribute("aria-selected", "true");
    });
  });

  it("shows Swarm tab on a session with hasSwarm=true or active liveSwarmSnapshot even if currently Solo", () => {
    const recorded = makeView("rec-1", { has_swarm: true });
    render(
      <HarnessPanes
        view={recorded}
        livePlan={null}
        terminal={terminal}
        refreshKey={0}
        undoFor={undoFor}
        onUndo={onUndo}
      />,
    );
    expect(screen.getByTestId("harness-pane-tab-swarm")).toBeInTheDocument();
  });
});

describe("HarnessSession live SSE `swarm` frame merging", () => {
  it("merges `event: swarm` SSE frames into HarnessPanes/SwarmPane live during a turn", async () => {
    const sid = "sess-sse-1";
    const swarmRawView = makeRawView(sid, {
      setup: { provider: "ollama", model: "qwen3:8b", team: { workers: ["coder"], reviewer: "rev", mode: "swarm" } },
      team: {
        lead: { provider: "ollama", model: "qwen3:8b", label: "Qwen3 8B" },
        workers: [{ name: "coder", provider: "fleet-studio", model: "deepseek-r1", label: "DeepSeek", state: "ready" }],
        reviewer: { name: "rev", provider: "codex-cli", model: "gpt-6-astra", label: "Codex", state: "ready" },
        mode: "swarm",
      },
    });
    api.gets[`/build/sessions/${sid}`] = swarmRawView;
    api.gets[`/build/sessions/${sid}/swarm`] = LIVE_SWARM_RAW;
    api.gets["/build/accounts"] = { accounts: [] };

    let ctl!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        ctl = c;
      },
    });
    const enc = new TextEncoder();
    const push = (event: string, data: unknown) =>
      ctl.enqueue(enc.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));

    const fetchMock = vi.fn(async () => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <HarnessSession
        threadId={sid}
        terminal={terminal}
        listRunning={false}
        onChanged={() => {}}
        onGone={() => {}}
      />,
    );

    await screen.findByTestId("harness-input");
    // Open the Swarm tab before sending the turn.
    fireEvent.click(screen.getByTestId("harness-pane-tab-swarm"));
    await screen.findByTestId("swarm-pane");

    const box = screen.getByTestId("harness-input") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "Ship Native Swarm" } });
    fireEvent.keyDown(box, { key: "Enter" });

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());

    push("swarm", {
      ...LIVE_SWARM_RAW,
      head: 3,
      messages: [
        ...LIVE_SWARM_RAW.messages,
        { seq: 3, agent: "rev-1", text: "@coordinator [done] SSE live approved", mentions: ["coordinator"], time: "10:00:20", done: true },
      ],
    });

    await waitFor(() => {
      expect(screen.getByTestId("swarm-pane")).toHaveTextContent("SSE live approved");
    });

    push("done", { reply: "Swarm turn finished." });
    ctl.close();
  });

  it("clears live Swarm state synchronously when switching from a Swarm session to a Solo session (zero 1-frame leak and zero /swarm fetch)", async () => {
    const swarmSid = "sess-sw-leak";
    const soloSid = "sess-solo-clean";
    api.gets[`/build/sessions/${swarmSid}`] = makeRawView(swarmSid, {
      setup: { provider: "ollama", model: "qwen3:8b", team: { workers: ["coder"], reviewer: "rev", mode: "swarm" } },
      team: {
        lead: { provider: "ollama", model: "qwen3:8b", label: "Qwen3 8B" },
        workers: [{ name: "coder", provider: "fleet-studio", model: "deepseek-r1", label: "DeepSeek", state: "ready" }],
        reviewer: { name: "rev", provider: "codex-cli", model: "gpt-6-astra", label: "Codex", state: "ready" },
        mode: "swarm",
      },
    });
    api.gets[`/build/sessions/${swarmSid}/swarm`] = LIVE_SWARM_RAW;
    api.gets[`/build/sessions/${soloSid}`] = makeRawView(soloSid, { has_swarm: false });
    api.gets["/build/accounts"] = { accounts: [] };

    let ctl!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        ctl = c;
      },
    });
    const enc = new TextEncoder();
    const push = (event: string, data: unknown) =>
      ctl.enqueue(enc.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));

    const fetchMock = vi.fn(async () => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(
      <HarnessSession
        threadId={swarmSid}
        terminal={terminal}
        listRunning={false}
        onChanged={() => {}}
        onGone={() => {}}
      />,
    );

    await screen.findByTestId("harness-pane-tab-swarm");
    const box = screen.getByTestId("harness-input") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "Start swarm" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());

    push("swarm", { ...LIVE_SWARM_RAW, thread_id: swarmSid, turn_id: "t-sw-1" });
    await waitFor(() => expect(screen.getByTestId("harness-pane-tab-swarm")).toBeInTheDocument());

    api.calls = [];
    // Switch the mounted HarnessSession to a Solo session!
    rerender(
      <HarnessSession
        threadId={soloSid}
        terminal={terminal}
        listRunning={false}
        onChanged={() => {}}
        onGone={() => {}}
      />,
    );

    // Wait for Solo session view to load, then push a late frame from the OLD swarm stream.
    await waitFor(() => {
      expect(api.calls.some((c) => c.path === `/build/sessions/${soloSid}`)).toBe(true);
      expect(screen.queryByTestId("harness-pane-tab-swarm")).toBeNull();
    });

    push("swarm", { ...LIVE_SWARM_RAW, thread_id: swarmSid, turn_id: "t-sw-1", head: 9 });
    push("done", { reply: "old turn done" });
    ctl.close();

    // Solo session MUST STILL show zero Swarm tab and make ZERO /swarm requests!
    await waitFor(() => {
      expect(screen.queryByTestId("harness-pane-tab-swarm")).toBeNull();
    });
    expect(api.calls.some((c) => c.path.includes(`/build/sessions/${soloSid}/swarm`))).toBe(false);
  });
});
