/**
 * @guide panel UX in Chat:
 *
 *  1. Guide (`builtin:guide` or bare `guide`) is a read-only reference advisor
 *     with no action tools, so its panel replies never offer the misleading
 *     `Have guide do this` (`panel-hand-off`) button; actionable built-in
 *     agents (`builtin:builder`) and custom dynamic agents (`dynamic:*`) keep
 *     `Have <agent> do this`.
 *  2. Server-derived `doors` returned on `POST /chat/panel` entries (such as
 *     Microsoft 365 Connect + Handbook setup steps under `@guide how to add my
 *     outlook`) render via `DoorsStrip`, persist in the saved thread payload,
 *     restore when the thread is reloaded (including daemon-appended threads),
 *     and navigate when clicked.
 */

import type React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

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
    navigated: [] as string[],
    api: {
      posts: [] as { path: string; body: Record<string, unknown> }[],
      puts: [] as { path: string; body: Record<string, unknown> }[],
      getResponses: {} as Record<string, unknown>,
      postResponses: {} as Record<string, unknown>,
    },
    stream: { bodies: [] as Record<string, unknown>[] },
  };
});

vi.mock("next/link", () => ({
  default: ({ children, href, onClick, ...rest }: React.ComponentProps<"a">) => (
    <a
      href={href}
      onClick={(e) => {
        onClick?.(e);
        if (!e.defaultPrevented && typeof href === "string") {
          e.preventDefault();
          H.navigated.push(href);
        }
      }}
      {...rest}
    >
      {children}
    </a>
  ),
}));

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    const r = H.api.getResponses[path];
    if (typeof r === "function") return (r as () => unknown)();
    return r === undefined ? {} : r;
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
    return {
      id: m && m[1] !== "new" ? m[1] : "t1",
      title: "Outlook help",
      updated_at: `2026-12-31T12:00:0${H.api.puts.length}Z`,
    };
  },
  del: async () => ({}),
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: H.FakeStreamError,
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    run: async (body: Record<string, unknown>, onDelta: (d: string, f: string) => void) => {
      H.stream.bodies.push(body);
      onDelta("Noted.", "Noted.");
      return {
        reply: "Noted.",
        route: { requested: "", provider: "mock", model: "mock", reason: "default" },
        tools_used: [],
        remembered: [],
      };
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
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import ChatPage from "@/app/chat/page";
import { CODING_OFFER_HREF } from "@/lib/codingStart";

const GUIDE = {
  mention: "guide",
  name: "guide",
  kind: "builtin",
  source: "builtin",
  description: "Answers how Iron Jarvis works",
  healthy: true,
  delegable: false,
};

const BUILDER = {
  mention: "builder",
  name: "builder",
  kind: "builtin",
  source: "builtin",
  description: "Builds things",
  healthy: true,
  delegable: true,
};

const TAXPRO = {
  mention: "taxpro",
  name: "custom:taxpro",
  kind: "dynamic",
  source: "dynamic",
  description: "Tax advisor",
  healthy: true,
  delegable: true,
};

const OUTLOOK_DOORS = [
  {
    href: "/settings?section=connections-apps",
    label: "Connect Microsoft 365 in Settings",
  },
  {
    href: "/help?guide=handbook&section=microsoft-365-locked-down-for-client-data",
    label: "Read the Microsoft 365 setup steps",
  },
];

beforeEach(() => {
  H.navigated.length = 0;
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
    "/agents/mentionable": { agents: [GUIDE, BUILDER, TAXPRO] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": { actions: [] },
    "/chat/approvals/pending": { approvals: [] },
  };
  window.history.replaceState({}, "", "/chat");
  window.localStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function box() {
  return screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
}

async function catalogReady(mention = "guide") {
  await waitFor(() => expect(box()).toBeTruthy());
  fireEvent.change(box(), { target: { value: `@${mention.slice(0, 2)}` } });
  await screen.findByRole("option", { name: new RegExp(mention) });
  fireEvent.change(box(), { target: { value: "" } });
}

async function sendMessage(text: string) {
  fireEvent.change(box(), { target: { value: text } });
  fireEvent.keyDown(box(), { key: "Enter" });
}

function lastSavedMessages() {
  const saved = H.api.puts.filter((p) => p.path.startsWith("/chat/threads/")).at(-1);
  return (saved?.body.messages ?? []) as {
    role: string;
    content: string;
    panelWho?: string;
    panelThreadId?: string;
    doors?: { href: string; label: string }[];
  }[];
}

describe("@guide panel hand-off suppression", () => {
  it("does not render 'Have guide do this' on builtin:guide replies, while builtin:builder keeps 'Have builder do this'", async () => {
    H.api.postResponses["/chat/panel"] = (body: Record<string, unknown>) => {
      const msg = String(body.message ?? "");
      if (msg.includes("@guide")) {
        return {
          mode: "panel",
          thread_id: "athr-guide",
          entries: [
            { who: "user", content: msg, at: "2026-12-31T10:00:00Z" },
            {
              who: "builtin:guide",
              content: "Open the Directory in Settings › Connections and choose Microsoft 365.",
              at: "2026-12-31T10:00:02Z",
            },
          ],
          spoke: ["builtin:guide"],
          skipped: [],
          unknown_mentions: [],
        };
      }
      return {
        mode: "panel",
        thread_id: "athr-builder",
        entries: [
          { who: "user", content: msg, at: "2026-12-31T10:01:00Z" },
          {
            who: "builtin:builder",
            content: "I can draft that memo in three sections.",
            at: "2026-12-31T10:01:02Z",
          },
        ],
        spoke: ["builtin:builder"],
        skipped: [],
        unknown_mentions: [],
      };
    };

    render(<ChatPage />);
    await catalogReady("guide");
    await sendMessage("@guide how to add my outlook");
    await screen.findByText("Open the Directory in Settings › Connections and choose Microsoft 365.");

    expect(await screen.findByTestId("addressee-strip")).toHaveTextContent(/Talking to guide/);
    expect(screen.queryByTestId("panel-hand-off")).toBeNull();
    expect(screen.queryByText(/Have guide do this/i)).toBeNull();

    // Control: an actionable built-in agent still renders Have builder do this.
    await sendMessage("@builder how would you structure the memo?");
    await screen.findByText("I can draft that memo in three sections.");
    const handOff = await screen.findByTestId("panel-hand-off");
    expect(handOff).toHaveTextContent("Have builder do this");
  });

  it("also suppresses hand-off for bare 'guide' while keeping it for custom dynamic agents", async () => {
    H.api.getResponses["/chat/threads/t-bare"] = {
      id: "t-bare",
      title: "Guide",
      messages: [
        { role: "user", content: "@guide where are backups?" },
        { role: "assistant", content: "In Settings › System.", panelWho: "guide", panelThreadId: "athr1" },
      ],
    };
    window.history.replaceState({}, "", "/chat?thread=t-bare");
    render(<ChatPage />);
    await screen.findByText("In Settings › System.");
    expect(screen.queryByTestId("panel-hand-off")).toBeNull();

    cleanup();
    H.api.getResponses["/chat/threads/t-dyn"] = {
      id: "t-dyn",
      title: "Tax",
      messages: [
        { role: "user", content: "@taxpro review this plan" },
        { role: "assistant", content: "Looks solid.", panelWho: "dynamic:taxpro", panelThreadId: "athr2" },
      ],
    };
    window.history.replaceState({}, "", "/chat?thread=t-dyn");
    render(<ChatPage />);
    await screen.findByText("Looks solid.");
    expect(await screen.findByTestId("panel-hand-off")).toHaveTextContent("Have taxpro do this");
  });
});

describe("@guide panel doors rendering, persistence, reload, and navigation", () => {
  it("renders doors from the panel response, persists them in the saved thread, restores on reload, and navigates on click", async () => {
    const replyText =
      "Open the Directory in Settings › Connections, choose Microsoft 365 (Outlook, Calendar, OneDrive), and sign in.";
    H.api.postResponses["/chat/panel"] = () => ({
      mode: "panel",
      thread_id: "athr-m365",
      entries: [
        { who: "user", content: "@guide how to add my outlook", at: "2026-12-31T10:00:00Z" },
        {
          who: "builtin:guide",
          content: replyText,
          at: "2026-12-31T10:00:02Z",
          doors: OUTLOOK_DOORS,
        },
      ],
      spoke: ["builtin:guide"],
      skipped: [],
      unknown_mentions: [],
    });

    render(<ChatPage />);
    await catalogReady("guide");
    await sendMessage("@guide how to add my outlook");
    await screen.findByText(replyText);

    // Both doors render immediately under the @guide reply, with no hand-off button.
    const connectLink = await screen.findByRole("link", { name: OUTLOOK_DOORS[0].label });
    const stepsLink = await screen.findByRole("link", { name: OUTLOOK_DOORS[1].label });
    expect(connectLink).toHaveAttribute("href", OUTLOOK_DOORS[0].href);
    expect(stepsLink).toHaveAttribute("href", OUTLOOK_DOORS[1].href);
    expect(screen.queryByTestId("panel-hand-off")).toBeNull();

    // Doors persist in the saved thread PUT payload.
    await waitFor(() => {
      const savedReply = lastSavedMessages().at(-1);
      expect(savedReply?.panelWho).toBe("builtin:guide");
      expect(savedReply?.doors).toEqual(OUTLOOK_DOORS);
    });
    const persistedMessages = lastSavedMessages();

    // Reload the saved thread from GET /chat/threads/t1 and verify both doors restore and navigate.
    cleanup();
    H.api.getResponses["/chat/threads"] = {
      threads: [{ id: "t1", title: "Outlook help", updated_at: "2026-12-31T12:00:02Z", messages: 2 }],
    };
    H.api.getResponses["/chat/threads/t1"] = {
      id: "t1",
      title: "Outlook help",
      updated_at: "2026-12-31T12:00:02Z",
      messages: persistedMessages,
    };
    window.history.replaceState({}, "", "/chat?thread=t1");
    render(<ChatPage />);
    await screen.findByText(replyText);

    const reloadedConnect = await screen.findByRole("link", { name: OUTLOOK_DOORS[0].label });
    const reloadedSteps = await screen.findByRole("link", { name: OUTLOOK_DOORS[1].label });
    expect(reloadedConnect).toHaveAttribute("href", OUTLOOK_DOORS[0].href);
    expect(reloadedSteps).toHaveAttribute("href", OUTLOOK_DOORS[1].href);
    expect(screen.queryByTestId("panel-hand-off")).toBeNull();

    fireEvent.click(reloadedConnect);
    fireEvent.click(reloadedSteps);
    expect(H.navigated).toEqual([OUTLOOK_DOORS[0].href, OUTLOOK_DOORS[1].href]);
    const usage = JSON.parse(window.localStorage.getItem("ironjarvis.doors.usage") ?? "{}") as Record<string, number>;
    expect(usage[OUTLOOK_DOORS[0].href]).toBe(1);
    expect(usage[OUTLOOK_DOORS[1].href]).toBe(1);
  });

  it("preserves doors when the daemon appends the panel round (`appended: true`) and wires onOpen without rendering on error lines", async () => {
    const replyText = "Connect Microsoft 365 from Settings › Connections.";
    H.api.postResponses["/chat/panel"] = () => {
      H.api.getResponses["/chat/threads/t1"] = {
        id: "t1",
        title: "Outlook help",
        updated_at: "2026-12-31T12:05:00Z",
        messages: [
          { role: "user", content: "@guide how do I connect outlook" },
          {
            role: "assistant",
            content: replyText,
            panelWho: "builtin:guide",
            panelThreadId: "athr-appended",
            doors: [...OUTLOOK_DOORS, { href: CODING_OFFER_HREF, label: "Work on this in a coding session" }],
          },
          {
            role: "assistant",
            content: "Guide could not answer right now.",
            panelWho: "builtin:guide",
            panelThreadId: "athr-appended",
            panelError: true,
            doors: [{ href: "/workflows", label: "Should not render on error" }],
          },
        ],
      };
      return {
        mode: "panel",
        thread_id: "athr-appended",
        appended: true,
        updated_at: "2026-12-31T12:05:00Z",
        entries: [],
        spoke: ["builtin:guide"],
        skipped: [],
        unknown_mentions: [],
      };
    };

    render(<ChatPage />);
    await catalogReady("guide");
    await sendMessage("@guide how do I connect outlook");
    await screen.findByText(replyText);

    expect(await screen.findByRole("link", { name: OUTLOOK_DOORS[0].label })).toHaveAttribute(
      "href",
      OUTLOOK_DOORS[0].href,
    );
    expect(await screen.findByRole("link", { name: OUTLOOK_DOORS[1].label })).toHaveAttribute(
      "href",
      OUTLOOK_DOORS[1].href,
    );
    // Error panel lines never draw doors.
    expect(screen.queryByRole("link", { name: "Should not render on error" })).toBeNull();

    // Clicking a coding-offer door runs ChatPage's real onOpen (`h.openDoor`), which prevents default link navigation.
    const codingLink = screen.getByRole("link", { name: "Work on this in a coding session" });
    fireEvent.click(codingLink);
    expect(H.navigated).toEqual([]);
  });
});
