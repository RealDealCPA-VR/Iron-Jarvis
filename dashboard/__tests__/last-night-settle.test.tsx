/**
 * 25-b (R4.11) — Last night › SETTLE IT, on a row that would clash
 * (components/harness/LastNightMerge SettleIt, lib/nightLand; the daemon's
 * routes/night_settle.py).
 *
 *  - a row that would clash offers "Settle it" under its clash line; the
 *    press sends exactly the preview's settle id for that task;
 *  - while it runs the row says what it is settling ("Settling the clash with
 *    main: 1 file (src/cart.ts).") and the record is read again until it ends;
 *  - when it ends the preview is read again, so the row follows what is true
 *    now: settled (no clash, no Settle it, the record's words) or put back
 *    (the clash, Settle it again, and why);
 *  - a refused press says why and reads the preview again;
 *  - a settle already running when Last night opens shows its words, never a
 *    second Settle it;
 *  - "Settle it" is in VOCABULARY.md.
 */
import React from "react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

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
    calls: [] as [string, string, unknown][],
    preview: null as unknown,
    afterPost: null as unknown,
    record: null as unknown,
    fail: {} as Record<string, Error>,
  };
});

const NIGHT = "2026-11-21";
const SID = "st_0123456789abcdef0123";

function summaries() {
  return {
    nights: [
      {
        night: NIGHT,
        label: "Saturday, November 21",
        rows: ROWS,
        counts: { failed: 0, needs_you: 0, running: 0, done: 2, stopped: 0 },
        words: { title: "Last night: 2 done", body: "" },
        land: {
          folders: [
            {
              folder: "D:\\code\\shop", folder_key: "d:\\code\\shop", folder_name: "shop", green: 2, total: 2,
              words: "2 of 2 passed their tests.", button: "Merge all 2",
            },
          ],
          green: 2,
          total: 2,
          merges: [],
        },
      },
    ],
    keep: 14,
  };
}

function step(taskId: string, title: string, clash: boolean) {
  return {
    task_id: taskId, thread_id: `bs_${taskId}`, title, branch: `ij/${taskId}`, ready: !clash,
    commits: [{ sha: "1a2b3c4", subject: title }], commit_count: 1,
    files: [{ path: "src/cart.ts", status: "modified", added: 5, removed: 5 }],
    file_count: 1, added: 5, removed: 5,
    clash: clash ? ["src/cart.ts"] : [],
    clash_words: clash ? "Merging would clash in src/cart.ts." : "",
    settle_id: clash ? SID : "",
  };
}

const RUNNING = {
  id: "settle_1", night: NIGHT, task_id: "night_b", thread_id: "bs_night_b", title: "Rename the cart",
  base: "main", branch: "ij/night_b", state: "running", files: ["src/cart.ts"],
  words: "Settling the clash with main: 1 file (src/cart.ts).",
};

const SETTLED = {
  ...RUNNING,
  state: "settled",
  words:
    "Settled the clash with main: the tests passed, the reviewer approved it, and the merge is committed on ij/night_b. Nothing was merged into main and nothing was pushed: Merge all can merge it now.",
};

const PUT_BACK = {
  ...RUNNING,
  state: "put_back",
  words: "Not settled: 2 tests failed after settling it. Its branch is back as it was.",
};

/** The night's preview: night_b clashes (with Settle it), or it is being
 *  settled (left out, its settle running), or it was settled (no clash). */
function preview(kind: "clash" | "running" | "settled" | "put_back") {
  const b = kind === "clash" || kind === "put_back";
  const steps = [step("night_a", "Add CSV export", false)];
  if (kind !== "running") steps.push(step("night_b", "Rename the cart", b));
  const settles: Record<string, unknown> = {};
  if (kind === "running") settles.night_b = RUNNING;
  if (kind === "settled") settles.night_b = SETTLED;
  if (kind === "put_back") settles.night_b = PUT_BACK;
  return {
    night: NIGHT,
    emergency_stop: false,
    merges: [],
    landings: [
      {
        id: "lp_0123456789abcdef0123", folder: "D:\\code\\shop", folder_key: "d:\\code\\shop", folder_name: "shop",
        base: "main", into: "main in D:\\code\\shop", command: "npm test",
        command_words: "Tests run after each: `npm test`",
        ready: b ? 1 : kind === "running" ? 1 : 2, green: 2, total: 2, blocked: "",
        words: "2 of 2 passed their tests.", button: b || kind === "running" ? "Merge it" : "Merge all 2",
        steps,
        left: kind === "running" ? [{ task_id: "night_b", title: "Rename the cart", why: "Iron Jarvis is settling its clash with main." }] : [],
        merged: [],
        settles,
      },
    ],
  };
}

function row(id: string, title: string) {
  return {
    id, thread_id: `bs_${id}`, title, folder: "D:\\code\\shop", folder_name: "shop", branch: `ij/${id}`, state: "done",
    tests: "passed", files: 1, session: { exists: true, has_branch: true, merged: false, merged_into: "" },
  };
}

const ROWS = [row("night_a", "Add CSV export"), row("night_b", "Rename the cart")];

vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(["GET", p, undefined]);
    if (api.fail[p]) return Promise.reject(api.fail[p]);
    if (p === "/build/night/summaries") return Promise.resolve(summaries());
    if (p === `/build/night/summaries/${NIGHT}/land`) return Promise.resolve(api.preview);
    if (p === "/build/night/settle/settle_1") return Promise.resolve(api.record);
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: (p: string, b?: unknown) => {
    api.calls.push(["POST", p, b]);
    if (api.fail[p]) return Promise.reject(api.fail[p]);
    if (p === `/build/night/summaries/${NIGHT}/settle`) return Promise.resolve({ settle: api.afterPost });
    return Promise.resolve({});
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({ ok: true }),
}));

import { LastNightList } from "@/components/harness/LastNightList";
import { settleByTask, type LandPreview } from "@/lib/nightLand";

const previewReads = () => api.calls.filter(([m, p]) => m === "GET" && p === `/build/night/summaries/${NIGHT}/land`).length;
const settlePosts = () => api.calls.filter(([m, p]) => m === "POST" && p === `/build/night/summaries/${NIGHT}/settle`);

async function shown() {
  render(<LastNightList onOpenSession={vi.fn()} />);
  return screen.findByTestId(`merge-all-${NIGHT}`);
}

beforeEach(() => {
  api.calls = [];
  api.fail = {};
  api.preview = preview("clash");
  api.afterPost = RUNNING;
  api.record = RUNNING;
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("Settle it", () => {
  it("a clashing row offers Settle it; the press sends the preview's id; it is read until settled, then the row follows the preview", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await shown();
    expect((await screen.findByTestId("last-night-clash-night_b")).textContent).toBe("Merging would clash in src/cart.ts.");
    const press = await screen.findByTestId("settle-it-night_b");
    expect(press.textContent).toBe("Settle it");
    expect(screen.queryByTestId("settle-it-night_a")).toBeNull(); // no clash, no Settle it
    fireEvent.click(press);
    await waitFor(() =>
      expect(settlePosts()).toEqual([
        ["POST", `/build/night/summaries/${NIGHT}/settle`, { task_id: "night_b", settle_id: SID }],
      ]),
    );
    expect((await screen.findByTestId("settle-running-night_b")).textContent).toBe(
      "Settling the clash with main: 1 file (src/cart.ts).",
    );
    expect(screen.queryByTestId("settle-it-night_b")).toBeNull(); // never a second press while it runs
    const readsBefore = previewReads();
    // It ends: the record says settled, and the preview read now has no clash.
    api.record = SETTLED;
    api.preview = preview("settled");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_600);
    });
    const result = await screen.findByTestId("settle-result-night_b");
    expect(result.dataset.state).toBe("settled");
    expect(result.textContent).toBe(SETTLED.words);
    await waitFor(() => expect(previewReads()).toBeGreaterThan(readsBefore));
    await waitFor(() => expect(screen.queryByTestId("last-night-clash-night_b")).toBeNull());
    expect(screen.queryByTestId("settle-it-night_b")).toBeNull();
    expect(screen.queryByTestId("settle-running-night_b")).toBeNull();
    expect(api.calls.filter(([m, p]) => m === "GET" && p === "/build/night/settle/settle_1").length).toBeGreaterThanOrEqual(1);
  });

  it("put back: the row says why, and the clash and Settle it are back", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await shown();
    fireEvent.click(await screen.findByTestId("settle-it-night_b"));
    await screen.findByTestId("settle-running-night_b");
    api.record = PUT_BACK;
    api.preview = preview("put_back");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_600);
    });
    const result = await screen.findByTestId("settle-result-night_b");
    await waitFor(() => expect(result.dataset.state).toBe("put_back"));
    expect(result.textContent).toBe("Not settled: 2 tests failed after settling it. Its branch is back as it was.");
    expect(screen.getByTestId("last-night-clash-night_b").textContent).toBe("Merging would clash in src/cart.ts.");
    expect((await screen.findByTestId("settle-it-night_b")).textContent).toBe("Settle it");
  });

  it("a refused press says why and reads the preview again", async () => {
    await shown();
    const press = await screen.findByTestId("settle-it-night_b");
    const readsBefore = previewReads();
    api.fail[`/build/night/summaries/${NIGHT}/settle`] = new api.ApiError(
      "Something changed since you looked (its branch or main moved), so nothing was settled. Look again.", 409,
    );
    fireEvent.click(press);
    expect((await screen.findByTestId("settle-problem-night_b")).textContent).toBe(
      "Something changed since you looked (its branch or main moved), so nothing was settled. Look again.",
    );
    await waitFor(() => expect(previewReads()).toBe(readsBefore + 1));
    expect(screen.queryByTestId("settle-running-night_b")).toBeNull();
  });

  it("a settle already running when Last night opens shows its words and offers no second Settle it", async () => {
    api.preview = preview("running");
    await shown();
    expect((await screen.findByTestId("settle-running-night_b")).textContent).toBe(
      "Settling the clash with main: 1 file (src/cart.ts).",
    );
    expect(screen.queryByTestId("settle-it-night_b")).toBeNull();
    expect(screen.queryByTestId("last-night-clash-night_b")).toBeNull();
  });
});

describe("what a row knows about settling", () => {
  it("joins the step's settle id with the task's newest settle", () => {
    const look = {
      night: NIGHT,
      emergencyStop: false,
      merges: [],
      landings: [
        {
          base: "main",
          steps: [{ taskId: "night_b", settleId: SID }, { taskId: "night_a", settleId: "" }],
          settles: { night_b: { id: "settle_0", state: "put_back", base: "main" }, night_c: { id: "settle_2", state: "settled", base: "dev" } },
        },
      ],
    } as unknown as LandPreview;
    const out = settleByTask(look);
    expect(out.night_b.settleId).toBe(SID);
    expect(out.night_b.settle?.id).toBe("settle_0");
    expect(out.night_c).toEqual({ settleId: "", base: "dev", settle: { id: "settle_2", state: "settled", base: "dev" } });
    expect(out.night_a).toBeUndefined();
  });
});

describe("one word per thing", () => {
  it("Settle it is in VOCABULARY.md beside clash", () => {
    const vocab = readFileSync(path.join(__dirname, "..", "..", "VOCABULARY.md"), "utf-8");
    expect(vocab).toMatch(/\*\*Settle it\*\*/);
    expect(vocab).toMatch(/\*\*clash\*\*/);
  });
});
