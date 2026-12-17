/**
 * 29-f (R5.23): the FENCE on screen (lib/sealedRoom, components/settings/
 * SealedRoomLine, components/harness/TonightList).
 *
 *  - a night task that ran fenced shows the daemon's fenced sentence on its
 *    row, outside "What happened", and the row never says "sealed";
 *  - Settings' Night shift line shows the fence's line on Windows (the
 *    daemon's words) and each folder whose own check was tried fenced;
 *    with the setting off, or with no fence in the view (not Windows, or an
 *    older Iron Jarvis), nothing of the fence is shown.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return { ApiError, list: null as unknown, room: null as unknown, summaries: null as unknown };
});
vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    if (p === "/build/night") return Promise.resolve(api.list);
    if (p === "/build/night/room") return Promise.resolve(api.room);
    if (p === "/build/night/summaries") return Promise.resolve(api.summaries);
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: () => Promise.resolve(api.room ?? {}),
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({ ok: true }),
}));
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], usable: [], data: { models: [] }, loading: false, error: null, reload: () => {} }),
}));

import { LastNightList } from "@/components/harness/LastNightList";
import { TonightList } from "@/components/harness/TonightList";
import { SealedRoomLine } from "@/components/settings/SealedRoomLine";
import { decodeFence, decodeRoomView, fencedWords, sealedWords } from "@/lib/sealedRoom";

const FENCED =
  "Fenced: its commands could not change other folders, except the few left open to fenced programs. " +
  "They could still read them and use the network, and other programs they reached through it could still act " +
  "for them.";
const READY = "Night tasks the sealed room cannot hold are fenced on this PC once their folder's own check passes fenced.";
const LINE =
  "Fenced: its commands cannot change other folders, except the few left open to fenced programs. " +
  "They can still read them and use the network, and other programs they reach through it can still act for " +
  "them.";
const NOT_FENCED = "Not fenced: its own check did not pass under the fence (it ended with exit 1).";

function task(id: string, over: Record<string, unknown> = {}) {
  return {
    id, folder: "C:\\work\\shop", words: `Task ${id}`, provider: "", model: "", team: false, try_on: [],
    position: 1, state: "queued", thread_id: "", turn_id: "", branch: "", notes: [],
    created_at: "2026-10-26T18:00:00Z", updated_at: "2026-10-26T18:00:00Z", started_at: null, ended_at: null,
    ...over,
  };
}

function listOf(tasks: unknown[]) {
  return {
    tasks,
    window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
    limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
    emergency_stop: false,
    room: { on: true, ready: false, engine: "", reason: "", asks: [] },
  };
}

const FENCE = {
  ready: true, line: READY, on: true,
  folders: [
    { folder: "C:\\work\\shop", fenced: true, line: LINE, seconds: 4.2, command: "npm test" },
    { folder: "C:\\work\\site", fenced: false, line: NOT_FENCED, seconds: 1.0, command: "npm test" },
  ],
};

beforeEach(() => {
  api.list = listOf([]);
  api.room = { ready: false, engine: "", reason: "This PC has no Docker or Podman, so there is no sealed room here.",
               on: true, folders: [], fence: FENCE };
});
afterEach(() => cleanup());

describe("a fenced night task's row", () => {
  it("says the fenced sentence outside What happened, and never sealed", async () => {
    api.list = listOf([
      task("f1", { state: "done", thread_id: "s1", notes: [
        { kind: "fenced", text: FENCED, at: null },
        { kind: "tests", text: "Its tests passed.", at: null },
      ] }),
    ]);
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    const fenced = await screen.findByTestId("tonight-fenced-f1");
    expect(fenced.textContent).toBe(FENCED);
    expect(fenced.closest("details")).toBeNull();
    expect(screen.queryByTestId("tonight-sealed-f1")).toBeNull();
    const notes = [{ kind: "fenced", text: FENCED }];
    expect(fencedWords(notes)).toBe(FENCED);
    expect(sealedWords(notes)).toBe("");
  });
});

describe("a fenced task on Last night", () => {
  it("says the fenced sentence on its row, outside What happened", async () => {
    api.summaries = {
      nights: [{
        night: "2026-10-26", label: "Monday, October 26", counts: { done: 1 },
        rows: [{
          id: "night_f", thread_id: "", title: "Add a cart total", folder: "C:\\work\\shop", folder_name: "shop",
          branch: "", state: "done", needs: [], try_on: 0,
          notes: [{ kind: "fenced", text: FENCED, at: null }, { kind: "tests", text: "Its tests passed.", at: null }],
          session: { exists: false, archived: false, has_branch: false },
        }],
      }],
    };
    render(<LastNightList onOpenSession={vi.fn()} />);
    const fenced = await screen.findByTestId("last-night-fenced-night_f");
    expect(fenced.textContent).toBe(FENCED);
    expect(fenced.closest("details")).toBeNull();
    expect(screen.queryByTestId("last-night-sealed-night_f")).toBeNull();
  });
});

describe("Settings › Night shift's fence line", () => {
  it("shows the fence's line and each folder tried, in the daemon's words", async () => {
    render(<SealedRoomLine />);
    expect((await screen.findByTestId("fence-status")).textContent).toBe(READY);
    const rows = screen.getAllByTestId("fence-folder").map((r) => r.textContent);
    expect(rows).toEqual([`shop: ${LINE}`, `site: ${NOT_FENCED}`]);
    expect((screen.getByTestId("fence-line").textContent ?? "")).not.toMatch(/sandbox|integrity|job\b|container/i);
  });

  it("shows nothing of the fence with the setting off, or with no fence in the view", async () => {
    api.room = { ...(api.room as Record<string, unknown>), on: false };
    render(<SealedRoomLine />);
    await screen.findByTestId("sealed-room-status");
    expect(screen.queryByTestId("fence-line")).toBeNull();
    cleanup();
    const old = { ...(api.room as Record<string, unknown>), on: true };
    delete (old as Record<string, unknown>).fence;
    api.room = old;
    render(<SealedRoomLine />);
    await screen.findByTestId("sealed-room-status");
    expect(screen.queryByTestId("fence-line")).toBeNull();
    expect(decodeRoomView(old).fence).toBeNull();
  });

  it("drops a folder with no words, and keeps the daemon's ready flag", () => {
    const got = decodeFence({ ready: false, line: "The fence does not work on this PC: x.", on: true,
                              folders: [{ folder: "C:\\a", fenced: true, line: "" }, { folder: "", line: "y" }] });
    expect(got).toEqual({ ready: false, line: "The fence does not work on this PC: x.", on: true, folders: [] });
    expect(decodeFence(null)).toBeNull();
  });
});
