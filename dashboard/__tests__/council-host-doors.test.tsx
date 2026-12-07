/**
 * Next leaps 23-c review 1 and 3 — A COUNCIL HOST HAS NO DOOR OF ITS OWN, on
 * the screen. The council a Build › Code session asks runs on that session's
 * hidden host (a Chat › Code session); every line about it opens the Build ›
 * Code session, where the council's card is:
 *
 *  - the bell's stall row (`build.turn_stalled` with `surface: "build_app"`)
 *    opens Build › Code; a Chat › Code stall keeps its own link;
 *  - the bell's waiting row of a council says "The council is waiting for
 *    your OK" and opens the Build › Code session;
 *  - Running now's row of a council says "The council", opened there;
 *  - a link that reaches the host anyway (an old notice, a typed address):
 *    the Chat › Code page says where it goes and opens the Build › Code
 *    session (`council_of`), never the host's own message box;
 *  - the REAL chat stream hook puts the council's start card on the pending
 *    approval (`startCard`), and only when the frame carries one.
 */
import React from "react";
import { act, cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return { ApiError, gets: {} as Record<string, unknown> };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string) => {
    const value = method === "GET" ? api.gets[path] : undefined;
    if (value === undefined && method === "GET") return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(value ?? {});
  };
  return {
    ApiError: api.ApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d),
    get: (p: string) => answer("GET", p),
    post: (p: string) => answer("POST", p),
    put: (p: string) => answer("PUT", p),
    patch: (p: string) => answer("PATCH", p),
    del: (p: string) => answer("DELETE", p),
  };
});
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    checking: false,
    health: { default_provider: "mock", default_model: "mock-1", providers: [] },
    refresh: () => {},
  }),
}));
vi.mock("@/lib/useModels", () => ({ useModels: () => ({ models: [], usable: [], loading: false }) }));
vi.mock("@/components/terminal/FilesPanel", () => ({ FilesPanel: () => <div data-testid="files-panel" /> }));

import { HarnessSession } from "@/components/harness/HarnessSession";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { chatAskHref, chatAskRowWords, parseChatAsk, toActivity } from "@/components/NotificationBell";
import { buildCodeHref } from "@/lib/buildApp";
import { addressMove, buildSessionHref } from "@/lib/buildLinks";
import { COUNCIL_HOST_MOVED, councilHostHref, decodeSessionView } from "@/lib/buildSessions";
import { COUNCIL_WHO } from "@/lib/buildWords";
import { decodeCouncilPlan } from "@/lib/council";
import type { IJEvent } from "@/lib/types";
import { buildAppReplyItems } from "@/lib/runningNow";
import { useChatStream } from "@/lib/useChatStream";

const terminal: SessionTerminalApi = { find: () => null, open: async () => null, render: () => <div />, close: () => {} };

function view(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    title: "The council for Shop work",
    updated_at: "2026-12-07T10:00:00",
    running: false,
    waiting: false,
    archived: false,
    folder: "C:\\work\\shop",
    folder_name: "shop",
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

let moved: string[] = [];
const realReplace = addressMove.replace;

beforeEach(() => {
  localStorage.clear();
  moved = [];
  addressMove.replace = (href: string) => {
    moved.push(href);
  };
  api.gets = {
    "/build/sessions/chat_host1": view("chat_host1", { council_of: "a1" }),
    "/build/sessions/chat_own1": view("chat_own1", { title: "Shop work by hand" }),
    "/build/accounts": new api.ApiError("no such route", 404),
  };
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
});

afterEach(() => {
  addressMove.replace = realReplace;
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const PLAN = {
  plan_id: "plan_abc",
  title: "The council",
  task: "add a rate limit to the login route",
  lead: "The council will do this task 2 times: Codex on your plan and Jarvis on glm-local (Ollama), free.",
  seats: [
    { key: "tool:codex", label: "Codex", kind: "tool", where: "cloud", where_words: "cloud", cost: "plan",
      cost_words: "your plan", percent: 12 },
    { key: "ollama:glm-local", label: "glm-local (Ollama)", kind: "model", where: "local", where_words: "this PC",
      cost: "free", cost_words: "free", percent: null },
  ],
  usage_line: "About twice the usage of one reply.",
  check: { state: "run", command: "pytest -q", words: "Every attempt is checked the same way." },
  handoff_words: "",
};

describe("a council's lines open the Build › Code session", () => {
  it("the bell's stall row of a council opens Build › Code; a Chat › Code stall keeps its own link", () => {
    const stall = (session_id: string, payload: Record<string, unknown>) =>
      toActivity({ id: `e_${session_id}`, ts: "2026-12-07T10:00:00Z", type: "build.turn_stalled", session_id, payload } as IJEvent);
    const council = stall("build_app:a1", {
      thread_id: "a1", surface: "build_app", council: true, title: "Shop work", words: "Waiting on a command",
    });
    expect(council?.href).toBe(buildCodeHref("a1"));
    // No thread id on the payload: the session id names it.
    expect(stall("build_app:a2", { title: "Shop work", words: "Waiting" })?.href).toBe(buildCodeHref("a2"));
    const own = stall("build:chat_own1", { thread_id: "chat_own1", title: "Shop work by hand", words: "Waiting" });
    expect(own?.href).toBe(buildSessionHref("chat_own1"));
  });

  it("the bell's waiting row of a council says the council and opens the Build › Code session", () => {
    const ask = parseChatAsk({
      id: "chat:chat_host1", kind: "chat", thread_id: "chat_host1", surface: "build_app", app_session: "a1",
      harness: "", council: true, tool: "write_file", requested_at: "2026-12-07T10:00:00Z",
    })!;
    expect(ask.app?.tool).toBe(COUNCIL_WHO);
    expect(chatAskRowWords(ask).title).toBe("The council is waiting for your OK");
    expect(chatAskHref(ask)).toBe(buildCodeHref("a1"));
    // A Build › Code session's own waiting row is unchanged.
    const codex = parseChatAsk({ id: "build_app:a7", surface: "build_app", app_session: "a7", harness: "codex" })!;
    expect(codex.app?.tool).toBe("Codex");
  });

  it("Running now's row of a council says the council, opened on the Build › Code session", () => {
    const [council, codex] = buildAppReplyItems(
      [
        { turn_id: "bt_1", thread_id: "a1", surface: "build_app", title: "Shop work", harness: "", council: true,
          started_at: "2026-12-07T10:00:00Z", waiting: false },
        { turn_id: "t_2", thread_id: "a7", surface: "build_app", title: "Docs", harness: "codex",
          started_at: "2026-12-07T09:00:00Z", waiting: false },
      ],
      Date.parse("2026-12-07T10:05:00Z"),
    );
    expect(council.who).toBe(COUNCIL_WHO);
    expect(council.href).toBe(buildCodeHref("a1"));
    expect(council.detail).toBe("Shop work");
    expect(codex.who).toBe("Coding session (Codex)");
  });
});

describe("a link that reaches the host anyway", () => {
  it("the session's view names the Build › Code session; an ordinary one names none", () => {
    expect(decodeSessionView(view("chat_host1", { council_of: "a1" }))?.councilOf).toBe("a1");
    expect(councilHostHref(decodeSessionView(view("chat_host1", { council_of: "a1" })))).toBe(buildCodeHref("a1"));
    expect(decodeSessionView(view("chat_own1"))?.councilOf).toBe("");
    expect(councilHostHref(decodeSessionView(view("chat_own1")))).toBeNull();
  });

  it("the Chat › Code page says where it goes and opens the Build › Code session, with no message box", async () => {
    render(
      <HarnessSession threadId="chat_host1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );
    await waitFor(() => expect(moved).toEqual([buildCodeHref("a1")]));
    expect(await screen.findByText(COUNCIL_HOST_MOVED)).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("an ordinary session opens as itself", async () => {
    render(
      <HarnessSession threadId="chat_own1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );
    expect(await screen.findByRole("textbox")).toBeInTheDocument();
    expect(moved).toEqual([]);
    expect(screen.queryByText(COUNCIL_HOST_MOVED)).toBeNull();
  });
});

describe("the council asked in chat: the real stream hook", () => {
  const frame = { id: "apr_c1", call_id: "c0", tool: "council_start", args: {}, why: "w", once_only: true };

  async function approvalAfter(f: Record<string, unknown>) {
    let close: () => void = () => {};
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(`event: approval\ndata: ${JSON.stringify(f)}\n\n`));
        close = () => controller.close();
      },
    });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(stream, { status: 200 })));
    const { result } = renderHook(() => useChatStream());
    let run: Promise<unknown> = Promise.resolve();
    act(() => {
      run = result.current.run({ messages: [] }).catch(() => null);
    });
    await vi.waitFor(() => expect(result.current.approval?.id).toBe("apr_c1"));
    const seen = result.current.approval;
    await act(async () => {
      close();
      await run;
    });
    return seen!;
  }

  it("puts the start card on the pending approval, and only when the frame carries one", async () => {
    const got = await approvalAfter({ ...frame, start_card: PLAN });
    expect(got.startCard).toEqual(decodeCouncilPlan(PLAN));
    expect(got.startCard?.seats).toHaveLength(2);
    const plain = await approvalAfter(frame);
    expect("startCard" in plain).toBe(false);
  });
});
