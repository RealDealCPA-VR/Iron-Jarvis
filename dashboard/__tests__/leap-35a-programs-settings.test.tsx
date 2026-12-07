/**
 * Next leaps 35-a — Settings › Permissions & ledger › Programs, and the thin
 * border while Jarvis reads another program's window.
 *
 * The daemon's half (asked once per program, the never list checked before
 * any read, a password never read, the fence) is pinned by
 * tests/test_leap35a_*.py. Here:
 *
 *  - the section lists each program Jarvis asked about with the answer in
 *    words (May read / Switched off) and a switch that sends ONE PATCH with
 *    the other answer; the daemon's refusal (a program on the never list) is
 *    shown in its own words;
 *  - Never touched lists the fixed classes and the user's additions, and has
 *    NO way to take one off; adding takes two presses and sends one POST;
 *  - an install without the route shows nothing;
 *  - it is a section of Permissions & ledger, not a settings group;
 *  - the reading border: a fresh start is drawn once, an end takes it away,
 *    an old start or one whose end is already in hand is never drawn.
 */

import { afterEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    responses: {} as Record<string, unknown>,
    patches: [] as { path: string; body: unknown }[],
    posts: [] as { path: string; body: unknown }[],
    patchFails: null as null | { message: string; status: number },
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  wsUrl: (p: string) => `ws://api.test${p}`,
  api: () => Promise.resolve({}),
  get: (path: string) => {
    const r = api.responses[path];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    if (r instanceof api.FakeApiError) return Promise.reject(r);
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    return Promise.resolve({});
  },
  patch: (path: string, body?: unknown) => {
    api.patches.push({ path, body });
    if (api.patchFails) return Promise.reject(new api.FakeApiError(api.patchFails.message, api.patchFails.status));
    return Promise.resolve({});
  },
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

import { DesktopPrograms } from "@/components/settings/DesktopPrograms";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { DockAsk } from "@/components/chat/DockAsk";
import { PaneAsk } from "@/components/terminal/PaneAsk";
import {
  CLICK_TO_ALLOW_HINT,
  ENTER_BLOCKED_NOTE,
  PROGRAM_CLICK_TO_ALLOW_HINT,
  PROGRAM_ENTER_BLOCKED_NOTE,
  dockAskKeyHint,
  enterBlockedNote,
  type DockAskItem,
} from "@/lib/dockAsk";
import { ALLOW_PROGRAM, DENY_PROGRAM } from "@/lib/approvalWords";
import type { PendingApproval } from "@/lib/useChatStream";
import { isSafetyOnceReason, onceReasonOf } from "@/lib/onceReason";
import { readingSteps, READING_FRESH_MS } from "@/components/DesktopReadingBridge";
import type { IJEvent } from "@/lib/types";

const NEVER = [
  { key: "passwords", words: "password managers" },
  { key: "browsers", words: "web browsers (Your browser and the Jarvis browser are the way to work in a website)" },
];

function state(over: Record<string, unknown> = {}) {
  return {
    available: true,
    programs: [
      { program_path: "c:\\programs\\notes\\notes.exe", publisher: "Example Software", name: "Notes", access: "read", last_used_at: null },
      { program_path: "c:\\programs\\mail\\mail.exe", publisher: "", name: "Mail", access: "off", last_used_at: null },
    ],
    never: NEVER,
    never_yours: ["paint.exe"],
    ...over,
  };
}

afterEach(() => {
  cleanup();
  api.responses = {};
  api.patches = [];
  api.posts = [];
  api.patchFails = null;
});

describe("Programs", () => {
  it("lists each program with its answer and a switch that sends the other answer", async () => {
    // 35-b: the switch is No / Read only / Read and act; the 35-a answers
    // (off and read) are two of its three.
    api.responses["/desktop/programs"] = state();
    render(<DesktopPrograms />);
    const notes = await screen.findByTestId("desktop-program-notes.exe");
    expect(notes.getAttribute("data-access")).toBe("read");
    expect(within(notes).getByText("May read")).toBeTruthy();
    const mail = screen.getByTestId("desktop-program-mail.exe");
    expect(within(mail).getByText("Switched off")).toBeTruthy();

    fireEvent.click(within(notes).getByRole("radio", { name: "No" }));
    await waitFor(() => expect(api.patches).toHaveLength(1));
    expect(api.patches[0]).toEqual({
      path: "/desktop/programs",
      body: { path: "c:\\programs\\notes\\notes.exe", access: "off" },
    });
    fireEvent.click(within(mail).getByRole("radio", { name: "Read only" }));
    await waitFor(() => expect(api.patches).toHaveLength(2));
    expect(api.patches[1].body).toEqual({ path: "c:\\programs\\mail\\mail.exe", access: "read" });
  });

  it("shows the refusal in the daemon's own words", async () => {
    api.responses["/desktop/programs"] = state();
    api.patchFails = {
      message: "That program is on the list of programs Jarvis never touches, so it cannot be switched on.",
      status: 409,
    };
    render(<DesktopPrograms />);
    const mail = await screen.findByTestId("desktop-program-mail.exe");
    fireEvent.click(within(mail).getByRole("radio", { name: "Read only" }));
    expect(await screen.findByText(/never touches, so it cannot be switched on/)).toBeTruthy();
  });

  it("lists never touched, yours too, with no way to take one off; adding takes two presses", async () => {
    api.responses["/desktop/programs"] = state();
    render(<DesktopPrograms />);
    const never = await screen.findByTestId("desktop-never");
    expect(within(never).getByText("password managers")).toBeTruthy();
    expect(within(never).getByTestId("desktop-never-yours").textContent).toContain("paint.exe");
    // No press near the list takes anything off it.
    const presses = within(never).getAllByRole("button").map((b) => (b.textContent || "").toLowerCase());
    expect(presses.some((t) => /remove|delete|take off|undo/.test(t))).toBe(false);

    fireEvent.change(within(never).getByLabelText("A program to add to never touched"), {
      target: { value: "  notes.exe " },
    });
    const add = screen.getByTestId("desktop-never-add");
    fireEvent.click(add);
    expect(api.posts).toHaveLength(0);
    expect(add.textContent).toBe("Add for good?");
    fireEvent.click(add);
    await waitFor(() => expect(api.posts).toHaveLength(1));
    expect(api.posts[0]).toEqual({ path: "/desktop/never", body: { name: "notes.exe" } });
  });

  it("says so when there is nothing yet, and when this PC cannot read windows", async () => {
    api.responses["/desktop/programs"] = state({ programs: [], available: false });
    render(<DesktopPrograms />);
    expect(await screen.findByTestId("desktop-programs-empty")).toBeTruthy();
    expect(screen.getByTestId("desktop-programs-not-here").textContent).toContain("needs Windows");
  });

  it("an install without the route shows nothing", async () => {
    api.responses["/desktop/programs"] = new api.FakeApiError("Not Found", 404);
    const { container } = render(<DesktopPrograms />);
    await new Promise((r) => setTimeout(r, 0));
    expect(container.innerHTML).toBe("");
  });

  it("is a section of Permissions & ledger, not a group of its own", () => {
    const src = readFileSync(join(__dirname, "..", "components", "settings", "SettingsHome.tsx"), "utf-8").replace(/\r\n/g, "\n");
    const permissions = src.slice(src.indexOf("  permissions: ["), src.indexOf("  system: ["));
    expect(permissions).toContain('id: "permissions-programs"');
    expect(permissions).toContain('label: "Programs"');
  });
});

function ev(id: string, state: "start" | "end", readId: string, ageMs: number, now: number): IJEvent {
  return {
    id,
    type: "desktop.reading",
    session_id: null,
    ts: new Date(now - ageMs).toISOString(),
    payload: { state, id: readId, program: "Notes", rect: [10, 20, 810, 620] },
  };
}

describe("the reading border", () => {
  const now = Date.parse("2026-12-04T12:00:00Z");

  it("draws a fresh start once and takes it away at its end", () => {
    const seen = new Set<string>();
    const first = readingSteps([ev("e1", "start", "dsk1", 500, now)], seen, now);
    expect(first.show).toEqual([{ id: "dsk1", rect: [10, 20, 810, 620], program: "Notes" }]);
    expect(first.hide).toEqual([]);
    // The same frame again (a re-render): nothing new.
    expect(readingSteps([ev("e1", "start", "dsk1", 500, now)], seen, now)).toEqual({ show: [], hide: [] });
    // Newest first, as the stream holds them.
    const second = readingSteps([ev("e2", "end", "dsk1", 0, now), ev("e1", "start", "dsk1", 500, now)], seen, now);
    expect(second).toEqual({ show: [], hide: ["dsk1"] });
  });

  it("never draws an old start, or one whose end is already in hand", () => {
    const old = readingSteps([ev("e3", "start", "dsk2", READING_FRESH_MS + 1000, now)], new Set(), now);
    expect(old.show).toEqual([]);
    const done = readingSteps([ev("e5", "end", "dsk3", 0, now), ev("e4", "start", "dsk3", 100, now)], new Set(), now);
    expect(done.show).toEqual([]);
    expect(done.hide).toEqual(["dsk3"]);
  });

  it("the bridge is mounted once in the root layout", () => {
    const src = readFileSync(join(__dirname, "..", "app", "layout.tsx"), "utf-8");
    expect(src.match(/<DesktopReadingBridge \/>/g)).toHaveLength(1);
  });
});

describe("the card that asks once per program", () => {
  it("says the answer is kept for the program and offers only Allow and No, never once", () => {
    render(
      <ApprovalCard
        approval={{
          id: "apr_p",
          callId: "c1",
          tool: "desktop_look",
          args: { program: "Notes" },
          onceOnly: true,
          onceReason: "program",
        }}
      />,
    );
    expect(screen.getByTestId("approval-program-once").textContent).toContain("Settings › Permissions & ledger › Programs");
    expect(screen.queryByTestId("approval-every-time")).toBeNull();
    const names = screen.getAllByRole("button").map((b) => (b.textContent || "").toLowerCase());
    expect(names.some((n) => n.includes("always"))).toBe(false);
    // Review round 1: Allow is KEPT for the program, so no button and no
    // sentence on this card says "once" (Allow once / runs only this call).
    expect(names).toEqual(["allow", "no"]);
    const card = document.body.textContent || "";
    expect(card).not.toMatch(/once”|only this call/);
    expect(screen.getByTestId("approval-program-answer").textContent).toContain("from now on");
    expect(screen.getByTestId("approval-program-answer").textContent).toContain("kept for this program");
  });

  it("leaves every other once-only card as it was", () => {
    render(
      <ApprovalCard
        approval={{ id: "apr_e", callId: "c2", tool: "extension_add", args: {}, onceOnly: true, onceReason: "extension" }}
      />,
    );
    const names = screen.getAllByRole("button").map((b) => (b.textContent || "").toLowerCase());
    expect(names).toEqual(["allow once", "deny"]);
    expect(screen.queryByTestId("approval-program-answer")).toBeNull();
  });

  it("is a safety reason: Enter never allows it", () => {
    expect(onceReasonOf("program")).toBe("program");
    expect(isSafetyOnceReason("program")).toBe(true);
  });
});

describe("the dock and the pane around the once-per-program card (review round 2)", () => {
  const PROGRAM: PendingApproval = {
    id: "apr_p2",
    callId: "c9",
    tool: "desktop_look",
    args: { program: "Notes" },
    onceOnly: true,
    onceReason: "program",
  };
  const EXTENSION: PendingApproval = { id: "apr_e2", callId: "c8", tool: "extension_add", args: {}, onceOnly: true, onceReason: "extension" };
  const asItem = (a: PendingApproval): DockAskItem => ({ kind: "approval", id: a.id, approval: a });

  it("the keys line and the Enter note name the card's own buttons, never Allow once", () => {
    const line = dockAskKeyHint("approval", asItem(PROGRAM));
    expect(line).toBe(PROGRAM_CLICK_TO_ALLOW_HINT);
    expect(line).toBe(`Click ${ALLOW_PROGRAM} to let Jarvis read it · Esc for ${DENY_PROGRAM}`);
    expect(line).not.toMatch(/once/i);
    // Quick Ask's answer window (Esc is the window's): the note alone.
    expect(dockAskKeyHint("approval", asItem(PROGRAM), { escAnswers: false })).toBe(PROGRAM_ENTER_BLOCKED_NOTE);
    expect(enterBlockedNote(asItem(PROGRAM))).toBe(PROGRAM_ENTER_BLOCKED_NOTE);
    expect(PROGRAM_ENTER_BLOCKED_NOTE).not.toMatch(/once/i);
    // Control: every other safety card keeps its words.
    expect(dockAskKeyHint("approval", asItem(EXTENSION))).toBe(CLICK_TO_ALLOW_HINT);
    expect(enterBlockedNote(asItem(EXTENSION))).toBe(ENTER_BLOCKED_NOTE);
  });

  it("in the chat dock, Enter says the program card's words and allows nothing; the Allow it names is a real button", async () => {
    api.posts.length = 0;
    render(
      <DockAsk
        asks={[asItem(PROGRAM)]}
        onAnswerElicitation={vi.fn(async () => ({ ok: true }) as const)}
        onDecideSampling={vi.fn(async () => true)}
        onConversation={vi.fn()}
        armDelayMs={0}
      />,
    );
    (document.activeElement as HTMLElement | null)?.blur?.();
    fireEvent.keyDown(document.body, { key: "Enter" });
    expect(screen.getByTestId("dock-ask-enter-blocked").textContent).toBe(PROGRAM_ENTER_BLOCKED_NOTE);
    expect(document.body.textContent || "").not.toMatch(/Allow once/);
    expect(api.posts).toEqual([]);
    const labels = screen.getAllByRole("button").map((b) => b.textContent || "");
    expect(labels).toContain(ALLOW_PROGRAM);
    expect(labels).toContain(DENY_PROGRAM);
    fireEvent.click(screen.getByRole("button", { name: ALLOW_PROGRAM }));
    await waitFor(() => expect(api.posts.map((x) => x.body)).toEqual([{ decision: "once" }]));
  });

  it("in a terminal pane's chat, the keys line and the Enter note are the program card's too", () => {
    render(<PaneAsk approval={PROGRAM} armDelayMs={0} />);
    expect(screen.getByText(PROGRAM_CLICK_TO_ALLOW_HINT)).toBeTruthy();
    fireEvent.keyDown(screen.getByTestId("pane-ask"), { key: "Enter" });
    expect(screen.getByTestId("pane-ask-enter-blocked").textContent).toBe(PROGRAM_ENTER_BLOCKED_NOTE);
    expect(document.body.textContent || "").not.toMatch(/Allow once/);
  });
});
