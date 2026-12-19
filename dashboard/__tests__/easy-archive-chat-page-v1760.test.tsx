/**
 * v1.760.0 — easy archiving in the chat page's chat list (the owner,
 * 2026-12-17: "do the same for Build › Code and the chat list").
 *
 *  - every row has an Archive button beside its ⋯ (class archive-glow),
 *    not in the Archived view;
 *  - a drag of a row shows "Drop here to archive" under the list; a drop
 *    there (or on "Archived (N)") archives; a chat still working asks first
 *    (the same "Stop and archive" question its ⋯ Archive asks);
 *  - after any archive a note says where it went (Archived, at the foot of
 *    this list) with Show and Bring back, and "Archived (N)" glows once.
 *
 * Harness: chat-archive-v1328's tiny daemon (copied, so that file stays
 * the pin of the ⋯ menu's archive).
 */

import { type ReactNode } from "react";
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
  type Row = { id: string; title: string; updated_at: string; messages: number; project_id?: string | null };
  return {
    FakeApiError,
    FakeStreamError,
    /** The daemon: every chat, and which are archived. */
    db: {
      rows: [] as Row[],
      archived: new Set<string>(),
      /** What the chat is running (the 409's list); [] = idle. */
      running: {} as Record<string, string[]>,
      /** What a stop could not reach (still_running). */
      unstoppable: {} as Record<string, string[]>,
    },
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    dels: [] as string[],
    archives: [] as { id: string; body: Record<string, unknown> }[],
  };
});

const detail = (id: string) => {
  const r = H.db.rows.find((x) => x.id === id)!;
  return {
    id: r.id,
    title: r.title,
    updated_at: r.updated_at,
    messages: [
      { role: "user", content: `question in ${r.title}` },
      { role: "assistant", content: `answer in ${r.title}` },
    ],
  };
};

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  onNetworkError: () => () => {},
  get: async (path: string) => {
    H.gets.push(path);
    if (path === "/chat/threads") {
      return { threads: H.db.rows.filter((r) => !H.db.archived.has(r.id)) };
    }
    if (path === "/chat/threads?archived=only") {
      return { threads: H.db.rows.filter((r) => H.db.archived.has(r.id)) };
    }
    const m = /^\/chat\/threads\/([^/?]+)$/.exec(path);
    if (m && H.db.rows.some((r) => r.id === m[1])) return detail(m[1]);
    if (path === "/models") return { models: [] };
    if (path === "/projects") return { projects: [] };
    return {};
  },
  post: async (path: string, body?: unknown) => {
    H.posts.push({ path, body });
    const m = /^\/chat\/threads\/([^/]+)\/unarchive$/.exec(path);
    if (m) {
      H.db.archived.delete(decodeURIComponent(m[1]));
      return { id: m[1], archived: false, archived_at: null };
    }
    return {};
  },
  put: async (path: string) => {
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t-new", title: "t", updated_at: "2026-10-09T10:00:00" };
  },
  patch: async () => ({}),
  del: async (path: string) => {
    H.dels.push(path);
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    if (m) H.db.rows = H.db.rows.filter((r) => r.id !== m[1]);
    return undefined;
  },
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: H.FakeStreamError,
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    run: () => Promise.resolve({ reply: "Streamed answer.", tools_used: [] }),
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
  useProviderHealth: () => ({
    byProvider: {}, signedOutByProvider: {}, defaultProvider: "", loading: false, stale: false, refresh: () => {},
  }),
}));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));
vi.mock("next/link", () => ({
  default: ({ children, href, ...rest }: { children: ReactNode; href: string } & Record<string, unknown>) => (
    <a href={href} {...(rest as Record<string, never>)}>
      {children}
    </a>
  ),
}));
vi.mock("@/components/project/ProjectSurfaces", () => ({
  ProjectSurface: ({ view }: { view: string }) => <div data-testid="surface-stub">surface:{view}</div>,
}));

import ChatPage from "@/app/chat/page";
import { __resetApiCache } from "@/lib/apiCache";

/* ------------------------------------------------------------------ data */

const T1 = { id: "t1", title: "Quarterly notes", updated_at: "2026-10-08T10:00:00", messages: 2 };
const T2 = { id: "t2", title: "Harbor menu", updated_at: "2026-10-07T10:00:00", messages: 2 };
const T3 = { id: "t3", title: "Old receipts", updated_at: "2026-10-01T10:00:00", messages: 2 };

/** The daemon's POST /chat/threads/{id}/archive, served to lib/archiveChat's fetch. */
function fakeArchiveFetch(url: string, init?: RequestInit) {
  const m = /\/chat\/threads\/([^/]+)\/archive$/.exec(url);
  if (!m) return Promise.resolve({ status: 404, ok: false, statusText: "Not Found", json: async () => ({}) });
  const id = decodeURIComponent(m[1]);
  const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
  H.archives.push({ id, body });
  const running = H.db.running[id] ?? [];
  if (running.length && !body.stop) {
    return Promise.resolve({
      status: 409,
      ok: false,
      statusText: "Conflict",
      json: async () => ({ detail: "This chat is still working.", running }),
    });
  }
  const still = running.length ? H.db.unstoppable[id] ?? [] : [];
  H.db.archived.add(id);
  return Promise.resolve({
    status: 200,
    ok: true,
    statusText: "OK",
    json: async () => ({
      id,
      archived: true,
      stopped: running.filter((r) => !still.includes(r)),
      still_running: still,
      ...(still.length
        ? { note: `Archived. This could not be stopped from here and will finish on its own: ${still.join(", ")}.` }
        : {}),
    }),
  });
}

/* --------------------------------------------------------------- helpers */

async function settle(): Promise<void> {
  for (let i = 0; i < 3; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
  }
}

const rail = () => screen.getByTestId("chat-thread-rail");

async function openMenu(title: string) {
  fireEvent.click(await within(rail()).findByLabelText(`Options for ${title}`));
  return screen.findByRole("menu", { name: `Options for ${title}` });
}

beforeEach(() => {
  __resetApiCache();
  H.db.rows = [{ ...T1 }, { ...T2 }, { ...T3 }];
  H.db.archived = new Set();
  H.db.running = {};
  H.db.unstoppable = {};
  H.gets.length = 0;
  H.posts.length = 0;
  H.dels.length = 0;
  H.archives.length = 0;
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => fakeArchiveFetch(String(url), init)));
  window.history.replaceState({}, "", "/chat");
  window.localStorage.clear();
  window.sessionStorage.clear();
  Element.prototype.scrollIntoView = function scrollIntoView() {} as unknown as Element["scrollIntoView"];
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* ================================================================ v1.760.0 */

function drag(el: Element, type: "dragStart" | "dragEnter" | "dragOver" | "drop") {
  const dataTransfer = { setData: () => {}, getData: () => "", types: [], dropEffect: "", effectAllowed: "" };
  fireEvent[type](el, { dataTransfer });
}
const row = (id: string) => within(rail()).findByTestId(`thread-row-${id}`);

describe("the row's Archive button", () => {
  it("glows (archive-glow), archives in one press, and the note says where it went", async () => {
    render(<ChatPage />);
    const btn = await within(rail()).findByTestId("thread-archive-button-t1");
    expect(btn.className).toContain("archive-glow");
    expect(btn.getAttribute("aria-label")).toBe("Archive Quarterly notes");
    fireEvent.click(btn);
    await waitFor(() => expect(H.archives).toEqual([{ id: "t1", body: {} }]));
    await waitFor(() => expect(within(rail()).queryByText("Quarterly notes", { selector: "span" })).toBeNull());
    const note = await within(rail()).findByTestId("thread-archived-note");
    expect(note.getAttribute("role")).toBe("status");
    expect(note.textContent).toContain("Archived “Quarterly notes”.");
    expect(note.textContent).toContain("It is in Archived, at the foot of this list.");
    expect((await within(rail()).findByTestId("thread-archived-glow")).className).toBe("archive-ring");
  });

  it("a chat still working asks first, and nothing is archived until 'Stop and archive'", async () => {
    H.db.running.t1 = ["a reply in progress"];
    render(<ChatPage />);
    fireEvent.click(await within(rail()).findByTestId("thread-archive-button-t1"));
    const dialog = await screen.findByTestId("archive-chat-dialog");
    expect(H.db.archived.has("t1")).toBe(false);
    expect(within(rail()).queryByTestId("thread-archived-note")).toBeNull();
    fireEvent.click(within(dialog).getByTestId("archive-chat-confirm"));
    await waitFor(() => expect(H.db.archived.has("t1")).toBe(true));
    expect(H.archives.at(-1)).toEqual({ id: "t1", body: { stop: true } });
    expect(await within(rail()).findByTestId("thread-archived-note")).toBeInTheDocument();
  });

  it("the ⋯ menu's Archive gives the same note", async () => {
    render(<ChatPage />);
    fireEvent.click(await within(rail()).findByLabelText("Options for Harbor menu"));
    const menu = await screen.findByRole("menu", { name: "Options for Harbor menu" });
    fireEvent.click(within(menu).getByTestId("thread-menu-archive"));
    expect((await within(rail()).findByTestId("thread-archived-note")).textContent).toContain("Archived “Harbor menu”.");
  });

  it("CONTROL: no archive, no note and no glow", async () => {
    H.db.archived.add("t3");
    render(<ChatPage />);
    await within(rail()).findByTestId("thread-archived-link");
    expect(within(rail()).queryByTestId("thread-archived-note")).toBeNull();
    expect(within(rail()).queryByTestId("thread-archived-glow")).toBeNull();
  });

  it("the Archived view's rows have no Archive button", async () => {
    H.db.archived.add("t3");
    render(<ChatPage />);
    fireEvent.click(await within(rail()).findByTestId("thread-archived-link"));
    await within(rail()).findByTestId("thread-archived-view");
    await within(rail()).findByTestId("thread-row-t3");
    expect(within(rail()).queryByTestId("thread-archive-button-t3")).toBeNull();
  });
});

describe("the note's Show and Bring back", () => {
  it("Show opens the Archived view", async () => {
    render(<ChatPage />);
    fireEvent.click(await within(rail()).findByTestId("thread-archive-button-t1"));
    fireEvent.click(await within(rail()).findByTestId("thread-archived-note-show"));
    const view = await within(rail()).findByTestId("thread-archived-view");
    expect(await within(view).findByTestId("thread-row-t1")).toBeInTheDocument();
  });

  it("Bring back puts the chat back in the list", async () => {
    render(<ChatPage />);
    fireEvent.click(await within(rail()).findByTestId("thread-archive-button-t1"));
    fireEvent.click(await within(rail()).findByTestId("thread-archived-note-bring-back"));
    await waitFor(() => expect(H.posts.map((p) => p.path)).toContain("/chat/threads/t1/unarchive"));
    expect(await row("t1")).toBeInTheDocument();
    expect(H.db.archived.has("t1")).toBe(false);
  });
});

// 2026-12-18 (the owner, on a screenshot of Chat › Code's list: "Pin archived
// above the line where the icons are located"). Archived floated right under
// the last row of a short list; it is pinned under the scrolling list now.
describe("'Archived (N)' is pinned under the chats", () => {
  it("is outside the scrolling list, the last thing in the list's room", async () => {
    H.db.archived.add("t3");
    render(<ChatPage />);
    const link = await within(rail()).findByTestId("thread-archived-link");
    const scroll = within(rail()).getByTestId("thread-rail-scroll");
    expect(scroll.contains(await row("t1"))).toBe(true);
    expect(scroll.contains(link)).toBe(false);
    const foot = within(rail()).getByTestId("thread-archived-foot");
    expect(foot.contains(link)).toBe(true);
    expect(foot.className.split(/\s+/)).toContain("shrink-0");
    expect(rail().lastElementChild).toBe(foot);
  });
});

describe("drag to archive", () => {
  it("dragging a row shows the drop target; a drop there archives it", async () => {
    render(<ChatPage />);
    const r = await row("t2");
    expect(r.getAttribute("draggable")).toBe("true");
    expect(within(rail()).queryByTestId("thread-archive-drop")).toBeNull();
    drag(r, "dragStart");
    const zone = await within(rail()).findByTestId("thread-archive-drop");
    expect(zone.textContent).toContain("Drop here to archive");
    drag(zone, "dragEnter");
    await waitFor(() => expect(zone.getAttribute("data-over")).toBe("true"));
    drag(zone, "drop");
    await waitFor(() => expect(H.archives).toEqual([{ id: "t2", body: {} }]));
    expect((await within(rail()).findByTestId("thread-archived-note")).textContent).toContain("Archived “Harbor menu”.");
  });

  it("'Archived (N)' takes the drop too", async () => {
    H.db.archived.add("t3");
    render(<ChatPage />);
    const link = await within(rail()).findByTestId("thread-archived-link");
    drag(await row("t1"), "dragStart");
    await waitFor(() => expect(link.className).toContain("archive-drop"));
    drag(link, "drop");
    await waitFor(() => expect(H.archives).toEqual([{ id: "t1", body: {} }]));
    expect(within(rail()).queryByTestId("thread-archived-view")).toBeNull();
  });

  it("a drag that ends elsewhere takes the target away and archives nothing", async () => {
    render(<ChatPage />);
    drag(await row("t1"), "dragStart");
    await within(rail()).findByTestId("thread-archive-drop");
    fireEvent(document, new Event("dragend"));
    await waitFor(() => expect(within(rail()).queryByTestId("thread-archive-drop")).toBeNull());
    expect(H.archives).toEqual([]);
  });
});
