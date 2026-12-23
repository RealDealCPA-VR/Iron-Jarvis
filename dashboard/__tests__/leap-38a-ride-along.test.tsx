/**
 * Next leaps 38-a (R3.16): Chat beside any page, that knows the page.
 *
 * What must hold:
 *  - it is CLOSED until the user opens it, then remembered on this device
 *    (D-38.1); it never shows on the chat itself, in a pop-out or in Quick
 *    Ask's window;
 *  - the title bar's way in is a quiet ICON among its actions (its name is its
 *    label and title, no visible word), absent on the chat;
 *  - each message carries the page AS IT IS AT THE SEND (a second message
 *    after the page changed carries the new text), never the panel itself or
 *    what is typed in a box; its own saved chat and turn ride with it;
 *  - a change card that lands (and its Undo) makes the page that lists that
 *    record read it again, once per change; the pages that do are listed;
 *  - a phone gets the whole screen as a sheet; md and up a column beside;
 *  - a schedule's row reads "Paused until 1 January 2027";
 *  - Local only: a NEW conversation starts on when "Start new chats local
 *    only" is on, else on the user's last choice (the chat page's rule), and
 *    a kept one follows its saved setup; when on, every turn says so and the
 *    new chat is saved with it.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const routerState = vi.hoisted(() => ({ pathname: "/schedules" }));
vi.mock("next/navigation", () => ({
  usePathname: () => routerState.pathname,
  useRouter: () => ({ push: () => {} }),
}));
vi.mock("next/link", () => ({
  default: ({ children, href, ...rest }: React.ComponentProps<"a">) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

const H = vi.hoisted(() => ({
  posts: [] as { path: string; body: unknown }[],
  puts: [] as { path: string; body: Record<string, unknown> }[],
  gets: [] as string[],
  settings: {} as Record<string, unknown>,
  threads: {} as Record<string, Record<string, unknown>>,
}));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    API_BASE: "",
    ijToken: () => "",
    get: async (path: string) => {
      H.gets.push(path);
      if (path.startsWith("/config/changes/")) return { action_id: "act_1", undone: false };
      if (path === "/settings") return { settings: H.settings };
      const kept = path.startsWith("/chat/threads/") ? H.threads[decodeURIComponent(path.slice(14))] : undefined;
      if (kept) return kept;
      throw new ApiError("not found", 404);
    },
    post: async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      return { output: "undone" };
    },
    put: async (path: string, body: Record<string, unknown>) => {
      H.puts.push({ path, body });
      return { id: "th_beside" };
    },
  };
});

const S = vi.hoisted(() => ({
  bodies: [] as Record<string, unknown>[],
  result: { reply: "It is paused." } as Record<string, unknown>,
}));
vi.mock("@/lib/useChatStream", () => ({
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  StreamError: class StreamError extends Error {
    partial = "";
  },
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    run: async (body: Record<string, unknown>) => {
      S.bodies.push(body);
      return S.result;
    },
    abort: () => {},
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import { RideAlong } from "@/components/RideAlong";
import { TitleBar } from "@/components/TitleBar";
import { ConfigCards } from "@/components/chat/ConfigCards";
import { AUTO_TOOLS_STORAGE_KEY } from "@/lib/deviceSettings";
import {
  BESIDE_AUTO_TOOLS_KEY,
  CHAT_BESIDE_OPEN_KEY,
  CHAT_BESIDE_THREAD_KEY,
  CHAT_BESIDE_WIDTH,
  CHAT_BESIDE_WORDS,
  __resetChatBeside,
  besideShownOn,
  besideTitle,
  setChatBesideOpen,
} from "@/lib/chatBeside";
import {
  RECORD_KEY_PREFIXES,
  __resetRecordChanged,
  emitRecordChanged,
  isSettingKey,
  mergeFresh,
  useRecordChanged,
} from "@/lib/recordChanged";
import { pausedUntilWords } from "@/lib/schedules";
import { LOCAL_ONLY_KEY } from "@/lib/localOnly";
import type { ConfigChangeCard } from "@/lib/configCards";

const DASH = join(__dirname, "..");
// CI's Windows runners check out with CRLF: normalise at the reader.
const read = (p: string) => readFileSync(join(DASH, p), "utf-8").replace(/\r\n/g, "\n");

function Page({ text }: { text: string }) {
  return (
    <main>
      <div id="main-content">
        <h1>Schedules</h1>
        <p>{text}</p>
        <input aria-label="name" defaultValue="TYPED-IN-A-BOX" />
      </div>
    </main>
  );
}

// RideAlong loads the panel with next/dynamic: loaded once here, so the first
// test's one-second wait is not spent on the first import (a busy run of 32
// files took longer, 2026-12-13; the 38-c test does the same).
beforeAll(async () => {
  await import("@/components/ChatBesidePanel");
}, 60_000);

beforeEach(() => {
  window.localStorage.clear();
  __resetChatBeside();
  __resetRecordChanged();
  H.posts = [];
  H.puts = [];
  H.gets = [];
  H.settings = {};
  H.threads = {};
  S.bodies = [];
  routerState.pathname = "/schedules";
  window.history.pushState({}, "", "/schedules");
});

afterEach(() => {
  cleanup();
  window.history.pushState({}, "", "/");
});

describe("where it shows", () => {
  it("is closed until it is opened, then remembered on this device", async () => {
    render(<RideAlong />);
    expect(screen.queryByTestId("chat-beside")).toBeNull();
    act(() => setChatBesideOpen(true));
    expect(await screen.findByTestId("chat-beside")).toBeInTheDocument();
    expect(window.localStorage.getItem(CHAT_BESIDE_OPEN_KEY)).toBe("1");
    // A new window on this device reads the same choice.
    cleanup();
    __resetChatBeside();
    render(<RideAlong />);
    expect(await screen.findByTestId("chat-beside")).toBeInTheDocument();
    // Closed from its own X, and remembered closed.
    fireEvent.click(screen.getByTestId("chat-beside-close"));
    await waitFor(() => expect(screen.queryByTestId("chat-beside")).toBeNull());
    expect(window.localStorage.getItem(CHAT_BESIDE_OPEN_KEY)).toBe("0");
  });

  it("the panel's code loads only when it is opened, and never on the server", () => {
    const gate = read("components/RideAlong.tsx");
    expect(gate).toMatch(/dynamic\(\s*\(\) => import\("@\/components\/ChatBesidePanel"\)/);
    expect(gate).toContain("ssr: false");
    expect(gate).not.toMatch(/from "@\/lib\/useChatStream"/);
    expect(read("lib/chatBeside.ts")).not.toMatch(/from "@\/lib\/deviceSettings"/);
  });

  it("is never on the chat itself, a pop-out or Quick Ask's window", () => {
    expect(besideShownOn("/")).toBe(false);
    expect(besideShownOn("/chat")).toBe(false);
    expect(besideShownOn("/chat/")).toBe(false);
    expect(besideShownOn("/schedules")).toBe(true);
    expect(besideShownOn("/schedules", { popout: true })).toBe(false);
    expect(besideShownOn("/schedules", { answer: true })).toBe(false);
    window.localStorage.setItem(CHAT_BESIDE_OPEN_KEY, "1");
    routerState.pathname = "/chat";
    render(<RideAlong />);
    expect(screen.queryByTestId("chat-beside")).toBeNull();
  });

  it("in a pop-out or Quick Ask's window, neither the panel nor its icon is drawn, even when stored open", async () => {
    const shell = window as unknown as { ironjarvis?: unknown };
    window.localStorage.setItem(CHAT_BESIDE_OPEN_KEY, "1");
    routerState.pathname = "/schedules";
    try {
      // The control: the main window of the desktop app draws both.
      shell.ironjarvis = { isDesktop: true, popout: { open: async () => {}, isPopout: false } };
      render(
        <>
          <TitleBar />
          <RideAlong />
        </>,
      );
      expect(await screen.findByTestId("chat-beside")).toBeInTheDocument();
      expect(screen.getByTestId("chat-beside-toggle")).toBeInTheDocument();
      cleanup();

      // A popped-out module: neither.
      shell.ironjarvis = { isDesktop: true, popout: { open: async () => {}, isPopout: true } };
      render(
        <>
          <TitleBar />
          <RideAlong />
        </>,
      );
      // The title bar reads the bridge in an effect: wait for what it draws.
      await waitFor(() => expect(screen.getByTestId("popout-badge")).toBeInTheDocument());
      expect(screen.queryByTestId("chat-beside-toggle")).toBeNull();
      expect(screen.queryByTestId("chat-beside")).toBeNull();
      cleanup();

      // Quick Ask's answer window (its own module): no panel.
      shell.ironjarvis = {
        isDesktop: true,
        popout: { open: async () => {}, isPopout: false },
        quickAsk: { isAnswerWindow: true },
      };
      render(<RideAlong />);
      await act(async () => {});
      expect(screen.queryByTestId("chat-beside")).toBeNull();
    } finally {
      delete shell.ironjarvis;
    }
  });

  it("the title bar's way in is one quiet icon, named by its label, and not on the chat", () => {
    routerState.pathname = "/schedules";
    render(<TitleBar />);
    const btn = screen.getByTestId("chat-beside-toggle");
    expect(btn.getAttribute("aria-label")).toBe(CHAT_BESIDE_WORDS);
    expect(btn.textContent).toBe(""); // an icon, not a labelled button
    expect((btn.style as unknown as Record<string, string>).WebkitAppRegion).toBe("no-drag");
    expect(btn.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(btn);
    expect(window.localStorage.getItem(CHAT_BESIDE_OPEN_KEY)).toBe("1");
    cleanup();
    routerState.pathname = "/chat";
    render(<TitleBar />);
    expect(screen.queryByTestId("chat-beside-toggle")).toBeNull();
  });

  it("Ctrl K offers it by its name, off the chat and outside a pop-out", () => {
    const src = read("components/CommandPalette.tsx");
    expect(src).toMatch(/label: CHAT_BESIDE_WORDS/);
    expect(src).toMatch(/!isChatSurface\(window\.location\.pathname\) && !isPopoutWindow\(\)\s*\n\s*\? \[chatBesideItem\(\)\]/);
    expect(src).toMatch(/run: \(\) => setChatBesideOpen\(true\)/);
  });

  it("is a sheet over the whole screen on a phone, a panel over the right on a tablet, a column beside from lg", async () => {
    window.localStorage.setItem(CHAT_BESIDE_OPEN_KEY, "1");
    render(<RideAlong />);
    const cls = (await screen.findByTestId("chat-beside")).className;
    expect(cls).toMatch(/(^| )fixed inset-0 z-50/);
    expect(cls).toContain("md:left-auto md:top-10");
    expect(cls).toContain(`md:w-[${CHAT_BESIDE_WIDTH}px]`);
    expect(cls).toContain("lg:relative lg:inset-auto");
    expect(cls).toContain(`xl:w-[var(--side-w,${CHAT_BESIDE_WIDTH}px)]`);
    // It is never part of the page it is beside.
    expect(screen.getByTestId("chat-beside").hasAttribute("data-no-page-context")).toBe(true);
    // The layout mounts it beside the page, after <main>.
    const layout = read("app/layout.tsx");
    expect(layout.indexOf("<RideAlong />")).toBeGreaterThan(layout.indexOf("</main>"));
  });
});

describe("each message carries the page as it is now", () => {
  it("sends fresh page text, its own chat and turn, and Auto tools", async () => {
    window.localStorage.setItem(CHAT_BESIDE_OPEN_KEY, "1");
    const { rerender } = render(
      <>
        <Page text="Monday backup | Every Monday at 9:00 | On" />
        <RideAlong />
      </>,
    );
    fireEvent.change(await screen.findByTestId("chat-beside-box"), { target: { value: "pause the Monday one until January" } });
    fireEvent.click(screen.getByTestId("chat-beside-send"));
    await waitFor(() => expect(S.bodies.length).toBe(1));
    const first = S.bodies[0] as { page_context: { path: string; title: string; text: string }; turn_id?: string; auto_tools?: boolean };
    expect(first.page_context.path).toBe("/schedules");
    expect(first.page_context.title).toBe("Schedules");
    expect(first.page_context.text).toContain("Monday backup | Every Monday at 9:00 | On");
    expect(first.page_context.text).not.toContain("TYPED-IN-A-BOX");
    expect(first.page_context.text).not.toContain("pause the Monday one");
    expect(first.page_context.text).not.toContain(CHAT_BESIDE_WORDS);
    expect(typeof first.turn_id).toBe("string");
    expect(first.auto_tools).toBe(true);
    await waitFor(() => expect(screen.getByText("It is paused.")).toBeInTheDocument());
    // The first save named the chat by its first words; the next message rides it.
    await waitFor(() => expect(H.puts.some((p) => p.path === "/chat/threads/new")).toBe(true));
    expect(H.puts.find((p) => p.path === "/chat/threads/new")?.body.title).toBe("pause the Monday one until January");
    await waitFor(() => expect(window.localStorage.getItem(CHAT_BESIDE_THREAD_KEY)).toBe("th_beside"));

    // The page changed; the next message carries the page as it is NOW.
    rerender(
      <>
        <Page text="Monday backup | Every Monday at 9:00 | Paused until 1 January 2027" />
        <RideAlong />
      </>,
    );
    fireEvent.change(screen.getByTestId("chat-beside-box"), { target: { value: "and the other one?" } });
    fireEvent.click(screen.getByTestId("chat-beside-send"));
    await waitFor(() => expect(S.bodies.length).toBe(2));
    const second = S.bodies[1] as { page_context: { text: string }; thread_id?: string; messages: unknown[] };
    expect(second.page_context.text).toContain("Paused until 1 January 2027");
    expect(second.thread_id).toBe("th_beside");
    expect(second.messages).toHaveLength(3);
    // "Open in Chat" carries the conversation to the chat page.
    expect(screen.getByTestId("chat-beside-open-in-chat").getAttribute("href")).toBe("/chat?thread=th_beside");
  });

  it("Turns off Auto tools when the device turned them off", async () => {
    window.localStorage.setItem(CHAT_BESIDE_OPEN_KEY, "1");
    window.localStorage.setItem(AUTO_TOOLS_STORAGE_KEY, "0");
    expect(BESIDE_AUTO_TOOLS_KEY).toBe(AUTO_TOOLS_STORAGE_KEY);
    render(<RideAlong />);
    fireEvent.change(await screen.findByTestId("chat-beside-box"), { target: { value: "hi" } });
    fireEvent.click(screen.getByTestId("chat-beside-send"));
    await waitFor(() => expect(S.bodies.length).toBe(1));
    expect("auto_tools" in S.bodies[0]).toBe(false);
  });

  it("titles a new chat by its first words, cut", () => {
    expect(besideTitle("  what  does\nthis mean? ")).toBe("what does this mean?");
    expect(besideTitle("x".repeat(80))).toHaveLength(60);
    expect(besideTitle("")).toBe(CHAT_BESIDE_WORDS);
  });
});

describe("Local only, as the chat page has it", () => {
  async function firstTurn(): Promise<Record<string, unknown>> {
    window.localStorage.setItem(CHAT_BESIDE_OPEN_KEY, "1");
    render(<RideAlong />);
    fireEvent.change(await screen.findByTestId("chat-beside-box"), { target: { value: "what is on this page?" } });
    fireEvent.click(screen.getByTestId("chat-beside-send"));
    await waitFor(() => expect(S.bodies.length).toBe(1));
    return S.bodies[0];
  }

  it("a new conversation is Local only when \"Start new chats local only\" is on, and is saved so", async () => {
    H.settings = { chat_new_local_only: true };
    const body = await firstTurn();
    expect(body.local_only).toBe(true);
    // Saved with it, so "Open in Chat" and a reopen keep it.
    await waitFor(() => expect(H.puts.some((p) => p.path === "/chat/threads/new")).toBe(true));
    expect(H.puts.find((p) => p.path === "/chat/threads/new")?.body.setup).toEqual({ local_only: true });
  });

  it("a new conversation follows the user's last Local only choice", async () => {
    window.localStorage.setItem(LOCAL_ONLY_KEY, "1");
    const body = await firstTurn();
    expect(body.local_only).toBe(true);
  });

  it("with neither, the turn and the save say nothing of it", async () => {
    const body = await firstTurn();
    expect("local_only" in body).toBe(false);
    await waitFor(() => expect(H.puts.some((p) => p.path === "/chat/threads/new")).toBe(true));
    expect("setup" in (H.puts.find((p) => p.path === "/chat/threads/new")?.body ?? {})).toBe(false);
  });

  it("\"New chat\" reads \"Start new chats local only\" as it is now, not as it was when the panel opened", async () => {
    // The panel stays mounted across pages: the setting can change under it.
    const first = await firstTurn();
    expect("local_only" in first).toBe(false);
    await waitFor(() => expect(screen.getByText("It is paused.")).toBeInTheDocument());
    H.settings = { chat_new_local_only: true };
    const fresh = screen.getByTestId("chat-beside-new");
    await waitFor(() => expect(fresh).not.toBeDisabled());
    fireEvent.click(fresh);
    await waitFor(() => expect(screen.getByTestId("chat-beside-empty")).toBeInTheDocument());
    fireEvent.change(screen.getByTestId("chat-beside-box"), { target: { value: "and now?" } });
    fireEvent.click(screen.getByTestId("chat-beside-send"));
    await waitFor(() => expect(S.bodies.length).toBe(2));
    expect(S.bodies[1].local_only).toBe(true);
    expect("thread_id" in S.bodies[1] && S.bodies[1].thread_id).toBeFalsy();
  });

  it("a kept conversation follows its saved setup, not the new-chat default", async () => {
    window.localStorage.setItem(CHAT_BESIDE_THREAD_KEY, "th_local");
    H.threads.th_local = { messages: [{ role: "user", content: "earlier" }], setup: { local_only: true } };
    let body = await firstTurn();
    expect(body.local_only).toBe(true);
    expect(body.thread_id).toBe("th_local");
    cleanup();
    __resetChatBeside();
    S.bodies = [];
    // A kept chat that is not Local only stays as it was saved, even with the setting on.
    window.localStorage.setItem(CHAT_BESIDE_THREAD_KEY, "th_cloud");
    H.threads.th_cloud = { messages: [{ role: "user", content: "earlier" }], setup: {} };
    H.settings = { chat_new_local_only: true };
    body = await firstTurn();
    expect(body.thread_id).toBe("th_cloud");
    expect("local_only" in body).toBe(false);
  });
});

describe("a landed card makes the page read its rows again", () => {
  function Listener({ match, onHit }: { match: string; onHit: () => void }) {
    useRecordChanged(match, onHit);
    return null;
  }

  const card: ConfigChangeCard = {
    kind: "change",
    title: "Paused until 1 January 2027",
    key: "schedule.Monday backup",
    label: "Schedule “Monday backup”",
    old: "cron 0 9 * * 1",
    new: "cron 0 9 * * 1 (paused until 1 January 2027)",
    change_id: "rec_1",
  } as ConfigChangeCard;

  it("once when it lands, again when it is undone, and only on its own page", async () => {
    const schedules = vi.fn();
    const watchers = vi.fn();
    const settings = vi.fn();
    const settle = vi.fn();
    const { rerender } = render(
      <>
        <Listener match={RECORD_KEY_PREFIXES.schedules} onHit={schedules} />
        <Listener match={RECORD_KEY_PREFIXES.watchers} onHit={watchers} />
        <Listener match="setting" onHit={settings} />
        <ConfigCards cards={[card]} onSettle={settle} />
      </>,
    );
    expect(schedules).toHaveBeenCalledTimes(1);
    expect(watchers).not.toHaveBeenCalled();
    expect(settings).not.toHaveBeenCalled();
    // Drawn again (a re-render, the chat reopened): not said again.
    rerender(
      <>
        <Listener match={RECORD_KEY_PREFIXES.schedules} onHit={schedules} />
        <ConfigCards cards={[{ ...card }]} onSettle={settle} />
      </>,
    );
    expect(schedules).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByText("Undo"));
    await waitFor(() => expect(settle).toHaveBeenCalled());
    expect(schedules).toHaveBeenCalledTimes(2);
  });

  it("a setting's card reaches the Settings page, not a record page", () => {
    const settings = vi.fn();
    const schedules = vi.fn();
    render(
      <>
        <Listener match="setting" onHit={settings} />
        <Listener match={RECORD_KEY_PREFIXES.schedules} onHit={schedules} />
      </>,
    );
    act(() => emitRecordChanged("device.theme", "landed", "rec_9"));
    expect(settings).toHaveBeenCalledTimes(1);
    expect(schedules).not.toHaveBeenCalled();
    expect(isSettingKey("schedule.x")).toBe(false);
    expect(isSettingKey("double_check")).toBe(true);
  });

  it("the pages that list records subscribe, each on its own prefix", () => {
    const pages: [string, RegExp][] = [
      ["app/schedules/page.tsx", /useRecordChanged\(RECORD_KEY_PREFIXES\.schedules, reload\)/],
      ["components/reflex/WatchersPanel.tsx", /useRecordChanged\(RECORD_KEY_PREFIXES\.watchers, reload\)/],
      ["app/reflex/page.tsx", /useRecordChanged\(RECORD_KEY_PREFIXES\.rules, reload\)/],
      ["components/workflow/SavedWorkflows.tsx", /useRecordChanged\(RECORD_KEY_PREFIXES\.workflows, reload\)/],
      ["components/workflow/WorkflowCanvas.tsx", /useRecordChanged\(RECORD_KEY_PREFIXES\.workflows, refreshDefs\)/],
      ["components/settings/SettingsHome.tsx", /useRecordChanged\("setting",/],
    ];
    for (const [file, rx] of pages) expect(read(file), file).toMatch(rx);
  });

  it("Settings keeps a value the user is still editing", () => {
    const original = { a: 1, b: "x" };
    const form = { a: 1, b: "typed" };
    expect(mergeFresh(form, original, { a: 2, b: "y", c: true })).toEqual({ a: 2, b: "typed", c: true });
  });
});

describe("the row's words", () => {
  it("a schedule paused until a day says the day", () => {
    expect(pausedUntilWords("2027-01-01T00:00:00")).toBe("Paused until 1 January 2027");
    expect(pausedUntilWords("2027-03-09")).toBe("Paused until 9 March 2027");
    expect(pausedUntilWords(null)).toBe("Paused");
    expect(pausedUntilWords("soon")).toBe("Paused");
    expect(read("app/schedules/page.tsx")).toContain("{pausedUntilWords(s.resume_at)}");
  });
});
