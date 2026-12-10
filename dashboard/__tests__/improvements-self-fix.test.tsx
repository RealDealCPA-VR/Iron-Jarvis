// @vitest-environment jsdom
/**
 * Next leaps 21-a: "Fixes to Iron Jarvis itself" on Improvements.
 *
 *  - the item shows its evidence, and Fix it tonight is BLOCKED with the
 *    daemon's one sentence before any press while a gate is not met: the
 *    button cannot be pressed and nothing is posted;
 *  - with no source folder, "Copy the report" reads the item's own masked
 *    report (a GET, only when pressed) and copies it; nothing is posted;
 *  - Not now presses its own route;
 *  - the link names the setting that changes why it waits;
 *  - only the item's own routes are decisions or a report to read.
 *  - The Settings row "Iron Jarvis source folder" is picked with the folder
 *    picker (Windows' own in the desktop app).
 *
 * Next leaps 21-b: with every gate met, Fix it tonight asks twice and posts
 * its own route; a fix queued for tonight or running waits for nothing (no
 * answer, no "answered where it lives", never counted); a fix whose night
 * task ended offers Review the change (its session, on the Changes pane),
 * Keep the branch, and Throw it away (twice), each saying what it does.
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
import { ImprovementsInbox, PRESS_AGAIN, SECOND_PRESS_AFTER_MS } from "@/components/improvements/ImprovementsInbox";
import { SettingRow, type SchemaSetting } from "@/components/settings/SettingRow";
import {
  groupsToShow,
  isDecisionPath,
  selfFixReport,
  selfFixReview,
  type ImprovementItem,
  type ImprovementsInbox as Inbox,
} from "@/lib/improvements";
import { PANE_NEXT_KEY } from "@/lib/paneNext";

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

  it("every gate's sentence is drawn the same way, the two-week wait's included", async () => {
    const tooSoon =
      "Fix it tonight needs the night review and the results of changes you accepted to have run on this PC for two weeks (so far they have run for 3 days).";
    H.inbox = { ...(H.inbox as object), items: [fix(tooSoon)] };
    render(<ImprovementsInbox />);
    expect((await screen.findByTestId("improvement-blocked")).textContent).toBe(tooSoon);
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

// --------------------------------------------------------------------------- //
// 21-b: Fix it tonight, and the fix's night task on Improvements.
// --------------------------------------------------------------------------- //

const THREAD = "build_7f3a9c21d0e4";
const FIX_NOTE =
  "Queues one night task in your source folder: it works on a branch of its own, Iron Jarvis commits it there, and nothing is merged or pushed.";
// 21-b review (G10): what it spends and sends is said before the press too
// (the daemon's ``self_fix.FIX_SAYS``).
const SPEND_NOTE =
  "It runs on the model the night shift uses for that folder and spends that model's plan usage (a pay-per-use model only within your monthly limit), and the masked problem report is sent to that model.";
const FIX_SAYS = `${FIX_NOTE} ${SPEND_NOTE}`;
const QUEUED_WORDS =
  "Queued for tonight: it runs in your source folder on a branch of its own, and nothing is merged or pushed.";
const READY_WORDS =
  "A fix is ready on its own branch: 2 files changed, 1 new test, tests passed. This fix reaches your app only after a new version is built from this folder and installed. Iron Jarvis does not do that.";
const KEEP_NOTE = "Its branch stays in your source folder: merge it yourself, or ask a coding session to.";
const THROW_NOTE =
  "Its own copy of the folder goes to Iron Jarvis's trash and the fix leaves this list; its branch stays in your source folder.";

function openFix() {
  const f = fix("");
  return {
    ...f,
    accept: { ...f.accept, note: FIX_SAYS, confirm: true, blocked: "" },
    home: null,
    extra: { ...f.extra, gate: "open", status: "waiting" },
  };
}

function queuedFix(id = FID) {
  return {
    ...fix(),
    id: `self_fix:${id}`,
    ref: id,
    why: QUEUED_WORDS,
    accept: null,
    decline: null,
    home: { href: "/chat?view=code", label: "See tonight's list in Chat › Code" },
    extra: { report_path: `/self-fixes/${id}/report`, copy_label: "Copy the report", status: "queued",
             waits_for_nothing: true },
  };
}

function readyFix(committed = true) {
  return {
    ...fix(),
    why: READY_WORDS,
    accept: committed
      ? { label: "Keep the branch", method: "POST", path: `/self-fixes/${FID}/keep`, body: {}, note: KEEP_NOTE,
          confirm: false, blocked: "" }
      : null,
    decline: { label: "Throw it away", method: "POST", path: `/self-fixes/${FID}/throw-away`, body: {},
               note: THROW_NOTE, confirm: true, blocked: "" },
    home: { href: `/chat?view=code&session=${THREAD}`, label: "Review the change" },
    extra: { report_path: `/self-fixes/${FID}/report`, copy_label: "Copy the report", status: "ready",
             review: true, branch: "night/fix-pdf-rotation" },
  };
}

function onlyThese(items: unknown[], count: number) {
  H.inbox = {
    items, groups: [{ kind: "self_fix", label: "Fixes to Iron Jarvis itself", count, shown: items.length }],
    total: count, unreadable: [], hidden: [], results: [],
  };
}

describe("21-b: Fix it tonight", () => {
  it("with every gate met, says what it does before the press, asks twice, then posts its own route", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    H.answer = { id: FID, status: "queued", task_id: "night_1", note: "Queued for tonight." };
    onlyThese([openFix()], 1);
    render(<ImprovementsInbox />);
    expect((await screen.findByTestId("improvement-does")).textContent).toBe(FIX_SAYS);
    expect(screen.queryByTestId("improvement-blocked")).toBeNull();
    const press = screen.getByTestId("improvement-accept") as HTMLButtonElement;
    expect(press.disabled).toBe(false);
    fireEvent.click(press);
    expect(press.textContent).toBe(PRESS_AGAIN);
    expect(H.posts).toEqual([]);
    now += SECOND_PRESS_AFTER_MS + 1;
    fireEvent.click(press);
    await waitFor(() => expect(H.posts).toEqual([`/self-fixes/${FID}/queue`]));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe("Queued for tonight."));
  });

  it("a fix queued for tonight waits for nothing: its words and Tonight's list, no answer, never counted", async () => {
    onlyThese([queuedFix()], 0);
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId(`improvement-self_fix:${FID}`);
    expect(card.textContent).toContain(QUEUED_WORDS);
    expect(screen.queryByTestId("improvement-accept")).toBeNull();
    expect(screen.queryByTestId("improvement-decline")).toBeNull();
    expect(screen.queryByTestId("improvement-offer-only")).toBeNull();
    const home = screen.getByTestId("improvement-home");
    expect(home.getAttribute("href")).toBe("/chat?view=code");
    expect(home.textContent).toBe("See tonight's list in Chat › Code");
    // Nothing waits for you: no count on the page or on its group.
    expect(screen.queryByTestId("improvements-count")).toBeNull();
    expect(screen.getByTestId("improvements-group-self_fix").querySelector("h2")!.textContent).toBe(
      "Fixes to Iron Jarvis itself",
    );
  });

  it("the counts leave out what waits for nothing, beside one that waits", async () => {
    onlyThese([openFix(), queuedFix("fix_00000000000b")], 1);
    render(<ImprovementsInbox />);
    await screen.findByTestId("improvement-self_fix:fix_00000000000b");
    expect(screen.getByTestId("improvements-count").textContent).toBe("1 suggestion is waiting for you.");
    expect(screen.getByTestId("improvements-group-self_fix").querySelector("h2")!.textContent).toBe(
      "Fixes to Iron Jarvis itself · 1",
    );
    expect(screen.queryByTestId("improvements-more-self_fix")).toBeNull();
    // Past the list's bound: 3 wait, one is drawn, so 2 more (the queued one is not one of them).
    const groups = groupsToShow(
      { ...(H.inbox as Inbox), groups: [{ kind: "self_fix", label: "Fixes", count: 3, shown: 2 }],
        items: [openFix(), queuedFix("fix_00000000000b")] as unknown as ImprovementItem[] },
      new Set(),
    );
    expect(groups.map((g) => [g.more, g.waiting])).toEqual([[2, 3]]);
  });

  it("a fix whose night task ended: Review the change opens its session on the Changes pane", async () => {
    window.localStorage.setItem(PANE_NEXT_KEY, "terminal");
    onlyThese([readyFix()], 1);
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId(`improvement-self_fix:${FID}`);
    expect(card.textContent).toContain(READY_WORDS);
    const review = screen.getByTestId("improvement-home");
    expect(review.textContent).toBe("Review the change");
    expect(review.getAttribute("href")).toBe(`/chat?view=code&session=${THREAD}`);
    fireEvent.click(review);
    expect(window.localStorage.getItem(PANE_NEXT_KEY)).toBe("changes");
    expect(screen.getByTestId("improvement-does").textContent).toBe(KEEP_NOTE);
    expect(screen.getByTestId("improvement-does-decline").textContent).toBe(THROW_NOTE);
    expect(screen.getByTestId("improvement-accept").textContent).toBe("Keep the branch");
  });

  it("Keep the branch posts its own route and says the route's words", async () => {
    const said = "Kept: the branch night/fix-pdf-rotation stays in your source folder. Merge it yourself, or ask a coding session to.";
    H.answer = { id: FID, status: "kept", note: said };
    onlyThese([readyFix()], 1);
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-accept"));
    await waitFor(() => expect(H.posts).toEqual([`/self-fixes/${FID}/keep`]));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe(said));
  });

  it("Throw it away asks twice, posts its own route, and says what it did", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    const said = "Thrown away: its own copy of the folder is in Iron Jarvis's trash, and the branch stays.";
    H.answer = { id: FID, status: "thrown_away", note: said };
    onlyThese([readyFix()], 1);
    render(<ImprovementsInbox />);
    const away = await screen.findByTestId("improvement-decline");
    fireEvent.click(away);
    expect(away.textContent).toBe(PRESS_AGAIN);
    expect(H.posts).toEqual([]);
    now += SECOND_PRESS_AFTER_MS + 1;
    fireEvent.click(away);
    await waitFor(() => expect(H.posts).toEqual([`/self-fixes/${FID}/throw-away`]));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe(said));
  });

  it("a night task that committed nothing offers no Keep, only Throw it away with its words", async () => {
    onlyThese([readyFix(false)], 1);
    render(<ImprovementsInbox />);
    await screen.findByTestId(`improvement-self_fix:${FID}`);
    expect(screen.queryByTestId("improvement-accept")).toBeNull();
    expect(screen.getByTestId("improvement-does").textContent).toBe(THROW_NOTE);
    expect(screen.getByTestId("improvement-decline").textContent).toBe("Throw it away");
  });

  it("only the fix's own routes are its answers, and only its own session is a review", () => {
    expect(isDecisionPath(`/self-fixes/${FID}/keep`)).toBe(true);
    expect(isDecisionPath(`/self-fixes/${FID}/throw-away`)).toBe(true);
    expect(isDecisionPath(`/self-fixes/${FID}/throw-away/now`)).toBe(false);
    expect(isDecisionPath(`/self-fixes/${FID}/discard`)).toBe(false);
    const item = readyFix() as unknown as ImprovementItem;
    expect(selfFixReview(item)).toEqual({ href: `/chat?view=code&session=${THREAD}`, label: "Review the change" });
    expect(selfFixReview({ ...item, home: { href: "https://example.invalid/x", label: "x" } })).toBeNull();
    expect(selfFixReview({ ...item, home: { href: `/chat?view=code&session=${THREAD}&beside=x`, label: "x" } })).toBeNull();
    expect(selfFixReview({ ...item, extra: { ...item.extra, review: false } })).toBeNull();
    expect(selfFixReview({ ...item, kind: "report" })).toBeNull();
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
