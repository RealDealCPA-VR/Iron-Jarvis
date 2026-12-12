// @vitest-environment jsdom
/**
 * Next leaps 11-c: an approval alert's link (`/chat?card=<id>`, opened on a
 * paired phone) lands on that card.
 *
 *  - The bell opens by itself with that card marked among the waiting ones,
 *    answerable there, and the address drops `card` (a reload does not open
 *    it again).
 *  - A card no longer waiting says so in words.
 *  - Without `card` the bell stays closed.
 *  - The query name is the daemon's (`phone/links.CARD_PARAM`).
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));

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
  useEvents: () => ({ events: [], connected: true }),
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
import { CARD_GONE, CARD_PARAM, cardFromSearch, withoutCard } from "@/lib/phoneLinks";

const PENDING_PATH = "/chat/approvals/pending";

function ask(id: string, tool = "write_file") {
  return {
    id,
    tool,
    session_id: `run_${id}`,
    requested_at: "2026-12-11T10:00:00",
    timeout_s: 300,
    task: "tidy the notes folder",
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

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
});

afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
});

describe("an alert's link to a card", () => {
  it("opens the bell on that card, answerable, and drops card from the address", async () => {
    mockDaemon([ask("apr_other"), ask("apr_link_01")]);
    window.history.replaceState(null, "", `/chat?thread=chat_1&${CARD_PARAM}=apr_link_01`);
    render(<NotificationBell />);
    // Open without a press.
    await waitFor(() => expect(screen.getAllByTestId("bell-agent-approval")).toHaveLength(2));
    const rows = screen.getAllByTestId("bell-agent-approval");
    const linked = rows.filter((r) => r.getAttribute("data-linked") === "true");
    expect(linked).toHaveLength(1);
    expect(linked[0].getAttribute("data-ask-id")).toBe("apr_link_01");
    expect(rows.find((r) => r.getAttribute("data-ask-id") === "apr_other")!.getAttribute("data-linked")).toBeNull();
    expect(screen.queryByTestId("bell-card-gone")).toBeNull();
    // The address keeps everything but card.
    expect(window.location.pathname).toBe("/chat");
    expect(window.location.search).toBe("?thread=chat_1");
    // Answerable there: its own Allow once answers that card.
    postMock.mockResolvedValue({ ok: true });
    const allow = Array.from(linked[0].querySelectorAll("button")).find((b) => /allow once/i.test(b.textContent ?? ""));
    expect(allow).toBeTruthy();
    fireEvent.click(allow!);
    await waitFor(() =>
      expect(postMock.mock.calls.some((c) => String(c[0]) === "/chat/approvals/apr_link_01")).toBe(true),
    );
  });

  it("says in words when the card is no longer waiting", async () => {
    mockDaemon([ask("apr_other")]);
    window.history.replaceState(null, "", `/chat?${CARD_PARAM}=apr_gone_01`);
    render(<NotificationBell />);
    expect((await screen.findByTestId("bell-card-gone")).textContent).toBe(CARD_GONE);
    expect(window.location.search).toBe("");
    // Closed and opened again: the link was read once.
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("bell-card-gone")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /notification/i }));
    await screen.findByTestId("bell-agent-approval");
    expect(screen.queryByTestId("bell-card-gone")).toBeNull();
  });

  it("stays closed without a card in the address", async () => {
    mockDaemon([ask("apr_other")]);
    window.history.replaceState(null, "", "/chat?thread=chat_1");
    render(<NotificationBell />);
    await waitFor(() => expect(getMock).toHaveBeenCalledWith(PENDING_PATH));
    expect(screen.queryByTestId("bell-agent-approval")).toBeNull();
    expect(window.location.search).toBe("?thread=chat_1");
  });

  it("reads a plain id only, and keeps the rest of the address", () => {
    expect(cardFromSearch("?card=apr_1")).toBe("apr_1");
    expect(cardFromSearch("?card=a%20b")).toBe("");
    expect(cardFromSearch(`?card=${"x".repeat(201)}`)).toBe("");
    expect(cardFromSearch("?thread=x")).toBe("");
    expect(withoutCard("/chat", "?view=code&card=apr_1&session=s", "#end")).toBe("/chat?view=code&session=s#end");
    expect(withoutCard("/chat", "?card=apr_1", "")).toBe("/chat");
  });

  it("names the query the daemon's links use", () => {
    const py = readFileSync(join(__dirname, "..", "..", "src", "iron_jarvis", "phone", "links.py"), "utf8");
    expect(py).toContain(`CARD_PARAM = "${CARD_PARAM}"`);
    expect(py).toContain('CARD = f"/chat?{CARD_PARAM}="');
  });
});
