/**
 * v1.206.0 — Build-chat: the pane-bound chat room's engine (PaneChat).
 *
 * One LEAN chat component bound to a working directory, mounted inside a
 * Build/terminals pane. What must hold:
 *
 *  - every turn is GROUNDED: the /chat/stream body carries workspace_dir=cwd
 *    and auto_tools (the pane's whole point);
 *  - attachments upload first (/documents/upload, base64), then RIDE the next
 *    turn as paths;
 *  - the engine pick lands `provider` in the body AND persists into the
 *    thread's setup snapshot;
 *  - cwd under a project root (case-insensitive, segment boundary) passes
 *    project_id — and never when the cwd is outside every root;
 *  - one thread per pane: the id persists in localStorage ij.pane.thread.<id>,
 *    the first save PUTs "new" (with the "Build: <folder>" title), later saves
 *    PUT the real id, and a reopened thread restores its transcript + engine;
 *  - autosaves MERGE the setup — keys the pane does not manage (tools, skill,
 *    approval_mode…) ride forward verbatim, never clobbered with empties;
 *  - the receipt/doors under a reply are the done frame's server truth;
 *  - a stream error renders AS an error (partial kept, marked interrupted);
 *    daemon-down is the OfflineHint, with the composer disabled.
 */

import { answerPageQuestions } from "./helpers/pageQuestion";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

// ------------------------------------------------------------- module mocks

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    FakeApiError,
    api: {
      gets: [] as string[],
      posts: [] as { path: string; body: Record<string, unknown> }[],
      puts: [] as { path: string; body: Record<string, unknown> }[],
      threads: {} as Record<string, unknown>,
      /** Thread ids whose GET fails with a NON-404 (db locked, offline). */
      failThreads: new Set<string>(),
      projects: [] as { id: string; name: string; root?: string }[],
      nextThreadId: "th_1",
      /** GET /undo?session_id=chat rows (newest first, the route's order). */
      undoRows: [] as Record<string, unknown>[],
      /** When set, POST /undo/{id} fails with this (the guard's refusal). */
      undoFail: null as { detail: string; status: number } | null,
      /** v1.339.0: `GET /chat/turns?thread_id=` rows, by thread. */
      turns: {} as Record<string, Record<string, unknown>[]>,
    },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    H.api.gets.push(path);
    if (path === "/projects") return { projects: H.api.projects };
    if (path === "/undo?session_id=chat") return { actions: H.api.undoRows };
    const turnsFor = /^\/chat\/turns\?thread_id=([^&]+)/.exec(path);
    if (turnsFor) return { turns: H.api.turns[decodeURIComponent(turnsFor[1])] ?? [] };
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    if (m) {
      const id = decodeURIComponent(m[1]);
      if (H.api.failThreads.has(id)) throw new H.FakeApiError("db locked", 500);
      const t = H.api.threads[id];
      if (!t) throw new H.FakeApiError("thread not found", 404);
      return t;
    }
    throw new H.FakeApiError(`unexpected GET ${path}`, 500);
  },
  post: async (path: string, body: Record<string, unknown>) => {
    H.api.posts.push({ path, body });
    if (path === "/documents/upload")
      return { path: `C:/up/${body.filename}`, name: body.filename };
    if (path.startsWith("/undo/")) {
      if (H.api.undoFail)
        throw new H.FakeApiError(H.api.undoFail.detail, H.api.undoFail.status);
      return { undone: decodeURIComponent(path.slice("/undo/".length)) };
    }
    if (path === "/documents/open") return { ok: true, app: "Notepad" };
    return { ok: true };
  },
  put: async (path: string, body: Record<string, unknown>) => {
    H.api.puts.push({ path, body });
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    const id = m && m[1] !== "new" ? m[1] : H.api.nextThreadId;
    return { id, title: (body?.title as string) ?? "t" };
  },
}));

const S = vi.hoisted(() => {
  class FakeStreamError extends Error {
    status: number;
    committed: boolean;
    offline: boolean;
    partial: string;
    constructor(
      message: string,
      status = 0,
      committed = false,
      offline = false,
      partial = "",
    ) {
      super(message);
      this.name = "StreamError";
      this.status = status;
      this.committed = committed;
      this.offline = offline;
      this.partial = partial;
    }
  }
  return {
    FakeStreamError,
    stream: {
      bodies: [] as Record<string, unknown>[],
      /** v1.339.0: each run's options (`rejoin`). */
      opts: [] as { rejoin?: string }[],
      result: { reply: "ok" } as Record<string, unknown>,
      reject: null as Error | null,
      streaming: false,
      text: "",
      tools: [] as Record<string, unknown>[],
      // A mid-turn approval frame the hook is currently holding (BC1 D1).
      approval: null as Record<string, unknown> | null,
    },
  };
});

vi.mock("@/lib/useChatStream", () => ({
  // v1.250.0 (S-03): the live bubble reads streamed text through `useLiveText`.
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  StreamError: S.FakeStreamError,
  useChatStream: () => ({
    streaming: S.stream.streaming,
    text: S.stream.text,
    tools: S.stream.tools,
    approval: S.stream.approval,
    run: async (
      body: Record<string, unknown>,
      _onToken?: unknown,
      _onReset?: unknown,
      opts?: { rejoin?: string },
    ) => {
      S.stream.bodies.push(body);
      S.stream.opts.push(opts ?? {});
      if (S.stream.reject) throw S.stream.reject;
      return S.stream.result;
    },
    abort: () => {},
  }),
}));

const D = vi.hoisted(() => ({
  daemon: {
    online: true,
    checking: false,
    providers: [
      { provider: "claude-cli", available: true, class: "cli" },
      { provider: "lmstudio", available: true, class: "local" },
      { provider: "openai", available: false, class: "api" },
    ],
  },
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: D.daemon.online,
    unauthorized: false,
    requestError: false,
    checking: D.daemon.checking,
    refresh: () => {},
    health: {
      status: "ok",
      version: "test",
      default_provider: "mock",
      default_model: "m",
      providers: D.daemon.providers,
    },
  }),
}));

// The markdown pipeline is not under test here (house idiom).
vi.mock("react-markdown", () => ({
  default: ({ children }: { children?: string }) => <div>{children}</div>,
}));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import { PaneChat } from "@/components/terminal/PaneChat";
import { getDeviceId } from "@/lib/device";
import {
  engineOptions,
  mergeSetup,
  paneTitle,
  paneThreadKey,
  pathIsUnder,
  projectForCwd,
  runnableBlocks,
} from "@/components/terminal/paneChatCore";

const CWD = "C:\\work\\demo";

beforeEach(() => {
  H.api.gets = [];
  H.api.posts = [];
  H.api.puts = [];
  H.api.threads = {};
  H.api.failThreads = new Set();
  H.api.projects = [];
  H.api.nextThreadId = "th_1";
  H.api.undoRows = [];
  H.api.undoFail = null;
  S.stream.bodies = [];
  S.stream.opts = [];
  H.api.turns = {};
  S.stream.result = { reply: "ok" };
  S.stream.reject = null;
  S.stream.streaming = false;
  S.stream.text = "";
  S.stream.tools = [];
  S.stream.approval = null;
  D.daemon.online = true;
  D.daemon.checking = false;
  window.localStorage.clear();
});
afterEach(() => cleanup());

async function typeAndSend(text: string) {
  const box = screen.getByLabelText("Message");
  await waitFor(() => expect(box).toBeEnabled());
  fireEvent.change(box, { target: { value: text } });
  fireEvent.click(screen.getByLabelText("Send"));
}

describe("grounding: every turn carries the pane's folder", () => {
  it("POSTs workspace_dir=cwd + auto_tools, messages verbatim", async () => {
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await typeAndSend("fix the failing test");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    const body = S.stream.bodies[0];
    expect(body.workspace_dir).toBe(CWD);
    expect(body.auto_tools).toBe(true);
    expect(body.messages).toEqual([
      { role: "user", content: "fix the failing test" },
    ]);
    // Default engine = provider OMITTED (the daemon routes), never "".
    expect("provider" in body).toBe(false);
    // v1.434.0 (Wave 2, F, moved on purpose): which screen asked rides every
    // turn, the chat page's field, so a per-device setting changed in the
    // pane's chat lands on THIS screen.
    expect(body.device_id).toBe(getDeviceId());
    expect(String(body.device_id)).toMatch(/^dev_[A-Za-z0-9]{6,32}$/);
  });
});

describe("attachments: upload first, then ride the next turn", () => {
  it("drop → /documents/upload (base64) → chip → path in the turn body", async () => {
    render(<PaneChat paneId="p1" cwd={CWD} />);
    const surface = screen.getByTestId("pane-chat");
    const file = new File(["hello"], "notes.txt", { type: "text/plain" });
    fireEvent.drop(surface, {
      dataTransfer: { types: ["Files"], files: [file] },
    });
    // The upload carries the contract fields: filename + bare base64.
    await waitFor(() => {
      const up = H.api.posts.find((p) => p.path === "/documents/upload");
      expect(up).toBeTruthy();
      expect(up?.body.filename).toBe("notes.txt");
      expect(up?.body.content_b64).toBe("aGVsbG8="); // "hello"
    });
    // The chip is removable, and visible before sending.
    expect(screen.getByText("notes.txt")).toBeInTheDocument();
    await typeAndSend("summarize this");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect(S.stream.bodies[0].attachments).toEqual(["C:/up/notes.txt"]);
    // Consumed by the turn — the chip must not ride a SECOND turn too.
    await waitFor(() =>
      expect(screen.queryByLabelText("Remove notes.txt")).not.toBeInTheDocument(),
    );
  });

  it("a paste that carries TEXT is never claimed as an image (the Excel rule)", () => {
    render(<PaneChat paneId="p1" cwd={CWD} />);
    const surface = screen.getByTestId("pane-chat");
    const file = new File([new Uint8Array([1, 2])], "grid.png", {
      type: "image/png",
    });
    fireEvent.paste(surface, {
      clipboardData: {
        files: [file],
        getData: (t: string) => (t === "text/plain" ? "Q1\t1234" : ""),
      },
    });
    expect(H.api.posts.filter((p) => p.path === "/documents/upload")).toEqual([]);
  });

  it("a text-free image paste uploads", async () => {
    render(<PaneChat paneId="p1" cwd={CWD} />);
    const surface = screen.getByTestId("pane-chat");
    const file = new File([new Uint8Array([1, 2])], "snip.png", {
      type: "image/png",
    });
    fireEvent.paste(surface, {
      clipboardData: { files: [file], getData: () => "" },
    });
    await waitFor(() =>
      expect(
        H.api.posts.some(
          (p) => p.path === "/documents/upload" && p.body.filename === "snip.png",
        ),
      ).toBe(true),
    );
  });
});

describe("engine picker", () => {
  it("lists Default + AVAILABLE providers with the login labels", async () => {
    render(<PaneChat paneId="p1" cwd={CWD} />);
    const select = screen.getByLabelText("Engine");
    const labels = Array.from(select.querySelectorAll("option")).map(
      (o) => o.textContent,
    );
    expect(labels).toEqual(["Default", "Claude (your login)", "lmstudio"]);
    // openai is in /health but NOT available — it must not be offered.
    expect(labels).not.toContain("openai");
  });

  it("a pick rides the body as `provider` and persists into the thread setup", async () => {
    render(<PaneChat paneId="p1" cwd={CWD} />);
    fireEvent.change(screen.getByLabelText("Engine"), {
      target: { value: "claude-cli" },
    });
    await typeAndSend("hello");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect(S.stream.bodies[0].provider).toBe("claude-cli");
    // A fresh pick carries no model pin — never a stale or empty one.
    expect("model" in S.stream.bodies[0]).toBe(false);
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    const setup = H.api.puts[1].body.setup as Record<string, unknown>;
    expect(setup.provider).toBe("claude-cli");
    expect(setup.model).toBe(""); // no stored model for a fresh pick
    expect(setup.workspace_dir).toBe(CWD);
  });
});

describe("project grounding (context spine)", () => {
  it("cwd under a project root passes project_id and shows the chip", async () => {
    H.api.projects = [
      { id: "pr1", name: "Demo", root: "c:\\WORK" }, // case differs on purpose
      { id: "pr2", name: "Other", root: "D:\\other" },
    ];
    render(<PaneChat paneId="p1" cwd={CWD} />);
    // Wait for the CHIP (the thing asserted), not just the fetch.
    await waitFor(() =>
      expect(screen.getByTestId("pane-chat-project")).toHaveTextContent("Demo"),
    );
    await typeAndSend("what is this project?");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect(S.stream.bodies[0].project_id).toBe("pr1");
    // ...and the thread save tags into the same project.
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    expect(H.api.puts[1].body.project_id).toBe("pr1");
  });

  it("a cwd OUTSIDE every root sends no project_id (plain folder grounding)", async () => {
    H.api.projects = [{ id: "pr1", name: "Demo", root: "C:\\work\\demo-app" }];
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await waitFor(() => expect(H.api.gets).toContain("/projects"));
    await typeAndSend("hi");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect("project_id" in S.stream.bodies[0]).toBe(false);
    expect(screen.queryByTestId("pane-chat-project")).not.toBeInTheDocument();
  });

  it("projectForCwd: segment boundary, case-insensitive, most specific wins", () => {
    const projects = [
      { id: "a", name: "A", root: "C:\\work" },
      { id: "b", name: "B", root: "C:\\work\\demo" },
      { id: "c", name: "C", root: "" },
    ];
    // "C:\work" must NOT claim "C:\workshop".
    expect(projectForCwd("C:\\workshop\\x", projects)).toBeNull();
    expect(projectForCwd("c:\\WORK\\demo\\sub", projects)?.id).toBe("b");
    expect(projectForCwd("C:\\work\\other", projects)?.id).toBe("a");
    expect(projectForCwd("C:\\work\\demo", projects)?.id).toBe("b");
  });
});

describe("one thread per pane", () => {
  it("first save PUTs 'new' with the Build title; the real id lands in localStorage; the SECOND save reuses it", async () => {
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await typeAndSend("turn one");
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    expect(H.api.puts[0].path).toBe("/chat/threads/new");
    expect(H.api.puts[0].body.title).toBe("Build: demo");
    // The turn's own reply save already writes the REAL id.
    expect(H.api.puts[1].path).toBe("/chat/threads/th_1");
    // The id persists per paneId — the pane finds its room again.
    await waitFor(() =>
      expect(window.localStorage.getItem("ij.pane.thread.p1")).toBe("th_1"),
    );
    expect(paneThreadKey("p1")).toBe("ij.pane.thread.p1");
    // Second turn: the serialized chain writes the REAL id, never "new" again.
    await typeAndSend("turn two");
    await waitFor(() => expect(H.api.puts.length).toBe(4));
    expect(H.api.puts[2].path).toBe("/chat/threads/th_1");
    expect("title" in H.api.puts[2].body).toBe(false); // rename-safe
  });

  it("a stored thread reloads: transcript + engine restore; setup keys the pane does not manage ride forward verbatim", async () => {
    window.localStorage.setItem("ij.pane.thread.p9", "th_9");
    H.api.threads["th_9"] = {
      id: "th_9",
      title: "Build: demo",
      messages: [
        { role: "user", content: "earlier question" },
        { role: "assistant", content: "earlier answer" },
      ],
      setup: {
        tools: ["shell"],
        skill: "deploy",
        approval_mode: "yolo",
        provider: "lmstudio",
        model: "qwen-14b",
        workspace_dir: "C:\\old\\place",
      },
    };
    render(<PaneChat paneId="p9" cwd={CWD} />);
    await waitFor(() =>
      expect(screen.getByText("earlier answer")).toBeInTheDocument(),
    );
    expect(screen.getByLabelText("Engine")).toHaveValue("lmstudio");
    await typeAndSend("continue");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect(S.stream.bodies[0].provider).toBe("lmstudio");
    // BC1 D5: the pinned MODEL rides with its provider — a pinned
    // lmstudio::qwen-14b thread must not silently run the default model.
    expect(S.stream.bodies[0].model).toBe("qwen-14b");
    // BC1 D1: the thread's armed set rides too.
    expect(S.stream.bodies[0].tools).toEqual(["shell"]);
    // BC1 D4: the stored consent posture rides — yolo must not re-ask here.
    expect(S.stream.bodies[0].approval_mode).toBe("yolo");
    // The whole history rides the wire (stateless backend).
    expect((S.stream.bodies[0].messages as unknown[]).length).toBe(3);
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    expect(H.api.puts[1].path).toBe("/chat/threads/th_9");
    const setup = H.api.puts[1].body.setup as Record<string, unknown>;
    // THE GUARD: unmanaged keys never clobbered by the pane's autosave.
    expect(setup.tools).toEqual(["shell"]);
    expect(setup.skill).toBe("deploy");
    expect(setup.approval_mode).toBe("yolo");
    // Managed keys: cwd rebinds, provider unchanged keeps its stored model.
    expect(setup.workspace_dir).toBe(CWD);
    expect(setup.provider).toBe("lmstudio");
    expect(setup.model).toBe("qwen-14b");
  });

  it("mergeSetup clears the stored model only when the provider actually changed", () => {
    const base = { provider: "lmstudio", model: "qwen-14b", tools: ["shell"] };
    expect(mergeSetup(base, CWD, "lmstudio").model).toBe("qwen-14b");
    expect(mergeSetup(base, CWD, "claude-cli").model).toBe("");
    expect(mergeSetup(base, CWD, "claude-cli").tools).toEqual(["shell"]);
    expect(mergeSetup(null, CWD, "").workspace_dir).toBe(CWD);
    expect(paneTitle("C:\\work\\demo\\")).toBe("Build: demo");
  });
});

describe("receipt + doors: the done frame's server truth renders", () => {
  it("route/adapted/denied land in the TurnReceipt and doors in the DoorsStrip", async () => {
    S.stream.result = {
      reply: "All done.",
      route: { requested: "", provider: "mock", reason: "mock" },
      adapted: { model: "qwen-3b", changes: ["tool_cap:4"] },
      tools_used: ["read_file"],
      deniedTools: ["shell"],
      doors: [{ href: "/workflows", label: "Workflows" }],
    };
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await typeAndSend("do the thing");
    // The dishonesty case, visible WITHOUT expanding — the exact fabrication
    // disclosure the receipt exists for.
    await waitFor(() =>
      expect(
        screen.getByText(/Demo answer\. No AI model ran\./i),
      ).toBeInTheDocument(),
    );
    expect(screen.getByText(/adapted to qwen-3b/i)).toBeInTheDocument();
    expect(screen.getByText(/1 blocked/i)).toBeInTheDocument();
    const door = screen.getByRole("link", { name: /Workflows/i });
    expect(door).toHaveAttribute("href", "/workflows");
    // ...and the saved bubble carries the same server truth verbatim.
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    const saved = H.api.puts[1].body.messages as Record<string, unknown>[];
    expect(saved[1].route).toEqual({
      requested: "",
      provider: "mock",
      reason: "mock",
    });
    expect(saved[1].doors).toEqual([{ href: "/workflows", label: "Workflows" }]);
  });
});

describe("honest failure states", () => {
  it("a stream error renders AS an error; the streamed partial is kept and marked interrupted; the failed turn still saves", async () => {
    S.stream.reject = new S.FakeStreamError(
      "provider exploded",
      500,
      true,
      false,
      "half an answ",
    );
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await typeAndSend("try this");
    await waitFor(() =>
      expect(screen.getByText(/provider exploded/i)).toBeInTheDocument(),
    );
    // The partial the user watched appear is kept — but never looks complete.
    expect(screen.getByText("half an answ")).toBeInTheDocument();
    expect(
      screen.getByText(/interrupted — this answer is incomplete/i),
    ).toBeInTheDocument();
    // The user bubble is not lost.
    expect(screen.getByTestId("pane-user-bubble")).toHaveTextContent("try this");
    // v1.353.0 (G51): the question is also back in the box for an edit
    // (the chat page's restore rule), and Retry is offered.
    expect(screen.getByLabelText("Message")).toHaveValue("try this");
    expect(screen.getByTestId("pane-chat-retry")).toBeInTheDocument();
    // FAILED turns save too (the chat page's own rule) — nothing is lost to a
    // pane close.
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    const saved = H.api.puts[1].body.messages as Record<string, unknown>[];
    expect(saved.length).toBe(2);
    expect(saved[1].interrupted).toBe(true);
  });

  it("daemon down = the app's OfflineHint, composer disabled — no fabricated empty state", async () => {
    D.daemon.online = false;
    render(<PaneChat paneId="p1" cwd={CWD} />);
    expect(
      screen.getByText(/Iron Jarvis isn't responding/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toBeDisabled();
    expect(screen.getByLabelText("Send")).toBeDisabled();
  });

  it("a DELETED thread (404) starts fresh: key cleared, composer usable", async () => {
    window.localStorage.setItem("ij.pane.thread.p1", "th_gone");
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await waitFor(() =>
      expect(window.localStorage.getItem("ij.pane.thread.p1")).toBeNull(),
    );
    await waitFor(() => expect(screen.getByLabelText("Message")).toBeEnabled());
  });

  it("a thread that FAILS to load (non-404) blocks sending — a save would PUT two bubbles over the stored transcript — and Retry recovers", async () => {
    window.localStorage.setItem("ij.pane.thread.p1", "th_boom");
    H.api.failThreads.add("th_boom");
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await waitFor(() =>
      expect(
        screen.getByText(/Couldn't load this terminal's conversation/i),
      ).toBeInTheDocument(),
    );
    expect(screen.getByLabelText("Message")).toBeDisabled();
    expect(screen.getByLabelText("Send")).toBeDisabled();
    // The key is NOT cleared — the conversation still exists server-side.
    expect(window.localStorage.getItem("ij.pane.thread.p1")).toBe("th_boom");
    // The daemon recovers → Retry loads the transcript and unblocks.
    H.api.failThreads.delete("th_boom");
    H.api.threads["th_boom"] = {
      id: "th_boom",
      messages: [
        { role: "user", content: "before the outage" },
        { role: "assistant", content: "still here" },
      ],
    };
    fireEvent.click(screen.getByRole("button", { name: /retry loading/i }));
    await waitFor(() =>
      expect(screen.getByText("still here")).toBeInTheDocument(),
    );
    await waitFor(() => expect(screen.getByLabelText("Message")).toBeEnabled());
  });
});

describe("mid-turn approval (BC1 D1)", () => {
  const APPROVAL = {
    id: "apr_1",
    callId: "c1",
    tool: "shell",
    args: { command: "npm test" },
  };

  it("the pause is VISIBLE: the card renders the verbatim command; Deny POSTs exactly that decision", async () => {
    S.stream.approval = APPROVAL;
    render(<PaneChat paneId="p1" cwd={CWD} />);
    expect(screen.getByTestId("chat-approval-card")).toBeInTheDocument();
    // The payload, verbatim — approving a command you cannot read is not a
    // decision.
    expect(screen.getByText("npm test")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^deny$/i }));
    await waitFor(() => {
      const dec = H.api.posts.find((p) => p.path === "/chat/approvals/apr_1");
      expect(dec?.body).toEqual({ decision: "deny" });
    });
  });

  it("'Allow for this conversation' POSTs the grant, arms the tool for LATER turns, and persists it into setup.tools", async () => {
    S.stream.approval = APPROVAL;
    render(<PaneChat paneId="p1" cwd={CWD} />);
    fireEvent.click(
      screen.getByRole("button", { name: /allow for this chat/i }),
    );
    await waitFor(() => {
      const dec = H.api.posts.find((p) => p.path === "/chat/approvals/apr_1");
      expect(dec?.body).toEqual({ decision: "conversation" });
    });
    // The resolved frame clears the hook's approval (real-hook behaviour).
    S.stream.approval = null;
    await typeAndSend("run it again");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    // The grant rides the next turn — "stops asking here" made true.
    expect(S.stream.bodies[0].tools).toEqual(["shell"]);
    // ...and the turn's save persists it into the thread setup.
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    const setup = H.api.puts[1].body.setup as Record<string, unknown>;
    expect(setup.tools).toEqual(["shell"]);
  });

  // Next leaps 20-b: the card that asks to use an extension in this chat.
  const USE_CARD = {
    id: "apr_2",
    callId: "c2",
    tool: "mcp__faxline__send_fax",
    args: { number: "555 0100" },
    why: "Jarvis found this in an extension that is not on for this chat.",
    useExtension: { id: "faxline", name: "faxline" },
  };

  it("20-b: 'Allow for this chat' on the use card turns THE EXTENSION on (connectors, saved), never the tool by name", async () => {
    S.stream.approval = USE_CARD;
    render(<PaneChat paneId="p1" cwd={CWD} />);
    expect(screen.getByTestId("approval-use-extension").textContent).toBe("Use faxline for this chat?");
    fireEvent.click(screen.getByRole("button", { name: /allow for this chat/i }));
    await waitFor(() => {
      const dec = H.api.posts.find((p) => p.path === "/chat/approvals/apr_2");
      expect(dec?.body).toEqual({ decision: "conversation" });
    });
    S.stream.approval = null;
    await typeAndSend("send the other one too");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    // The extension rides as the chat's switch; the carded changer is NOT
    // armed by name (its next call shows its card).
    expect(S.stream.bodies[0].connectors).toEqual(["faxline"]);
    expect("tools" in S.stream.bodies[0]).toBe(false);
    await waitFor(() => expect(H.api.puts.length).toBe(2));
    const setup = H.api.puts[1].body.setup as Record<string, unknown>;
    expect(setup.connectors).toEqual(["faxline"]);
    expect(setup.tools).toBeUndefined();
  });

  it("20-b: the thread's saved switches ride every pane turn; a chat with none sends no connectors", async () => {
    window.localStorage.setItem("ij.pane.thread.pc", "th_c");
    H.api.threads["th_c"] = {
      id: "th_c",
      messages: [
        { role: "user", content: "x" },
        { role: "assistant", content: "switched on in the chat page" },
      ],
      setup: { connectors: ["faxline"] },
    };
    render(<PaneChat paneId="pc" cwd={CWD} />);
    await waitFor(() => expect(screen.getByText("switched on in the chat page")).toBeInTheDocument());
    await typeAndSend("did it arrive?");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect(S.stream.bodies[0].connectors).toEqual(["faxline"]);
    cleanup();
    S.stream.bodies = [];
    render(<PaneChat paneId="pd" cwd={CWD} />);
    await typeAndSend("hello");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect("connectors" in S.stream.bodies[0]).toBe(false);
  });

  it("20-b: a switch turned off on the chat page stays off: the pane's next turn and save never turn it back on", async () => {
    window.localStorage.setItem("ij.pane.thread.pe", "th_e");
    H.api.threads["th_e"] = {
      id: "th_e",
      messages: [
        { role: "user", content: "x" },
        { role: "assistant", content: "a chat with a pane" },
      ],
      setup: {},
    };
    S.stream.approval = USE_CARD;
    render(<PaneChat paneId="pe" cwd={CWD} />);
    await waitFor(() => expect(screen.getByText("a chat with a pane")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /allow for this chat/i }));
    // The pane's save turns the extension on in the chat's saved switches...
    await waitFor(() => expect(H.api.puts.length).toBe(1));
    expect((H.api.puts[0].body.setup as Record<string, unknown>).connectors).toEqual(["faxline"]);
    // ...which the daemon keeps: the next turn sends it, as the chat page would.
    (H.api.threads["th_e"] as Record<string, unknown>).setup = { connectors: ["faxline"] };
    S.stream.approval = null;
    await typeAndSend("did it go?");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect(S.stream.bodies[0].connectors).toEqual(["faxline"]);
    await waitFor(() => expect(H.api.puts.length).toBe(3)); // the question, then the reply
    // The user turns it OFF in the chat's Tools menu › Connections.
    (H.api.threads["th_e"] as Record<string, unknown>).setup = { connectors: [] };
    await typeAndSend("check the other one");
    await waitFor(() => expect(S.stream.bodies.length).toBe(2));
    // The switch is the truth: the turn does not send it as on...
    expect(S.stream.bodies[1].connectors ?? []).not.toContain("faxline");
    // ...and neither save turns it back on.
    await waitFor(() => expect(H.api.puts.length).toBe(5));
    for (const p of H.api.puts.slice(3)) {
      const setup = p.body.setup as Record<string, unknown>;
      expect((setup.connectors as string[] | undefined) ?? []).not.toContain("faxline");
    }
  });
});

describe("approval posture rides the body (BC1 D4)", () => {
  it("a stored always_ask thread sends approval_mode on pane turns", async () => {
    window.localStorage.setItem("ij.pane.thread.pa", "th_a");
    H.api.threads["th_a"] = {
      id: "th_a",
      messages: [
        { role: "user", content: "x" },
        { role: "assistant", content: "strict thread" },
      ],
      setup: { approval_mode: "always_ask" },
    };
    render(<PaneChat paneId="pa" cwd={CWD} />);
    await waitFor(() =>
      expect(screen.getByText("strict thread")).toBeInTheDocument(),
    );
    await typeAndSend("careful now");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    // The consent the user set in /chat is NOT downgraded to the default.
    expect(S.stream.bodies[0].approval_mode).toBe("always_ask");
  });

  it("a fresh pane (no stored posture) OMITS approval_mode — the daemon default rules", async () => {
    render(<PaneChat paneId="pb" cwd={CWD} />);
    await typeAndSend("fresh");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect("approval_mode" in S.stream.bodies[0]).toBe(false);
  });
});

describe("model pin (BC1 D5)", () => {
  it("switching provider clears the stale model pin from body AND setup", async () => {
    window.localStorage.setItem("ij.pane.thread.pm", "th_m");
    H.api.threads["th_m"] = {
      id: "th_m",
      messages: [
        { role: "user", content: "x" },
        { role: "assistant", content: "pinned thread" },
      ],
      setup: { provider: "lmstudio", model: "qwen-14b" },
    };
    render(<PaneChat paneId="pm" cwd={CWD} />);
    await waitFor(() =>
      expect(screen.getByText("pinned thread")).toBeInTheDocument(),
    );
    fireEvent.change(screen.getByLabelText("Engine"), {
      target: { value: "claude-cli" },
    });
    await typeAndSend("switch it up");
    await waitFor(() => expect(S.stream.bodies.length).toBe(1));
    expect(S.stream.bodies[0].provider).toBe("claude-cli");
    // qwen-14b belongs to lmstudio — it must not ride the new provider.
    expect("model" in S.stream.bodies[0]).toBe(false);
    await waitFor(() => expect(H.api.puts.length).toBeGreaterThanOrEqual(1));
    const last = H.api.puts[H.api.puts.length - 1];
    const setup = last.body.setup as Record<string, unknown>;
    expect(setup.provider).toBe("claude-cli");
    expect(setup.model).toBe("");
  });
});

describe("save-time setup refresh (BC1 D3)", () => {
  it("a setup changed in /chat between mount and save SURVIVES the pane's save", async () => {
    window.localStorage.setItem("ij.pane.thread.ps", "th_s");
    H.api.threads["th_s"] = {
      id: "th_s",
      messages: [
        { role: "user", content: "x" },
        { role: "assistant", content: "shared thread" },
      ],
      setup: { tools: ["shell"], provider: "", model: "" },
    };
    render(<PaneChat paneId="ps" cwd={CWD} />);
    await waitFor(() =>
      expect(screen.getByText("shared thread")).toBeInTheDocument(),
    );
    // THE REVIEWER'S FLOW: while the pane sits open, the user changes this
    // thread's setup in /chat — different tools, a skill, a posture, a pin.
    (H.api.threads["th_s"] as Record<string, unknown>).setup = {
      tools: ["web_search"],
      skill: "review",
      approval_mode: "always_ask",
      provider: "lmstudio",
      model: "qwen-14b",
    };
    await typeAndSend("go");
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    const setup = H.api.puts[1].body.setup as Record<string, unknown>;
    // The FOREIGN change survives — mount-time state is not resurrected over
    // it ("shell" is gone because /chat disarmed it; the pane made no grant).
    expect(setup.tools).toEqual(["web_search"]);
    expect(setup.skill).toBe("review");
    expect(setup.approval_mode).toBe("always_ask");
    // The untouched picker ADOPTS the thread's new pick too.
    expect(setup.provider).toBe("lmstudio");
    expect(setup.model).toBe("qwen-14b");
    // The pane still overwrites the one key it owns.
    expect(setup.workspace_dir).toBe(CWD);
  });
});

describe("v1.339.0: a pane's chat turn outlives a reload", () => {
  it("the question is saved as it is sent, and the turn is NAMED and tied to the conversation", async () => {
    window.localStorage.setItem("ij.pane.thread.p1", "th_9");
    H.api.threads["th_9"] = {
      id: "th_9",
      messages: [
        { role: "user", content: "earlier" },
        { role: "assistant", content: "before" },
      ],
      setup: {},
    };
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await screen.findByText("before");
    await typeAndSend("build it");
    await waitFor(() => expect(H.api.puts.length).toBe(2)); // v1.339.0: the question, then the reply
    // The FIRST save carries the question alone — a reload mid-turn keeps it.
    const first = H.api.puts[0].body.messages as Record<string, unknown>[];
    expect(first[first.length - 1]).toMatchObject({ role: "user", content: "build it" });
    expect(String(S.stream.bodies[0].turn_id)).toMatch(/^chat-/);
    expect(S.stream.bodies[0].thread_id).toBe("th_9");
    expect(S.stream.opts[0]).toEqual({});
  });

  it("a NEW conversation's turn is linked to it once its first save names it", async () => {
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await typeAndSend("first words");
    await waitFor(() => {
      const link = H.api.posts.find((p) => /^\/chat\/turns\/.+\/thread$/.test(p.path));
      expect(link?.body).toEqual({ thread_id: "th_1" });
      expect(link?.path).toBe(
        `/chat/turns/${encodeURIComponent(String(S.stream.bodies[0].turn_id))}/thread`,
      );
    });
  });

  it("reopened on an unanswered question, the pane FOLLOWS the turn that answers it", async () => {
    window.localStorage.setItem("ij.pane.thread.p1", "th_9");
    const asked = new Date(Date.now() - 5_000).toISOString();
    H.api.threads["th_9"] = {
      id: "th_9",
      messages: [{ role: "user", content: "still working?", at: asked }],
      setup: {},
    };
    H.api.turns["th_9"] = [
      { turn_id: "chat-live-1", status: "running", running: true, started_at: asked },
    ];
    S.stream.result = { reply: "Done while you were away." };
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await screen.findByText("Done while you were away.");
    expect(S.stream.opts[0]).toEqual({ rejoin: "chat-live-1" });
    await waitFor(() => expect(H.api.puts.length).toBe(1));
    const saved = H.api.puts[0].body.messages as Record<string, unknown>[];
    expect(saved.map((m) => m.role)).toEqual(["user", "assistant"]);
  });

  it("a turn that started BEFORE the question does not answer it (nothing is followed)", async () => {
    window.localStorage.setItem("ij.pane.thread.p1", "th_9");
    H.api.threads["th_9"] = {
      id: "th_9",
      messages: [{ role: "user", content: "new question", at: new Date().toISOString() }],
      setup: {},
    };
    H.api.turns["th_9"] = [
      { turn_id: "chat-old", status: "done", started_at: new Date(Date.now() - 3_600_000).toISOString() },
    ];
    render(<PaneChat paneId="p1" cwd={CWD} />);
    await screen.findByText("new question");
    await waitFor(() => expect(H.api.gets.some((g) => g.startsWith("/chat/turns?"))).toBe(true));
    expect(S.stream.bodies.length).toBe(0);
  });
});

describe("runnableBlocks (pure, BC2)", () => {
  it("detects every tagged shell language, case-insensitively", () => {
    for (const lang of ["sh", "bash", "shell", "powershell", "ps1", "cmd", "bat", "BASH"]) {
      const md = `Run:\n\`\`\`${lang}\nnpm test\n\`\`\`\n`;
      expect(runnableBlocks(md)).toEqual([
        { lang: lang.toLowerCase(), code: "npm test" },
      ]);
    }
  });

  it("EXCLUDES language-less fences and non-shell languages — no guessing", () => {
    // A bare fence is how models paste terminal OUTPUT, logs and diffs; a
    // guessed Run button would type that text into a REAL PTY.
    expect(runnableBlocks("```\nnpm test\n```")).toEqual([]);
    expect(runnableBlocks("```python\nprint(1)\n```")).toEqual([]);
    expect(runnableBlocks("```json\n{}\n```")).toEqual([]);
    expect(runnableBlocks("no fences at all")).toEqual([]);
  });

  it("keeps multi-line code VERBATIM and reads only the info string's first token", () => {
    const md = "```bash title=deploy\ncd app\nnpm run build   # keep  spaces\n```";
    expect(runnableBlocks(md)).toEqual([
      { lang: "bash", code: "cd app\nnpm run build   # keep  spaces" },
    ]);
  });

  it("an UNCLOSED fence and an empty block yield nothing", () => {
    expect(runnableBlocks("```bash\nnpm test")).toEqual([]);
    expect(runnableBlocks("```bash\n\n```")).toEqual([]);
  });

  it("finds multiple blocks and skips the non-shell ones between them", () => {
    const md =
      "```sh\nfirst\n```\ntext\n```python\nx=1\n```\n```powershell\nSecond-Cmd\n```";
    expect(runnableBlocks(md)).toEqual([
      { lang: "sh", code: "first" },
      { lang: "powershell", code: "Second-Cmd" },
    ]);
  });

  it("pathIsUnder: boundary + case-insensitive (win32)", () => {
    expect(pathIsUnder("C:\\work\\demo\\out.md", "c:\\WORK\\demo")).toBe(true);
    expect(pathIsUnder("C:\\workshop\\x", "C:\\work")).toBe(false);
    expect(pathIsUnder("D:\\other\\f.txt", "C:\\work")).toBe(false);
  });
});

describe("Run in terminal (BC2)", () => {
  const REPLY =
    "Build it:\n```bash\nnpm run build\npnpm test\n```\nand this is just code:\n```python\nprint(1)\n```";

  function seedThread(paneId: string, content = REPLY) {
    window.localStorage.setItem(`ij.pane.thread.${paneId}`, "th_run");
    H.api.threads["th_run"] = {
      id: "th_run",
      messages: [
        { role: "user", content: "build it" },
        { role: "assistant", content },
      ],
    };
  }

  it("shell fences get a button; the code is handed over VERBATIM; python does not", async () => {
    seedThread("pr");
    const onRunCommand = vi.fn(() => true);
    render(<PaneChat paneId="pr" cwd={CWD} onRunCommand={onRunCommand} />);
    const btns = await screen.findAllByRole("button", {
      name: /run in terminal/i,
    });
    expect(btns.length).toBe(1); // the python fence gets nothing
    fireEvent.click(btns[0]);
    expect(onRunCommand).toHaveBeenCalledWith("npm run build\npnpm test");
    // The write landed — no note.
    expect(screen.queryByText(/terminal not connected/i)).not.toBeInTheDocument();
  });

  it("a false return renders the honest note instead of pretending it ran", async () => {
    seedThread("pf");
    const onRunCommand = vi.fn(() => false);
    render(<PaneChat paneId="pf" cwd={CWD} onRunCommand={onRunCommand} />);
    fireEvent.click(
      await screen.findByRole("button", { name: /run in terminal/i }),
    );
    expect(
      await screen.findByText(/terminal not connected/i),
    ).toBeInTheDocument();
  });

  it("no onRunCommand prop = no Run buttons at all", async () => {
    seedThread("pn");
    render(<PaneChat paneId="pn" cwd={CWD} />);
    // The user bubble's exact text — the assistant reply also contains the
    // phrase, so a regex would match two nodes.
    await waitFor(() => expect(screen.getByText("build it")).toBeInTheDocument());
    expect(
      screen.queryByRole("button", { name: /run in terminal/i }),
    ).not.toBeInTheDocument();
  });
});

describe("a reply's files: listed once, opened and undone from the receipt (BC2; v1.353.0 G51)", () => {
  // v1.353.0 (G51): the pane's own changed-file cards were the THIRD list of
  // the same files (the changes line, the cards, the receipt). They are gone
  // on purpose; the receipt — the chat page's, word for word — carries Open
  // and Undo, and the pane's honest confirm still decides every Undo. These
  // tests moved from the cards to the receipt with the same promises.
  const DOC = "C:\\work\\demo\\notes\\out.md";

  function seedFileThread(paneId: string, docs: string[] = [DOC]) {
    window.localStorage.setItem(`ij.pane.thread.${paneId}`, "th_f");
    H.api.threads["th_f"] = {
      id: "th_f",
      messages: [
        { role: "user", content: "write it" },
        { role: "assistant", content: "Wrote the file.", documents: docs },
      ],
    };
  }

  /** Open the (only, or the n-th) reply's receipt. */
  async function openReceipt(n = 0) {
    await waitFor(() => expect(screen.getAllByTestId("turn-receipt").length).toBeGreaterThan(n));
    fireEvent.click(screen.getAllByTestId("turn-receipt")[n]);
    return screen.findByTestId("turn-receipt-detail");
  }

  let confirmSpy: ReturnType<typeof answerPageQuestions>;
  beforeEach(() => {
    confirmSpy = answerPageQuestions("pane-undo-confirm", true);
  });
  afterEach(() => confirmSpy.stop());

  it("no pane file cards; the receipt counts the file once and Open posts the full path", async () => {
    seedFileThread("pc");
    render(<PaneChat paneId="pc" cwd={CWD} />);
    await waitFor(() => expect(screen.getByTestId("turn-receipt")).toHaveTextContent("1 file"));
    expect(screen.queryByTestId("pane-file-card")).not.toBeInTheDocument();
    const detail = await openReceipt();
    const doc = within(detail).getByTestId("turn-doc");
    expect(doc).toHaveTextContent("out.md");
    expect(doc).toHaveAttribute("title", DOC);
    fireEvent.click(doc);
    await waitFor(() =>
      expect(
        H.api.posts.some((p) => p.path === "/documents/open" && p.body.path === DOC),
      ).toBe(true),
    );
  });

  it("Undo joins the NEWEST journal row, the confirm says so honestly, POSTs that id; then it is spent", async () => {
    seedFileThread("pu");
    // Newest first (the route's order): tool_new must win over tool_old.
    H.api.undoRows = [
      { action_id: "tool_new", kind: "file_write", undoable: true, path: "notes/out.md", workspace: "C:\\work\\demo" },
      { action_id: "tool_old", kind: "file_write", undoable: true, path: "notes/out.md", workspace: "C:\\work\\demo" },
    ];
    render(<PaneChat paneId="pu" cwd={CWD} />);
    await openReceipt();
    // BC2 defect 3: the join is newest-per-path over the SHARED session-
    // "chat" journal, so the reverted write may be another surface's — the
    // confirm must say "newest write", never "this message's".
    const undo = await screen.findByRole("button", { name: /undo the write to out\.md/i });
    fireEvent.click(undo);
    await waitFor(() => {
      const posts = H.api.posts.filter((p) => p.path.startsWith("/undo/"));
      expect(posts.length).toBe(1);
      expect(posts[0].path).toBe("/undo/tool_new");
    });
    expect(confirmSpy).toHaveBeenCalledTimes(1);
    const prompt = String(confirmSpy.mock.calls[0][0]);
    expect(prompt).toContain("out.md");
    expect(prompt).toContain("NEWEST write");
    expect(prompt).toContain("terminals and Chat share one journal");
    // Remembered by action id: the press is spent even after the refetch.
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /undo the write to out\.md/i })).toBeDisabled(),
    );
  });

  it("the since-changed guard's refusal renders VERBATIM and the button stays usable", async () => {
    seedFileThread("pg");
    H.api.undoRows = [
      { action_id: "tool_1", kind: "file_write", undoable: true, path: "notes/out.md", workspace: "C:\\work\\demo" },
    ];
    H.api.undoFail = {
      detail: "out.md changed since this write — refusing to clobber the newer content",
      status: 409,
    };
    render(<PaneChat paneId="pg" cwd={CWD} />);
    await openReceipt();
    fireEvent.click(await screen.findByRole("button", { name: /undo the write to out\.md/i }));
    // The daemon's own words, where the user clicked.
    expect(
      await screen.findByText(/out\.md changed since this write — refusing to clobber the newer content/i),
    ).toBeInTheDocument();
    // A refused undo did not happen — the affordance must not die.
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /undo the write to out\.md/i })).toBeEnabled(),
    );
  });

  it("no matching journal row = NO undo affordance (never a guess); Open still offered", async () => {
    seedFileThread("pz");
    H.api.undoRows = []; // nothing joinable
    render(<PaneChat paneId="pz" cwd={CWD} />);
    const detail = await openReceipt();
    await waitFor(() => expect(H.api.gets).toContain("/undo?session_id=chat"));
    expect(within(detail).getByTestId("turn-doc")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /undo the write to/i })).not.toBeInTheDocument();
  });

  it("a path OUTSIDE the pane cwd still renders — the receipt is truth, full path kept", async () => {
    seedFileThread("po", ["D:\\elsewhere\\gen.txt"]);
    render(<PaneChat paneId="po" cwd={CWD} />);
    const detail = await openReceipt();
    const doc = within(detail).getByTestId("turn-doc");
    expect(doc).toHaveTextContent("gen.txt");
    expect(doc).toHaveAttribute("title", "D:\\elsewhere\\gen.txt");
  });

  it("a file re-written by a LATER reply: the older reply's Undo confirm says so, the newest's does not", async () => {
    // The detectable half of the shared-journal hazard: a later assistant
    // message in THIS thread lists the same path, so the newest journal row
    // cannot be the older message's write.
    window.localStorage.setItem("ij.pane.thread.pn2", "th_n2");
    H.api.threads["th_n2"] = {
      id: "th_n2",
      messages: [
        { role: "user", content: "write it" },
        { role: "assistant", content: "First write.", documents: [DOC] },
        { role: "user", content: "again" },
        { role: "assistant", content: "Second write.", documents: [DOC] },
      ],
    };
    H.api.undoRows = [
      { action_id: "tool_2", kind: "file_write", undoable: true, path: "notes/out.md", workspace: "C:\\work\\demo" },
    ];
    confirmSpy.mockReturnValue(false); // read the words, undo nothing
    render(<PaneChat paneId="pn2" cwd={CWD} />);
    // The older reply's receipt.
    await openReceipt(0);
    fireEvent.click(await screen.findByRole("button", { name: /undo the write to out\.md/i }));
    await waitFor(() => expect(confirmSpy).toHaveBeenCalledTimes(1));
    expect(String(confirmSpy.mock.calls[0][0])).toMatch(
      /A later reply in this conversation wrote out\.md again/,
    );
    // Close it, open the newest reply's receipt: no such note.
    fireEvent.click(screen.getAllByTestId("turn-receipt")[0]);
    await waitFor(() => expect(screen.queryByTestId("turn-receipt-detail")).not.toBeInTheDocument());
    await openReceipt(1);
    fireEvent.click(await screen.findByRole("button", { name: /undo the write to out\.md/i }));
    await waitFor(() => expect(confirmSpy).toHaveBeenCalledTimes(2));
    expect(String(confirmSpy.mock.calls[1][0])).not.toMatch(/A later reply/);
    // Declined twice: nothing was undone.
    expect(H.api.posts.some((p) => p.path.startsWith("/undo/"))).toBe(false);
  });

  it("the UNDETECTABLE half (cross-surface newer writes) is documented in-code (source-pinned)", () => {
    // Rows carry created_at but no thread/message attribution, and wire
    // messages carry no timestamps — so a newer write from the big page or
    // another pane cannot be flagged. The wording ("Undo newest write") is
    // the fix; this pin keeps the reasoning from being cleaned away.
    const src = readFileSync(
      join(process.cwd(), "components", "terminal", "PaneChat.tsx"),
      "utf8",
    );
    expect(src).toContain("CROSS-SURFACE half is NOT detectable");
    expect(src).toContain("no thread/message attribution");
    expect(src).toMatch(/Undo newest write/);
  });
});

describe("engineOptions (pure)", () => {
  it("filters to available, labels the login CLIs, dedupes", () => {
    expect(
      engineOptions([
        { provider: "claude-cli", available: true, class: "cli" },
        { provider: "claude-cli", available: true, class: "cli" },
        { provider: "codex-cli", available: true, class: "cli" },
        { provider: "openai", available: false, class: "api" },
      ]),
    ).toEqual([
      { id: "claude-cli", label: "Claude (your login)" },
      { id: "codex-cli", label: "Codex (your login)" },
    ]);
    expect(engineOptions(undefined)).toEqual([]);
  });
});
