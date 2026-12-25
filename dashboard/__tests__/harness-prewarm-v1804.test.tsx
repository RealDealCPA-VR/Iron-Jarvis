/**
 * v1.804.0 — Invisible VRAM + KV-prefix prewarm hook in HarnessSession:
 *   - debounced fire-and-forget POST /build/sessions/{id}/prewarm on mount/switch;
 *   - rapid switch cancels prior session's pending prewarm timer;
 *   - silent refresh on composer keystroke only when >60 s since last warm;
 *   - prewarm failures are silently swallowed with zero rendered DOM changes.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    gets: {} as Record<string, unknown | ((path: string) => unknown)>,
    calls: [] as { method: string; path: string; body?: unknown; signal?: AbortSignal }[],
    postAnswers: {} as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => {
  const answer = (
    method: string,
    path: string,
    body?: unknown,
    opts?: { signal?: AbortSignal },
  ) => {
    api.calls.push({ method, path, body, signal: opts?.signal });
    const hit = method === "GET" ? api.gets[path] : api.postAnswers[`${method} ${path}`];
    const value = typeof hit === "function" ? (hit as (p: string, o?: { signal?: AbortSignal }) => unknown)(path, opts) : hit;
    if (value instanceof Promise) return value;
    if (value instanceof Error) return Promise.reject(value);
    if (value === undefined && method === "GET") return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(value ?? {});
  };
  return {
    ApiError: api.ApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d),
    get: (p: string, o?: { signal?: AbortSignal }) => answer("GET", p, undefined, o),
    post: (p: string, b?: unknown, o?: { signal?: AbortSignal }) => answer("POST", p, b, o),
    put: (p: string, b?: unknown, o?: { signal?: AbortSignal }) => answer("PUT", p, b, o),
    patch: (p: string, b?: unknown, o?: { signal?: AbortSignal }) => answer("PATCH", p, b, o),
    del: (p: string, o?: { signal?: AbortSignal }) => answer("DELETE", p, undefined, o),
  };
});

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    checking: false,
    health: { default_provider: "ollama", default_model: "qwen3:32b", providers: [] },
    refresh: () => {},
  }),
}));
vi.mock("@/lib/useModels", () => ({ useModels: () => ({ models: [], usable: [], loading: false }) }));
vi.mock("@/components/terminal/FilesPanel", () => ({
  FilesPanel: ({ folder }: { folder: string | null }) => <div data-testid="files-panel">{folder}</div>,
}));

import { HarnessSession } from "@/components/harness/HarnessSession";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";

const terminal: SessionTerminalApi = {
  find: () => null,
  open: async () => null,
  render: () => <div data-testid="term-body" />,
  close: () => {},
};

function makeView(id: string) {
  return {
    id,
    title: `Session ${id}`,
    updated_at: "2026-10-22T10:00:00",
    running: false,
    waiting: false,
    archived: false,
    folder: "C:\\work\\shop",
    folder_name: "shop",
    is_project: false,
    project_id: null,
    mode: "act",
    plan: null,
    setup: { provider: "ollama", model: "qwen3:32b" },
    messages: [],
    session_id: `build:${id}`,
    queued: [],
    turn_id: "",
  };
}

function seedSession(id: string) {
  api.gets[`/build/sessions/${id}`] = makeView(id);
  api.gets[`/build/sessions/${id}/browser`] = { active: false };
  api.gets[`/build/sessions/${id}/programs`] = { programs: [] };
  api.gets[`/build/sessions/${id}/rewind`] = { points: [] };
  api.gets[`/build/sessions/${id}/skills`] = { skills: [] };
  api.gets[`/build/sessions/${id}/commands`] = { commands: [] };
  api.gets[`/undo?session_id=build:${id}&limit=100`] = { entries: [] };
  api.gets["/build/accounts"] = { accounts: [] };
  api.gets["/build/git/folder?path=C%3A%5Cwork%5Cshop"] = { repo: true, branch: "main" };
}

beforeEach(() => {
  vi.useFakeTimers();
  api.calls = [];
  api.gets = {};
  api.postAnswers = {};
  seedSession("s1");
  seedSession("s2");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("HarnessSession silent prewarm (v1.804.0)", () => {
  it("triggers debounced fire-and-forget prewarm on mount/switch and swallows errors with zero DOM change", async () => {
    const { container, rerender } = render(
      <HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );

    // Let initial view load microtasks settle.
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("harness-input")).toBeTruthy();
    const htmlBefore = container.innerHTML;

    // Still debounced before 200ms -> zero prewarm calls yet.
    expect(api.calls.filter((c) => c.path.endsWith("/prewarm"))).toHaveLength(0);

    // Advance past debounce -> fires exactly 1 prewarm for s1, zero DOM change.
    await act(async () => {
      vi.advanceTimersByTime(250);
      await Promise.resolve();
    });
    expect(api.calls.filter((c) => c.method === "POST" && c.path === "/build/sessions/s1/prewarm")).toHaveLength(1);
    expect(container.innerHTML).toBe(htmlBefore);

    // Typing within <60s does NOT trigger another prewarm.
    const box = screen.getByTestId("harness-input");
    await act(async () => {
      fireEvent.change(box, { target: { value: "h" } });
      await Promise.resolve();
    });
    expect(api.calls.filter((c) => c.method === "POST" && c.path === "/build/sessions/s1/prewarm")).toHaveLength(1);

    // Advance >60s and type -> triggers silent refresh prewarm once, even if it rejects!
    api.postAnswers["POST /build/sessions/s1/prewarm"] = new api.ApiError("offline", 503);
    await act(async () => {
      vi.advanceTimersByTime(61_000);
      fireEvent.change(box, { target: { value: "hi" } });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(api.calls.filter((c) => c.method === "POST" && c.path === "/build/sessions/s1/prewarm")).toHaveLength(2);
    // Error swallowed silently — no alert role rendered.
    expect(screen.queryByRole("alert")).toBeNull();

    // Switching to s2 triggers debounced prewarm for s2 cleanly.
    rerender(<HarnessSession threadId="s2" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />);
    await act(async () => {
      vi.advanceTimersByTime(250);
      await Promise.resolve();
    });
    expect(api.calls.filter((c) => c.method === "POST" && c.path === "/build/sessions/s2/prewarm")).toHaveLength(1);
  });

  it("cancels pending debounce on rapid switch/unmount, aborts in-flight prewarm, and ignores stale viewRef", async () => {
    // 1) Rapid switch (<200ms) cancels s1's timer; only s2 prewarms.
    const { rerender, unmount } = render(
      <HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );
    await act(async () => {
      vi.advanceTimersByTime(100);
    });
    rerender(<HarnessSession threadId="s2" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />);
    await act(async () => {
      vi.advanceTimersByTime(250);
      await Promise.resolve();
    });
    expect(api.calls.filter((c) => c.path === "/build/sessions/s1/prewarm")).toHaveLength(0);
    expect(api.calls.filter((c) => c.path === "/build/sessions/s2/prewarm")).toHaveLength(1);
    unmount();

    // 2) Unmount before 200ms cancels cleanly with 0 prewarm calls.
    api.calls.length = 0;
    const u2 = render(
      <HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );
    await act(async () => {
      vi.advanceTimersByTime(100);
    });
    u2.unmount();
    await act(async () => {
      vi.advanceTimersByTime(300);
      await Promise.resolve();
    });
    expect(api.calls.filter((c) => c.path.endsWith("/prewarm"))).toHaveLength(0);

    // 3) Switching from an archived session to an idle session whose GET hasn't resolved yet
    // must NOT be blocked by stale viewRef.current, and unmounting mid-request aborts AbortSignal.
    api.calls.length = 0;
    api.gets["/build/sessions/s_arch"] = { ...makeView("s_arch"), archived: true };
    api.gets["/build/sessions/s_arch/git"] = { repo: false };
    api.gets["/build/sessions/s_arch/programs"] = { programs: [] };
    api.gets["/build/sessions/s_arch/skills"] = { skills: [] };
    // Hold GET /build/sessions/s_idle pending so viewRef still points to s_arch at 200ms.
    api.gets["/build/sessions/s_idle"] = () => new Promise(() => {});
    api.postAnswers["POST /build/sessions/s_idle/prewarm"] = () => new Promise(() => {});

    const u3 = render(
      <HarnessSession threadId="s_arch" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    u3.rerender(
      <HarnessSession threadId="s_idle" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );
    await act(async () => {
      vi.advanceTimersByTime(250);
      await Promise.resolve();
    });
    const idleCalls = api.calls.filter((c) => c.method === "POST" && c.path === "/build/sessions/s_idle/prewarm");
    expect(idleCalls).toHaveLength(1);
    expect(idleCalls[0].signal).toBeDefined();
    expect(idleCalls[0].signal?.aborted).toBe(false);

    // Unmount mid-request aborts the signal cleanly.
    u3.unmount();
    expect(idleCalls[0].signal?.aborted).toBe(true);
  });
});
