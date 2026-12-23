/**
 * H-39 (29-e's gap): a coding tool never starts in a sealed room's copy from
 * a Build terminal's OWN Launch menu or its Resume strip.
 *
 * Both type a coding tool's command into the pane's running shell. They now
 * tell the daemon what they are about to type FIRST (`PATCH /terminals/{id}`
 * `agent_cli`), and type it only on its yes: in a sealed room's copy the
 * daemon answers 409 in its own words (`tests/test_sealed_room_tools.py`
 * pins that side), the pane shows those words and types nothing. Any other
 * failure (the app offline) types as before.
 *
 * These render the REAL TerminalPane; only its xterm host is a stand-in that
 * records what is typed.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const hooks = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    cancelled = false;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    FakeApiError,
    typed: [] as string[],
    patches: [] as Array<{ path: string; body: unknown }>,
    patchFails: null as null | { status: number; message: string },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: hooks.FakeApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => null,
  get: (path: string) => Promise.reject(new hooks.FakeApiError(`unmocked GET ${path}`, 404)),
  post: () => Promise.resolve({}),
  patch: (path: string, body: unknown) => {
    hooks.patches.push({ path, body });
    const f = hooks.patchFails;
    return f ? Promise.reject(new hooks.FakeApiError(f.message, f.status)) : Promise.resolve({});
  },
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, replace: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/terminals",
}));

vi.mock("@/lib/layout", () => ({ waitForStableSize: () => Promise.resolve() }));

vi.mock("@/components/terminal/paneHost", () => {
  const term = { focus: () => {}, clear: () => {}, refresh: () => {}, scrollPages: () => {}, rows: 24, cols: 80 };
  const host = {
    term,
    daemonOnline: true,
    flowEnabled: false,
    keyHandler: null as unknown,
    isOpen: true,
    adopt: (_h: unknown, _o: unknown, cbs: { onConn: (s: string, lost: boolean) => void }) =>
      cbs.onConn("open", false),
    settle: () => {},
    start: () => {},
    park: () => {},
    release: () => {},
    reconnectNow: () => {},
    fit: () => {},
    send: (text: string) => {
      hooks.typed.push(text);
      return true;
    },
  };
  return { acquirePaneHost: () => Promise.resolve(host), flowWanted: () => false };
});

import { TerminalPane, sealedCopyRefusal } from "@/components/terminal/TerminalPane";
import type { AiCli, TerminalInfo } from "@/lib/types";

const REFUSAL =
  "This folder is a sealed room's own copy, and Claude Code does not run in the sealed room yet: it would run " +
  "here on this PC, outside the room. Open the session that owns this copy in Chat › Code, or start " +
  "Claude Code in your own folder.";

const CLAUDE = {
  id: "claude",
  label: "Claude Code",
  command: "claude",
  provider: "anthropic",
  url: "",
  installed: true,
} as unknown as AiCli;

const INFO = {
  id: "t1",
  shell: "bash",
  cwd: "/home/me/shop.ij-worktrees/s1",
  alive: true,
  resume_cli: "claude",
  resume_command: "claude --resume 0b0c4c3e",
} as unknown as TerminalInfo;

class NoopResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

beforeEach(() => {
  hooks.typed.length = 0;
  hooks.patches.length = 0;
  hooks.patchFails = null;
  (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = NoopResizeObserver;
});

afterEach(() => cleanup());

function pane() {
  render(<TerminalPane info={INFO} focused onFocus={() => {}} onClose={() => {}} aiClis={[CLAUDE]} />);
}

/** The strip is drawn at once, but the pane's shell is reached a moment
 *  later: press until the press is taken (it then asks the daemon). */
async function pressResume() {
  const button = screen.getByRole("button", { name: "Resume" });
  await waitFor(() => {
    if (hooks.patches.length === 0) fireEvent.click(button);
    expect(hooks.patches).toHaveLength(1);
  });
}

async function pressLaunch() {
  fireEvent.click(screen.getByTitle("Start a coding tool in this terminal (Claude Code, Codex, …)"));
  fireEvent.click(await screen.findByText("Claude Code"));
}

describe("H-39: a Build terminal asks the daemon before it types a coding tool", () => {
  it("only a 409 with words is a refusal", () => {
    expect(sealedCopyRefusal(new hooks.FakeApiError(REFUSAL, 409))).toBe(REFUSAL);
    expect(sealedCopyRefusal(new hooks.FakeApiError("busy", 503))).toBeNull();
    expect(sealedCopyRefusal(new hooks.FakeApiError("", 409))).toBeNull();
    expect(sealedCopyRefusal(new Error(REFUSAL))).toBeNull();
  });

  it("the Launch menu types the tool after the daemon's yes (the control)", async () => {
    pane();
    await pressLaunch();
    await waitFor(() => expect(hooks.typed).toHaveLength(1));
    expect(hooks.typed[0]).toMatch(/^claude --session-id [0-9a-f-]{36}$/);
    const sid = hooks.typed[0].slice("claude --session-id ".length);
    expect(hooks.patches).toEqual([
      { path: "/terminals/t1", body: { agent_cli: "claude", claude_session_id: sid } },
    ]);
    expect(screen.queryByTestId("pane-launch-refused")).toBeNull();
  });

  it("in a sealed room's copy the Launch menu types nothing and says the daemon's words", async () => {
    hooks.patchFails = { status: 409, message: REFUSAL };
    pane();
    await pressLaunch();
    expect((await screen.findByTestId("pane-launch-refused")).textContent).toContain(REFUSAL);
    expect(hooks.patches).toHaveLength(1);
    expect(hooks.typed).toEqual([]);
    fireEvent.click(screen.getByText("Dismiss"));
    expect(screen.queryByTestId("pane-launch-refused")).toBeNull();
  });

  it("the app offline still types (the classifier sniffs the tool later)", async () => {
    hooks.patchFails = { status: 0, message: "Iron Jarvis is not reachable" };
    pane();
    await pressLaunch();
    await waitFor(() => expect(hooks.typed).toHaveLength(1));
    expect(hooks.typed[0]).toMatch(/^claude --session-id [0-9a-f-]{36}$/);
    expect(screen.queryByTestId("pane-launch-refused")).toBeNull();
  });

  it("Resume types its command only after the daemon's yes", async () => {
    pane();
    await pressResume();
    await waitFor(() => expect(hooks.typed).toEqual(["claude --resume 0b0c4c3e\r"]));
    expect(hooks.patches[0]).toEqual({ path: "/terminals/t1", body: { agent_cli: "claude", resume_cli: "" } });
  });

  it("in a sealed room's copy Resume types nothing and says the daemon's words", async () => {
    hooks.patchFails = { status: 409, message: REFUSAL };
    pane();
    await pressResume();
    expect((await screen.findByTestId("pane-launch-refused")).textContent).toContain(REFUSAL);
    expect(hooks.typed).toEqual([]);
  });
});
