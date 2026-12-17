/**
 * v1.760.0 — easy archiving in the sidebar's chat list (every page but
 * Chat), and the shared pieces (components/archive/ArchiveKit).
 *
 *  - every row has an Archive button (class archive-glow); one press
 *    archives, the row leaves, and a note says where it went ("Archived
 *    chats", at the foot of the list) with Show (opens /chat?archived=1)
 *    and Bring back; "Archived chats" glows once;
 *  - a chat still working is never stopped quietly: the daemon's words say
 *    what is running, and only "Stop and archive" sends {stop: true};
 *  - a drag of a row shows "Drop here to archive"; a drop there or on
 *    "Archived chats" archives;
 *  - the note goes by itself after ARCHIVED_NOTE_MS.
 */

import { type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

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
    pushes: [] as string[],
    rows: [] as { id: string; title: string; updated_at: string }[],
    archived: new Set<string>(),
    running: {} as Record<string, string[]>,
    archives: [] as { id: string; body: Record<string, unknown> }[],
    posts: [] as string[],
  };
});

vi.mock("next/navigation", () => ({
  usePathname: () => "/usage",
  useRouter: () => ({ push: (h: string) => H.pushes.push(h), replace: () => {}, prefetch: () => {} }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("next/link", () => ({
  default: ({ children, href }: { children: ReactNode; href: string }) => <a href={href}>{children}</a>,
}));
vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  onNetworkError: () => () => {},
  get: async (path: string) => {
    if (path.startsWith("/chat/threads")) return { threads: H.rows.filter((r) => !H.archived.has(r.id)) };
    if (path === "/projects") return { projects: [] };
    return {};
  },
  post: async (path: string) => {
    H.posts.push(path);
    const m = /^\/chat\/threads\/([^/]+)\/unarchive$/.exec(path);
    if (m) H.archived.delete(decodeURIComponent(m[1]));
    return {};
  },
  put: async () => ({}),
  patch: async () => ({}),
  del: async () => ({}),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));

import SidebarChats from "@/components/chat/SidebarChats";
import { ArchivedNote, useArchivedNote } from "@/components/archive/ArchiveKit";
import { __resetApiCache } from "@/lib/apiCache";
import { __resetChatList } from "@/lib/chatList";
import { ARCHIVED_NOTE_MS } from "@/lib/harnessArchive";

const NOW = Date.now();
const iso = (msAgo: number) => new Date(NOW - msAgo).toISOString();

function fakeArchiveFetch(url: string, init?: RequestInit) {
  const m = /\/chat\/threads\/([^/]+)\/archive$/.exec(url);
  if (!m) return Promise.resolve({ status: 404, ok: false, statusText: "Not Found", json: async () => ({}) });
  const id = decodeURIComponent(m[1]);
  const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
  H.archives.push({ id, body });
  const running = H.running[id] ?? [];
  if (running.length && !body.stop) {
    return Promise.resolve({
      status: 409,
      ok: false,
      statusText: "Conflict",
      json: async () => ({ detail: "This chat is still working.", running }),
    });
  }
  H.archived.add(id);
  return Promise.resolve({ status: 200, ok: true, statusText: "OK", json: async () => ({ id, archived: true }) });
}

function drag(el: Element, type: "dragStart" | "dragEnter" | "drop") {
  const dataTransfer = { setData: () => {}, getData: () => "", types: [], dropEffect: "", effectAllowed: "" };
  fireEvent[type](el, { dataTransfer });
}

beforeEach(() => {
  __resetApiCache();
  __resetChatList();
  H.pushes.length = 0;
  H.archives.length = 0;
  H.posts.length = 0;
  H.rows = [
    { id: "t1", title: "Quarterly notes", updated_at: iso(60_000) },
    { id: "t2", title: "Harbor menu", updated_at: iso(120_000) },
  ];
  H.archived = new Set();
  H.running = {};
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => fakeArchiveFetch(String(url), init)));
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("the sidebar row's Archive button", () => {
  it("glows (archive-glow), archives in one press, and the note says where it went", async () => {
    render(<SidebarChats />);
    const btn = await screen.findByTestId("sidebar-archive-button-t1");
    expect(btn.className).toContain("archive-glow");
    fireEvent.click(btn);
    await waitFor(() => expect(H.archives).toEqual([{ id: "t1", body: {} }]));
    await waitFor(() => expect(screen.queryByTestId("thread-row-t1")).toBeNull());
    const note = await screen.findByTestId("sidebar-archived-note");
    expect(note.textContent).toContain("Archived “Quarterly notes”.");
    expect(note.textContent).toContain("It is in Archived chats, at the foot of this list.");
    expect(screen.getByTestId("sidebar-archived-glow").className).toBe("archive-ring");
    expect(screen.getByTestId("thread-row-t2")).toBeInTheDocument();
  });

  it("Show opens the chat page's Archived view", async () => {
    render(<SidebarChats />);
    fireEvent.click(await screen.findByTestId("sidebar-archive-button-t1"));
    fireEvent.click(await screen.findByTestId("sidebar-archived-note-show"));
    expect(H.pushes).toEqual(["/chat?archived=1"]);
  });

  it("Bring back puts it back in the list", async () => {
    render(<SidebarChats />);
    fireEvent.click(await screen.findByTestId("sidebar-archive-button-t1"));
    fireEvent.click(await screen.findByTestId("sidebar-archived-note-bring-back"));
    await waitFor(() => expect(H.posts).toContain("/chat/threads/t1/unarchive"));
    expect(await screen.findByTestId("thread-row-t1")).toBeInTheDocument();
  });

  it("a chat still working says what runs; only 'Stop and archive' stops it", async () => {
    H.running.t1 = ["a reply in progress"];
    render(<SidebarChats />);
    fireEvent.click(await screen.findByTestId("sidebar-archive-button-t1"));
    const ask = await screen.findByTestId("sidebar-archive-busy");
    expect(ask.textContent).toContain("“Quarterly notes” is still working: a reply in progress.");
    expect(H.archived.has("t1")).toBe(false);
    expect(screen.queryByTestId("sidebar-archived-note")).toBeNull();
    fireEvent.click(screen.getByTestId("sidebar-archive-busy-stop"));
    await waitFor(() => expect(H.archived.has("t1")).toBe(true));
    expect(H.archives.at(-1)).toEqual({ id: "t1", body: { stop: true } });
    expect(await screen.findByTestId("sidebar-archived-note")).toBeInTheDocument();
  });

  it("Cancel on a working chat sends nothing more", async () => {
    H.running.t1 = ["a reply in progress"];
    render(<SidebarChats />);
    fireEvent.click(await screen.findByTestId("sidebar-archive-button-t1"));
    fireEvent.click(await screen.findByTestId("sidebar-archive-busy-cancel"));
    await waitFor(() => expect(screen.queryByTestId("sidebar-archive-busy")).toBeNull());
    expect(H.archives).toEqual([{ id: "t1", body: {} }]);
    expect(screen.getByTestId("thread-row-t1")).toBeInTheDocument();
  });
});

describe("drag to archive in the sidebar", () => {
  it("a drop on the target archives the chat", async () => {
    render(<SidebarChats />);
    drag(await screen.findByTestId("thread-row-t2"), "dragStart");
    const zone = await screen.findByTestId("sidebar-archive-drop");
    expect(zone.textContent).toContain("Drop here to archive");
    drag(zone, "dragEnter");
    await waitFor(() => expect(zone.getAttribute("data-over")).toBe("true"));
    drag(zone, "drop");
    await waitFor(() => expect(H.archives).toEqual([{ id: "t2", body: {} }]));
  });

  it("'Archived chats' takes the drop too, and does not leave the page", async () => {
    render(<SidebarChats />);
    drag(await screen.findByTestId("thread-row-t1"), "dragStart");
    const link = screen.getByTestId("sidebar-archived-chats");
    await waitFor(() => expect(link.className).toContain("archive-drop"));
    drag(link, "drop");
    await waitFor(() => expect(H.archives).toEqual([{ id: "t1", body: {} }]));
    expect(H.pushes).toEqual([]);
  });

  it("CONTROL: no drag, no target", async () => {
    render(<SidebarChats />);
    await screen.findByTestId("thread-row-t1");
    expect(screen.queryByTestId("sidebar-archive-drop")).toBeNull();
    expect(screen.getByTestId("sidebar-archived-chats").className).not.toContain("archive-drop");
  });
});

describe("the shared note", () => {
  function Probe() {
    const n = useArchivedNote<{ id: string }>();
    return (
      <div>
        <button type="button" onClick={() => n.show([{ id: "a" }])}>
          go
        </button>
        {n.note ? <ArchivedNote testId="probe-note" said="Archived." where="There." onClose={n.clear} /> : null}
      </div>
    );
  }

  it("goes by itself after ARCHIVED_NOTE_MS, not before", () => {
    vi.useFakeTimers();
    render(<Probe />);
    fireEvent.click(screen.getByText("go"));
    expect(screen.getByTestId("probe-note")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(ARCHIVED_NOTE_MS - 100);
    });
    expect(screen.getByTestId("probe-note")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(screen.queryByTestId("probe-note")).toBeNull();
  });
});
