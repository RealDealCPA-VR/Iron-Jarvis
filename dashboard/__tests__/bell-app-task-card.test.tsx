/**
 * Next leaps 44-a — a card from a task another AI app handed in.
 *
 * The bell's card for an `app:<app>` run says who asks ("A task from Claude
 * desktop wants to save a file") and carries "Stop requests from Claude
 * desktop" (G6: every new kind of notice has its stop answer). The press
 * turns that app's switch off through the one route; the daemon declines the
 * card, and the row says it was denied. A card from any other run has no such
 * press.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const { getMock, postMock, eventsRef } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  eventsRef: { current: [] as unknown[] },
}));

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: getMock,
    post: postMock,
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: eventsRef.current, connected: true }),
}));

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: true,
    permission: "granted" as const,
    requestPermission: async () => "granted" as const,
    notify: vi.fn(),
  }),
}));

import { NotificationBell } from "@/components/NotificationBell";
import { appTasksPath } from "@/lib/appTasks";

const PENDING_PATH = "/chat/approvals/pending";

function ask(over: Record<string, unknown>) {
  return {
    id: "apr_app_01",
    tool: "write_file",
    session_id: "session_app1",
    requested_at: "2026-12-01T10:00:00",
    timeout_s: 300,
    task: "tidy the downloads folder",
    origin: "app:claude-desktop",
    ...over,
  };
}

function mockDaemon(approvals: unknown[]) {
  getMock.mockImplementation(async (path: unknown) => {
    if (path === PENDING_PATH) return { approvals };
    if (path === "/computeruse") return { pending_approvals: 0 };
    if (path === "/diagnostics") return { pending_reviews: 0 };
    return {};
  });
}

async function openBell() {
  fireEvent.click(await screen.findByRole("button", { name: /notification/i }));
}

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
  eventsRef.current = [];
});

afterEach(() => cleanup());

describe("a card from another app's task", () => {
  it("names the app and carries Stop requests from it, which turns its switch off", async () => {
    mockDaemon([ask({})]);
    postMock.mockResolvedValue({ work: false, words: "Claude desktop can no longer hand Jarvis tasks." });
    render(<NotificationBell />);
    await openBell();
    const row = await screen.findByTestId("bell-agent-approval");
    expect(within(row).getByTestId("bell-approval-line")).toHaveTextContent(
      "A task from Claude desktop wants to save a file",
    );
    const stop = within(row).getByTestId("bell-approval-stop-app");
    expect(stop).toHaveTextContent("Stop requests from Claude desktop");
    fireEvent.click(stop);
    await waitFor(() => expect(postMock).toHaveBeenCalledWith(appTasksPath("claude-desktop"), { on: false }));
    // Nothing else was answered: the daemon declines the card itself.
    expect(postMock.mock.calls.filter((c) => String(c[0]).startsWith("/chat/approvals/"))).toEqual([]);
    await waitFor(() => expect(screen.queryByTestId("bell-approval-stop-app")).toBeNull());
  });

  it("keeps the card answerable when the press did not land", async () => {
    mockDaemon([ask({})]);
    postMock.mockRejectedValue(new Error("Iron Jarvis is still starting. Try again in a moment."));
    render(<NotificationBell />);
    await openBell();
    const row = await screen.findByTestId("bell-agent-approval");
    fireEvent.click(within(row).getByTestId("bell-approval-stop-app"));
    expect(await within(row).findByText("Iron Jarvis is still starting. Try again in a moment.")).toBeTruthy();
    expect(within(row).getByTestId("bell-approval-stop-app")).not.toBeDisabled();
  });

  it("is not offered on a card from any other run", async () => {
    mockDaemon([ask({ origin: "schedule:nightly" }), ask({ id: "apr_2", session_id: "s2", origin: "remote:desk" })]);
    render(<NotificationBell />);
    await openBell();
    await waitFor(() => expect(screen.getAllByTestId("bell-agent-approval")).toHaveLength(2));
    expect(screen.queryByTestId("bell-approval-stop-app")).toBeNull();
  });
});
