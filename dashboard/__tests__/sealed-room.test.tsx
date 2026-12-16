/**
 * 29-b (R4.33): ANY Chat › Code session in the sealed room, on screen
 * (lib/sealedRoom, components/harness/SealedRoomSwitch, SealedRoomCard,
 * HarnessSidebar's row, HarnessStartComposer's switch, lib/sessionRail).
 *
 *  - the session menu's "Sealed room": ON posts the session's own switch;
 *    OFF ASKS first (Keep it on posts nothing; Turn it off posts with
 *    confirm); a HELD session never turns it off; a session with no copy of
 *    its own says so and posts nothing; a folder not set up shows its card
 *    (the session's words, its page door's ports) whose yes keeps the answer
 *    and turns the switch on; "Not now" saves nothing; a failed setup offers
 *    Try again;
 *  - the "Sealed" mark on a session's row;
 *  - the start box's switch rides the create with its own copy (branch);
 *  - the Session tab's room: what it holds and its page door, only ever an
 *    address on this PC.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    body?: unknown;
    constructor(message: string, status = 0, _quiet = false, body?: unknown) {
      super(message);
      this.status = status;
      if (body !== undefined) this.body = body;
    }
  }
  return {
    ApiError,
    gets: {} as Record<string, unknown>,
    calls: [] as { method: string; path: string; body?: unknown }[],
    answers: [] as unknown[],
  };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    if (method !== "GET") {
      const next = api.answers.length ? api.answers.shift() : {};
      return next instanceof Error ? Promise.reject(next) : Promise.resolve(next);
    }
    const value = api.gets[path];
    if (value instanceof Error) return Promise.reject(value);
    if (value === undefined) return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(value);
  };
  return {
    ApiError: api.ApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d),
    get: (p: string) => answer("GET", p),
    post: (p: string, b?: unknown) => answer("POST", p, b),
    put: (p: string, b?: unknown) => answer("PUT", p, b),
    patch: (p: string, b?: unknown) => answer("PATCH", p, b),
    del: (p: string) => answer("DELETE", p),
  };
});
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => null }));
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    checking: false,
    health: { default_provider: "claude-cli", default_model: "opus", providers: [] },
    refresh: () => {},
  }),
}));
vi.mock("@/lib/useModels", () => ({ useModels: () => ({ models: [], usable: [], loading: false }) }));
vi.mock("@/components/terminal/FilesPanel", () => ({ FilesPanel: () => <div data-testid="files-panel" /> }));

import { SealedRoomSwitch, SEALED_HELD, SEALED_NEEDS_COPY } from "@/components/harness/SealedRoomSwitch";
import { HarnessSession } from "@/components/harness/HarnessSession";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { HarnessSidebar } from "@/components/harness/HarnessSidebar";
import { startCreateBody } from "@/components/harness/HarnessStartComposer";
import { decodeFolders, decodeSessionView } from "@/lib/buildSessions";
import {
  SEALED_MARK_TITLE,
  SEALED_OFF_ASK,
  SEALED_START_TITLE,
  decodeSessionSealed,
  sealedRefusal,
  sealedStateLine,
  sessionAskWords,
  type SessionSealed,
} from "@/lib/sealedRoom";
import { decodePrograms, doorWords, noDoorWords, programWords, roomHeadline, roomHoldsWords } from "@/lib/sessionRail";
import { SessionRail } from "@/components/harness/HarnessSessionRail";
import { showInBrowserPane } from "@/components/harness/BrowserPreview";

const SWITCH = "/build/sessions/s1/sealed";
const READY: SessionSealed = { held: false, state: "ready", why: "", image: "node:22-bookworm-slim", ports: [5173] };
const CARD = {
  folder: "C:\\work\\shop", image: "node:22-bookworm-slim", source: "Docker Hub", prepare: "npm ci",
  dep_paths: ["node_modules"], engine: "Docker", ports: [5173],
};

function posts() {
  return api.calls.filter((c) => c.method === "POST");
}

beforeEach(() => {
  api.gets = {};
  api.calls = [];
  api.answers = [];
});
afterEach(() => cleanup());

function mount(sealed: SessionSealed | null, hasCopy = true) {
  const onChange = vi.fn();
  const view = render(<SealedRoomSwitch threadId="s1" sealed={sealed} hasCopy={hasCopy} onChange={onChange} />);
  return { onChange, view };
}

describe("the session menu's Sealed room switch", () => {
  it("turns it on through the session's own switch", async () => {
    api.answers = [{ sealed: { on: true, held: false, state: "getting_ready", why: "", image: "", ports: [] } }];
    const { onChange } = mount(null);
    const button = screen.getByTestId("harness-sealed-room");
    expect(button).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(button);
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(posts()).toEqual([{ method: "POST", path: SWITCH, body: { on: true, confirm: false } }]);
    expect(onChange.mock.calls[0][0]).toMatchObject({ state: "getting_ready" });
  });

  it("asks before turning it off: Keep it on posts nothing, Turn it off posts with confirm", async () => {
    api.answers = [{ sealed: null }];
    const { onChange } = mount(READY);
    expect(screen.getByTestId("harness-sealed-room")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("harness-sealed-room-state")).toHaveTextContent(sealedStateLine(READY));
    fireEvent.click(screen.getByTestId("harness-sealed-room"));
    expect(screen.getByTestId("harness-sealed-room-ask")).toHaveTextContent(SEALED_OFF_ASK);
    expect(posts()).toEqual([]);
    fireEvent.click(screen.getByTestId("harness-sealed-room-keep"));
    expect(screen.queryByTestId("harness-sealed-room-ask")).toBeNull();
    expect(posts()).toEqual([]);
    fireEvent.click(screen.getByTestId("harness-sealed-room"));
    fireEvent.click(screen.getByTestId("harness-sealed-room-off-yes"));
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(null));
    expect(posts()).toEqual([{ method: "POST", path: SWITCH, body: { on: false, confirm: true } }]);
  });

  it("never turns a held session off, and says why", () => {
    mount({ ...READY, held: true });
    const button = screen.getByTestId("harness-sealed-room");
    expect(button).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(button);
    expect(screen.queryByTestId("harness-sealed-room-ask")).toBeNull();
    expect(screen.getByTestId("harness-sealed-room-state")).toHaveTextContent(SEALED_HELD);
    expect(posts()).toEqual([]);
  });

  it("says a session with no copy of its own cannot be sealed, and posts nothing", () => {
    mount(null, false);
    fireEvent.click(screen.getByTestId("harness-sealed-room"));
    expect(screen.getByTestId("harness-sealed-room-error")).toHaveTextContent(SEALED_NEEDS_COPY);
    expect(posts()).toEqual([]);
  });

  it("shows the folder's card when its room is not set up: its yes keeps the answer, then turns it on", async () => {
    const refusal = new api.ApiError("This folder's sealed room has not been set up yet.", 409, false, {
      detail: "This folder's sealed room has not been set up yet.", code: "room_setup", card: CARD,
    });
    api.answers = [refusal, { folders: [] }, { sealed: { on: true, state: "getting_ready" } }];
    const { onChange } = mount(null);
    fireEvent.click(screen.getByTestId("harness-sealed-room"));
    const card = await screen.findByTestId("sealed-room-ask");
    expect(card).toHaveTextContent("This session can run its commands in a sealed room");
    expect(card).toHaveTextContent("downloads node:22-bookworm-slim from Docker Hub");
    expect(card).toHaveTextContent("port 5173");
    expect(card).toHaveTextContent("The same answer is kept for night tasks in this folder.");
    fireEvent.click(within(card).getByTestId("sealed-room-yes"));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(posts().map((c) => c.path)).toEqual([SWITCH, "/build/night/room", SWITCH]);
    expect(posts()[1].body).toEqual({
      folder: CARD.folder, answer: "yes", image: CARD.image, prepare: "npm ci", dep_paths: ["node_modules"], ports: [5173],
    });
    expect(screen.queryByTestId("sealed-room-ask")).toBeNull();
  });

  it("saves nothing for the folder when the card's quiet press is Not now", async () => {
    api.answers = [
      new api.ApiError("not set up", 409, false, { detail: "not set up", code: "room_setup", card: CARD }),
    ];
    mount(null);
    fireEvent.click(screen.getByTestId("harness-sealed-room"));
    const card = await screen.findByTestId("sealed-room-ask");
    const quiet = within(card).getByTestId("sealed-room-no");
    expect(quiet).toHaveTextContent("Not now");
    fireEvent.click(quiet);
    expect(screen.queryByTestId("sealed-room-ask")).toBeNull();
    expect(posts().map((c) => c.path)).toEqual([SWITCH]);
  });

  it("says why a setup failed and offers Try again", async () => {
    api.answers = [{ sealed: { on: true, state: "getting_ready" } }];
    const { onChange } = mount({ held: false, state: "not_ready", why: "its setup failed: npm ci ended with exit 1", image: "", ports: [] });
    expect(screen.getByTestId("harness-sealed-room-state")).toHaveTextContent("its setup failed: npm ci ended with exit 1");
    fireEvent.click(screen.getByTestId("harness-sealed-room-again"));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(posts()).toEqual([{ method: "POST", path: SWITCH, body: { on: true, confirm: false } }]);
  });

  it("reads Getting ready again on a paced timer until it is ready", async () => {
    vi.useFakeTimers();
    try {
      api.gets = { "/build/sessions/s1": { sealed: { on: true, state: "getting_ready" } } };
      const { onChange } = mount({ held: false, state: "getting_ready", why: "", image: "", ports: [] });
      await act(async () => {
        vi.advanceTimersByTime(2_900);
      });
      expect(api.calls.filter((c) => c.method === "GET")).toEqual([]);
      await act(async () => {
        vi.advanceTimersByTime(200);
      });
      expect(api.calls.filter((c) => c.method === "GET").length).toBe(1);
      expect(onChange).not.toHaveBeenCalled();
      api.gets = { "/build/sessions/s1": { sealed: { on: true, state: "ready", image: "node:22", ports: [] } } };
      await act(async () => {
        vi.advanceTimersByTime(3_000);
      });
      expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ state: "ready" }));
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("the words and the reads", () => {
  it("decodes a session's sealed room, and a refusal with its card", () => {
    expect(decodeSessionSealed(null)).toBeNull();
    expect(decodeSessionSealed({ on: false })).toBeNull();
    expect(decodeSessionSealed({ on: true, state: "weird" })?.state).toBe("not_ready");
    expect(decodeSessionSealed({ on: true, state: "ready", ports: [5173, 0, 5173, 70000, 3000] })?.ports).toEqual([5173, 3000]);
    const view = decodeSessionView({ id: "s1", title: "t", sealed: { on: true, state: "ready", image: "node:22" } });
    expect(view?.sealedRoom?.image).toBe("node:22");
    expect(decodeSessionView({ id: "s1", title: "t", sealed: null })?.sealedRoom).toBeNull();
    const r = sealedRefusal(new api.ApiError("x", 409, false, { detail: "words", code: "room_setup", card: CARD }));
    expect(r?.code).toBe("room_setup");
    expect(r?.ask?.ports).toEqual([5173]);
    expect(sealedRefusal(new Error("plain"))).toBeNull();
    expect(sessionAskWords({ ...r!.ask!, ports: [] }, "shop")).not.toContain("page door");
  });

  it("the start box's switch rides the create with the session's own copy", () => {
    expect(startCreateBody({ folder: "C:\\work\\shop", sealed: true, text: "hi", files: [] })).toMatchObject({
      sealed: true,
      branch: true,
    });
    expect(startCreateBody({ folder: "C:\\work\\shop", text: "hi", files: [] })).not.toHaveProperty("sealed");
  });

  it("the Session tab lists the room and its page door, only ever at an address on this PC", () => {
    const got = decodePrograms({
      programs: [{ id: "p1", command: "npm run dev", running: true, ran_s: 65, room: true }],
      others: 0,
      room: {
        on: true, state: "ready", image: "node:22", copy: "C:\\w\\ij\\s1", packages: ["node_modules"], running: true,
        door: [
          { port: 5173, address: "http://127.0.0.1:54321", listening: true },
          { port: 3000, address: "http://evil.example:80", listening: true },
        ],
      },
    });
    expect(programWords(got.programs[0])).toBe("Running in the sealed room · 1 min");
    expect(got.room && roomHeadline(got.room)).toBe("Sealed room: running (node:22)");
    expect(got.room?.door[0]).toEqual({ port: 5173, address: "http://127.0.0.1:54321", listening: true });
    expect(got.room?.door[1].address).toBe("");
    expect(doorWords(got.room!.door[0])).toBe("Port 5173 in the room is http://127.0.0.1:54321 on this PC.");
    expect(decodePrograms({ programs: [], others: 0 }).room).toBeUndefined();
  });

  it("opens the door's page in the session's Browser pane, never a new tab, and says when there is no door", async () => {
    // Review 1 of 29-b: a new tab goes to the user's own browser in the
    // desktop app, outside the session's pane.
    const view = decodeSessionView({ id: "s1", title: "t", sealed: { on: true, state: "ready", image: "node:22" } });
    if (!view) throw new Error("bad fixture");
    const room = {
      on: true, state: "ready", image: "node:22", copy: "C:/w/ij/s1", packages: [], running: true, ports: [5173],
      door: [{ port: 5173, address: "http://127.0.0.1:54321", listening: true }],
    };
    api.gets["/build/sessions/s1/programs"] = { programs: [], others: 0, room };
    const onOpenPage = vi.fn();
    render(
      <SessionRail view={view} messages={[]} modelWords="Opus 5.5" refreshKey={0} onOpenChanges={() => {}}
        onOpenPage={onOpenPage} />,
    );
    const open = await screen.findByTestId("session-rail-room-door-open");
    expect(open.textContent).toBe("Open in the Browser");
    expect(screen.getByTestId("session-rail-room").querySelector("a[target]")).toBeNull();
    fireEvent.click(open);
    expect(onOpenPage).toHaveBeenCalledWith("http://127.0.0.1:54321");
    expect(screen.queryByTestId("session-rail-room-no-door")).toBeNull();
    cleanup();
    // A ready room with no port says it has no page door.
    api.gets["/build/sessions/s1/programs"] = { programs: [], others: 0, room: { ...room, ports: [], door: [] } };
    render(<SessionRail view={view} messages={[]} modelWords="Opus 5.5" refreshKey={0} onOpenChanges={() => {}} />);
    expect(await screen.findByTestId("session-rail-room-no-door")).toHaveTextContent("It has no page door");
    expect(noDoorWords({ ...decodePrograms({ room }).room!, state: "getting_ready", ports: [] })).toBe("");
  });

  it("29-c: a room bubblewrap makes is named, holds the main folder's packages read-only, and has no page door", () => {
    const got = decodePrograms({
      programs: [], others: 0,
      room: { on: true, state: "ready", image: "", kind: "bwrap", copy: "/w/ij/s1", packages: [".venv", "node_modules"],
              running: false, door: [], ports: [] },
    });
    const room = got.room!;
    expect(roomHeadline(room)).toBe("Sealed room: ready (bubblewrap)");
    expect(roomHoldsWords(room)).toBe(
      "It holds this session's copy of the folder, and shows this PC's system folders and programs, your main " +
        "folder's .venv and node_modules, read-only. No network.",
    );
    expect(noDoorWords(room)).toBe(
      "It has no page door: in a room bubblewrap makes, each command has a network of its own, so a page served in " +
        "it cannot be seen here.",
    );
    for (const w of [roomHeadline(room), roomHoldsWords(room), noDoorWords(room)]) {
      expect(w).not.toMatch(/sandbox|container|kernel|bwrap/i);
    }
    // review 4 of 29-c: bubblewrap's room SHOWS the PC's system folders and the
    // main folder's packages, so no words a bubblewrap PC shows say "only" or
    // "none of your other files" (the Session tab, the mark's and the switch's titles)
    for (const w of [roomHoldsWords(room), SEALED_MARK_TITLE, SEALED_START_TITLE]) {
      expect(w).not.toMatch(/holds only|with only|none of your other files/);
      expect(w).toMatch(/no network/i);
    }
    // a room with an image is unchanged
    const dk = decodePrograms({ programs: [], others: 0, room: { on: true, state: "ready", image: "node:22", packages: [] } }).room!;
    expect(dk.kind).toBe("");
    expect(roomHeadline(dk)).toBe("Sealed room: ready (node:22)");
  });

  it("the Browser pane takes only a page on this PC or the user's network from the Session tab", () => {
    expect(showInBrowserPane("s1", "http://127.0.0.1:54321")).toBe(true);
    expect(window.localStorage.getItem("ij.build.preview.s1")).toBe("http://127.0.0.1:54321");
    expect(showInBrowserPane("s1", "https://evil.example/")).toBe(false);
    expect(window.localStorage.getItem("ij.build.preview.s1")).toBe("http://127.0.0.1:54321");
  });
});

describe("the Sealed mark on a session's row", () => {
  it("shows only on a sealed session", () => {
    const folders = decodeFolders({
      folders: [{
        path: "C:\\work\\shop", name: "Shop", is_project: false, project_id: null,
        sessions: [
          { id: "a1", title: "Sealed one", updated_at: "2026-12-05T10:00:00", running: false, waiting: false, archived: false, sealed: true },
          { id: "a2", title: "Plain one", updated_at: "2026-12-05T10:00:00", running: false, waiting: false, archived: false },
        ],
      }],
    });
    render(
      <HarnessSidebar
        folders={folders}
        listError={null}
        selectedId="a1"
        onSelect={() => {}}
        onStart={async () => null}
        onRename={async () => null}
        terminals={[]}
        onOpenTerminal={() => {}}
      />,
    );
    expect(screen.getByTestId("harness-row-sealed-a1")).toHaveTextContent("Sealed");
    expect(screen.queryByTestId("harness-row-sealed-a2")).toBeNull();
  });
});

describe("the open session: its menu and its mark", () => {
  const terminal: SessionTerminalApi = {
    find: () => null,
    open: async () => null,
    render: () => <div data-testid="term-body" />,
    close: () => {},
  };
  function sessionView(extra: Record<string, unknown> = {}) {
    return {
      id: "s1", title: "Shop", updated_at: "2026-12-05T10:00:00", running: false, waiting: false, archived: false,
      folder: "C:\work\shop", folder_name: "shop", is_project: false, project_id: null, mode: "act", plan: null,
      setup: { provider: "claude-cli", model: "opus", approval_mode: "yolo" }, messages: [], session_id: "build:s1",
      queued: [], turn_id: "",
      git: { branch: "ij/shop", base: "main", worktree: "C:\w\ij\s1", checkout: "C:\work\shop" },
      ...extra,
    };
  }
  function show(extra: Record<string, unknown>) {
    api.gets = {
      "/build/accounts": new api.ApiError("no such route", 404),
      "/skills": { skills: [] },
      "/build/sessions/s1/skills": { skills: [], note: "" },
      "/build/sessions/s1": sessionView(extra),
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(new ReadableStream(), { status: 200 })));
    render(<HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />);
  }
  afterEach(() => vi.unstubAllGlobals());

  it("a sealed session wears the mark, and its menu's switch is on beside Local only", async () => {
    show({ sealed: { on: true, held: false, state: "ready", why: "", image: "node:22", ports: [5173] } });
    const mark = await screen.findByTestId("harness-sealed-mark", {}, { timeout: 5000 });
    expect(mark).toHaveTextContent("Sealed");
    fireEvent.click(screen.getByRole("button", { name: "Session actions" }));
    const menu = await screen.findByTestId("harness-session-menu");
    expect(within(menu).getByTestId("harness-local-only")).toBeTruthy();
    expect(within(menu).getByTestId("harness-sealed-room")).toHaveAttribute("aria-pressed", "true");
  });

  it("a session that is not sealed wears no mark, and its switch is off", async () => {
    show({ sealed: null });
    await screen.findByTestId("harness-title", {}, { timeout: 5000 });
    expect(screen.queryByTestId("harness-sealed-mark")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Session actions" }));
    const menu = await screen.findByTestId("harness-session-menu");
    expect(within(menu).getByTestId("harness-sealed-room")).toHaveAttribute("aria-pressed", "false");
  });
});
