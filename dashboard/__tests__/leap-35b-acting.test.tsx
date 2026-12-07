/**
 * Next leaps 35-b — Jarvis acts in a window you allowed, and you can stop it.
 *
 * The daemon's half (the risk door in its desktop form, the once-per-program
 * act answer, Stop, the Save dialog's path check) is pinned by
 * tests/test_leap35b_*.py, and the desktop app's border, pointer, Stop button
 * and key by tests/test_leap35b_overlay.py. Here:
 *
 *  - Settings › Programs: the switch is No / Read only / Read and act; a
 *    program that may act says "May read and act"; each answer sends ONE
 *    PATCH with its value, and the answer already chosen sends nothing;
 *  - the card that asks about ACTING says so (its own sentence and line, the
 *    same Allow / No buttons), and so do the dock's keys line and Enter note;
 *  - the risk card for an action in a program's window names the desktop
 *    rule, never the agent's browser;
 *  - the bridge: a fresh `desktop.acting` start is drawn once with its
 *    pointer and words, its end takes it away, an old start or one whose end
 *    is in hand is never drawn, and a reading frame is not an acting one.
 */

import { afterEach, describe, expect, it, vi } from "vitest";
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
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    return Promise.resolve({});
  },
  patch: (path: string, body?: unknown) => {
    api.patches.push({ path, body });
    return Promise.resolve({});
  },
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

import { accessWords, ACCESS_CHOICES, DesktopPrograms } from "@/components/settings/DesktopPrograms";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { actingSteps, READING_FRESH_MS } from "@/components/DesktopReadingBridge";
import {
  PROGRAM_ACT_CLICK_TO_ALLOW_HINT,
  PROGRAM_ACT_ENTER_BLOCKED_NOTE,
  PROGRAM_CLICK_TO_ALLOW_HINT,
  dockAskKeyHint,
  enterBlockedNote,
  type DockAskItem,
} from "@/lib/dockAsk";
import { ALLOW_PROGRAM, DENY_PROGRAM, PROGRAM_ACT_SENTENCE, PROGRAM_SENTENCE } from "@/lib/approvalWords";
import { isDesktopActingTool } from "@/lib/toolWords";
import type { PendingApproval } from "@/lib/useChatStream";
import type { IJEvent } from "@/lib/types";

afterEach(() => {
  cleanup();
  api.responses = {};
  api.patches = [];
  api.posts = [];
});

function state() {
  return {
    available: true,
    programs: [
      { program_path: "c:\\programs\\notes\\notes.exe", publisher: "Example Software", name: "Notes", access: "act", last_used_at: null },
      { program_path: "c:\\programs\\viewer\\viewer.exe", publisher: "", name: "Viewer", access: "read", last_used_at: null },
      { program_path: "c:\\programs\\mail\\mail.exe", publisher: "", name: "Mail", access: "off", last_used_at: null },
    ],
    never: [],
    never_yours: [],
  };
}

describe("the Programs switch: No, Read only, Read and act", () => {
  it("says what each program may do and has three answers in order", async () => {
    expect(ACCESS_CHOICES.map((c) => [c.access, c.label])).toEqual([
      ["off", "No"],
      ["read", "Read only"],
      ["act", "Read and act"],
    ]);
    expect(accessWords("act")).toBe("May read and act");
    expect(accessWords("read")).toBe("May read");
    expect(accessWords("off")).toBe("Switched off");
    api.responses["/desktop/programs"] = state();
    render(<DesktopPrograms />);
    const notes = await screen.findByTestId("desktop-program-notes.exe");
    expect(notes.getAttribute("data-access")).toBe("act");
    expect(within(notes).getByText("May read and act")).toBeTruthy();
    expect(within(notes).getByRole("radio", { name: "Read and act" }).getAttribute("aria-checked")).toBe("true");
    expect(within(notes).getByRole("radio", { name: "Read only" }).getAttribute("aria-checked")).toBe("false");
    const viewer = screen.getByTestId("desktop-program-viewer.exe");
    expect(within(viewer).getByRole("radio", { name: "Read only" }).getAttribute("aria-checked")).toBe("true");
  });

  it("each answer sends one PATCH with its value; the answer already chosen sends nothing", async () => {
    api.responses["/desktop/programs"] = state();
    render(<DesktopPrograms />);
    const viewer = await screen.findByTestId("desktop-program-viewer.exe");
    fireEvent.click(within(viewer).getByRole("radio", { name: "Read only" }));
    // The press reaches the PATCH call at once when it sends one: none here.
    await new Promise((r) => setTimeout(r, 0));
    expect(api.patches).toHaveLength(0);
    fireEvent.click(within(viewer).getByRole("radio", { name: "Read and act" }));
    await waitFor(() => expect(api.patches).toHaveLength(1));
    expect(api.patches[0]).toEqual({
      path: "/desktop/programs",
      body: { path: "c:\\programs\\viewer\\viewer.exe", access: "act" },
    });
    const notes = screen.getByTestId("desktop-program-notes.exe");
    await waitFor(() =>
      expect(within(notes).getByRole("radio", { name: "Read only" }).hasAttribute("disabled")).toBe(false),
    );
    fireEvent.click(within(notes).getByRole("radio", { name: "Read only" }));
    await waitFor(() => expect(api.patches).toHaveLength(2));
    expect(api.patches[1].body).toEqual({ path: "c:\\programs\\notes\\notes.exe", access: "read" });
  });

  it("says in the section what acting means and that a Stop button shows", async () => {
    api.responses["/desktop/programs"] = state();
    render(<DesktopPrograms />);
    const section = await screen.findByTestId("desktop-programs");
    const words = section.textContent || "";
    expect(words).toContain("never with the mouse");
    expect(words).toContain("asks every time before anything like Delete, Pay, Send or Confirm");
    expect(words).toContain("Stop button");
    expect(words).not.toContain("It never presses or types anything in them");
  });
});

describe("the card that asks about acting in a program", () => {
  const ACT: PendingApproval = {
    id: "apr_a",
    callId: "c1",
    tool: "desktop_press",
    args: { program: "Notes" },
    onceOnly: true,
    onceReason: "program",
  };
  const READ: PendingApproval = { ...ACT, id: "apr_r", tool: "desktop_look" };
  const asItem = (a: PendingApproval): DockAskItem => ({ kind: "approval", id: a.id, approval: a });

  it("says it is about acting, kept for the program, with the same Allow and No", () => {
    render(<ApprovalCard approval={ACT} />);
    expect(screen.getByTestId("approval-program-answer").textContent).toBe(PROGRAM_ACT_SENTENCE);
    const line = screen.getByTestId("approval-program-once").textContent || "";
    expect(line).toContain("before it acts in its windows");
    expect(line).toContain("still asks every time");
    const names = screen.getAllByRole("button").map((b) => (b.textContent || "").toLowerCase());
    expect(names).toEqual(["allow", "no"]);
  });

  it("the reading card keeps its own words", () => {
    render(<ApprovalCard approval={READ} />);
    expect(screen.getByTestId("approval-program-answer").textContent).toBe(PROGRAM_SENTENCE);
    expect(screen.getByTestId("approval-program-once").textContent).toContain("before it reads its windows");
  });

  it("the dock's keys line and Enter note name acting", () => {
    expect(dockAskKeyHint("approval", asItem(ACT))).toBe(PROGRAM_ACT_CLICK_TO_ALLOW_HINT);
    expect(PROGRAM_ACT_CLICK_TO_ALLOW_HINT).toBe(`Click ${ALLOW_PROGRAM} to let Jarvis act in it · Esc for ${DENY_PROGRAM}`);
    expect(dockAskKeyHint("approval", asItem(ACT), { escAnswers: false })).toBe(PROGRAM_ACT_ENTER_BLOCKED_NOTE);
    expect(enterBlockedNote(asItem(ACT))).toBe(PROGRAM_ACT_ENTER_BLOCKED_NOTE);
    expect(dockAskKeyHint("approval", asItem(READ))).toBe(PROGRAM_CLICK_TO_ALLOW_HINT);
  });

  it("knows the four acting tools by exact name only", () => {
    for (const t of ["desktop_press", "desktop_type", "desktop_choose", "desktop_key"]) {
      expect(isDesktopActingTool(t)).toBe(true);
    }
    for (const t of ["desktop_look", "desktop_windows", "Desktop_press", " desktop_press", "browser_click"]) {
      expect(isDesktopActingTool(t)).toBe(false);
    }
  });
});

describe("the risk card for an action in a program's window", () => {
  it("names the desktop rule, not the agent's browser", () => {
    render(
      <ApprovalCard
        approval={{
          id: "apr_d",
          callId: "c3",
          tool: "desktop_press",
          args: { program: "Notes", control: "Delete invoice" },
          onceOnly: true,
          onceReason: "page",
        }}
      />,
    );
    const line = screen.getByTestId("approval-desktop-once").textContent || "";
    expect(line).toContain("another program");
    expect(line).toContain("Enter in a box");
    expect(screen.queryByTestId("approval-page-once")).toBeNull();
    const names = screen.getAllByRole("button").map((b) => (b.textContent || "").toLowerCase());
    expect(names.some((n) => n.includes("tab") || n.includes("always"))).toBe(false);
  });

  it("a browser click keeps its own line", () => {
    render(
      <ApprovalCard
        approval={{ id: "apr_b", callId: "c4", tool: "browser_click", args: {}, onceOnly: true, onceReason: "page" }}
      />,
    );
    expect(screen.getByTestId("approval-page-once")).toBeTruthy();
    expect(screen.queryByTestId("approval-desktop-once")).toBeNull();
  });
});

function ev(id: string, type: string, state: "start" | "end", actId: string, ageMs: number, now: number): IJEvent {
  return {
    id,
    type,
    session_id: null,
    ts: new Date(now - ageMs).toISOString(),
    payload: {
      state,
      id: actId,
      turn: "turn-1",
      program: "Notes",
      rect: [10, 20, 810, 620],
      point: [120, 90],
      words: "Pressing Export",
    },
  };
}

describe("the acting border", () => {
  const now = Date.parse("2026-12-07T12:00:00Z");

  it("draws a fresh start once with its pointer and words, and takes it away at its end", () => {
    const seen = new Set<string>();
    const first = actingSteps([ev("e1", "desktop.acting", "start", "dact1", 300, now)], seen, now);
    expect(first.show).toEqual([
      { id: "dact1", rect: [10, 20, 810, 620], point: [120, 90], program: "Notes", words: "Pressing Export" },
    ]);
    expect(actingSteps([ev("e1", "desktop.acting", "start", "dact1", 300, now)], seen, now)).toEqual({ show: [], hide: [] });
    const second = actingSteps(
      [ev("e2", "desktop.acting", "end", "dact1", 0, now), ev("e1", "desktop.acting", "start", "dact1", 300, now)],
      seen,
      now,
    );
    expect(second).toEqual({ show: [], hide: ["dact1"] });
  });

  it("never draws an old start, one whose end is in hand, or a reading frame", () => {
    expect(actingSteps([ev("e3", "desktop.acting", "start", "dact2", READING_FRESH_MS + 1000, now)], new Set(), now).show).toEqual([]);
    const done = actingSteps(
      [ev("e5", "desktop.acting", "end", "dact3", 0, now), ev("e4", "desktop.acting", "start", "dact3", 100, now)],
      new Set(),
      now,
    );
    expect(done).toEqual({ show: [], hide: ["dact3"] });
    expect(actingSteps([ev("e6", "desktop.reading", "start", "dsk1", 100, now)], new Set(), now)).toEqual({ show: [], hide: [] });
  });
});
