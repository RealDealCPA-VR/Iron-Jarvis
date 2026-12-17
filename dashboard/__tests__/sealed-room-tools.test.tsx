/**
 * 29-e (R5.22): a Build › Code session's Session tab says what its tool
 * ITSELF reported about its own protection, and that the sealed room is not
 * offered for that tool yet (D-29.4). Driven through the real CodePanes; the
 * daemon's `overview.protection` is the shape `tests/test_sealed_room_tools.py`
 * pins on the Python side (`hosted/protection.view`).
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

const H = vi.hoisted(() => ({ gets: {} as Record<string, unknown> }));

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
      const r = H.gets[path];
      if (r === undefined) return Promise.reject(new FakeApiError(`unmocked GET ${path}`, 404));
      return Promise.resolve(r);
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

import { CodePanes } from "@/components/buildCode/CodePanes";
import { decodeCodeSession, decodeCodingTools } from "@/lib/buildApp";
import { decodeCodeOverview } from "@/lib/codePanes";

const SESSION = decodeCodeSession({
  id: "app_1",
  harness: "codex",
  folder: "C:\\work\\shop",
  title: "Fix the cart",
  account: "",
  model: "",
  effort: "",
  mode: "ask",
  harness_session_id: "",
  created_at: "2026-12-17T09:00:00Z",
  updated_at: "2026-12-17T09:00:00Z",
  archived_at: null,
  last_error: "",
  capabilities: { files: false, shell: false, browser: false, extensions: false, memory: false },
})!;
const TOOLS = decodeCodingTools({
  harnesses: [
    {
      id: "codex",
      label: "Codex",
      installed: true,
      signed_in: true,
      own_sign_in: false,
      modes: [{ id: "ask", label: "Ask first", dangerous: false, about: "Asks before every command." }],
      hidden_modes: [],
      models: [{ id: "", label: "Codex's default" }],
      efforts: [],
      accounts: [],
      commands: [],
    },
  ],
});

const LINE = "Codex reports that its own protection is off: its commands can reach your other files and the network.";
const ROOM =
  "The sealed room is not offered for Codex yet: Codex would need its sign-in inside the room, and no sign-in goes " +
  "into one. In Chat › Code, a coding session in a folder has it, under Sealed room in its ⋯ menu.";
const OVERVIEW = {
  folder: "C:\\work\\shop",
  folder_exists: true,
  on_share: false,
  git: { repo: true, branch: "main", detached: false },
  rules: [],
  context: null,
  tool_running: false,
  programs: [],
  protection: {
    known: true,
    line: LINE,
    source: "Read from what Codex itself said when this conversation opened.",
    kind: "off",
    in_room: false,
    sealed_room: ROOM,
  },
};

function setGets(overview: unknown) {
  H.gets = {
    "/build/app/sessions/app_1/changes": { source: "none", words: "", changes: [], files: 0, added: 0, removed: 0 },
    "/build/app/sessions/app_1/usage": { harness: "codex", account: null, seen: null, totals: null, context: null },
    "/build/app/sessions/app_1/overview": overview,
    "/editor/options": { editors: [], preferred: "" },
  };
}

beforeEach(() => {
  window.localStorage.clear();
  setGets(OVERVIEW);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function openSession() {
  const r = render(<CodePanes session={SESSION} tools={TOOLS} events={[]} running={false} />);
  fireEvent.click(screen.getByRole("tab", { name: "Session" }));
  return r;
}

describe("what the coding tool reports about its own protection", () => {
  it("says the tool's own words, where they were read from, and why the sealed room is not offered", async () => {
    openSession();
    const line = await screen.findByTestId("code-session-protection");
    expect(line.textContent).toBe(LINE);
    expect(line.getAttribute("data-known")).toBe("true");
    expect(line.closest("[title]")?.getAttribute("title")).toBe(
      "Read from what Codex itself said when this conversation opened.",
    );
    expect(screen.getByTestId("code-session-room").textContent).toBe(ROOM);
    // Under "Where it works", beside the folder.
    const where = screen.getByTestId("code-session-folder").closest("section") ?? document.body;
    expect(where.contains(line)).toBe(true);
  });

  it("says a tool that does not report it does not, and draws nothing for an Iron Jarvis that does not say", async () => {
    setGets({
      ...OVERVIEW,
      protection: {
        known: false,
        line: "Claude Code does not report its own protection to Iron Jarvis, so nothing is said about it here.",
        source: "",
        sealed_room: ROOM.replace(/Codex/g, "Claude Code"),
      },
    });
    const first = openSession();
    const line = await screen.findByTestId("code-session-protection");
    expect(line.getAttribute("data-known")).toBe("false");
    expect(line.textContent).toContain("does not report its own protection");
    first.unmount();

    setGets({ ...OVERVIEW, protection: undefined });
    openSession();
    await screen.findByTestId("code-session-branch");
    expect(screen.queryByTestId("code-session-protection")).toBeNull();
    expect(screen.queryByTestId("code-session-room")).toBeNull();
  });

  it("decodes the daemon's shape and never invents a line", () => {
    expect(decodeCodeOverview(OVERVIEW)?.protection).toEqual({
      known: true,
      line: LINE,
      source: "Read from what Codex itself said when this conversation opened.",
      sealedRoom: ROOM,
    });
    expect(decodeCodeOverview({ ...OVERVIEW, protection: { known: true, line: "" } })?.protection).toBeNull();
    expect(decodeCodeOverview({ ...OVERVIEW, protection: "off" })?.protection).toBeNull();
  });

  it("wraps at a phone's width: the lines break, nothing is cut or pans sideways", async () => {
    openSession();
    const line = await screen.findByTestId("code-session-protection");
    expect(line.className).toContain("break-words");
    expect(screen.getByTestId("code-session-room").className).toContain("break-words");
    expect(line.className).not.toMatch(/truncate|whitespace-nowrap/);
  });
});
