/**
 * Next leaps 44-b — another AI app asks to run one of your saved workflows.
 *
 * The daemon files the card under the app's own ledger session
 * (`mcp:app:<app>`, `mcpserver/app_work.start_workflow`), "Allow once" and
 * "Deny" only, with its one sentence ("Claude desktop asks to run your
 * workflow “Monday report”."). The bell names the app (never "A coding
 * tool"), says how long the app waits, carries "Stop requests from Claude
 * desktop" (the same switch as a task from that app) and opens Workflows. A
 * Build terminal's card through the same door keeps its own words.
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

import { NotificationBell, doorAskOf } from "@/components/NotificationBell";
import { appTasksPath } from "@/lib/appTasks";

const PENDING_PATH = "/chat/approvals/pending";
const SENTENCE = "Claude desktop asks to run your workflow “Monday report”.";

/** The row the daemon lists for the app's card (no Session row: no task, no origin). */
function appAsk(over: Record<string, unknown> = {}) {
  return {
    id: "apr_wf_01",
    tool: "jarvis_workflow_start",
    session_id: "mcp:app:claude-desktop",
    requested_at: "2026-12-01T10:00:00",
    timeout_s: 45,
    once_only: true,
    why: SENTENCE,
    task: null,
    origin: null,
    mission_id: null,
    project_id: null,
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

describe("an app's card through the tools door", () => {
  it("reads the app from its session id", () => {
    expect(doorAskOf("mcp:app:claude-desktop", SENTENCE)).toEqual({
      sentence: SENTENCE,
      terminal: "",
      codeSession: "",
      app: "claude-desktop",
    });
    // An app this version does not know is no app: read as before.
    expect(doorAskOf("mcp:app:someone", "")?.app).toBeUndefined();
  });

  it("names the app, says it waits, offers Allow once and Deny only, and opens Workflows", async () => {
    mockDaemon([appAsk()]);
    postMock.mockResolvedValue({});
    render(<NotificationBell />);
    await openBell();
    const row = await screen.findByTestId("bell-agent-approval");
    expect(row).toHaveTextContent("Claude desktop is asking permission");
    expect(row).not.toHaveTextContent("A coding tool");
    expect(within(row).getByTestId("bell-door-line")).toHaveTextContent(SENTENCE);
    expect(within(row).getByTestId("bell-approval-line")).toHaveTextContent(
      "Claude desktop waits 45 seconds for your answer, then nothing is done.",
    );
    expect(within(row).getByRole("button", { name: "Allow once" })).toBeTruthy();
    expect(within(row).queryByRole("button", { name: /for this run/i })).toBeNull();
    expect(within(row).queryByTestId("bell-approval-always")).toBeNull();
    const open = within(row).getByTestId("bell-door-open");
    expect(open).toHaveTextContent("Open Workflows");
    expect(open.getAttribute("href")).toBe("/workflows");
    fireEvent.click(within(row).getByRole("button", { name: "Allow once" }));
    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith(`/chat/approvals/${encodeURIComponent("apr_wf_01")}`, {
        decision: "once",
      }),
    );
    expect(await screen.findByTestId("bell-agent-answered-line")).toHaveTextContent(
      "Allowed once. Claude desktop carries on",
    );
  });

  it("carries Stop requests from the app, which turns its switch off", async () => {
    mockDaemon([appAsk()]);
    postMock.mockResolvedValue({ work: false, words: "Claude desktop can no longer hand Jarvis tasks." });
    render(<NotificationBell />);
    await openBell();
    const row = await screen.findByTestId("bell-agent-approval");
    const stop = within(row).getByTestId("bell-approval-stop-app");
    expect(stop).toHaveTextContent("Stop requests from Claude desktop");
    fireEvent.click(stop);
    await waitFor(() => expect(postMock).toHaveBeenCalledWith(appTasksPath("claude-desktop"), { on: false }));
    expect(postMock.mock.calls.filter((c) => String(c[0]).startsWith("/chat/approvals/"))).toEqual([]);
  });

  it("another kind of card from an app opens Other tools", async () => {
    mockDaemon([appAsk({ tool: "jarvis_task_start", why: "Claude desktop wants to start a task." })]);
    render(<NotificationBell />);
    await openBell();
    const open = await screen.findByTestId("bell-door-open");
    expect(open).toHaveTextContent("Open Other tools");
    expect(open.getAttribute("href")).toBe("/chat");
  });

  it("a Build terminal's card keeps its own words and no app's press", async () => {
    mockDaemon([
      appAsk({ id: "apr_term", session_id: "mcp:term_1", tool: "browser_click", why: "The Build terminal “api” wants to click 'Save' in your browser." }),
    ]);
    render(<NotificationBell />);
    await openBell();
    const row = await screen.findByTestId("bell-agent-approval");
    expect(row).toHaveTextContent("A coding tool is asking permission");
    expect(within(row).getByTestId("bell-approval-line")).toHaveTextContent(
      "The coding tool waits 45 seconds for your answer, then nothing is done.",
    );
    expect(within(row).queryByTestId("bell-approval-stop-app")).toBeNull();
    expect(within(row).getByTestId("bell-door-open")).toHaveTextContent("Open the terminal");
  });
});
