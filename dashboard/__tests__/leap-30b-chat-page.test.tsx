/**
 * Idea 30-b on the CHAT PAGE itself (v1.710.0): a saved reply's worked-out
 * figure opens "How this was worked out" in the chat's side panel, and an
 * input read from a file opens that file there at its cell (the panel's
 * calculation gives way to the file). End to end through the real page, the
 * real Markdown renderer and the real panel; only the transport is mocked.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  class FakeStreamError extends FakeApiError {
    committed = false;
    offline = false;
    partial = "";
  }
  return {
    FakeApiError,
    FakeStreamError,
    gets: [] as string[],
    getResponses: {} as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => "tok",
  get: async (path: string) => {
    H.gets.push(path);
    const r = H.getResponses[path];
    if (r !== undefined) return r;
    const prefix = Object.keys(H.getResponses).find((k) => k.endsWith("*") && path.startsWith(k.slice(0, -1)));
    if (prefix) return H.getResponses[prefix];
    throw new H.FakeApiError(`unmocked GET ${path}`, 404);
  },
  post: async () => ({}),
  put: async (path: string) => {
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t1", title: "t" };
  },
  del: async () => ({}),
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: H.FakeStreamError,
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  useChatStream: () => ({
    streaming: false, text: "", tools: [], approval: null, phase: null,
    run: async () => ({ reply: "done" }), abort: () => {},
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));
vi.mock("@/lib/useRunStream", () => ({
  useRunStream: () => ({ text: "", tools: [], phase: null, active: false, start: () => {}, stop: () => {} }),
}));
vi.mock("@/lib/useDictation", () => ({
  useDictation: () => ({
    supported: false, reason: null, engine: null, listening: false, processing: false,
    transcript: "", interim: "", error: null, start: () => {}, stop: () => {}, reset: () => {},
  }),
}));
vi.mock("@/lib/useTTS", () => ({
  useTTS: () => ({
    supported: true, enabled: false, speaking: false, enable: () => {}, disable: () => {},
    toggle: () => {}, speak: () => {}, resetStream: () => {}, speakMore: () => {}, cancel: () => {},
    readAloud: () => {}, readingKey: null,
  }),
}));
vi.mock("@/lib/useProviderHealth", () => ({
  useProviderHealth: () => ({ byProvider: {}, defaultProvider: "", loading: false, stale: false, refresh: () => {} }),
}));
vi.mock("react-markdown", async () => await vi.importActual("react-markdown"));

import ChatPage from "@/app/chat/page";

const AT = "2026-11-20T08:20:00";
const BOOK = "C:\\Work\\expenses.xlsx";
const REPLY = "Travel plus tax comes to [1,775.85](#source/src_cccc3333cccc3333).";
const THREAD = {
  id: "t1",
  title: "Travel",
  messages: [
    { role: "user", content: "What are travel plus tax?", at: AT },
    { role: "assistant", content: REPLY, at: AT },
  ],
};
const TRAVEL = {
  id: "src_aaaa1111aaaa1111", path: BOOK, name: "expenses.xlsx", kind: "sheet",
  locator: { sheet: "Expenses", cell: "B2" }, shown: "1655.8", key: "1655.8",
  context: "Expenses!B2 · Travel: 1655.8", present: true, changed: false,
};
const TAX = { ...TRAVEL, id: "src_bbbb2222bbbb2222", locator: { sheet: "Expenses", cell: "B3" }, shown: "120.05", key: "120.05",
  context: "Expenses!B3 · Tax: 120.05" };
const TOTAL = {
  id: "src_cccc3333cccc3333", path: "", name: "", kind: "calc",
  locator: { expression: "=1655.80+120.05", label: "total", inputs: [] },
  shown: "1,775.85", key: "1775.85", context: "total: =1655.80+120.05 = 1,775.85", present: true, changed: null,
  inputs: [
    { name: "", shown: "1655.80", marks: [TRAVEL] },
    { name: "", shown: "120.05", marks: [TAX] },
  ],
};

beforeEach(() => {
  H.gets.length = 0;
  H.getResponses = {
    "/models": { models: [] },
    "/chat/personas": { personas: [] },
    "/chat/threads": { threads: [] },
    "/chat/threads/t1": THREAD,
    "/settings": { settings: {} },
    "/projects": { projects: [] },
    "/agents/mentionable": { agents: [] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": { actions: [] },
    "/chat/approvals/pending": { approvals: [] },
    "/sources/src_cccc3333cccc3333": { marks: [TOTAL] },
    [`/documents/preview?path=${encodeURIComponent(BOOK)}&sheet=Expenses`]: {
      kind: "sheet", name: "expenses.xlsx", path: BOOK, suffix: ".xlsx", sheets: ["Expenses"],
      sheet: "Expenses", rows: [["Item", "Amount"], ["Travel", "1655.8"], ["Tax", "120.05"]], first_row: 1,
    },
    "/documents/siblings*": { files: [] },
    "/documents/places*": { places: [] },
  };
  window.localStorage.clear();
  window.sessionStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("a saved reply's worked-out figure (idea 30-b)", () => {
  it("opens how it was worked out beside the chat, and an input opens its cell", async () => {
    window.history.replaceState({}, "", "/chat?thread=t1");
    render(<ChatPage />);
    await screen.findByText(/Travel plus tax/);
    fireEvent.click(screen.getByTestId("source-link"));
    const panel = await screen.findByTestId("how-worked-out");
    expect(within(panel).getByTestId("how-worked-out-sum")).toHaveTextContent("=1655.80+120.05 = 1,775.85");
    expect(H.gets).toContain("/sources/src_cccc3333cccc3333");
    // Opened in the panel: the press says nothing beside the figure.
    expect(screen.getByTestId("source-link-note").textContent).toBe("");
    fireEvent.click(within(panel).getByRole("button", { name: "cell B3 on Expenses of expenses.xlsx" }));
    await waitFor(() => expect(screen.getByTestId("doc-preview-lit-cell")).toHaveTextContent("120.05"));
    expect(screen.queryByTestId("how-worked-out")).toBeNull();
    expect(screen.getByTestId("doc-preview-place")).toHaveTextContent("Read from cell B3 on Expenses of expenses.xlsx.");
  });
});
