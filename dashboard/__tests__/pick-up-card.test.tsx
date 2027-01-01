/**
 * Next leaps 04-a (build-out plan R2.1, idea 04 "Pick up where you left off"):
 * the card when you open a folder.
 *
 * Pinned here:
 *  - lib/pickUp: the answer decoded (nothing on record = no card), the day
 *    words, the cross kept in this browser until new work is on record,
 *    under a digest that holds no folder's path, and cleared for a folder
 *    the Memory page forgets;
 *  - the card: the full card (Last time, Done, Decided, Still open, one main
 *    press, Continue) only when the daemon says `full` (D-04.4), else one
 *    quiet "Last here: 12 Mar" line that opens it; read ONCE per folder;
 *    Continue sent once however often it is pressed; a failed read says so
 *    in words with Try again; on all three surfaces it steps aside while the
 *    box holds words or a file (one still going up included);
 *  - mounted on all three surfaces: a NEW chat (the real chat page: a folder
 *    pick shows it, Continue sends the fixed sentence as the chat's one
 *    message, a chat being opened neither reads nor shows it, even while its
 *    read is still out), a new Chat › Code session (HarnessStartComposer) and
 *    a new Build › Code session (StartComposer: Continue starts the session
 *    with the fixed sentence alone, and the card says on screen that the
 *    coding tool is told only that, not what the card lists);
 *  - what Continue starts is named after the work it continues
 *    ("<title> (continued)"), never after the fixed sentence.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  class FakeStreamError extends FakeApiError {
    committed = false;
    offline = false;
    partial = "";
  }
  return {
    FakeApiError,
    FakeStreamError,
    api: {
      gets: [] as string[],
      posts: [] as { path: string; body: Record<string, unknown> }[],
      puts: [] as { path: string; body: Record<string, unknown> }[],
      getResponses: {} as Record<string, unknown>,
      postResponses: {} as Record<string, unknown>,
    },
    stream: { bodies: [] as Record<string, unknown>[] },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  flattenDetail: (d: unknown) => String(d),
  get: async (path: string) => {
    H.api.gets.push(path);
    if (path.startsWith("/fs/list")) return { path: "", entries: [] };
    if (path === "/fs/drives") return { drives: [{ path: "C:\\", label: "C:" }] };
    const r = H.api.getResponses[path];
    if (typeof r === "function") return (r as () => unknown)();
    if (r instanceof Error) throw r;
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 404);
    return r;
  },
  post: async (path: string, body: Record<string, unknown>) => {
    H.api.posts.push({ path, body });
    const r = H.api.postResponses[path];
    if (r instanceof Error) throw r;
    if (typeof r === "function") return (r as (b: Record<string, unknown>) => unknown)(body);
    return r ?? {};
  },
  put: async (path: string, body: Record<string, unknown>) => {
    H.api.puts.push({ path, body });
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t1", title: "t" };
  },
  patch: async () => ({}),
  del: async () => ({}),
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: H.FakeStreamError,
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  streamSSE: async function* () {},
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    run: async (body: Record<string, unknown>, onDelta: (d: string, f: string) => void) => {
      H.stream.bodies.push(body);
      await new Promise<void>((r) => setTimeout(r, 0));
      onDelta("done", "done");
      return { reply: "done" };
    },
    abort: () => {},
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));
vi.mock("@/lib/useRunStream", () => ({
  useRunStream: () => ({ text: "", tools: [], phase: null, active: false, start: () => {}, stop: () => {} }),
}));
vi.mock("@/lib/useDictation", () => ({
  useDictation: () => ({
    supported: false, reason: null, engine: null, listening: false, processing: false,
    transcript: "", interim: "", error: null, start: () => {}, stop: () => {}, reset: () => {},
  }),
}));
vi.mock("@/lib/useTTS", () => ({
  useTTS: () => ({
    supported: false, enabled: false, speaking: false, enable: () => {}, disable: () => {},
    toggle: () => {}, speak: () => {}, resetStream: () => {}, speakMore: () => {}, cancel: () => {},
  }),
}));
vi.mock("@/lib/useProviderHealth", () => ({
  useProviderHealth: () => ({ byProvider: {}, defaultProvider: "", loading: false, stale: false, refresh: () => {} }),
}));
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
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => <div data-testid="tree" /> }));

import ChatPage from "@/app/chat/page";
import { HarnessStartComposer, startCreateBody, type StartRequest } from "@/components/harness/HarnessStartComposer";
import { StartComposer } from "@/components/buildCode/StartComposer";
import { PickUpCard } from "@/components/work/PickUpCard";
import { decodeCodingTools } from "@/lib/buildApp";
import {
  COMPARE_SENTENCE,
  CONTINUE_ASK_MS,
  CONTINUE_SENTENCE,
  PICK_UP_COMPARE,
  aYearAgoWords,
  lastTimeYouDidThis,
  monthWords,
  PICK_ITEM_SENTENCE,
  PICK_UP_DIFFERENT_WORK,
  PICK_UP_IN_PROJECT,
  PICK_UP_NOTHING_TO_CONTINUE,
  PICK_UP_TOOL_NOTE,
  askContinueIn,
  askMatches,
  folderNoteKey,
  takeContinueAsk,
  afterAnswer,
  continuedItemTitle,
  continuedTitle,
  openItemClosePath,
  openItemReopenPath,
  dayWords,
  decodePickUp,
  forgetPickUpNote,
  hideFor,
  isHidden,
  pickUpPath,
  type PickUp,
} from "@/lib/pickUp";
import { WorkByFolder } from "@/components/memory/WorkByFolder";
import { FORGET_CONFIRM, WORK_FOLDERS_PATH, WORK_FORGET_PATH, workEntriesPath } from "@/lib/workRecord";
import { builtinStepWords, stepCounts, stepPhrase, stepPhraseText } from "@/lib/stepWords";
import { CLOUD_ASK_TITLE } from "@/lib/localOnly";
import { toolStepLine } from "@/lib/runWords";
import { eventHeadline, rowHeadline } from "@/lib/eventWords";

const BOOKS = "C:\\Work\\Books";
const LEDGERS = "C:\\Work\\Ledgers";

const NOW = Date.parse("2026-11-20T15:00:00Z");
const THIS_YEAR = new Date().getFullYear();
const SAME_YEAR_AT = `${THIS_YEAR}-11-18T10:00:00+00:00`;
const NEXT_DAY_AT = `${THIS_YEAR}-11-19T10:00:00+00:00`;
/** An open item's id, as the daemon makes them. */
const ITEM = "open_0123456789ab";

function answer(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    folder: BOOKS,
    name: "Books",
    client: null,
    last: {
      id: "chat:t1",
      kind: "chat",
      title: "Reconcile March bank statement",
      tool: "",
      at: SAME_YEAR_AT,
      link: "/chat?thread=t1",
      outcome: "",
    },
    done: ["Wrote recon_march.xlsx"],
    decided: [
      { text: "Use the bank's dates", entry_id: "chat:t1", title: "Reconcile March", link: "/chat?thread=t1", at: SAME_YEAR_AT },
    ],
    open: [
      {
        id: ITEM,
        text: "Two cheques are still unmatched",
        entry_id: "chat:t1",
        title: "Reconcile March",
        link: "/chat?thread=t1",
        at: SAME_YEAR_AT,
        maybe_done: null,
      },
    ],
    closed_lately: [],
    pieces: 1,
    recap_pending: false,
    full: true,
    words: "Last time (Nov 18, 2026): Reconcile March bank statement. 1 still open.",
    ...over,
  };
}

/** The name the chat or session Continue starts is given (the card's last
 *  piece of work, then "(continued)"). */
const CONTINUED = "Reconcile March bank statement (continued)";

beforeEach(() => {
  H.api.gets.length = 0;
  H.api.posts.length = 0;
  H.api.puts.length = 0;
  H.stream.bodies.length = 0;
  for (const k of Object.keys(H.api.postResponses)) delete H.api.postResponses[k];
  H.api.getResponses = {
    "/models": { models: [] },
    "/chat/personas": { personas: [] },
    "/chat/threads": { threads: [] },
    "/settings": { settings: {} },
    "/projects": { projects: [] },
    "/agents/mentionable": { agents: [] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": { actions: [] },
    "/chat/approvals/pending": { approvals: [] },
  };
  H.api.postResponses["/documents/folder-check"] = { problem: null, checked: true };
  window.history.replaceState({}, "", "/chat");
  window.localStorage.clear();
  window.sessionStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
  vi.clearAllMocks();
});

const pickUpReads = () => H.api.gets.filter((p) => p.startsWith("/work-record/pick-up"));

/* ------------------------------------------------------------ lib/pickUp */

describe("the answer, the day and the cross", () => {
  it("decodes the card and answers null when the folder has no earlier work", () => {
    const p = decodePickUp(answer()) as PickUp;
    expect(p.last.title).toBe("Reconcile March bank statement");
    expect(p.last.link).toBe("/chat?thread=t1");
    expect(p.done).toEqual(["Wrote recon_march.xlsx"]);
    expect(p.decided.map((d) => d.text)).toEqual(["Use the bank's dates"]);
    expect(p.open[0].entryId).toBe("chat:t1");
    expect(p.full).toBe(true);
    expect(decodePickUp(answer({ last: null, pieces: 0, full: false }))).toBeNull();
    expect(decodePickUp(null)).toBeNull();
    // A link that leaves the app is dropped, never followed.
    expect((decodePickUp(answer({ last: { id: "x", title: "t", link: "//evil.example" } })) as PickUp).last.link).toBe("");
  });

  it("asks for exactly the folder, and says when the new chat is Local only or a Chat › Code session", () => {
    expect(pickUpPath(BOOKS)).toBe("/work-record/pick-up?folder=C%3A%5CWork%5CBooks");
    expect(pickUpPath(BOOKS, true)).toBe("/work-record/pick-up?folder=C%3A%5CWork%5CBooks&local=true");
    expect(pickUpPath(BOOKS, false, true)).toBe("/work-record/pick-up?folder=C%3A%5CWork%5CBooks&chat_code=true");
  });

  it("says the day as the app does, with the year only when it is not this year", () => {
    expect(dayWords("2026-03-12T12:00:00+00:00", NOW)).toBe("12 Mar");
    expect(dayWords("2025-03-12T12:00:00+00:00", NOW)).toBe("12 Mar 2025");
    expect(dayWords(null, NOW)).toBe("");
  });

  it("the cross hides the card for that folder until new work is on record", () => {
    const p = decodePickUp(answer()) as PickUp;
    expect(isHidden(BOOKS, p)).toBe(false);
    hideFor(BOOKS, p);
    expect(isHidden(BOOKS, p)).toBe(true);
    expect(isHidden("c:/work/books/", p)).toBe(true); // the same folder, spelled another way
    expect(isHidden(LEDGERS, p)).toBe(false);
    const later = decodePickUp(answer({ last: { ...(answer().last as object), at: NEXT_DAY_AT } })) as PickUp;
    expect(isHidden(BOOKS, later)).toBe(false);
  });

  it("the cross's note keeps no folder's path or name, and forgetting the folder clears its note only", () => {
    const p = decodePickUp(answer()) as PickUp;
    hideFor(BOOKS, p);
    hideFor(LEDGERS, p);
    const raw = window.localStorage.getItem("ij_pick_up_hidden") ?? "";
    expect(Object.keys(JSON.parse(raw))).toHaveLength(2);
    for (const bit of ["work", "books", "ledgers", "\\", "/"]) expect(raw.toLowerCase()).not.toContain(bit);
    forgetPickUpNote("c:/work/books/"); // the same folder, spelled another way
    expect(isHidden(BOOKS, p)).toBe(false);
    expect(isHidden(LEDGERS, p)).toBe(true);
    expect(Object.keys(JSON.parse(window.localStorage.getItem("ij_pick_up_hidden") ?? "{}"))).toHaveLength(1);
  });

  it("names what Continue starts after the work it continues, never after the fixed sentence", () => {
    const named = (title: string, name = "Books") =>
      continuedTitle(decodePickUp(answer({ name, last: { ...(answer().last as object), title } })) as PickUp);
    expect(named("Reconcile March bank statement")).toBe(CONTINUED);
    // A chain of Continues keeps one mark.
    expect(named(CONTINUED)).toBe(CONTINUED);
    expect(named(`${CONTINUED} (continued)`)).toBe(CONTINUED);
    // A last piece named by the sentence itself (typed by the owner): the folder's name.
    expect(named(CONTINUE_SENTENCE)).toBe("Books (continued)");
    expect(named(CONTINUE_SENTENCE.toLowerCase(), "")).toBe("Earlier work (continued)");
    // As long as a chat's own name from its first message, at most.
    const long = named("x".repeat(120));
    expect(long).toBe(`${"x".repeat(47)}… (continued)`);
    expect(long.includes(CONTINUE_SENTENCE)).toBe(false);
  });
});

/* ------------------------------------------------------------ the card */

describe("the card", () => {
  it("the full card: Last time, Done, Decided, Still open and one Continue", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    const card = await screen.findByTestId("pick-up-card");
    expect(card.getAttribute("data-state")).toBe("full");
    expect(within(card).getByTestId("pick-up-last").textContent).toContain("Last time (18 Nov)");
    expect(within(card).getByRole("link", { name: "Reconcile March bank statement" }).getAttribute("href")).toBe(
      "/chat?thread=t1",
    );
    expect(within(card).getByTestId("pick-up-done").textContent).toContain("Wrote recon_march.xlsx");
    expect(within(card).getByTestId("pick-up-decided").textContent).toContain("Use the bank's dates");
    expect(within(card).getByTestId("pick-up-open").textContent).toContain("Still open");
    expect(within(card).getByTestId("pick-up-open").textContent).toContain("Two cheques are still unmatched");
    // One main press (G4): the cross, the item's quiet ⋯ menu, Continue.
    expect(within(card).getAllByRole("button").map((b) => b.textContent)).toEqual(["", "", "Continue"]);
    expect(within(card).getByTestId("pick-up-continue").getAttribute("title")).toContain(CONTINUE_SENTENCE);
  });

  it("D-04.4: otherwise one quiet line, Last here, that opens the card", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ full: false, open: [] });
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    const quiet = await screen.findByTestId("pick-up-quiet");
    expect(quiet.textContent).toBe("Last here: 18 Nov");
    expect(screen.queryByTestId("pick-up-continue")).toBeNull();
    fireEvent.click(quiet);
    expect(screen.getByTestId("pick-up-card").getAttribute("data-state")).toBe("full");
    expect(screen.getByTestId("pick-up-continue")).toBeTruthy();
  });

  it("a folder with no earlier work shows nothing", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ last: null, pieces: 0, done: [], decided: [], open: [], full: false });
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    await waitFor(() => expect(pickUpReads()).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
  });

  it("is read once per folder, never again for the same folder", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    H.api.getResponses[pickUpPath(LEDGERS)] = answer({ folder: LEDGERS });
    const { rerender } = render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    await screen.findByTestId("pick-up-card");
    rerender(<PickUpCard folder={BOOKS} onContinue={() => {}} hidden />);
    rerender(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    await act(async () => {});
    expect(pickUpReads()).toEqual([pickUpPath(BOOKS)]);
    rerender(<PickUpCard folder={LEDGERS} onContinue={() => {}} />);
    await waitFor(() => expect(pickUpReads()).toEqual([pickUpPath(BOOKS), pickUpPath(LEDGERS)]));
  });

  it("Continue is sent once, however often it is pressed while it goes", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    let release: () => void = () => {};
    const onContinue = vi.fn(() => new Promise<void>((r) => (release = r)));
    render(<PickUpCard folder={BOOKS} onContinue={onContinue} />);
    const press = await screen.findByTestId("pick-up-continue");
    fireEvent.click(press);
    fireEvent.click(press);
    fireEvent.click(press);
    expect(onContinue).toHaveBeenCalledTimes(1);
    await act(async () => release());
  });

  it("a failed read says so in words, and Try again reads again", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = new H.FakeApiError(
      "Your work record could not be read right now. Try again in a moment.",
      503,
    );
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    const failed = await screen.findByTestId("pick-up-failed");
    expect(failed.textContent).toBe("Earlier work in this folder couldn't load. Try again.");
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    expect(pickUpReads()).toHaveLength(2);
  });

  it("an Iron Jarvis that has no such read (404) shows nothing", async () => {
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    await waitFor(() => expect(pickUpReads()).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
  });

  it("the cross hides it for this folder", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    const { unmount } = render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    fireEvent.click(await screen.findByTestId("pick-up-hide"));
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    unmount();
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    await waitFor(() => expect(pickUpReads()).toHaveLength(2));
    await act(async () => {});
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
  });

  it("a recap waiting to be written again is said", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ done: [], decided: [], open: [], recap_pending: true });
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    expect((await screen.findByTestId("pick-up-pending")).textContent).toContain("written before the latest messages");
  });
});

/* ------------------------------------------------------------ a new chat */

type Bridge = { pickFolder: ReturnType<typeof vi.fn> };
function desktop(...answers: Array<{ path?: string; cancelled?: boolean }>): Bridge {
  const queue = [...answers];
  const pickFolder = vi.fn(async () => queue.shift() ?? { cancelled: true });
  (window as unknown as { ironjarvis?: unknown }).ironjarvis = { dialog: { pickFolder } };
  return { pickFolder };
}

async function box(): Promise<HTMLTextAreaElement> {
  return (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;
}

describe("a new chat", () => {
  it("a folder pick shows the card, and Continue sends the fixed sentence as the chat's one message", async () => {
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    const card = await screen.findByTestId("pick-up-card");
    expect(within(card).getByTestId("pick-up-open").textContent).toContain("Two cheques are still unmatched");
    const press = within(card).getByTestId("pick-up-continue");
    fireEvent.click(press);
    fireEvent.click(press);
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    const body = H.stream.bodies[0];
    expect(body.workspace_dir).toBe(BOOKS);
    const messages = body.messages as { role: string; content: string }[];
    const users = messages.filter((m) => m.role === "user");
    expect(users.map((m) => m.content)).toEqual([CONTINUE_SENTENCE]);
    // The conversation has started: the card is gone.
    await waitFor(() => expect(screen.queryByTestId("pick-up-card")).toBeNull());
    await act(async () => {});
    expect(H.stream.bodies).toHaveLength(1);
    // The chat is named after the work it continues, by its FIRST save only
    // (a later save never undoes a rename), never after the fixed sentence.
    await waitFor(() => expect(H.api.puts.filter((p) => p.path.startsWith("/chat/threads/")).length).toBeGreaterThan(1));
    const saves = H.api.puts.filter((p) => p.path.startsWith("/chat/threads/"));
    expect(saves[0].path).toBe("/chat/threads/new");
    expect(saves[0].body.title).toBe(CONTINUED);
    expect(saves.slice(1).every((p) => !("title" in p.body))).toBe(true);
  });

  it("a message typed in a new chat is named by the daemon as before (no title is sent)", async () => {
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    await screen.findByTestId("pick-up-card");
    const input = await box();
    fireEvent.change(input, { target: { value: "check the March figures" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(H.api.puts.some((p) => p.path === "/chat/threads/new")).toBe(true));
    expect(H.api.puts.every((p) => !("title" in p.body))).toBe(true);
  });

  it("steps aside while the box holds words", async () => {
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    await screen.findByTestId("pick-up-card");
    fireEvent.change(await box(), { target: { value: "something else" } });
    await waitFor(() => expect(screen.queryByTestId("pick-up-card")).toBeNull());
    fireEvent.change(await box(), { target: { value: "" } });
    expect(await screen.findByTestId("pick-up-card")).toBeTruthy();
  });

  it("steps aside while a file goes up (a send pressed then is queued, and would lose Continue's sentence)", async () => {
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    let uploaded: (v: unknown) => void = () => {};
    H.api.postResponses["/documents/upload"] = () => new Promise((r) => (uploaded = r));
    H.api.postResponses["/documents/workfolder"] = { path: BOOKS, created: false, files: [], note: "" };
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    await screen.findByTestId("pick-up-continue");
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(["abc"], "notes.txt", { type: "text/plain" })] } });
    await waitFor(() => expect(H.api.posts.some((x) => x.path === "/documents/upload")).toBe(true));
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    await act(async () => uploaded({ name: "notes.txt", path: "C:\\Work\\Books\\notes.txt" }));
    // The file is in the box (its chip shows), and the card is still aside.
    expect(await screen.findByText("notes.txt")).toBeTruthy();
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("a new chat in a project neither reads nor shows it (its turn is told the project's activity)", async () => {
    H.api.getResponses["/projects"] = {
      projects: [{ id: "p1", name: "Books project", root: BOOKS, root_exists: true }],
    };
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    window.history.replaceState({}, "", "/chat?project=p1");
    render(<ChatPage />);
    await waitFor(() => expect(screen.getByTestId("chat-hero-folder").getAttribute("data-folder")).toBe(BOOKS));
    await act(async () => {});
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    expect(pickUpReads()).toEqual([]);
  });

  // The reviewer's probe: the folder this browser remembers is already the
  // new-chat folder while a chat is being OPENED (no thread id, no messages
  // until its read answers). The card must neither read nor flash a live
  // Continue over the chat being opened: on a ?thread= link (the card's own
  // title link among them) and on the restore of the last open chat at start.
  it.each([
    ["a ?thread= link", () => window.history.replaceState({}, "", "/chat?thread=t9")],
    [
      "the restore of the last open chat",
      () => window.sessionStorage.setItem("ij_chat_open_thread", JSON.stringify({ id: "t9", project: null })),
    ],
  ])("a chat being opened (%s) neither reads nor shows it, before or after its read answers", async (_how, land) => {
    window.localStorage.setItem("ij_chat_workspace", BOOKS);
    let answerThread: () => void = () => {};
    const thread = new Promise<unknown>(
      (r) =>
        (answerThread = () =>
          r({
            id: "t9",
            title: "books",
            updated_at: "S1",
            messages: [
              { role: "user", content: "hi there" },
              { role: "assistant", content: "hello back" },
            ],
            setup: { workspace_dir: BOOKS },
          })),
    );
    H.api.getResponses["/chat/threads/t9"] = () => thread;
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    land();
    render(<ChatPage />);
    // The pane a new chat in Books would show: the hero, its folder chip on
    // Books, and the chat's read asked for (and not answered).
    await waitFor(() => expect(screen.getByTestId("chat-hero-folder").getAttribute("data-folder")).toBe(BOOKS));
    await waitFor(() => expect(H.api.gets).toContain("/chat/threads/t9"));
    await act(async () => {});
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    expect(pickUpReads()).toEqual([]);
    // The read answers: the chat is open, and still nothing was read for it.
    await act(async () => answerThread());
    expect(await screen.findByText("hello back")).toBeTruthy();
    await act(async () => {});
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    expect(pickUpReads()).toEqual([]);
  });

  it("a chat that could not be opened is a new chat again: its card shows", async () => {
    window.localStorage.setItem("ij_chat_workspace", BOOKS);
    window.sessionStorage.setItem("ij_chat_open_thread", JSON.stringify({ id: "gone", project: null }));
    H.api.getResponses["/chat/threads/gone"] = new H.FakeApiError("not found", 404);
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    expect(H.api.gets).toContain("/chat/threads/gone");
  });
});

/* ------------------------------------------------------------ the two start composers */

describe("a new Chat › Code session", () => {
  it("shows the card for its folder, and Continue starts the session with the fixed sentence once", async () => {
    // Asked as a Chat › Code session (the daemon answers no card for a folder
    // inside a project: that session's turns are told the project's activity).
    H.api.getResponses[pickUpPath(BOOKS, false, true)] = answer();
    const starts: StartRequest[] = [];
    let release: (v: string | null) => void = () => {};
    const onStart = vi.fn((req: StartRequest) => {
      starts.push(req);
      return new Promise<string | null>((r) => (release = r));
    });
    render(<HarnessStartComposer initialFolder={BOOKS} onStart={onStart} />);
    const press = await screen.findByTestId("pick-up-continue");
    fireEvent.click(press);
    fireEvent.click(press);
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    expect(starts[0].text).toBe(CONTINUE_SENTENCE);
    expect(starts[0].folder).toBe(BOOKS);
    // Named after the work it continues, at its create (a session with a
    // name is not named by its first message).
    expect(starts[0].title).toBe(CONTINUED);
    expect(startCreateBody(starts[0]).title).toBe(CONTINUED);
    await act(async () => release(null));
  });

  it("a session started from the box sends no name (its first message names it, as before)", async () => {
    H.api.getResponses[pickUpPath(BOOKS, false, true)] = answer();
    const onStart = vi.fn(async (_req: StartRequest) => null);
    render(<HarnessStartComposer initialFolder={BOOKS} onStart={onStart} />);
    await screen.findByTestId("pick-up-card");
    fireEvent.change(screen.getByTestId("harness-new-box"), { target: { value: "fix the import" } });
    fireEvent.keyDown(screen.getByTestId("harness-new-box"), { key: "Enter" });
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    expect(onStart.mock.calls[0][0].title).toBeUndefined();
    expect("title" in startCreateBody(onStart.mock.calls[0][0])).toBe(false);
  });

  it("asks as Local only when the session is, and steps aside while the box holds words", async () => {
    H.api.getResponses[pickUpPath(BOOKS, false, true)] = answer();
    H.api.getResponses[pickUpPath(BOOKS, true, true)] = answer();
    render(<HarnessStartComposer initialFolder={BOOKS} onStart={async () => null} />);
    await screen.findByTestId("pick-up-card");
    fireEvent.click(screen.getByTestId("harness-new-local-only"));
    await waitFor(() => expect(pickUpReads()).toContain(pickUpPath(BOOKS, true, true)));
    fireEvent.change(screen.getByTestId("harness-new-box"), { target: { value: "fix the import" } });
    await waitFor(() => expect(screen.queryByTestId("pick-up-card")).toBeNull());
  });

  it("steps aside while a file goes up and once it is in the box", async () => {
    H.api.getResponses[pickUpPath(BOOKS, false, true)] = answer();
    let uploaded: (v: unknown) => void = () => {};
    H.api.postResponses["/documents/upload"] = () => new Promise((r) => (uploaded = r));
    const onStart = vi.fn(async (_req: StartRequest) => null);
    render(<HarnessStartComposer initialFolder={BOOKS} onStart={onStart} />);
    await screen.findByTestId("pick-up-continue");
    fireEvent.change(screen.getByTestId("harness-attach-input"), {
      target: { files: [new File(["abc"], "notes.txt", { type: "text/plain" })] },
    });
    await waitFor(() => expect(H.api.posts.some((x) => x.path === "/documents/upload")).toBe(true));
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    await act(async () => uploaded({ name: "notes.txt", path: "C:\\Work\\Books\\notes.txt" }));
    expect(await screen.findByTestId("harness-attachment")).toBeTruthy();
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("no folder: no card and no read", async () => {
    render(<HarnessStartComposer onStart={async () => null} />);
    await screen.findByTestId("harness-new-box");
    await act(async () => {});
    expect(pickUpReads()).toEqual([]);
  });
});

const TOOLS = decodeCodingTools({
  harnesses: [
    {
      id: "codex",
      label: "Codex",
      installed: true,
      signed_in: true,
      modes: [{ id: "ask", label: "Ask first", dangerous: false }],
      hidden_modes: [],
      models: [{ id: "", label: "Codex's default" }],
      efforts: [],
      accounts: [],
    },
  ],
});

const MADE = {
  id: "s1",
  harness: "codex",
  folder: BOOKS,
  no_folder: false,
  work_root: "C:\\Users\\VR\\Documents\\Iron Jarvis",
  title: "",
  account: "",
  model: "",
  effort: "",
  mode: "ask",
  harness_session_id: "",
  created_at: "2026-10-30T09:00:00Z",
  updated_at: "2026-10-30T09:00:00Z",
  archived_at: null,
  last_error: "",
};

describe("a new Build › Code session", () => {
  it("shows the card for its folder, and Continue starts the session with the fixed sentence once", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    H.api.postResponses["/build/app/sessions"] = MADE;
    const onStarted = vi.fn();
    render(<StartComposer tools={TOOLS} toolsError={null} startFolder={BOOKS} onStarted={onStarted} />);
    await waitFor(() => expect(screen.getByTestId("code-start-tool").textContent).toContain("Codex"));
    const press = await screen.findByTestId("pick-up-continue");
    // The user's own coding tool is told only the sentence, never what the
    // card lists: the card SAYS so in those words, on screen beside Continue
    // (a hover is never seen on a phone), and the press's hover says it too.
    const card = screen.getByTestId("pick-up-card");
    expect(within(card).getByTestId("pick-up-tool-note").textContent).toBe(PICK_UP_TOOL_NOTE);
    expect(PICK_UP_TOOL_NOTE).toBe(
      `Your coding tool is not told what this card lists. Continue sends it only "${CONTINUE_SENTENCE}" and nothing else.`,
    );
    expect(press.getAttribute("title")).toBe(PICK_UP_TOOL_NOTE);
    fireEvent.click(press);
    fireEvent.click(press);
    await waitFor(() => expect(onStarted).toHaveBeenCalledTimes(1));
    // What the note says is what happens: the session starts with the
    // sentence alone (no card line, no file).
    expect(onStarted.mock.calls[0][1]).toBe(CONTINUE_SENTENCE);
    expect(onStarted.mock.calls[0][2]).toEqual([]);
    const creates = H.api.posts.filter((p) => p.path === "/build/app/sessions");
    expect(creates).toHaveLength(1);
    expect(creates[0].body.folder).toBe(BOOKS);
    // Named after the work it continues, never after the fixed sentence.
    expect(creates[0].body.title).toBe(CONTINUED);
  });

  it("steps aside while the box holds words or a file, one still going up included", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    let uploaded: (v: unknown) => void = () => {};
    H.api.postResponses["/documents/upload"] = () => new Promise((r) => (uploaded = r));
    render(<StartComposer tools={TOOLS} toolsError={null} startFolder={BOOKS} onStarted={() => {}} />);
    await screen.findByTestId("pick-up-continue");
    const box = screen.getByTestId("code-start-box");
    fireEvent.change(box, { target: { value: "fix the cart" } });
    await waitFor(() => expect(screen.queryByTestId("pick-up-card")).toBeNull());
    fireEvent.change(box, { target: { value: "" } });
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    // A file going up: aside at once (a Continue held for the upload would
    // start the session WITH that file)...
    fireEvent.change(screen.getByTestId("harness-attach-input"), {
      target: { files: [new File(["abc"], "notes.txt", { type: "text/plain" })] },
    });
    await waitFor(() => expect(H.api.posts.some((x) => x.path === "/documents/upload")).toBe(true));
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    // ...and still aside once it is in the box.
    await act(async () => uploaded({ name: "notes.txt", path: "C:\\Work\\Books\\notes.txt" }));
    expect(await screen.findByTestId("harness-attachment")).toBeTruthy();
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    expect(H.api.posts.filter((x) => x.path === "/build/app/sessions")).toEqual([]);
  });

  it("a new chat and a Chat › Code session say nothing about a coding tool", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    await screen.findByTestId("pick-up-continue");
    expect(screen.queryByTestId("pick-up-tool-note")).toBeNull();
  });
});

/* ------------------------------------------------------------ Forget this folder */

describe("Forget this folder on the Memory page", () => {
  it("clears that folder's cross note in this browser, and keeps every other folder's", async () => {
    const p = decodePickUp(answer()) as PickUp;
    hideFor(BOOKS, p);
    hideFor(LEDGERS, p);
    H.api.getResponses[WORK_FOLDERS_PATH] = {
      folders: [{ folder: BOOKS, name: "Books", count: 1, last_at: null, kinds: { chat: 1 } }],
      total: 1,
      building: false,
      forgotten: [],
    };
    H.api.getResponses[workEntriesPath(BOOKS)] = {
      folder: BOOKS,
      name: "Books",
      total: 1,
      entries: [
        {
          id: "chat:t1", kind: "chat", ref: "t1", title: "Reconcile March bank statement", tool: "", outcome: "",
          local_only: false, files: [], files_total: 0, note: "", updated_at: null, link: "/chat?thread=t1", recap: null,
        },
      ],
    };
    H.api.postResponses[WORK_FORGET_PATH] = { ok: true, removed: 1, folder: BOOKS };
    render(<WorkByFolder />);
    fireEvent.click(await screen.findByRole("button", { name: /Books/ }));
    await screen.findByText("Reconcile March bank statement");
    fireEvent.click(screen.getByTestId("work-forget"));
    expect(screen.getByTestId("work-forget").textContent).toContain(FORGET_CONFIRM);
    expect(isHidden(BOOKS, p)).toBe(true);
    await act(async () => {
      fireEvent.click(screen.getByTestId("work-forget"));
    });
    await waitFor(() => expect(H.api.posts.filter((x) => x.path === WORK_FORGET_PATH)).toHaveLength(1));
    await waitFor(() => expect(isHidden(BOOKS, p)).toBe(false));
    expect(isHidden(LEDGERS, p)).toBe(true);
  });
});

/* ------------------------------------------------ open items (next leaps 04-b) */

const ITEM2 = "open_0123456789cd";
const ITEM3 = "open_0123456789ef";

function item(id: string, text: string, over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id,
    text,
    entry_id: "chat:t0",
    title: "Bank work",
    link: "/chat?thread=t0",
    at: "2026-10-01T10:00:00+00:00",
    maybe_done: null,
    ...over,
  };
}

function closed(id: string, text: string, status: string, over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    ...item(id, text),
    status,
    how: status === "settled" ? "conversation" : "you",
    closed_at: "2026-11-19T10:00:00+00:00",
    ...over,
  };
}

describe("open items that stay until they are done (04-b)", () => {
  it("decodes every open item with its id and question, and the items closed lately", () => {
    const p = decodePickUp(
      answer({
        open: [
          item(ITEM, "Call the bank", { maybe_done: { entry_id: "chat:t2", title: "April close", link: "/chat?thread=t2" } }),
          item("not-an-id", "dropped: no id"),
        ],
        closed_lately: [closed(ITEM2, "Send the letter", "done"), closed(ITEM3, "x", "maybe")],
      }),
    ) as PickUp;
    expect(p.open.map((i) => i.id)).toEqual([ITEM]);
    expect(p.open[0].maybeDone).toEqual({ entryId: "chat:t2", title: "April close", link: "/chat?thread=t2" });
    expect(p.closedLately.map((i) => [i.id, i.status])).toEqual([[ITEM2, "done"]]);
    expect(openItemClosePath(ITEM)).toBe(`/work-record/open-items/${ITEM}/close`);
    expect(openItemReopenPath(ITEM)).toBe(`/work-record/open-items/${ITEM}/reopen`);
  });

  it("each item has ONE main press, Continue, and its menu holds Done and No longer needed", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    const onContinueItem = vi.fn();
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} onContinueItem={onContinueItem} />);
    const row = await screen.findByTestId(`pick-up-item-${ITEM}`);
    expect(within(row).getAllByRole("button").map((b) => b.textContent)).toEqual(["Continue", ""]);
    expect(within(row).getByTestId(`pick-up-item-continue-${ITEM}`).getAttribute("title")).toContain(PICK_ITEM_SENTENCE);
    expect(screen.queryByRole("menu")).toBeNull();
    const trigger = within(row).getByTestId(`pick-up-item-menu-${ITEM}`);
    trigger.focus();
    fireEvent.click(trigger);
    const menu = screen.getByRole("menu");
    expect(within(menu).getAllByRole("menuitem").map((b) => b.textContent)).toEqual(["Done", "No longer needed"]);
    // A real Escape: the focus is still on ⋯ after the press that opened it.
    expect(document.activeElement).toBe(trigger);
    fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    fireEvent.click(within(row).getByTestId(`pick-up-item-continue-${ITEM}`));
    expect(onContinueItem).toHaveBeenCalledTimes(1);
    expect(onContinueItem.mock.calls[0][1].id).toBe(ITEM);
  });

  it("an item's menu closes on a press outside it, and Escape from inside it puts the focus back on ⋯", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(
      <div>
        <button type="button" data-testid="outside">elsewhere</button>
        <PickUpCard folder={BOOKS} onContinue={() => {}} onContinueItem={() => {}} />
      </div>,
    );
    const trigger = await screen.findByTestId(`pick-up-item-menu-${ITEM}`);
    fireEvent.click(trigger);
    // A press inside the menu does not close it before its click lands.
    const done = screen.getByTestId(`pick-up-item-done-${ITEM}`);
    fireEvent.pointerDown(done);
    fireEvent.mouseDown(done);
    expect(screen.queryByRole("menu")).not.toBeNull();
    // A press anywhere else does.
    const outside = screen.getByTestId("outside");
    fireEvent.pointerDown(outside);
    fireEvent.mouseDown(outside);
    expect(screen.queryByRole("menu")).toBeNull();
    // Opened again, Escape with the focus on one of its entries.
    fireEvent.click(trigger);
    const drop = screen.getByTestId(`pick-up-item-drop-${ITEM}`);
    drop.focus();
    fireEvent.keyDown(drop, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(H.api.posts).toEqual([]);
  });

  it("an item's menu, once open, scrolls just enough to be seen (a row at a phone's bottom edge)", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    fireEvent.click(await screen.findByTestId(`pick-up-item-menu-${ITEM}`));
    const menu = screen.getByTestId(`pick-up-item-menu-list-${ITEM}`);
    const scrolled = (Element.prototype.scrollIntoView as unknown as ReturnType<typeof vi.fn>).mock.contexts;
    expect(scrolled).toContain(menu);
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledWith({ block: "nearest" });
  });

  it("a second press on an item's Continue while the first is being sent does nothing", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    let release: () => void = () => {};
    const onContinueItem = vi.fn(() => new Promise<void>((r) => (release = r)));
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} onContinueItem={onContinueItem} />);
    const press = await screen.findByTestId(`pick-up-item-continue-${ITEM}`);
    fireEvent.click(press);
    fireEvent.click(press);
    expect(onContinueItem).toHaveBeenCalledTimes(1);
    await act(async () => release());
    await waitFor(() => expect(press.hasAttribute("disabled")).toBe(false));
  });

  it("a host that cannot say which item shows no item Continue, only the menu", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    const row = await screen.findByTestId(`pick-up-item-${ITEM}`);
    expect(within(row).queryByTestId(`pick-up-item-continue-${ITEM}`)).toBeNull();
    expect(within(row).getByTestId(`pick-up-item-menu-${ITEM}`)).toBeTruthy();
  });

  it("Done moves the item to Closed lately, which starts folded, and Reopen in its menu puts it back", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    H.api.postResponses[openItemClosePath(ITEM)] = {
      ok: true,
      item: { id: ITEM, status: "done", how: "you", closed_at: "2026-11-20T10:00:00+00:00" },
    };
    H.api.postResponses[openItemReopenPath(ITEM)] = { ok: true, item: { id: ITEM, status: "open", how: "", closed_at: null } };
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    fireEvent.click(await screen.findByTestId(`pick-up-item-menu-${ITEM}`));
    fireEvent.click(screen.getByTestId(`pick-up-item-done-${ITEM}`));
    await waitFor(() => expect(screen.queryByTestId(`pick-up-item-${ITEM}`)).toBeNull());
    expect(H.api.posts.filter((x) => x.path === openItemClosePath(ITEM)).map((x) => x.body)).toEqual([{ how: "done" }]);
    // Folded: the count only, nothing listed until it is opened.
    const toggle = screen.getByTestId("pick-up-closed-toggle");
    expect(toggle.textContent).toBe("Closed lately (1)");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByTestId(`pick-up-closed-${ITEM}`)).toBeNull();
    fireEvent.click(toggle);
    const shut = screen.getByTestId(`pick-up-closed-${ITEM}`);
    expect(shut.textContent).toContain("Two cheques are still unmatched · Done");
    fireEvent.click(within(shut).getByTestId(`pick-up-item-menu-${ITEM}`));
    expect(within(screen.getByRole("menu")).getAllByRole("menuitem").map((b) => b.textContent)).toEqual(["Reopen"]);
    fireEvent.click(screen.getByTestId(`pick-up-item-reopen-${ITEM}`));
    expect(await screen.findByTestId(`pick-up-item-${ITEM}`)).toBeTruthy();
    expect(screen.queryByTestId("pick-up-closed")).toBeNull();
  });

  it("No longer needed is its own answer, and a closed list from Iron Jarvis starts folded", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ closed_lately: [closed(ITEM3, "Old item", "settled")] });
    H.api.postResponses[openItemClosePath(ITEM)] = { ok: true, item: { id: ITEM, status: "dropped", how: "you", closed_at: null } };
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    expect((await screen.findByTestId("pick-up-closed-toggle")).getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(screen.getByTestId(`pick-up-item-menu-${ITEM}`));
    fireEvent.click(screen.getByTestId(`pick-up-item-drop-${ITEM}`));
    await waitFor(() => expect(screen.getByTestId("pick-up-closed-toggle").textContent).toBe("Closed lately (2)"));
    expect(H.api.posts.map((x) => x.body)).toContainEqual({ how: "dropped" });
    fireEvent.click(screen.getByTestId("pick-up-closed-toggle"));
    expect(screen.getByTestId(`pick-up-closed-${ITEM}`).textContent).toContain("No longer needed");
    expect(screen.getByTestId(`pick-up-closed-${ITEM3}`).textContent).toContain("Settled in the work it came from");
  });

  it("D-04.3: where later work may have done it, the card ASKS, and Not yet only takes the question away", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer({
      open: [item(ITEM, "Send recon_march.xlsx to Ann", { maybe_done: { entry_id: "chat:t2", title: "April close", link: "" } })],
    });
    H.api.postResponses[openItemReopenPath(ITEM)] = { ok: true, item: { id: ITEM, status: "open" } };
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    const ask = await screen.findByTestId(`pick-up-maybe-${ITEM}`);
    expect(ask.textContent).toContain("This may be done. Mark it done?");
    expect(H.api.posts).toEqual([]); // asking closes nothing
    fireEvent.click(within(ask).getByTestId(`pick-up-maybe-no-${ITEM}`));
    await waitFor(() => expect(screen.queryByTestId(`pick-up-maybe-${ITEM}`)).toBeNull());
    expect(H.api.posts.map((x) => x.path)).toEqual([openItemReopenPath(ITEM)]);
    expect(screen.getByTestId(`pick-up-item-${ITEM}`)).toBeTruthy(); // still open
  });

  it("Mark it done closes it", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer({
      open: [item(ITEM, "Send the file", { maybe_done: { entry_id: "chat:t2", title: "April close", link: "" } })],
    });
    H.api.postResponses[openItemClosePath(ITEM)] = { ok: true, item: { id: ITEM, status: "done", how: "you" } };
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    fireEvent.click(await screen.findByTestId(`pick-up-maybe-yes-${ITEM}`));
    await waitFor(() => expect(screen.queryByTestId(`pick-up-item-${ITEM}`)).toBeNull());
    expect(H.api.posts.map((x) => [x.path, x.body])).toEqual([[openItemClosePath(ITEM), { how: "done" }]]);
  });

  it("a press that did not land says so in words, and the item stays where it was", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    H.api.postResponses[openItemClosePath(ITEM)] = new H.FakeApiError("That open item is not on record any more.", 404);
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    fireEvent.click(await screen.findByTestId(`pick-up-item-menu-${ITEM}`));
    fireEvent.click(screen.getByTestId(`pick-up-item-done-${ITEM}`));
    expect((await screen.findByTestId("pick-up-item-problem")).textContent).toBe(
      "That item couldn't be changed: That open item is not on record any more.",
    );
    expect(screen.getByTestId(`pick-up-item-${ITEM}`)).toBeTruthy();
    H.api.postResponses[openItemClosePath(ITEM)] = new H.FakeApiError("boom", 503);
    fireEvent.click(screen.getByTestId(`pick-up-item-menu-${ITEM}`));
    fireEvent.click(screen.getByTestId(`pick-up-item-done-${ITEM}`));
    await waitFor(() =>
      expect(screen.getByTestId("pick-up-item-problem").textContent).toBe("Couldn't change that item. Try again."),
    );
  });

  it("every open item is on the card: the oldest three, then Show N more", async () => {
    const all = ["a", "b", "c", "d", "e"].map((t, i) => item(`open_0123456789${i}0`, `item ${t}`));
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ open: all });
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    const open = await screen.findByTestId("pick-up-open");
    expect(within(open).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["item a", "item b", "item c"]);
    expect(within(open).getByTestId("pick-up-open-more").textContent).toBe("Show 2 more");
    fireEvent.click(within(open).getByTestId("pick-up-open-more"));
    expect(within(screen.getByTestId("pick-up-open")).getAllByRole("listitem")).toHaveLength(5);
    expect(screen.queryByTestId("pick-up-open-more")).toBeNull();
  });

  it("afterAnswer moves items only by Iron Jarvis's own answer", () => {
    const p = decodePickUp(answer({ closed_lately: [closed(ITEM2, "Sent", "done")] })) as PickUp;
    const shut = afterAnswer(p, ITEM, { status: "done", how: "you", closed_at: "2026-11-20T10:00:00+00:00" });
    expect(shut.open).toEqual([]);
    expect(shut.closedLately.map((i) => i.id)).toEqual([ITEM, ITEM2]);
    const back = afterAnswer(shut, ITEM2, { status: "open" });
    expect(back.open.map((i) => i.id)).toEqual([ITEM2]);
    expect(afterAnswer(p, ITEM, { status: "nonsense" })).toBe(p);
  });

  it("in a new chat an item's Continue sends the fixed sentence with that item, as the chat's one message", async () => {
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    const press = await screen.findByTestId(`pick-up-item-continue-${ITEM}`);
    fireEvent.click(press);
    fireEvent.click(press);
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    const body = H.stream.bodies[0];
    expect(body.pick_up_item).toBe(ITEM);
    expect(body.workspace_dir).toBe(BOOKS);
    const users = (body.messages as { role: string; content: string }[]).filter((m) => m.role === "user");
    expect(users.map((m) => m.content)).toEqual([PICK_ITEM_SENTENCE]);
    await waitFor(() => expect(H.api.puts.filter((p) => p.path.startsWith("/chat/threads/")).length).toBeGreaterThan(0));
    // Named after the piece THE ITEM came from ("Reconcile March"), not the
    // card's last piece ("Reconcile March bank statement").
    expect(H.api.puts.filter((p) => p.path.startsWith("/chat/threads/"))[0].body.title).toBe("Reconcile March (continued)");
    await act(async () => {});
    expect(H.stream.bodies).toHaveLength(1);
  });

  it("an item's Continue is named after the work that item came from, by Continue's own rules", () => {
    const p = decodePickUp(
      answer({ open: [item(ITEM, "Ask the bank for the statement", { title: "Bank reconciliation" })] }),
    ) as PickUp;
    expect(continuedTitle(p)).toBe(CONTINUED);
    expect(continuedItemTitle(p, p.open[0])).toBe("Bank reconciliation (continued)");
    expect(continuedItemTitle(p, { title: "Bank reconciliation (continued) (continued)" })).toBe(
      "Bank reconciliation (continued)",
    );
    expect(continuedItemTitle(p, { title: PICK_ITEM_SENTENCE })).toBe("Books (continued)");
    expect(continuedItemTitle(p, { title: CONTINUE_SENTENCE })).toBe("Books (continued)");
    expect(continuedItemTitle(p, { title: "y".repeat(120) })).toBe(`${"y".repeat(47)}… (continued)`);
  });

  it("the card's own Continue sends no item", async () => {
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    fireEvent.click(await screen.findByTestId("pick-up-continue"));
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect("pick_up_item" in H.stream.bodies[0]).toBe(false);
  });

  it("a Local only chat: Keep it local after an item's Continue keeps the pick (the box stays empty, the card stays)", async () => {
    // Review 5 of 04-b: the sentence alone in the box would send no
    // pick_up_item, and words in the box put the card (and its item
    // Continue) aside.
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    H.api.getResponses[pickUpPath(BOOKS, true)] = answer();
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("local-only-chip"));
    await waitFor(() => expect(screen.getByTestId("local-only-chip").getAttribute("aria-pressed")).toBe("true"));
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    fireEvent.click(await screen.findByTestId(`pick-up-item-continue-${ITEM}`));
    fireEvent.click(await screen.findByRole("button", { name: "Keep it local" }));
    await waitFor(() => expect(screen.queryByTestId("cloud-ask-card")).toBeNull());
    expect((await box()).value).toBe("");
    expect(H.stream.bodies).toHaveLength(0);
    // The item's own Continue is there again, and still sends that item.
    fireEvent.click(await screen.findByTestId(`pick-up-item-continue-${ITEM}`));
    fireEvent.click(await screen.findByRole("button", { name: "Send once" }));
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(H.stream.bodies[0].pick_up_item).toBe(ITEM);
  });

  it("a step of either open item tool never says Closed or Reopened: a listing and a Not yet close or reopen nothing", () => {
    // Review 6 of 04-b (north star 1): the work line, its count and the run
    // log word a step that worked by its tool alone.
    const claims = /\b(?:re)?(?:open|clos)(?:ed|ing)\b/i;
    for (const name of ["open_item_close", "open_item_reopen"]) {
      const said = [
        ...(builtinStepWords(name) ?? []),
        stepPhraseText(stepPhrase(name)),
        ...stepCounts([{ name, ok: true }]),
        toolStepLine(name, true),
        toolStepLine(name, false),
      ];
      expect(said.length).toBe(6);
      for (const words of said) expect(words).not.toMatch(claims);
    }
  });

  it("the Activity row of a Not yet never says the item was closed or reopened", () => {
    // Review 7 of 04-b (north star 1): a Not yet publishes
    // work.open_item_changed {status: open} and closes nothing.
    const payload = { id: ITEM, status: "open" };
    const said = [
      eventHeadline("work.open_item_changed", payload),
      rowHeadline({ type: "work.open_item_changed", summary: "", payload }),
    ];
    for (const words of said) {
      expect(words.startsWith("An open item")).toBe(true);
      expect(words).not.toMatch(/\b(?:re)?(?:open|clos)ed\b/i);
    }
  });

  it("both Code views show the items with their menu, and no item Continue", async () => {
    H.api.getResponses[pickUpPath(BOOKS, false, true)] = answer();
    render(<HarnessStartComposer initialFolder={BOOKS} onStart={async () => null} />);
    const row = await screen.findByTestId(`pick-up-item-${ITEM}`);
    expect(within(row).queryByTestId(`pick-up-item-continue-${ITEM}`)).toBeNull();
    expect(within(row).getByTestId(`pick-up-item-menu-${ITEM}`)).toBeTruthy();
    cleanup();
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    render(<StartComposer tools={TOOLS} toolsError={null} startFolder={BOOKS} onStarted={() => {}} />);
    const row2 = await screen.findByTestId(`pick-up-item-${ITEM}`);
    expect(within(row2).queryByTestId(`pick-up-item-continue-${ITEM}`)).toBeNull();
  });
});

/* --------------------------------------- Continue from a client's page (04-c) */

describe("Continue pressed on a client's page (next leaps 04-c)", () => {
  const door = (f: string) => `/chat?new=1&folder=${encodeURIComponent(f)}`;
  /** What the client's page showed for BOOKS: the same work `answer()` holds. */
  const SHOWN = { last: "chat:t1", open: [ITEM] };
  const userWords = () =>
    H.stream.bodies.flatMap((b) =>
      (b.messages as { role: string; content: string }[]).filter((m) => m.role === "user").map((m) => m.content),
    );
  const settle = () =>
    act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
  const NOTHING = {
    folder: BOOKS, name: "Books", client: null, last: null, done: [], decided: [], open: [], closed_lately: [],
    pieces: 0, recap_pending: false, full: false, in_project: false, words: "No earlier work on record in this folder.",
  };
  afterEach(() => {
    takeContinueAsk(""); // nothing is left asked for the next test
    window.history.replaceState({}, "", "/chat");
  });

  it("the new chat in that folder starts at once with the fixed sentence, once, named after the work", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    askContinueIn(BOOKS, SHOWN);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(H.stream.bodies[0].workspace_dir).toBe(BOOKS);
    expect(userWords()).toEqual([CONTINUE_SENTENCE]);
    await waitFor(() => expect(H.api.puts.some((p) => p.path === "/chat/threads/new")).toBe(true));
    expect(H.api.puts.find((p) => p.path === "/chat/threads/new")?.body.title).toBe(CONTINUED);
    await settle();
    expect(H.stream.bodies).toHaveLength(1);
    expect(pickUpReads()).toEqual([pickUpPath(BOOKS)]);
  });

  it("the door alone (a suggestion's Yes, a link) sends nothing: the card waits for the owner's own press", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("an ask for another folder, or an old one, sends nothing", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    askContinueIn(LEDGERS, SHOWN);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
    cleanup();
    askContinueIn(BOOKS, SHOWN, Date.now() - CONTINUE_ASK_MS - 1);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("taken once: a second visit of the same door sends nothing", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    askContinueIn(BOOKS, SHOWN);
    expect(takeContinueAsk(BOOKS)).toEqual(SHOWN);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("with no earlier work here for this chat, it says nothing was sent", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = NOTHING;
    askContinueIn(BOOKS, SHOWN);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-nothing-sent")).toHaveTextContent(PICK_UP_NOTHING_TO_CONTINUE);
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("a first read that failed never sends later by itself: Try again only shows the card", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = new H.FakeApiError("busy", 503);
    askContinueIn(BOOKS, SHOWN);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    const failed = await screen.findByTestId("pick-up-failed");
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    fireEvent.click(within(failed).getByRole("button"));
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("words already in the box are never replaced or joined", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    askContinueIn(BOOKS, SHOWN);
    window.history.replaceState({}, "", `${door(BOOKS)}&ask=${encodeURIComponent("Draft the party invite")}`);
    render(<ChatPage />);
    await waitFor(() => expect(pickUpReads()).toEqual([pickUpPath(BOOKS)]));
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
  });

  it("a card read that lands long after the door (an ask gone stale) sends nothing", async () => {
    let release: (v: unknown) => void = () => {};
    H.api.getResponses[pickUpPath(BOOKS)] = () => new Promise((r) => (release = r));
    askContinueIn(BOOKS, SHOWN);
    window.history.replaceState({}, "", door(BOOKS));
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      render(<ChatPage />);
      await waitFor(() => expect(pickUpReads()).toEqual([pickUpPath(BOOKS)]));
      vi.setSystemTime(Date.now() + CONTINUE_ASK_MS + 1000);
      await act(async () => {
        release(answer());
      });
      expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
      await settle();
      expect(H.stream.bodies).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("the card offers it once per folder, on its first read only, and presses its own Continue once", async () => {
    const asked: string[] = [];
    const sent: string[] = [];
    const always = (f: string) => {
      asked.push(f);
      return SHOWN;
    };
    H.api.getResponses[pickUpPath(BOOKS)] = new H.FakeApiError("busy", 503);
    const view = render(
      <PickUpCard folder={BOOKS} onContinue={(c) => void sent.push(c.last.title)} continueOnRead={always} />,
    );
    const failed = await screen.findByTestId("pick-up-failed");
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    fireEvent.click(within(failed).getByRole("button"));
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    expect(asked).toEqual([BOOKS]);
    expect(sent).toEqual([]);
    view.unmount();
    // A first read that lands a card: its own Continue, once, however often it draws.
    asked.length = 0;
    const again = render(
      <PickUpCard folder={BOOKS} onContinue={(c) => void sent.push(c.last.title)} continueOnRead={always} />,
    );
    await waitFor(() => expect(sent).toHaveLength(1));
    again.rerender(
      <PickUpCard folder={BOOKS} onContinue={(c) => void sent.push(c.last.title)} continueOnRead={always} />,
    );
    await settle();
    expect(asked).toEqual([BOOKS]);
    expect(sent).toHaveLength(1);
  });

  it("the ask lives in this window's memory only: never in the address or the browser's storage", () => {
    askContinueIn(BOOKS, SHOWN);
    const kept = JSON.stringify({ ...window.localStorage }) + JSON.stringify({ ...window.sessionStorage });
    expect(kept.toLowerCase()).not.toContain("books");
    expect(kept).not.toContain(folderNoteKey(BOOKS));
    expect(kept).not.toContain(ITEM);
    expect(window.location.search).toBe("");
    expect(takeContinueAsk(BOOKS)).toEqual(SHOWN);
    // An ask that names no last piece of work is not kept.
    askContinueIn(BOOKS, { last: "", open: [ITEM] });
    expect(takeContinueAsk(BOOKS)).toBeNull();
  });

  /* ------------------------------------------------ review 1 (04-c) */

  const project = (id: string, root: string) => ({ id, name: id === "p1" ? "Garden" : "Work", root, root_exists: true });

  it("a remembered project whose folder does not hold the door's folder never takes the new chat over", async () => {
    H.api.getResponses["/projects"] = { projects: [project("p1", "C:\\Other\\Garden")] };
    window.localStorage.setItem("ij_chat_project", "p1");
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    askContinueIn(BOOKS, SHOWN);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    const body = H.stream.bodies[0];
    expect(body.workspace_dir).toBe(BOOKS);
    expect("project_id" in body).toBe(false);
    expect(userWords()).toEqual([CONTINUE_SENTENCE]);
    // Forgotten, as picking a folder outside a project forgets it.
    expect(window.localStorage.getItem("ij_chat_project")).toBeNull();
    await settle();
    expect(H.stream.bodies).toHaveLength(1);
  });

  it("a folder inside the remembered project: the chat stays in the project, in that folder, and says nothing was sent", async () => {
    let release: (v: unknown) => void = () => {};
    // /projects answers only after the card's read: the ask waits for it.
    H.api.getResponses["/projects"] = () => new Promise((r) => (release = r));
    window.localStorage.setItem("ij_chat_project", "p2");
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    askContinueIn(BOOKS, SHOWN);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
    await act(async () => {
      release({ projects: [project("p2", "C:\\Work")] });
    });
    expect(await screen.findByTestId("chat-notice")).toHaveTextContent(PICK_UP_IN_PROJECT);
    expect(screen.queryByTestId("pick-up-card")).toBeNull();
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
    // The chat works in the door's folder, inside the project.
    expect(screen.getByTestId("chat-hero-folder").getAttribute("data-folder")).toBe(BOOKS);
  });

  it("a Local only setting that answers after the card's read is waited for: nothing leaves this PC unasked", async () => {
    let release: (v: unknown) => void = () => {};
    H.api.getResponses["/settings"] = () => new Promise((r) => (release = r));
    // The page showed the newest work, kept Local only: only a Local only
    // chat's card shows it (the other card shows the older work).
    const PRIVATE = { last: "chat:t9", open: [ITEM] };
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    H.api.getResponses[pickUpPath(BOOKS, true)] = answer({
      last: { id: "chat:t9", kind: "chat", title: "Newer private work", tool: "", at: "2026-11-19T10:00:00+00:00", link: "/chat?thread=t9", outcome: "" },
    });
    askContinueIn(BOOKS, PRIVATE);
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    // The card was read, but the chat's Local only switch is not settled yet.
    expect(H.stream.bodies).toHaveLength(0);
    await act(async () => {
      release({ settings: { chat_new_local_only: true } });
    });
    await waitFor(() => expect(pickUpReads()).toContain(pickUpPath(BOOKS, true)));
    // Sent only as a Local only chat, or held by its own question first; never
    // judged on the card read before the switch settled.
    await waitFor(() =>
      expect(H.stream.bodies.length > 0 || screen.queryByText(CLOUD_ASK_TITLE) !== null).toBe(true),
    );
    await settle();
    expect(H.stream.bodies.every((b) => b.local_only === true)).toBe(true);
    expect(screen.queryByTestId("pick-up-different")).toBeNull();
  });

  it("the chat's card shows other work than the page did: nothing is sent, and it says so", async () => {
    // The page showed a newer piece of work (kept Local only); this chat is not.
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    askContinueIn(BOOKS, { last: "chat:t9", open: [ITEM] });
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-different")).toHaveTextContent(PICK_UP_DIFFERENT_WORK);
    // The card shows what THIS chat would carry on with.
    expect(screen.getByTestId("pick-up-continue")).toBeTruthy();
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("the page listed an open item this chat is not told: nothing is sent, and it says so", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer();
    askContinueIn(BOOKS, { last: "chat:t1", open: [ITEM, "open_ffffffffffff"] });
    window.history.replaceState({}, "", door(BOOKS));
    render(<ChatPage />);
    expect(await screen.findByTestId("pick-up-different")).toHaveTextContent(PICK_UP_DIFFERENT_WORK);
    await settle();
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("askMatches: the same last piece of work and every item the page listed", () => {
    const card = decodePickUp(answer()) as PickUp;
    expect(askMatches(SHOWN, card)).toBe(true);
    expect(askMatches({ last: "chat:t1", open: [] }, card)).toBe(true);
    expect(askMatches({ last: "chat:t2", open: [ITEM] }, card)).toBe(false);
    expect(askMatches({ last: "chat:t1", open: [ITEM, "open_ffffffffffff"] }, card)).toBe(false);
    expect(askMatches({ last: "", open: [] }, card)).toBe(false);
  });
});

/* ---------------------------------------- compare with last time (04-d) */

const EARLIER = {
  id: "chat:t0",
  kind: "chat",
  title: "Reconcile February bank statement",
  at: "2026-02-15T10:00:00+00:00",
  link: "/chat?thread=t0",
  folder_name: "",
  same_folder: true,
  files: 4,
  decisions: 2,
};
const YEAR = { ...EARLIER, id: "chat:ty", at: "2025-11-12T10:00:00+00:00", files: 1, decisions: 1 };

describe("compare with last time (04-d)", () => {
  it("the answer's earlier times are decoded, and said in the row's words", () => {
    const card = decodePickUp(answer({ last_time: EARLIER, a_year_ago: YEAR })) as PickUp;
    expect(card.lastTime?.id).toBe("chat:t0");
    expect(card.aYearAgo?.id).toBe("chat:ty");
    expect(lastTimeYouDidThis(card.lastTime!)).toBe("Last time you did this (February 2026): 4 files, 2 decisions.");
    expect(aYearAgoWords(card.aYearAgo!)).toBe("A year ago (November 2025): 1 file, 1 decision.");
    // Another folder of the same client is named; nothing to count says nothing.
    expect(
      lastTimeYouDidThis({ ...card.lastTime!, sameFolder: false, folderName: "Books 2025", files: 0, decisions: 0 }),
    ).toBe("Last time you did this (February 2026, in Books 2025).");
    expect(monthWords("not a day")).toBe("");
    // None, or not one: null.
    expect(decodePickUp(answer())?.lastTime).toBeNull();
    expect(decodePickUp(answer({ last_time: { id: "chat:t0" } }))?.lastTime).toBeNull();
    // The row's calm note: never "job" in what is shown or sent.
    for (const words of [COMPARE_SENTENCE, PICK_UP_COMPARE, lastTimeYouDidThis(card.lastTime!)])
      expect(words.toLowerCase()).not.toContain("job");
    // A chat Compare starts that was itself named by the sentence: the folder's name.
    expect(continuedTitle({ ...card, last: { ...card.last, title: COMPARE_SENTENCE } })).toBe("Books (continued)");
  });

  it("the card says it, and Compare is a quiet text press that sends once", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ last_time: EARLIER, a_year_ago: YEAR });
    let release: () => void = () => {};
    const onCompare = vi.fn(() => new Promise<void>((r) => (release = r)));
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} onCompare={onCompare} />);
    const line = await screen.findByTestId("pick-up-last-time");
    expect(line.textContent).toContain("Last time you did this (February 2026): 4 files, 2 decisions.");
    expect(screen.getByTestId("pick-up-a-year-ago").textContent).toBe("A year ago (November 2025): 1 file, 1 decision.");
    const press = within(line).getByTestId("pick-up-compare");
    expect(press.textContent).toBe(PICK_UP_COMPARE);
    expect(press.getAttribute("title")).toContain(COMPARE_SENTENCE);
    // A text press, never a second main button: Continue keeps the filled style.
    expect(press.className).not.toContain("rounded-full");
    expect(screen.getByTestId("pick-up-continue").className).toContain("rounded-full");
    fireEvent.click(press);
    fireEvent.click(press);
    fireEvent.click(screen.getByTestId("pick-up-continue"));
    expect(onCompare).toHaveBeenCalledTimes(1);
    expect((onCompare.mock.calls[0] as unknown[])[1]).toMatchObject({ id: "chat:t0" });
    await act(async () => release());
  });

  it("a host that cannot say which piece shows the line with no press; no earlier time shows nothing", async () => {
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ last_time: EARLIER });
    const { unmount } = render(<PickUpCard folder={BOOKS} onContinue={() => {}} />);
    expect((await screen.findByTestId("pick-up-last-time")).textContent).toContain("Last time you did this");
    expect(screen.queryByTestId("pick-up-compare")).toBeNull();
    expect(screen.queryByTestId("pick-up-a-year-ago")).toBeNull();
    unmount();
    H.api.getResponses[pickUpPath(LEDGERS)] = answer({ folder: LEDGERS });
    render(<PickUpCard folder={LEDGERS} onContinue={() => {}} onCompare={() => {}} />);
    await screen.findByTestId("pick-up-continue");
    expect(screen.queryByTestId("pick-up-last-time")).toBeNull();
  });

  it("D-04.4: on the quiet line it waits until the card is opened, then shows with Compare", async () => {
    // Last work over 30 days old and nothing open: ONE quiet line (D-04.4),
    // never a second line; the earlier time is said once the card is opened.
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ full: false, open: [], last_time: EARLIER, a_year_ago: YEAR });
    render(<PickUpCard folder={BOOKS} onContinue={() => {}} onCompare={() => {}} />);
    const quiet = await screen.findByTestId("pick-up-quiet");
    expect(quiet.textContent).toBe("Last here: 18 Nov");
    expect(screen.queryByTestId("pick-up-last-time")).toBeNull();
    expect(screen.queryByTestId("pick-up-a-year-ago")).toBeNull();
    expect(screen.queryByTestId("pick-up-compare")).toBeNull();
    fireEvent.click(quiet);
    const line = await screen.findByTestId("pick-up-last-time");
    expect(line.textContent).toContain("Last time you did this (February 2026): 4 files, 2 decisions.");
    expect(within(line).getByTestId("pick-up-compare").textContent).toBe(PICK_UP_COMPARE);
    expect(screen.getByTestId("pick-up-a-year-ago")).toBeTruthy();
  });

  it("in a new chat, Compare sends the fixed sentence with the earlier piece's id, named after the work", async () => {
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ last_time: EARLIER });
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    fireEvent.click(await screen.findByTestId("pick-up-compare"));
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    const body = H.stream.bodies[0];
    expect(body.compare_with).toBe("chat:t0");
    expect(body.pick_up_item).toBeUndefined();
    const users = (body.messages as { role: string; content: string }[]).filter((m) => m.role === "user");
    expect(users.map((m) => m.content)).toEqual([COMPARE_SENTENCE]);
    await waitFor(() => expect(H.api.puts.some((p) => p.path === "/chat/threads/new")).toBe(true));
    expect(H.api.puts.find((p) => p.path === "/chat/threads/new")?.body.title).toBe(CONTINUED);
  });

  it("a message typed in a new chat carries no compare_with", async () => {
    desktop({ path: BOOKS });
    H.api.getResponses[pickUpPath(BOOKS)] = answer({ last_time: EARLIER });
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-hero-folder-choose"));
    await screen.findByTestId("pick-up-compare");
    const input = await box();
    fireEvent.change(input, { target: { value: "compare this with last time" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(H.stream.bodies[0].compare_with).toBeUndefined();
  });
});
