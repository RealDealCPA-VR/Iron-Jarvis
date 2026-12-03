// @vitest-environment jsdom
/**
 * Next leaps 21-a: "Fixes to Iron Jarvis itself" on Improvements.
 *
 *  - the item shows its evidence, and Fix it tonight is BLOCKED with the
 *    daemon's one sentence before any press (this version never queues a
 *    night fix): the button cannot be pressed and nothing is posted;
 *  - with no source folder, "Copy the report" reads the item's own masked
 *    report (a GET, only when pressed) and copies it; nothing is posted;
 *  - Not now presses its own route;
 *  - the link names the setting that changes why it waits;
 *  - only the item's own routes are decisions or a report to read.
 *  - The Settings row "Iron Jarvis source folder" is picked with the folder
 *    picker (Windows' own in the desktop app).
 *
 * The real ImprovementsInbox and SettingRow; only the network, the event
 * socket and the desktop bridge are stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const FID = "fix_4921d1bacaed";
const NO_FOLDER = "Name the folder that holds Iron Jarvis's source code, or copy the problem report to pass on.";
const REPORT = "A problem report from Iron Jarvis, for a coding agent.\n\n~~~\n# Fix request\n~~~\n";

const H = vi.hoisted(() => ({
  inbox: {} as unknown,
  posts: [] as string[],
  gets: [] as string[],
  answer: {} as unknown,
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      if (path === "/improvements/night") return { offer: null, night: null };
      if (path === `/self-fixes/${FID}/report`) return { id: FID, text: REPORT, chars: REPORT.length };
      return JSON.parse(JSON.stringify(H.inbox));
    }),
    post: vi.fn(async (path: string) => {
      H.posts.push(path);
      return H.answer;
    }),
    put: vi.fn(async () => ({})),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import type React from "react";
import { ImprovementsInbox } from "@/components/improvements/ImprovementsInbox";
import { SettingRow, type SchemaSetting } from "@/components/settings/SettingRow";
import { isDecisionPath, selfFixReport, type ImprovementItem } from "@/lib/improvements";

function fix(blocked = NO_FOLDER) {
  return {
    id: `self_fix:${FID}`,
    kind: "self_fix",
    ref: FID,
    title: "“extract pdf” failed 5 times this week",
    about: "",
    why: "Iron Jarvis's own code may need a fix.",
    evidence: [
      "5 times in chats, most recently on 2 Dec.",
      "In src/iron_jarvis/documents/pdf.py: ValueError: page N is rotated N degrees in <path>",
      "3 more are left out of the report: Local only work stays on this PC.",
    ],
    created_at: "2026-12-02T10:00:00",
    detail: null,
    accept: {
      label: "Fix it tonight", method: "POST", path: `/self-fixes/${FID}/queue`, body: {},
      note: "", confirm: false, blocked,
    },
    decline: {
      label: "Not now", method: "POST", path: `/self-fixes/${FID}/decline`, body: {},
      note: "Iron Jarvis won't show this again for this week's failures.", confirm: false, blocked: "",
    },
    home: { href: "/settings?focus=self_dev_root", label: "Name the source folder" },
    extra: { report_path: `/self-fixes/${FID}/report`, copy_label: "Copy the report", source: "tool_failures",
             gate: "no_folder" },
  };
}

let copied: string[] = [];

beforeEach(() => {
  H.posts = [];
  H.gets = [];
  H.inbox = {
    items: [fix()], groups: [{ kind: "self_fix", label: "Fixes to Iron Jarvis itself", count: 1, shown: 1 }],
    total: 1, unreadable: [], hidden: [], results: [],
  };
  copied = [];
  Object.assign(navigator, { clipboard: { writeText: vi.fn(async (t: string) => void copied.push(t)) } });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
});

describe("a fix to Iron Jarvis itself", () => {
  it("shows its evidence, and Fix it tonight is blocked with its one sentence before any press", async () => {
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId(`improvement-self_fix:${FID}`);
    expect(card.textContent).toContain("“extract pdf” failed 5 times this week");
    expect(screen.getByTestId("improvement-evidence").textContent).toContain("Local only work stays on this PC");
    expect(screen.getByTestId("improvement-blocked").textContent).toBe(NO_FOLDER);
    const press = screen.getByTestId("improvement-accept") as HTMLButtonElement;
    expect(press.textContent).toBe("Fix it tonight");
    expect(press.disabled).toBe(true);
    fireEvent.click(press);
    expect(H.posts).toEqual([]);
  });

  it("every gate's sentence is drawn the same way, the version's own included", async () => {
    const notYet =
      "This version of Iron Jarvis cannot fix itself at night yet, so nothing is queued: copy the report and give it to a coding session in your source folder.";
    H.inbox = { ...(H.inbox as object), items: [fix(notYet)] };
    render(<ImprovementsInbox />);
    expect((await screen.findByTestId("improvement-blocked")).textContent).toBe(notYet);
    expect((screen.getByTestId("improvement-accept") as HTMLButtonElement).disabled).toBe(true);
  });

  it("Copy the report reads the item's own masked report and copies it, posting nothing", async () => {
    render(<ImprovementsInbox />);
    const copy = await screen.findByTestId("improvement-self-fix-copy");
    expect(copy.textContent).toBe("Copy the report");
    expect(H.gets).not.toContain(`/self-fixes/${FID}/report`); // only when pressed
    fireEvent.click(copy);
    await waitFor(() => expect(copied).toEqual([REPORT]));
    await screen.findByText("Copied");
    expect(H.gets).toContain(`/self-fixes/${FID}/report`);
    expect(H.posts).toEqual([]);
  });

  it("Not now presses its own route", async () => {
    H.answer = { id: FID, status: "declined", note: "Iron Jarvis won't show this again for this week's failures." };
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-decline"));
    await waitFor(() => expect(H.posts).toEqual([`/self-fixes/${FID}/decline`]));
  });

  it("links to the setting that changes why it waits", async () => {
    render(<ImprovementsInbox />);
    const home = await screen.findByTestId("improvement-home");
    expect(home.getAttribute("href")).toBe("/settings?focus=self_dev_root");
    expect(home.textContent).toBe("Name the source folder");
  });

  it("the old tool-failure tasks' hidden line shows beside Phase 1's, both in the daemon's words", async () => {
    const phase1 = "1 older suggestion to change Iron Jarvis's own code is hidden because Self-development is off.";
    const old =
      "2 older suggestions to find out why a tool keeps failing are hidden: these now come as fixes to Iron Jarvis itself, with Self-development on.";
    H.inbox = {
      ...(H.inbox as object),
      hidden: [{ kind: "wants", count: 1, words: phase1 }, { kind: "wants", count: 2, words: old }],
    };
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    render(<ImprovementsInbox />);
    await screen.findByTestId(`improvement-self_fix:${FID}`);
    const lines = screen.getAllByTestId("improvements-hidden-wants").map((p) => p.textContent);
    expect(lines).toEqual([phase1, old]);
    // One key per line (two lines of one kind are not one React key).
    expect(errors.mock.calls.some((c) => String(c[0]).includes("same key"))).toBe(false);
  });

  it("only the item's own routes are decisions, and only its own report is read", () => {
    expect(isDecisionPath(`/self-fixes/${FID}/queue`)).toBe(true);
    expect(isDecisionPath(`/self-fixes/${FID}/decline`)).toBe(true);
    expect(isDecisionPath(`/self-fixes/${FID}/merge`)).toBe(false);
    expect(isDecisionPath(`/self-fixes/${FID}/report`)).toBe(false);
    expect(isDecisionPath("/self-fixes/..\\settings/queue")).toBe(false);
    const item = fix() as unknown as ImprovementItem;
    expect(selfFixReport({ ...item, extra: { ...item.extra } })).toEqual({
      path: `/self-fixes/${FID}/report`, label: "Copy the report",
    });
    expect(selfFixReport({ ...item, extra: { report_path: "/settings" } })).toBeNull();
    expect(selfFixReport({ ...item, extra: { report_path: "/self-fixes/fix_other/report" } })).toBeNull();
    expect(selfFixReport({ ...item, kind: "report" })).toBeNull();
  });
});

describe("Settings › System: Iron Jarvis source folder", () => {
  const def: SchemaSetting = {
    key: "self_dev_root", label: "Iron Jarvis source folder", group: "system", section: "Self-development",
    type: "string", tier: "ask-floor", restart: false,
  };

  it("is chosen with Windows' own folder picker in the desktop app, and takes effect at once", async () => {
    const pickFolder = vi.fn(async () => ({ path: "D:\\code\\Iron-Jarvis" }));
    (window as unknown as { ironjarvis: unknown }).ironjarvis = { dialog: { pickFolder } };
    const changes: unknown[] = [];
    render(<SettingRow def={def} value="" changed={false} onChange={(v) => changes.push(v)} />);
    expect(screen.queryByTestId("setting-self_dev_root-restart")).toBeNull();
    fireEvent.click(screen.getByTestId("setting-self_dev_root-choose"));
    await waitFor(() => expect(changes).toEqual(["D:\\code\\Iron-Jarvis"]));
    expect((screen.getByRole("textbox") as HTMLInputElement).value).toBe("D:\\code\\Iron-Jarvis");
  });

  it("a cancelled picker changes nothing, and the path can still be typed", async () => {
    const pickFolder = vi.fn(async () => ({ cancelled: true }));
    (window as unknown as { ironjarvis: unknown }).ironjarvis = { dialog: { pickFolder } };
    const changes: unknown[] = [];
    render(<SettingRow def={def} value="" changed={false} onChange={(v) => changes.push(v)} />);
    fireEvent.click(screen.getByTestId("setting-self_dev_root-choose"));
    await waitFor(() => expect(pickFolder).toHaveBeenCalled());
    expect(changes).toEqual([]);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "C:\\src\\ij" } });
    expect(changes).toEqual(["C:\\src\\ij"]);
  });
});
