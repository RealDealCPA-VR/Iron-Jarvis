/**
 * Watch and steer coding work from the phone (next leaps 11-b): the coding
 * pages at 375 px, and a press made on a paired phone named where the work is.
 *
 *  W1 the coding view opens on a paired phone: Chat › Code renders the code
 *     view itself, never the 11-a "Open this on your PC" stand-in.
 *  W2 at phone width nothing pans sideways: the diff folds to one column
 *     below `md` (the side-by-side table is `hidden md:block`) and its lines
 *     wrap; the file list, a night's rows, the Branch view and the session's
 *     header wrap instead of growing wider than the screen. jsdom has no
 *     layout, so the classes are pinned here (phone-overflow-v1443's way).
 *  W3 a press made on a paired phone is named on the Branch view and on the
 *     night's row ("Pull request opened, pressed on Pocket."), from the
 *     daemon's own words (phone/presses.pressed_lines); none when nothing
 *     was pressed on a phone. A night's row on the phone shows its changed
 *     files and its Open a pull request goes through the session's own route.
 *  W4 Your phone says, per phone, until when the cards that always ask may
 *     be answered on it, or that they wait for this PC and how to sign the
 *     phone in again (D-11.2).
 */
import React from "react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    gets: {} as Record<string, unknown>,
    calls: [] as [string, string, unknown][],
  };
});
vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(["GET", p, undefined]);
    const hit = api.gets[p];
    return hit === undefined ? Promise.reject(new api.ApiError(`unmocked ${p}`, 404)) : Promise.resolve(hit);
  },
  post: (p: string, b?: unknown) => {
    api.calls.push(["POST", p, b]);
    if (p.endsWith("/git/pr")) return Promise.resolve({ url: "https://github.com/acme/parser/pull/9", number: 9 });
    return Promise.resolve({});
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({ ok: true }),
}));
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], usable: [], data: { models: [] }, loading: false, error: null, reload: () => {} }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => null }));

import { LastNightList } from "@/components/harness/LastNightList";
import { BranchView } from "@/components/harness/HarnessBranch";
import { YourPhone } from "@/components/settings/YourPhone";
import { decodeBranchStatus, decodeSessionGit } from "@/lib/buildGit";
import { decodeRow } from "@/lib/nightShift";
import { pressedLines } from "@/lib/phonePresses";
import { CARDS_WAIT, ON_YOUR_PC, cardsLine, decodeView } from "@/lib/yourPhone";

const ROOT = path.join(__dirname, "..");
const read = (p: string) => readFileSync(path.join(ROOT, p), "utf8").replace(/\r\n/g, "\n");

const CODING_FILES = [
  "components/harness/HarnessSession.tsx",
  "components/harness/HarnessBranch.tsx",
  "components/harness/LastNightList.tsx",
  "components/harness/ChangesReview.tsx",
  "components/chat/DiffView.tsx",
];

/** Every literal className in a file. */
function classes(src: string): string[] {
  return [...src.matchAll(/className="([^"]*)"/g)].map((m) => m[1]);
}

beforeEach(() => {
  api.gets = {};
  api.calls = [];
  localStorage.clear();
});
afterEach(() => cleanup());

describe("W1: the coding view opens on a paired phone", () => {
  it("Chat › Code renders the code view, never the stand-in that sent the phone to the PC", () => {
    const src = read("components/chat/ChatCodeSurface.tsx");
    expect(src).not.toMatch(/onPhoneDoor/);
    expect(src).not.toMatch(/code-on-your-pc/);
    expect(src).not.toContain("ON_YOUR_PC");
    // The code panel holds the code view with no condition in front of it.
    const panel = src.slice(src.indexOf('data-testid="chat-view-panel-code"'));
    const view = panel.indexOf("<CodeView");
    expect(view).toBeGreaterThan(0);
    expect(panel.slice(0, view)).not.toMatch(/\?\s*\(/);
    // "Open this on your PC" stays for the pages not checked at phone width.
    expect(ON_YOUR_PC).toBe("Open this on your PC");
  });
});

describe("W2: nothing pans sideways at 375 px", () => {
  it("the diff folds to one column below md and contains long lines inside overflow-x-auto or wrap", () => {
    // v1.791.0 (Phase 3 Track 5): diffs default to horizontal scrolling inside
    // their own overflow-x-auto box (so the page itself never pans sideways at
    // 375 px) with optional Wrap (whitespace-pre-wrap break-words) and Unified/Split toggles.
    const src = read("components/chat/DiffView.tsx");
    expect(src).toMatch(/data-testid="diff-split"[\s\S]*?className=\{always \? "block" : "hidden md:block"\}/);
    expect(src).toMatch(/data-testid="diff-unified"[\s\S]*?always \? "" : "md:hidden"[\s\S]*?wrap \? "" : "overflow-x-auto"/);
    const wrapped = [...src.matchAll(/"([^"]*whitespace-pre-wrap[^"]*)"/g)].map((m) => m[1]);
    expect(wrapped.length).toBeGreaterThanOrEqual(2);
    for (const c of wrapped) expect(c).toMatch(/\bbreak-(words|all)\b/);
  });

  it("the file list is one column that can shrink to the screen", () => {
    const src = read("components/harness/ChangesReview.tsx");
    expect(src).toMatch(/data-testid="changes-review" className="min-w-0 /);
    expect(src).toMatch(/data-testid=\{`review-path-\$\{index\}`\} className="min-w-0 truncate/);
  });

  it("a night's row breaks long names, and the rows of presses wrap instead of growing", () => {
    const night = read("components/harness/LastNightList.tsx");
    // every line of a task's row (a branch, a folder, a file path or the
    // phone's name can be one long word) breaks it
    const rowLines = [...night.matchAll(/<p[^>]*data-testid=\{`last-night-[a-z-]+-\$\{row\.id\}`\}[^>]*className="([^"]*)"/g)];
    expect(rowLines.length).toBeGreaterThanOrEqual(10);
    for (const m of rowLines) expect([m[0], /\bbreak-words\b/.test(m[1])]).toEqual([m[0], true]);
    expect(night).toMatch(/<p className="break-words text-\[12px\] text-zinc-500">\n\s*\{row\.folderName \|\| row\.folder\}/);
    expect(night).toMatch(/className="min-w-0 flex-1 break-words text-\[13px\] text-zinc-200">\{row\.title\}/);
    expect(night).toMatch(/data-testid="last-night"[^>]*className="mx-auto w-full max-w-\[768px\]/);
    // the presses on a row and on the Branch view wrap to a second line
    const buttons = night.match(/<div className="([^"]*)">\n\s*\{s\.exists && row\.threadId \?/);
    expect(buttons).not.toBeNull();
    expect(buttons![1]).toMatch(/\bflex-wrap\b/);
    const branch = read("components/harness/HarnessBranch.tsx");
    for (const id of ["branch-actions", "branch-pr-row", "branch-merged"]) {
      expect(branch).toMatch(new RegExp(`data-testid="${id}" className="[^"]*\\bflex-wrap\\b`));
    }
    expect(branch).toMatch(/data-testid="branch-pressed" className="min-w-0 break-words /);
    const session = read("components/harness/HarnessSession.tsx");
    expect(session).toMatch(/<header className="flex min-w-0 flex-wrap /);
  });

  it("text that never wraps is cut to the screen's width, and nothing is wider than a phone", () => {
    for (const f of CODING_FILES) {
      const all = classes(read(f));
      for (const c of all.filter((x) => /\bwhitespace-nowrap\b/.test(x))) {
        // never wider than its row: cut (truncate) and held to a width
        expect([f, c, /\btruncate\b/.test(c) && /\bmax-w-/.test(c)]).toEqual([f, c, true]);
      }
      for (const c of all) {
        for (const m of c.matchAll(/(?:^|\s)(?:min-)?w-\[(\d+(?:\.\d+)?)(px|rem)\]/g)) {
          const px = m[2] === "rem" ? Number(m[1]) * 16 : Number(m[1]);
          expect([f, c, px <= 375]).toEqual([f, c, true]);
        }
      }
    }
    // The two chips in the session's header that never wrap are held to it.
    const session = read("components/harness/HarnessSession.tsx");
    expect(session).toMatch(/className="max-w-full shrink-0 truncate whitespace-nowrap px-2 text-\[12px\] text-tone-warn"/);
    expect(session).toMatch(/data-testid="harness-place" className="max-w-full shrink-0 truncate /);
  });
});

function nightFixture(): { nights: Array<{ rows: Array<Record<string, unknown>> }> } {
  const file = path.join(__dirname, "fixtures", "last-night-v1399.json");
  return JSON.parse(readFileSync(file, "utf-8").replace(/\r\n/g, "\n"));
}

describe("W3: a press made on a paired phone is named where the work is", () => {
  it("the daemon's lines are read safely: strings only, at most three, each held short", () => {
    expect(pressedLines(["Pushed, pressed on Pocket.", 7, null, "", "Merged, pressed on Pocket."])).toEqual([
      "Pushed, pressed on Pocket.", "Merged, pressed on Pocket.",
    ]);
    expect(pressedLines("Pushed")).toEqual([]);
    expect(pressedLines(["a", "b", "c", "d"])).toEqual(["a", "b", "c"]);
    expect(pressedLines(["x".repeat(400)])[0]).toHaveLength(120);
    expect(decodeBranchStatus({ exists: true, pressed: ["Pushed, pressed on Pocket."] })!.pressed).toEqual([
      "Pushed, pressed on Pocket.",
    ]);
    expect(decodeBranchStatus({ exists: true })!.pressed).toEqual([]);
  });

  it("the Branch view names the phone under its status, and says nothing when no phone pressed", async () => {
    const SID = "bs_1";
    const sgit = decodeSessionGit({ branch: "ij/fix-3f2a", base: "main", worktree: "C:\\w", pr_url: "" })!;
    const status = {
      exists: true, ahead: 1, behind: 0, uncommitted: 0, remote: "origin", pushed: true, unpushed: 0,
      in_base: false, base_exists: true, base_checked_out_at: "", commits: [{ sha: "1a2b3c4", subject: "Fix" }],
      pr_draft: { title: "Fix", body: "" }, compare_url: "", gh: { installed: true, signed_in: true, note: "" },
      pressed: ["Pushed, pressed on Pocket.", "Pull request opened, pressed on Pocket."],
    };
    api.gets[`/build/sessions/${SID}/git`] = status;
    api.gets[`/build/sessions/${SID}/git/diff`] = { changes: [], files: 0, added: 0, removed: 0, truncated_files: false, base: "main", merge_base: "abc" };
    render(<BranchView sessionId={SID} git={sgit} refreshKey={0} watchCi={false} />);
    const line = await screen.findByTestId("branch-pressed");
    expect(line.textContent).toBe("Pushed, pressed on Pocket. Pull request opened, pressed on Pocket.");
    expect(line.className).toMatch(/\bbreak-words\b/);
    cleanup();
    api.gets[`/build/sessions/${SID}/git`] = { ...status, pressed: [] };
    render(<BranchView sessionId={SID} git={sgit} refreshKey={0} watchCi={false} />);
    await screen.findByTestId("branch-actions");
    expect(screen.queryByTestId("branch-pressed")).toBeNull();
  });

  it("a night's row names the phone, shows its changed files, and its Open a pull request goes through", async () => {
    const fx = nightFixture();
    const rows = fx.nights[0].rows;
    const done = rows.find((r) => r.id === "night_done")!;
    (done.session as Record<string, unknown>).pressed = ["Pull request opened, pressed on Pocket."];
    api.gets["/build/night/summaries"] = fx;
    api.gets["/build/night"] = { tasks: [], window: {}, limits: {}, emergency_stop: false };
    api.gets["/build/sessions/bs_fail/git"] = { pr_draft: { title: "Fix the parser", body: "Committed by Iron Jarvis." } };
    render(<LastNightList onOpenSession={vi.fn()} focusNight={null} />);
    const named = await screen.findByTestId("last-night-pressed-night_done");
    expect(named.textContent).toBe("Pull request opened, pressed on Pocket.");
    expect(screen.queryByTestId("last-night-pressed-night_fail")).toBeNull();
    expect(screen.queryByTestId("last-night-pressed-night_needs")).toBeNull();
    // its changed files, on the row itself
    expect(screen.getByTestId("last-night-facts-night_fail").textContent).toContain("1 file changed (+4 −1)");
    fireEvent.click(screen.getByTestId("last-night-pr-night_fail"));
    await waitFor(() =>
      expect(api.calls).toContainEqual([
        "POST", "/build/sessions/bs_fail/git/pr", { title: "Fix the parser", body: "Committed by Iron Jarvis." },
      ]),
    );
  });

  it("a night's row with nothing pressed on a phone decodes as before", () => {
    const fx = nightFixture();
    const row = decodeRow(fx.nights[0].rows[0])!;
    expect(row.session && "pressed" in row.session).toBe(false);
    const named = decodeRow({ ...fx.nights[0].rows[0], session: { exists: true, pressed: ["Merged, pressed on Pocket."] } })!;
    expect(named.session?.pressed).toEqual(["Merged, pressed on Pocket."]);
  });
});

const PC = "100.100.1.1";

function phoneView(phone: Record<string, unknown>) {
  return {
    on: true, running: true, port: 8789, error: "", addresses: [PC], pair_urls: [`http://${PC}:8789/pair`],
    code: null, tailscale: true, words: "",
    phones: [{
      id: "phone_1", name: "Pocket", created_at: "2026-12-01T10:00:00+00:00",
      last_seen_at: new Date(Date.now() - 120_000).toISOString(), last_address: "100.64.0.5",
      switched_off_at: null, idle: false, user_agent: "", ...phone,
    }],
  };
}

describe("W4: Your phone says until when the cards that always ask may be answered on it", () => {
  const until = "2026-12-06T10:00:00+00:00";

  it("a phone signed in under a day: until when; past a day: they wait for this PC and how to sign in again", () => {
    const fresh = decodeView(phoneView({ cards_until: until, cards_here: true })).phones[0];
    expect(fresh.cardsHere).toBe(true);
    expect(cardsLine(fresh, (iso) => `<${iso}>`)).toBe(`Cards that always ask can be answered on it until <${until}>.`);
    const stale = decodeView(phoneView({ cards_until: until, cards_here: false })).phones[0];
    expect(cardsLine(stale, () => "x")).toBe(CARDS_WAIT);
    expect(CARDS_WAIT).toContain("press Add your phone and type the new code on it");
    // a daemon that does not say (an older one) is read as "wait for this PC"
    const unsaid = decodeView(phoneView({})).phones[0];
    expect(cardsLine(unsaid, () => "x")).toBe(CARDS_WAIT);
    // a phone switched off or signed out has no such line
    expect(cardsLine(decodeView(phoneView({ switched_off_at: until, cards_here: true, cards_until: until })).phones[0], () => "x")).toBe("");
    expect(cardsLine(decodeView(phoneView({ idle: true })).phones[0], () => "x")).toBe("");
  });

  it("the card shows the line under the phone", async () => {
    api.gets["/phone"] = phoneView({ cards_until: until, cards_here: false });
    render(<YourPhone />);
    const line = await screen.findByTestId("phone-cards-phone_1");
    expect(line.textContent).toBe(CARDS_WAIT);
    cleanup();
    api.gets["/phone"] = phoneView({ cards_until: until, cards_here: true });
    render(<YourPhone />);
    expect((await screen.findByTestId("phone-cards-phone_1")).textContent).toMatch(
      /^Cards that always ask can be answered on it until .+\.$/,
    );
  });

  it("when the phone's day ends, the card reads again and says the cards wait for this PC", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const soon = new Date(Date.now() + 60_000).toISOString();
      api.gets["/phone"] = phoneView({ cards_until: soon, cards_here: true });
      render(<YourPhone />);
      expect((await screen.findByTestId("phone-cards-phone_1")).textContent).toMatch(/can be answered on it until/);
      api.gets["/phone"] = phoneView({ cards_until: soon, cards_here: false });
      const reads = () => api.calls.filter(([m, p]) => m === "GET" && p === "/phone").length;
      const before = reads();
      await vi.advanceTimersByTimeAsync(61_000);
      await waitFor(() => expect(screen.getByTestId("phone-cards-phone_1").textContent).toBe(CARDS_WAIT));
      expect(reads()).toBe(before + 1);
    } finally {
      vi.useRealTimers();
    }
  });
});
