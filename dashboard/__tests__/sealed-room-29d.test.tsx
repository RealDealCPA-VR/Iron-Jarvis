/**
 * 29-d (R5.21): the sealed room on Windows with no Docker or Podman
 * (lib/sealedRoom, components/settings/SealedRoomLine, lib/sessionRail).
 *
 *  - "Set up the sealed room" shows its card first (what is downloaded and
 *    from where: D-29.3); only the card's yes posts the setup, with confirm;
 *    "Not now" posts nothing;
 *  - while the setup runs, its step is shown and read again on a paced timer,
 *    and never once it has stopped;
 *  - Windows' own Linux layer off: the line says so, links Microsoft's page
 *    (only ever learn.microsoft.com) and offers no setup;
 *  - a ready room is named, and the Session tab says what it holds.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return { ApiError, room: null as unknown, after: null as unknown, calls: [] as [string, string, unknown][] };
});
vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(["GET", p, undefined]);
    if (p === "/build/night/room") return Promise.resolve(api.room);
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: (p: string, b?: unknown) => {
    api.calls.push(["POST", p, b]);
    return Promise.resolve(api.after ?? api.room ?? {});
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({ ok: true }),
}));

import { SealedRoomLine, SETUP_READ_MS } from "@/components/settings/SealedRoomLine";
import { decodeRoomView, LAYER_OFF_WORDS, SETUP_PRESS } from "@/lib/sealedRoom";
import { decodePrograms, noDoorWords, roomHeadline, roomHoldsWords } from "@/lib/sessionRail";

const CARD =
  "Set up the sealed room on this PC: Iron Jarvis downloads a small Linux (Alpine Linux 3.21, about 4 MB) from Alpine Linux's own download site (dl-cdn.alpinelinux.org).";
const PAGE = "https://learn.microsoft.com/windows/wsl/install";

function room(setup: Record<string, unknown> | null, over: Record<string, unknown> = {}) {
  return {
    ready: false, engine: "", reason: "The sealed room is not set up on this PC yet.", on: true, kind: "", note: "",
    folders: [],
    setup: setup && { offer: true, layer_off: false, page: PAGE, card: CARD, source: "x", state: "idle", step: "", words: "", ...setup },
    ...over,
  };
}

const posts = () => api.calls.filter(([m]) => m === "POST");
const gets = () => api.calls.filter(([m]) => m === "GET");

beforeEach(() => {
  api.calls = [];
  api.room = null;
  api.after = null;
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("Settings › Night shift: setting up the sealed room on Windows", () => {
  it("shows the card first; only its yes posts the setup, with confirm", async () => {
    api.room = room({});
    api.after = room({ state: "running", step: "Downloading the small Linux" });
    render(<SealedRoomLine />);
    fireEvent.click(await screen.findByText(SETUP_PRESS));
    expect(posts()).toEqual([]);
    expect(screen.getByTestId("sealed-room-setup-card").textContent).toContain("dl-cdn.alpinelinux.org");
    fireEvent.click(screen.getByTestId("sealed-room-setup-not-now"));
    expect(posts()).toEqual([]);
    expect(screen.queryByTestId("sealed-room-setup-card")).toBeNull();
    fireEvent.click(screen.getByTestId("sealed-room-setup"));
    await act(async () => {
      fireEvent.click(screen.getByTestId("sealed-room-setup-yes"));
    });
    expect(posts()).toEqual([["POST", "/build/night/room/setup", { confirm: true }]]);
    expect((await screen.findByTestId("sealed-room-setup-step")).textContent).toBe(
      "Setting up the sealed room: Downloading the small Linux…",
    );
    expect(screen.queryByTestId("sealed-room-setup")).toBeNull(); // no second press while it runs
  });

  it("reads the step again on a paced timer while it runs, and stops when it is done", async () => {
    vi.useFakeTimers();
    api.room = room({ state: "running", step: "Checking that the room is sealed" });
    render(<SealedRoomLine />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(gets().length).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SETUP_READ_MS - 10);
    });
    expect(gets().length).toBe(1); // paced: nothing before the interval
    api.room = room({ state: "done", offer: false }, { ready: true, engine: "Iron Jarvis's own small Linux", kind: "wsl" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(gets().length).toBe(2);
    expect(screen.getByTestId("sealed-room-status").textContent).toBe("Sealed room: ready (Iron Jarvis's own small Linux)");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SETUP_READ_MS * 5);
    });
    expect(gets().length).toBe(2); // done: no more reads
  });

  it("says why a setup failed and offers it again", async () => {
    api.room = room({ state: "failed", words: "The sealed room could not be set up: it has a network." });
    render(<SealedRoomLine />);
    expect((await screen.findByTestId("sealed-room-setup-failed")).textContent).toContain("it has a network");
    expect(screen.getByTestId("sealed-room-setup").textContent).toBe(SETUP_PRESS);
  });

  it("with Windows' Linux layer off says so, opens Microsoft's page, and offers no setup", async () => {
    api.room = room({ offer: false, layer_off: true });
    render(<SealedRoomLine />);
    const off = await screen.findByTestId("sealed-room-layer-off");
    expect(off.textContent).toContain(LAYER_OFF_WORDS);
    expect(screen.queryByTestId("sealed-room-reason")).toBeNull(); // said once, not twice
    const link = screen.getByTestId("sealed-room-page");
    expect(link.getAttribute("href")).toBe(PAGE);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(screen.queryByTestId("sealed-room-setup")).toBeNull();
  });

  it("never links a page that is not Microsoft's", () => {
    const v = decodeRoomView(room({ layer_off: true, page: "https://evil.example/learn.microsoft.com/" }));
    expect(v.setup?.page).toBe("");
    expect(decodeRoomView(room(null)).setup).toBeNull();
  });

  it("off Windows there is no setup line at all", async () => {
    api.room = room(null, { ready: true, engine: "Docker", reason: "" });
    render(<SealedRoomLine />);
    await screen.findByTestId("sealed-room-status");
    expect(screen.queryByTestId("sealed-room-setup")).toBeNull();
    expect(screen.queryByTestId("sealed-room-layer-off")).toBeNull();
  });
});

describe("a session's room in the small Linux", () => {
  it("is named, says what it holds, and has no page door", () => {
    const rail = decodePrograms({ programs: [], others: 0, room: { on: true, state: "ready", kind: "wsl", image: "", ports: [], door: [] } });
    const r = rail.room!;
    expect(r.kind).toBe("wsl");
    expect(roomHeadline(r)).toBe("Sealed room: ready (Iron Jarvis's own small Linux)");
    expect(roomHoldsWords(r)).toContain("no Windows programs");
    expect(noDoorWords(r)).toBe(
      "It has no page door: in Iron Jarvis's own small Linux each command has a network of its own, so a page served in it cannot be seen here.",
    );
  });
});
