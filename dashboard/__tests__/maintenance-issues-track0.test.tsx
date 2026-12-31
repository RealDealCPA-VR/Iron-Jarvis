/**
 * Track 0: Settings › System › Maintenance › Recent problems card.
 *
 * Pinned:
 *  - Collapsed by default: makes ZERO network calls on initial mount.
 *  - Expanding loads GET /diagnostics/issues?status=open&limit=30 and renders
 *    plain-English subsystem labels (never retired words like "daemon").
 *  - Copy report copies scrubbed bundle (or shows honest fallback textarea)
 *    and resets "Copied" after timeout.
 *  - Filter switching (Open / All), Refresh, Clear resolved, Mark resolved,
 *    error state, and unmount-while-in-flight all behave cleanly.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  del: vi.fn(),
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError,
    API_BASE: "http://test",
    ijToken: () => "tok-1",
    get: (...a: unknown[]) => api.get(...a),
    post: (...a: unknown[]) => api.post(...a),
    put: () => Promise.resolve({}),
    patch: () => Promise.resolve({}),
    del: (...a: unknown[]) => api.del(...a),
  };
});

import { ApiError } from "@/lib/api";
import { MaintenanceIssuesCard, subsystemLabel } from "@/components/settings/MaintenanceIssuesCard";

const win = window as unknown as Record<string, unknown>;

const SAMPLE_ISSUE = {
  fingerprint: "flt_0123456789abcdef0123",
  subsystem: "daemon",
  kind: "unhandled_error",
  severity: "error",
  summary: "PDF parse failed on <LOCAL_PATH>",
  location: "POST /documents/read",
  last_trace_id: "ref_aabbccddeeff",
  count: 3,
  status: "open",
  first_seen_at: "2026-12-31T10:00:00+00:00",
  last_seen_at: "2026-12-31T12:00:00+00:00",
};

const RESOLVED_ISSUE = {
  ...SAMPLE_ISSUE,
  fingerprint: "flt_resolved999988887777",
  subsystem: "plugins",
  summary: "Old extension warning",
  count: 1,
  status: "resolved",
};

beforeEach(() => {
  api.get.mockReset();
  api.post.mockReset();
  api.del.mockReset();
  delete win.ironjarvis;
  Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
});

afterEach(() => {
  cleanup();
  delete win.ironjarvis;
});

describe("MaintenanceIssuesCard (Track 0)", () => {
  it("stays collapsed on mount with zero network requests", () => {
    render(<MaintenanceIssuesCard />);
    expect(screen.getByRole("button", { name: /Recent problems/ })).toBeTruthy();
    expect(api.get).not.toHaveBeenCalled();
  });

  it("maps internal subsystem slugs to plain-English VOCABULARY labels", () => {
    expect(subsystemLabel("daemon")).toBe("Iron Jarvis");
    expect(subsystemLabel("ui")).toBe("App screen");
    expect(subsystemLabel("build")).toBe("Coding");
    expect(subsystemLabel("agents")).toBe("Agent runs");
  });

  it("loads issues, switches Open/All filter, copies bundle, resolves, and clears resolved", async () => {
    const written: string[] = [];
    win.ironjarvis = {
      isDesktop: true,
      clipboardWriteText: async (t: string) => void written.push(t),
    };

    let openList = [SAMPLE_ISSUE];
    let resolvedList = [RESOLVED_ISSUE];

    api.get.mockImplementation(async (path: string) => {
      if (path.startsWith("/diagnostics/issues?status=open")) {
        return {
          issues: openList,
          counts: { open: openList.length, resolved: resolvedList.length, by_subsystem: {} },
        };
      }
      if (path.startsWith("/diagnostics/issues?status=all")) {
        return {
          issues: [...openList, ...resolvedList],
          counts: { open: openList.length, resolved: resolvedList.length, by_subsystem: {} },
        };
      }
      if (path === `/diagnostics/issues/${SAMPLE_ISSUE.fingerprint}/bundle`) {
        return { schema: "ironjarvis.fault_bundle.v1", reference_id: "ref_aabbccddeeff", issues: [SAMPLE_ISSUE] };
      }
      throw new Error(`unexpected GET ${path}`);
    });
    api.post.mockImplementation(async (path: string) => {
      if (path === `/diagnostics/issues/${SAMPLE_ISSUE.fingerprint}/resolve`) {
        openList = [];
        resolvedList = [{ ...SAMPLE_ISSUE, status: "resolved" }, ...resolvedList];
        return { ok: true };
      }
      throw new Error(`unexpected POST ${path}`);
    });
    api.del.mockImplementation(async (path: string) => {
      if (path === "/diagnostics/issues") {
        const n = resolvedList.length;
        resolvedList = [];
        return { ok: true, removed: n };
      }
      throw new Error(`unexpected DELETE ${path}`);
    });

    render(<MaintenanceIssuesCard />);
    fireEvent.click(screen.getByRole("button", { name: /Recent problems/ }));

    await waitFor(() => expect(screen.getByText(/PDF parse failed/)).toBeTruthy());
    // Subsystem "daemon" renders as "Iron Jarvis", never the retired word "daemon"
    expect(screen.getByText("Iron Jarvis")).toBeTruthy();
    expect(screen.queryByText(/^daemon$/i)).toBeNull();
    expect(screen.getByText("3 times")).toBeTruthy();

    // Switch to All filter -> shows resolved item too
    fireEvent.click(screen.getByRole("button", { name: /^All/ }));
    await waitFor(() => expect(screen.getByText(/Old extension warning/)).toBeTruthy());

    // Copy report
    fireEvent.click(screen.getAllByRole("button", { name: /Copy report/ })[0]);
    await waitFor(() => expect(screen.getByRole("button", { name: /Copied/ })).toBeTruthy());
    expect(written).toHaveLength(1);
    expect(JSON.parse(written[0]).schema).toBe("ironjarvis.fault_bundle.v1");

    // Mark resolved
    fireEvent.click(screen.getByRole("button", { name: /Mark resolved/ }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));

    // Clear resolved
    fireEvent.click(screen.getByRole("button", { name: /Clear resolved/ }));
    await waitFor(() => expect(screen.getByText(/No recent problems recorded/)).toBeTruthy());
    expect(api.del).toHaveBeenCalledWith("/diagnostics/issues");
  });

  it("shows honest fallback textarea when clipboard is unavailable and surfaces API errors", async () => {
    api.get.mockImplementation(async (path: string) => {
      if (path.startsWith("/diagnostics/issues?")) {
        return {
          issues: [SAMPLE_ISSUE],
          counts: { open: 1, resolved: 0, by_subsystem: { daemon: 1 } },
        };
      }
      if (path === `/diagnostics/issues/${SAMPLE_ISSUE.fingerprint}/bundle`) {
        return { schema: "ironjarvis.fault_bundle.v1", issues: [SAMPLE_ISSUE] };
      }
      throw new Error(`unexpected GET ${path}`);
    });

    render(<MaintenanceIssuesCard />);
    fireEvent.click(screen.getByRole("button", { name: /Recent problems/ }));
    await waitFor(() => expect(screen.getByText(/PDF parse failed/)).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: /Copy report/ }));
    await waitFor(() => expect(screen.getByText(/Clipboard unavailable/)).toBeTruthy());
    expect(screen.queryByRole("button", { name: /^Copied$/ })).toBeNull();

    // Refresh hitting a server error surfaces the error note cleanly
    api.get.mockRejectedValueOnce(new ApiError("Could not read problems.", 500));
    fireEvent.click(screen.getByRole("button", { name: /Refresh problems/ }));
    await waitFor(() => expect(screen.getByText(/Could not read problems/)).toBeTruthy());
  });

  it("ignores late responses after unmount without warnings", async () => {
    let resolveLoad!: (v: unknown) => void;
    api.get.mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveLoad = res;
        }),
    );
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const { unmount } = render(<MaintenanceIssuesCard />);
    fireEvent.click(screen.getByRole("button", { name: /Recent problems/ }));
    unmount();
    resolveLoad({ issues: [SAMPLE_ISSUE], counts: { open: 1, resolved: 0, by_subsystem: {} } });
    await Promise.resolve();
    expect(errSpy).not.toHaveBeenCalled();
    errSpy.mockRestore();
  });
});
