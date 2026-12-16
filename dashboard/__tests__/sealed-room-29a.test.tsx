/**
 * 29-a (R3.9): the SEALED ROOM on screen (lib/sealedRoom,
 * components/harness/SealedRoomCard, components/settings/SealedRoomLine).
 *
 *  - Tonight shows ONE card per folder that has not answered (the daemon's
 *    `room.asks`), naming the image, where it is downloaded from and the
 *    install step; Set it up posts EXACTLY what the card showed; Not for this
 *    folder posts "no"; with no asks there is no card;
 *  - a task's row says the sealed sentence and the files that run by
 *    themselves OUTSIDE "What happened" (never folded);
 *  - Settings' line: "Sealed room: ready (Docker)" / "not available on this
 *    PC: night tasks run as before." with its reason, and Ask again per folder.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return { ApiError, list: null as unknown, room: null as unknown, calls: [] as [string, string, unknown][] };
});
vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(["GET", p, undefined]);
    if (p === "/build/night") return Promise.resolve(api.list);
    if (p === "/build/night/room") return Promise.resolve(api.room);
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: (p: string, b?: unknown) => {
    api.calls.push(["POST", p, b]);
    return Promise.resolve(api.room ?? {});
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({ ok: true }),
}));
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], usable: [], data: { models: [] }, loading: false, error: null, reload: () => {} }),
}));

import { TonightList } from "@/components/harness/TonightList";
import { SealedRoomLine } from "@/components/settings/SealedRoomLine";
import { SECTION_LINES } from "@/components/settings/SettingsHome";
import { decodeList } from "@/lib/nightShift";
import { askWords, roomStatusLine } from "@/lib/sealedRoom";

const SEALED = "Its commands ran in a sealed room that held only this task's copy of the folder and had no network.";
const RUNS = "Files that run by themselves once you take this work changed: .husky/pre-commit. Look at them before you merge.";

function task(id: string, over: Record<string, unknown> = {}) {
  return {
    id, folder: "C:\\work\\shop", words: `Task ${id}`, provider: "", model: "", team: false, try_on: [],
    position: 1, state: "queued", thread_id: "", turn_id: "", branch: "", notes: [],
    created_at: "2026-10-26T18:00:00Z", updated_at: "2026-10-26T18:00:00Z", started_at: null, ended_at: null,
    ...over,
  };
}

const ASK = {
  folder: "C:\\work\\shop", image: "python:3.12-slim", source: "Docker Hub",
  prepare: "python -m venv .venv && .venv/bin/pip install -q -e .", dep_paths: [".venv"], engine: "Docker",
};

function listOf(tasks: unknown[], room: Record<string, unknown> = {}) {
  return {
    tasks,
    window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
    limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
    emergency_stop: false,
    room: { on: true, ready: true, engine: "Docker", reason: "", asks: [], ...room },
  };
}

beforeEach(() => {
  api.calls = [];
  api.list = listOf([]);
  api.room = { ready: true, engine: "Docker", reason: "", on: true, folders: [] };
});
afterEach(() => cleanup());

describe("Tonight's sealed room card", () => {
  it("asks once per folder, naming the image, its source and the install step", async () => {
    api.list = listOf([task("t1"), task("t2")], { asks: [ASK] });
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    const cards = await screen.findAllByTestId("sealed-room-ask");
    expect(cards).toHaveLength(1);
    const text = cards[0].textContent ?? "";
    expect(text).toContain("Sealed room for shop");
    expect(text).toContain("downloads python:3.12-slim from Docker Hub when it is not on this PC");
    expect(text).toContain("This step uses the internet; the task itself has none");
    // review (29-a): the plan's Risk, said on the card that gives the consent
    expect(text).toContain("It holds a copy of this folder's code, so a harmful package could send that code out.");
    expect(text).not.toMatch(/sandbox|container/i);
  });

  it("Set it up keeps exactly what the card showed; Not for this folder says no", async () => {
    api.list = listOf([task("t1")], { asks: [ASK] });
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("sealed-room-yes"));
    await waitFor(() => expect(api.calls.some(([m, p]) => m === "POST" && p === "/build/night/room")).toBe(true));
    const sent = api.calls.find(([m, p]) => m === "POST" && p === "/build/night/room")?.[2];
    expect(sent).toEqual({ folder: ASK.folder, answer: "yes", image: ASK.image, prepare: ASK.prepare, dep_paths: [".venv"] });
    cleanup();
    api.calls = [];
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("sealed-room-no"));
    await waitFor(() => expect(api.calls.some(([m, p]) => m === "POST" && p === "/build/night/room")).toBe(true));
    expect(api.calls.find(([m, p]) => m === "POST" && p === "/build/night/room")?.[2]).toEqual({ folder: ASK.folder, answer: "no" });
  });

  it("shows no card when the daemon asks nothing (an older Iron Jarvis sends no room)", async () => {
    const old = listOf([task("t1")]) as Record<string, unknown>;
    delete old.room;
    api.list = old;
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    await screen.findByTestId("tonight-window");
    expect(screen.queryByTestId("sealed-room-ask")).toBeNull();
    expect(decodeList(old).room.asks).toEqual([]);
  });

  it("a row says it was sealed, and the files that run by themselves, outside What happened", async () => {
    api.list = listOf([
      task("t9", { state: "done", thread_id: "s9", notes: [
        { kind: "sealed", text: SEALED, at: null },
        { kind: "runs_itself", text: RUNS, at: null },
        { kind: "tests", text: "Its tests passed.", at: null },
      ] }),
    ]);
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    const sealed = await screen.findByTestId("tonight-sealed-t9");
    expect(sealed.textContent).toBe(SEALED);
    expect(sealed.closest("details")).toBeNull();
    const runs = screen.getByTestId("tonight-runs-itself-t9");
    expect(runs.textContent).toContain(".husky/pre-commit");
    expect(runs.closest("details")).toBeNull();
  });
});

describe("Settings › Night shift's sealed room line", () => {
  it("is the Night shift section's line", () => {
    expect(SECTION_LINES["Night shift"]).toBe(SealedRoomLine);
  });

  it("says ready with the engine's name, and Ask again brings a folder's card back", async () => {
    api.room = {
      ready: true, engine: "Docker", reason: "", on: true,
      folders: [{ folder: "C:\\work\\shop", answer: "yes", image: "python:3.12-slim", prepare: "", dep_paths: [] }],
    };
    render(<SealedRoomLine />);
    expect((await screen.findByTestId("sealed-room-status")).textContent).toBe("Sealed room: ready (Docker)");
    const row = screen.getByTestId("sealed-room-folder");
    expect(row.textContent).toContain("shop: set up (python:3.12-slim)");
    fireEvent.click(within(row).getByTestId("sealed-room-forget"));
    await waitFor(() =>
      expect(api.calls.find(([m, p]) => m === "POST" && p === "/build/night/room")?.[2]).toEqual({
        folder: "C:\\work\\shop", answer: "forget",
      }),
    );
  });

  it("says not available, and why, on a PC with no room", async () => {
    api.room = { ready: false, engine: "", reason: "This PC has no Docker or Podman, so there is no sealed room here.",
                 on: true, folders: [] };
    render(<SealedRoomLine />);
    expect((await screen.findByTestId("sealed-room-status")).textContent).toBe(
      "Sealed room: not available on this PC: night tasks run as before.",
    );
    expect(screen.getByText(/no Docker or Podman/)).toBeTruthy();
  });

  it("29-c: a room bubblewrap makes says so, and that it is weaker, with nothing to set up", async () => {
    const note =
      "Nothing to download or set up: it holds each task's copy of the folder and shows this PC's own programs " +
      "and your main folder's packages, read-only. It has no network, but it shares this PC's system core with " +
      "your other programs, so it is weaker than a sealed room made by Docker or Podman.";
    api.room = { ready: true, engine: "bubblewrap", kind: "bwrap", note, reason: "", on: true, folders: [] };
    render(<SealedRoomLine />);
    expect((await screen.findByTestId("sealed-room-status")).textContent).toBe("Sealed room: ready (bubblewrap)");
    expect(screen.getByTestId("sealed-room-note").textContent).toBe(note);
    expect(note).not.toMatch(/sandbox|container|kernel|bwrap/i);
    cleanup();
    // Review of 29-c: there is no card here, so nothing says "Ask again": a
    // folder's "no" is taken back with "Use the sealed room", and a yes names
    // no image and has nothing to take back.
    api.room = {
      ready: true, engine: "bubblewrap", kind: "bwrap", note, reason: "", on: true,
      folders: [
        { folder: "/home/me/shop", answer: "no", image: "", prepare: "", dep_paths: [] },
        { folder: "/home/me/site", answer: "yes", image: "node:20-slim", prepare: "npm ci", dep_paths: [] },
      ],
    };
    render(<SealedRoomLine />);
    const rows = await screen.findAllByTestId("sealed-room-folder");
    expect(rows.map((r) => r.textContent)).toEqual([
      "shop: night tasks here run without the sealed roomUse the sealed room",
      "site: uses the sealed room",
    ]);
    expect(screen.queryByText("Ask again")).toBeNull();
    fireEvent.click(within(rows[0]).getByTestId("sealed-room-forget"));
    await waitFor(() =>
      expect(api.calls.find(([m, p]) => m === "POST" && p === "/build/night/room")?.[2]).toEqual({
        folder: "/home/me/shop", answer: "forget",
      }),
    );
    cleanup();
    // Review of 29-c: a folder bubblewrap's room cannot hold (inside /opt)
    // says why its night tasks run as before, whatever its answer, and has
    // no press (nothing it could change).
    const why = "its folder is inside /opt, which a sealed room made by bubblewrap shows whole to every command";
    api.room = {
      ready: true, engine: "bubblewrap", kind: "bwrap", note, reason: "", on: true,
      folders: [
        { folder: "/opt/work/app", answer: "yes", image: "", prepare: "", dep_paths: [], why },
        { folder: "/opt/work/old", answer: "no", image: "", prepare: "", dep_paths: [], why },
      ],
    };
    render(<SealedRoomLine />);
    const held = await screen.findAllByTestId("sealed-room-folder");
    expect(held.map((r) => r.textContent)).toEqual([
      `app: night tasks here run without the sealed room: ${why}`,
      `old: night tasks here run without the sealed room: ${why}`,
    ]);
    expect(screen.queryByTestId("sealed-room-forget")).toBeNull();
    cleanup();
    // A Docker room has no such line.
    api.room = { ready: true, engine: "Docker", kind: "container", reason: "", on: true, folders: [] };
    render(<SealedRoomLine />);
    expect((await screen.findByTestId("sealed-room-status")).textContent).toBe("Sealed room: ready (Docker)");
    expect(screen.queryByTestId("sealed-room-note")).toBeNull();
  });

  it("words: the status line and the card never say sandbox or container", () => {
    expect(roomStatusLine({ ready: true, engine: "Podman", on: true })).toBe("Sealed room: ready (Podman)");
    expect(roomStatusLine({ ready: false, engine: "", on: false })).toMatch(/^Sealed room: turned off/);
    const words = askWords({ folder: "x", image: "node:20-slim", source: "Docker Hub", prepare: "", depPaths: [], engine: "Docker" }, "x");
    expect(words).toContain("The task itself has no internet");
    expect(words).not.toMatch(/sandbox|container/i);
  });
});
