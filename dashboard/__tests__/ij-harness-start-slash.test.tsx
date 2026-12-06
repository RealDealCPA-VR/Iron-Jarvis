/**
 * Chat › Code's NEW-SESSION box has the "/" menu.
 *
 * The owner: "The native harness does not allow for / skill invocation and it
 * should be there at the beginning and at any point in development." A
 * session's box always had it; the box a session STARTS from had none, so a
 * skill could not be found or picked for the first message. Pinned here,
 * through the REAL IjHarnessView + HarnessSession against an api double:
 *
 *  - "/" in the start box lists your skills, the chosen folder's skills and
 *    Claude Code's commands for it (GET /build/start/slash), and makes
 *    nothing on the daemon;
 *  - a pick puts "/name " at the start of the box, and Send runs it: the new
 *    session's first turn carries the skill (or the command) and the words;
 *  - Claude Code's commands are offered only at the start of the message; a
 *    skill picked after words moves to the start with the words after it;
 *  - Escape closes the menu and leaves the words alone.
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
  return {
    ApiError,
    gets: {} as Record<string, unknown | ((path: string) => unknown)>,
    posts: {} as Record<string, unknown | ((path: string, body: unknown) => unknown)>,
    calls: [] as { method: string; path: string; body?: unknown }[],
  };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    const table = method === "GET" ? api.gets : method === "POST" ? api.posts : {};
    const hit = table[path];
    const value = typeof hit === "function" ? (hit as (p: string, b?: unknown) => unknown)(path, body) : hit;
    if (value instanceof Error) return Promise.reject(value);
    if (value === undefined && method === "GET") return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(value ?? {});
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
const DAEMON = {
  online: true,
  checking: false,
  health: { default_provider: "mock", default_model: "mock-1", providers: [] },
  refresh: () => {},
};
vi.mock("@/lib/daemon", () => ({ useDaemon: () => DAEMON }));
const MODELS = {
  models: [{ provider: "claude-cli", model: "opus", label: "Opus 5.5", available: true }],
  usable: [{ provider: "claude-cli", model: "opus", label: "Opus 5.5", available: true }],
  loading: false,
};
vi.mock("@/lib/useModels", () => ({ useModels: () => MODELS }));
vi.mock("@/components/terminal/FilesPanel", () => ({ FilesPanel: () => <div data-testid="files-panel" /> }));
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => <div data-testid="tree" /> }));

import { IjHarnessView } from "@/components/harness/IjHarnessView";
import { resetTurnCache } from "@/lib/turnCache";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";

const terminal: SessionTerminalApi = { find: () => null, open: async () => null, render: () => <div />, close: () => {} };

function view(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    title: "New session",
    updated_at: "2026-12-06T10:00:00",
    running: false,
    waiting: false,
    archived: false,
    folder: "",
    folder_name: "",
    no_folder: true,
    is_project: false,
    project_id: null,
    mode: "act",
    plan: null,
    setup: {},
    messages: [],
    session_id: `build:${id}`,
    queued: [],
    turn_id: "",
    ...over,
  };
}

function openStream() {
  const body = new ReadableStream<Uint8Array>({ start() {} });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

const YOURS = {
  skills: [
    { name: "pixio-story", description: "Make a short film", source: "claude" },
    { name: "tidy-notes", description: "Tidy meeting notes", source: "user" },
  ],
};
const START = {
  skills: [{ name: "tidy-up", description: "Tidy the folder", kind: "project" }],
  note: "",
  commands: [
    {
      name: "ship", description: "Ship it now.", argument_hint: "", source: "project", plugin: "", kind: "command", skill: "",
    },
  ],
  commands_note: "",
};

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetTurnCache();
  window.history.replaceState(null, "", "/chat?view=code");
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
  api.calls = [];
  api.gets = {
    "/build/sessions": { folders: [], work_root: "C:\\Users\\VR\\Documents\\Iron Jarvis" },
    "/build/sessions?archived=1": { folders: [] },
    "/skills": YOURS,
    "/build/start/slash": START,
    // What the new session reads for its first message's "/name".
    "/build/sessions/new1/skills": { skills: START.skills, note: "" },
    "/build/sessions/new1/commands": { commands: START.commands, note: "" },
  };
  api.posts = {
    "/build/sessions": (_p: string, body: unknown) =>
      view("new1", {
        folder: (body as { folder?: string }).folder ?? "",
        no_folder: !(body as { folder?: string }).folder,
      }),
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (/\/build\/sessions\/new1\/turn/.test(String(url))) return openStream();
      return new Response("{}", { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderView() {
  return render(
    <IjHarnessView initialSession={null} terminals={[]} onOpenTerminal={() => {}} defaultFolder={null} terminal={terminal} />,
  );
}

const count = (method: string, path: string) => api.calls.filter((c) => c.method === method && c.path === path).length;
function turnBody(): Record<string, unknown> | null {
  const sent = (fetch as unknown as { mock: { calls: unknown[][] } }).mock.calls.find((c) =>
    /\/build\/sessions\/new1\/turn/.test(String(c[0])),
  );
  return sent ? (JSON.parse(String((sent[1] as RequestInit)?.body ?? "{}")) as Record<string, unknown>) : null;
}
const names = (testId: string) =>
  within(screen.getByTestId("harness-slash-menu"))
    .queryAllByTestId(testId)
    .map((el) => el.getAttribute("data-name"));

describe("the new-session box's / menu", () => {
  it("lists your skills, the folder's skills and Claude Code's commands, and makes nothing", async () => {
    renderView();
    const box = await screen.findByTestId("harness-new-box");
    fireEvent.change(box, { target: { value: "/" } });
    await waitFor(() => expect(names("harness-slash-skill")).toEqual(["tidy-up", "pixio-story", "tidy-notes"]));
    expect(names("harness-slash-custom")).toEqual(["ship"]);
    expect(count("GET", "/build/start/slash")).toBe(1);
    expect(count("POST", "/build/sessions")).toBe(0);
    // Typing narrows it.
    fireEvent.change(box, { target: { value: "/pix" } });
    await waitFor(() => expect(names("harness-slash-skill")).toEqual(["pixio-story"]));
    expect(names("harness-slash-custom")).toEqual([]);
  });

  it("a picked skill goes to the start of the box, and Send runs it with the words in the first turn", async () => {
    renderView();
    const box = (await screen.findByTestId("harness-new-box")) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "/pix" } });
    await waitFor(() => expect(names("harness-slash-skill")).toEqual(["pixio-story"]));
    fireEvent.keyDown(box, { key: "Enter" });
    expect(box.value).toBe("/pixio-story ");
    expect(count("POST", "/build/sessions")).toBe(0);
    // The caret goes after "/pixio-story " on the next frame: the menu shuts.
    await waitFor(() => expect(screen.queryByTestId("harness-slash-menu")).toBeNull());
    // What Send will run is said above the box once words follow.
    fireEvent.change(box, { target: { value: "/pixio-story a film about a fox" } });
    expect(await screen.findByTestId("harness-slash-invoking")).toHaveTextContent("pixio-story");
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(turnBody()).not.toBeNull(), { timeout: 10_000 });
    expect(count("POST", "/build/sessions")).toBe(1);
    const body = turnBody()!;
    expect(body.skill).toBe("pixio-story");
    expect(body.text).toBe("a film about a fox");
  });

  it("Claude Code's commands are offered at the start only, and a picked one runs as the command", async () => {
    renderView();
    const box = (await screen.findByTestId("harness-new-box")) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "please /shi" } });
    await waitFor(() => expect(screen.getByTestId("harness-slash-menu")).toHaveTextContent("No command or skill matches."));
    fireEvent.change(box, { target: { value: "/shi" } });
    await waitFor(() => expect(names("harness-slash-custom")).toEqual(["ship"]));
    fireEvent.keyDown(box, { key: "Tab" });
    expect(box.value).toBe("/ship ");
    fireEvent.change(box, { target: { value: "/ship the cart page" } });
    fireEvent.click(screen.getByTestId("harness-new-send"));
    await waitFor(() => expect(turnBody()).not.toBeNull(), { timeout: 10_000 });
    const body = turnBody()!;
    expect(body.command).toBe("ship");
    expect(body.text).toBe("the cart page");
  });

  it("a skill picked after words moves to the start with the words after it; Escape leaves the words", async () => {
    renderView();
    const box = (await screen.findByTestId("harness-new-box")) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "make the notes neat /tidy-n" } });
    await waitFor(() => expect(names("harness-slash-skill")).toEqual(["tidy-notes"]));
    fireEvent.keyDown(box, { key: "Escape" });
    expect(screen.queryByTestId("harness-slash-menu")).toBeNull();
    expect(box.value).toBe("make the notes neat /tidy-n");
    fireEvent.change(box, { target: { value: "make the notes neat /tidy-no" } });
    await waitFor(() => expect(names("harness-slash-skill")).toEqual(["tidy-notes"]));
    fireEvent.click(within(screen.getByTestId("harness-slash-menu")).getByTestId("harness-slash-skill"));
    expect(box.value).toBe("/tidy-notes make the notes neat");
    expect(count("POST", "/build/sessions")).toBe(0);
  });
});
