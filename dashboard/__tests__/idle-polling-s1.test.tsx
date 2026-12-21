/**
 * Phase 2 S1 — verify idle polling reductions in NotificationBell and CodeView
 * without altering UI layout or event responsiveness.
 */

import React from "react";
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const H = vi.hoisted(() => ({
  pathname: "/chat",
  connected: true,
  events: [] as Array<{ id: string; type: string; ts?: string; payload?: Record<string, unknown> }>,
  gets: [] as string[],
  responses: {} as Record<string, unknown>,
}));

vi.mock("next/navigation", () => ({
  usePathname: () => H.pathname,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }),
  useSearchParams: () => new URLSearchParams(""),
}));

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      return H.responses[path] ?? {};
    }),
    post: vi.fn(async () => ({})),
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: H.events, connected: H.connected }),
}));

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: false,
    permission: "default" as const,
    requestPermission: async () => "default" as const,
    notify: vi.fn(),
  }),
}));

vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ usable: [], all: [], loading: false }),
}));

vi.mock("@/components/harness/IjHarnessView", () => ({
  IjHarnessView: () => {
    useDockPart({ key: "terminals", label: "Terminals", icon: SquareTerminal, note: "", count: 0, tone: "quiet" });
    return <div data-testid="stub-harness-view" />;
  },
}));

import { SquareTerminal } from "lucide-react";
import { __resetApiCache } from "@/lib/apiCache";
import { claimDockHost, closeDock, toggleDock, useDockPart } from "@/lib/sidebarDock";
import { NotificationBell } from "@/components/NotificationBell";
import { CodeView } from "@/components/harness/CodeView";

let hidden = false;
function setHidden(v: boolean) {
  hidden = v;
  document.dispatchEvent(new Event("visibilitychange"));
}

const count = (path: string) => H.gets.filter((p) => p === path).length;

beforeEach(() => {
  __resetApiCache();
  H.pathname = "/chat";
  H.connected = true;
  H.events = [];
  H.gets = [];
  H.responses = {
    "/computeruse": { pending_approvals: 0 },
    "/diagnostics": { pending_reviews: 0 },
    "/workflows/runs?status=waiting&slim=true&limit=200": { runs: [] },
    "/chat/approvals/pending": { approvals: [] },
    "/sessions?interrupted=true&limit=20": { sessions: [] },
    "/terminals/activity": { panes: [] },
    "/terminals": { terminals: [] },
    "/terminals/ai-clis": { clis: [] },
  };
  hidden = false;
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => (hidden ? "hidden" : "visible"),
  });
  vi.useFakeTimers();
});

afterEach(() => {
  closeDock();
  cleanup();
  vi.useRealTimers();
  delete (document as unknown as Record<string, unknown>).hidden;
  delete (document as unknown as Record<string, unknown>).visibilityState;
});

describe("S1 NotificationBell calm connected polling + event-driven refresh", () => {
  it("uses 60s fallback while /events WS is connected (0 extra polls before 60s)", async () => {
    render(<NotificationBell />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(count("/diagnostics")).toBe(1);
    expect(count("/computeruse")).toBe(1);
    expect(count("/chat/approvals/pending")).toBe(1);
    expect(count("/terminals/activity")).toBe(1);

    // At 59s, still zero additional idle polls (used to be 3 rounds of 6 requests = 18!).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(59_000);
    });
    expect(count("/diagnostics")).toBe(1);
    expect(count("/computeruse")).toBe(1);
    expect(count("/chat/approvals/pending")).toBe(1);
    expect(count("/terminals/activity")).toBe(1);

    // At 60s, one calm fallback tick runs.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(count("/diagnostics")).toBe(2);
    expect(count("/computeruse")).toBe(2);
  });

  it("skips /terminals/activity polling on Build (/terminals) and pauses completely when hidden", async () => {
    H.pathname = "/terminals";
    render(<NotificationBell />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(count("/terminals/activity")).toBe(0);

    await act(async () => {
      setHidden(true);
    });
    const diagBefore = count("/diagnostics");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(120_000);
    });
    expect(count("/diagnostics")).toBe(diagBefore);
  });

  it("refreshes immediately on workflow.completed and computeruse.run_finished events", async () => {
    const { rerender } = render(<NotificationBell />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    const runsBefore = count("/workflows/runs?status=waiting&slim=true&limit=200");
    const cuBefore = count("/computeruse");

    H.events = [
      { id: "ev-cu-1", type: "computeruse.run_finished", ts: "2026-12-21T00:00:00Z", payload: {} },
      { id: "ev-wf-1", type: "workflow.completed", ts: "2026-12-21T00:00:00Z", payload: {} },
    ];
    rerender(<NotificationBell />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(count("/workflows/runs?status=waiting&slim=true&limit=200")).toBeGreaterThan(runsBefore);
    expect(count("/computeruse")).toBeGreaterThan(cuBefore);
  });
});

describe("S1 CodeView gated /terminals/activity poll", () => {
  it("does not poll /terminals/activity when terminals dock is closed, and starts when opened", async () => {
    H.responses["/terminals"] = {
      terminals: [{ id: "t1", cwd: "C:\\proj", shell: "pwsh", alive: true }],
    };
    const hostEl = document.createElement("div");
    document.body.appendChild(hostEl);
    const claim = claimDockHost(hostEl);
    try {
      render(<CodeView initialSession={null} />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      // Dock is closed -> 0 /terminals/activity polls in 10s (used to be 5!).
      expect(count("/terminals/activity")).toBe(0);

      // Opening the Terminals dock immediately starts polling.
      await act(async () => {
        toggleDock("terminals");
        await vi.advanceTimersByTimeAsync(10);
      });
      expect(count("/terminals/activity")).toBeGreaterThanOrEqual(1);
    } finally {
      claim.release();
      hostEl.remove();
    }
  });

  it("does not poll /terminals/activity with no dock host when zero terminals are open", async () => {
    H.responses["/terminals"] = { terminals: [] };
    render(<CodeView initialSession={null} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(count("/terminals/activity")).toBe(0);
  });
});
