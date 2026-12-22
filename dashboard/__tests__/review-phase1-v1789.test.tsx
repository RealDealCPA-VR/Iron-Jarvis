/**
 * Phase 1 (v1.789.0) regression tests for confirmed live bugs B3, B4, B7, B8,
 * B9, and B10 (dashboard side).
 *
 * Every test drives the REAL components and route handlers with mocked network
 * seams only — falsifiable against reverting each individual fix.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    FakeApiError,
    pathname: "/settings",
    push: vi.fn(),
    redirectCalls: [] as string[],
    responses: {} as Record<string, unknown>,
    posts: [] as { path: string; body: unknown }[],
    postAnswers: {} as Record<string, unknown>,
    health: {
      default_provider: "claude-cli",
      default_model: "claude-opus-4-6",
      providers: [] as Record<string, unknown>[],
    },
    models: [] as Record<string, unknown>[],
  };
});

vi.mock("next/navigation", () => ({
  redirect: (url: string) => {
    H.redirectCalls.push(url);
    throw new Error(`NEXT_REDIRECT:${url}`);
  },
  usePathname: () => H.pathname,
  useRouter: () => ({ push: H.push, replace: vi.fn(), refresh: vi.fn(), prefetch: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: React.ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "http://127.0.0.1:18787",
  ijToken: () => "",
  flattenDetail: (d: unknown) => String(d),
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn((path: string) => {
    const val = H.responses[path];
    if (val instanceof Error) return Promise.reject(val);
    if (val !== undefined) return Promise.resolve(val);
    if (path === "/chat/threads") return Promise.resolve({ threads: [] });
    if (path === "/projects") return Promise.resolve({ projects: [] });
    return Promise.resolve({});
  }),
  post: vi.fn((path: string, body?: unknown) => {
    H.posts.push({ path, body });
    if (path in H.postAnswers) return Promise.resolve(H.postAnswers[path]);
    return Promise.resolve({ ok: true });
  }),
  put: vi.fn(() => Promise.resolve({})),
  patch: vi.fn(() => Promise.resolve({})),
  del: vi.fn(() => Promise.resolve({})),
}));

vi.mock("@/lib/useApi", () => {
  const read = (path: string | null) => ({
    data: path ? (H.responses[path] ?? null) : null,
    error: null,
    loading: false,
    reload: () => {},
  });
  return { useApi: read, usePolledApi: read };
});

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    unauthorized: false,
    requestError: false,
    checking: false,
    health: H.health,
    refresh: vi.fn(),
  }),
}));

vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: H.models, usable: H.models, loading: false }),
}));

vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));

vi.mock("framer-motion", async () => {
  const { createElement, Fragment } = await import("react");
  const strip = (tag: string) => (props: Record<string, unknown>) => {
    const rest: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(props)) {
      if (!["initial", "animate", "exit", "transition", "variants", "layout"].includes(k)) rest[k] = v;
    }
    return createElement(tag, rest);
  };
  const motion = new Proxy({} as Record<string, unknown>, { get: (_t, tag) => strip(String(tag)) });
  return {
    m: motion,
    motion,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => createElement(Fragment, null, children),
  };
});

vi.mock("@/components/connections/RestHookups", () => ({ RestHookups: () => null }));
vi.mock("@/components/connections/IronProxyCard", () => ({ IronProxyCard: () => null }));
vi.mock("@/components/BrandGlyph", () => ({ ProviderMark: () => null, BrandGlyph: () => null }));
vi.mock("@/components/terminal/FilesPanel", () => ({
  FilesPanel: ({ folder }: { folder: string | null }) => <div data-testid="files-panel">{folder}</div>,
}));
vi.mock("next/dynamic", () => ({
  default: (loader: () => Promise<unknown>) => {
    if (!String(loader).includes("ConnectionsHome")) return () => null;
    return function DynamicConnectionsHome(props: Record<string, unknown>) {
      const [Comp, setComp] = React.useState<React.ComponentType<Record<string, unknown>> | null>(null);
      React.useEffect(() => {
        let live = true;
        void loader().then((m) => {
          if (!live) return;
          const resolved = (m as { default?: React.ComponentType<Record<string, unknown>> })?.default ?? m;
          setComp(() => resolved as React.ComponentType<Record<string, unknown>>);
        });
        return () => {
          live = false;
        };
      }, []);
      return Comp ? React.createElement(Comp, props) : null;
    };
  },
}));

import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import DirectoryPage from "@/components/settings/pages/DirectoryPage";
import SecretsPage from "@/components/settings/pages/SecretsPage";
import { ConnectionsHome } from "@/components/settings/ConnectionsHome";
import { HarnessSession } from "@/components/harness/HarnessSession";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { AppSidebar } from "@/components/AppSidebar";
import { PIN_KEY } from "@/lib/surfaces";
import { LOCATION_CHANGE_EVENT, matchesRelocated } from "@/lib/relocated";
import { SETTINGS_OPEN_EVENT, type SettingsTarget } from "@/lib/settingsOpen";
import { useFocusRef } from "@/lib/useFocusRef";
import { SettingsHome } from "@/components/settings/SettingsHome";
import IntegrationsPage from "@/app/integrations/page";
import LessonsPage from "@/app/lessons/page";
import LtmPage from "@/app/ltm/page";
import HelpPage from "@/app/help/page";

const NET = { timeout: 5000 };

const terminal: SessionTerminalApi = {
  find: () => null,
  open: async () => null,
  render: () => <div data-testid="term-body" />,
  close: () => {},
};

class SseFeed {
  private ctl: ReadableStreamDefaultController<Uint8Array> | null = null;
  private enc = new TextEncoder();
  response(): Response {
    const body = new ReadableStream<Uint8Array>({
      start: (c) => {
        this.ctl = c;
      },
    });
    return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }
  frame(event: string, data: unknown): void {
    this.ctl?.enqueue(this.enc.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
  }
}

function before(a: Element, b: Element): boolean {
  return Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
}

beforeEach(() => {
  H.pathname = "/settings";
  H.push.mockReset();
  H.redirectCalls = [];
  H.responses = {};
  H.posts = [];
  H.postAnswers = {};
  H.health = { default_provider: "claude-cli", default_model: "claude-opus-4-6", providers: [] };
  H.models = [];
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

/* ------------------------------------------------------------------ B3 */
describe("B3 — CPA practice connectors grouped separately and honest about unwired tools", () => {
  it("groups QuickBooks, TaxDome, Karbon, ShareFile, and DocuSign under Practice & tax apps (never AI models)", async () => {
    const mk = (provider: string, display_name: string, extra: Record<string, unknown> = {}) => ({
      provider,
      display_name,
      method: "api_key",
      supports_oauth: false,
      supports_api_key: true,
      connected: false,
      status: "disconnected",
      account: "",
      source: "",
      scopes: [],
      ...extra,
    });
    H.responses["/connections"] = {
      connections: [
        mk("anthropic", "Anthropic (Claude)"),
        mk("dropbox", "Dropbox (memory)", { method: "oauth", supports_oauth: true, supports_api_key: false }),
        mk("pixio", "Pixio (creative media)"),
        mk("quickbooks_online", "QuickBooks Online", { method: "oauth", supports_oauth: true, supports_api_key: false }),
        mk("taxdome", "TaxDome", { connected: true, status: "connected", source: "vault" }),
        mk("karbon", "Karbon"),
        mk("sharefile", "ShareFile", { method: "oauth", supports_oauth: true, supports_api_key: false }),
        mk("docusign", "DocuSign", { method: "oauth", supports_oauth: true, supports_api_key: false }),
      ],
    };
    H.responses["/routing/quality"] = { bar: 0.75, min_samples: 3, rows: [] };
    H.responses["/fleet"] = { nodes: [] };
    H.postAnswers["/connections/taxdome/test"] = {
      ok: false,
      kind: "not_wired",
      detail: "taxdome credentials are saved, but live check and tools are not wired yet",
      title: "TaxDome is not yet connected to tools",
      fix: "Your credentials stay saved in the vault, but no live check or tools are wired for this app yet.",
    };

    render(<ConnectionsPage />);

    const aiHeading = await screen.findByRole("heading", { name: /AI models/i });
    const practiceHeading = await screen.findByRole("heading", { name: /Practice & tax apps/i });
    expect(before(aiHeading, practiceHeading)).toBe(true);

    const practiceIds = ["quickbooks_online", "taxdome", "karbon", "sharefile", "docusign"];
    for (const id of practiceIds) {
      const card = document.getElementById(`conn-card-${id}`);
      expect(card, id).not.toBeNull();
      expect(before(practiceHeading, card!), `${id} under Practice & tax apps`).toBe(true);
      expect(within(card!).getByTestId("conn-unwired-note").textContent).toMatch(/Not yet connected to tools/i);
    }

    // Connected TaxDome card shows honest amber status, hides "Make default", and warns on Test.
    const tdCard = document.getElementById("conn-card-taxdome")!;
    expect(within(tdCard).getByTestId("conn-status-pill").textContent).toMatch(/Saved · no tools yet/i);
    expect(within(tdCard).queryByRole("button", { name: /Make default/i })).toBeNull();

    fireEvent.click(within(tdCard).getByRole("button", { name: /Test/i }));
    await waitFor(() =>
      expect(tdCard.textContent).toMatch(/TaxDome is not yet connected to tools/),
    );
  });

  it("DirectoryPage renders unwired TaxDome with Saved · no tools yet badge and honest detail (never Ready to use)", async () => {
    H.responses["/connectors"] = {
      connectors: [
        {
          id: "taxdome",
          name: "TaxDome",
          category: "Practice & Accounting",
          glyph: "TD",
          blurb: "Tax client portal and organizer workflow.",
          unlocks: "Client status and organizer updates.",
          connect_via: "api_key",
          scopes: [],
          docs_url: "https://taxdome.example",
          fields: [{ name: "key", label: "API key", kind: "secret", required: true }],
          provider: "taxdome",
          connected: true,
          status: "not_wired",
          not_wired: true,
          tools_loaded: 0,
          detail: "TaxDome credentials are saved, but live check and tools are not yet wired up.",
        },
      ],
      categories: ["Practice & Accounting"],
    };
    H.responses["/mcp/import/sources"] = { sources: [] };
    H.responses["/mcp/servers"] = { servers: [] };

    render(<DirectoryPage />);

    const card = await screen.findByTestId("connector-card-taxdome", {}, NET);
    expect(within(card).getByTestId("connector-not-wired-badge-taxdome").textContent).toBe(
      "Saved · no tools yet",
    );
    expect(within(card).getByTestId("connector-not-wired-taxdome").textContent).toMatch(
      /TaxDome credentials are saved, but live check and tools are not yet wired up\./,
    );
    expect(card.textContent).not.toMatch(/Ready to use/i);
    expect(card.textContent).not.toMatch(/didn't accept this key/i);
  });
});

/* ------------------------------------------------------------------ B4 & B9 */
describe("B4 & B9 — Chat › Code mid-session Local only pill, ModelMenu filter, and single Thinking row", () => {
  function seedSession(localOnly: boolean) {
    H.models = [
      {
        provider: "ollama",
        model: "qwen2.5-coder:14b",
        name: "Qwen 2.5 Coder 14B",
        kind: "local",
        available: true,
        local: true,
        stays_on_network: true,
      },
      {
        provider: "anthropic",
        model: "claude-opus-4-6",
        name: "Claude Opus 4.6",
        kind: "api",
        available: true,
        local: false,
        stays_on_network: false,
      },
    ];
    H.responses["/build/accounts"] = new H.FakeApiError("no route", 404);
    H.responses["/skills"] = { skills: [] };
    H.responses["/build/sessions/s1/skills"] = { skills: [], note: "" };
    H.responses["/build/sessions/s1"] = {
      id: "s1",
      title: "Local refactor",
      updated_at: "2026-12-22T10:00:00",
      running: false,
      waiting: false,
      archived: false,
      folder: "/work/repo",
      folder_name: "repo",
      is_project: false,
      project_id: null,
      mode: "act",
      plan: null,
      setup: {
        provider: "ollama",
        model: "qwen2.5-coder:14b",
        approval_mode: "yolo",
        local_only: localOnly,
      },
      messages: [],
      session_id: "build:s1",
      queued: [],
      turn_id: "",
    };
  }

  it("B4: shows persistent Local only header pill and filters cloud models out of ModelMenu mid-session", async () => {
    seedSession(true);
    const feed = new SseFeed();
    vi.stubGlobal("fetch", vi.fn(async () => feed.response()));

    render(
      <HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );

    const pill = await screen.findByTestId("harness-local-only-mark", {}, NET);
    expect(pill.textContent).toContain("Local only");

    // Clicking the pill opens the session actions menu with the Local only switch.
    fireEvent.click(pill);
    expect(await screen.findByTestId("harness-session-menu")).toBeTruthy();

    // Opening ModelMenu shows ONLY local models and the Local only footer line (no cloud Anthropic).
    fireEvent.click(screen.getByTitle("Switch model"));
    const menu = await screen.findByTestId("model-menu");
    expect(menu.textContent).toMatch(/Local only: models on this PC or your network/);
    expect(menu.textContent).toMatch(/Local models|Qwen/i);
    expect(menu.textContent).not.toMatch(/Anthropic|Claude Opus/i);
  });

  it("B4 control: hides header pill and shows cloud models when Local only is off", async () => {
    seedSession(false);
    const feed = new SseFeed();
    vi.stubGlobal("fetch", vi.fn(async () => feed.response()));

    render(
      <HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );

    await screen.findByTestId("harness-empty", {}, NET);
    expect(screen.queryByTestId("harness-local-only-mark")).toBeNull();

    fireEvent.click(screen.getByTitle("Switch model"));
    const menu = await screen.findByTestId("model-menu");
    expect(menu.textContent).toMatch(/Anthropic|Claude/i);
  });

  it("B9: never renders two stacked Thinking… rows while a reasoning model streams thinking tokens", async () => {
    seedSession(true);
    const feed = new SseFeed();
    vi.stubGlobal("fetch", vi.fn(async () => feed.response()));

    render(
      <HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
    );

    await screen.findByTestId("harness-empty", {}, NET);
    fireEvent.change(screen.getByTestId("harness-input"), { target: { value: "fix the helper" } });
    await act(async () => {
      fireEvent.keyDown(screen.getByTestId("harness-input"), { key: "Enter" });
    });

    // Before thinking tokens arrive: the single fallback spinner row is visible.
    expect(await screen.findByTestId("harness-live-thinking", {}, NET)).toBeTruthy();

    // Once thinking tokens stream: ThinkingDisclosure renders and the fallback spinner disappears!
    await act(async () => {
      feed.frame("thinking", { text: "Inspecting the helper module first." });
    });

    await waitFor(() => {
      expect(screen.queryByTestId("harness-live-thinking")).toBeNull();
    }, NET);
    const thinkingNodes = screen.getAllByText(/Thinking…/);
    expect(thinkingNodes).toHaveLength(1);
  });
});

/* ------------------------------------------------------------------ B7 */
describe("B7 — SecretsPage placeholder matches lowercase vault key convention", () => {
  it("uses lowercase openai_api_key placeholder instead of ALL-CAPS OPENAI_API_KEY", () => {
    H.responses["/secrets"] = { secrets: [] };
    H.responses["/connectors"] = { connectors: [] };
    render(<SecretsPage />);
    expect(screen.getByPlaceholderText("openai_api_key")).toBeInTheDocument();
    expect(screen.queryByPlaceholderText("OPENAI_API_KEY")).toBeNull();
  });
});

/* ------------------------------------------------------------------ B8 */
describe("B8 — ConnectionsHome Discover links target the real destinations", () => {
  it("Another computer opens Settings › Connections › computers and Model servers navigates in-place with focus", () => {
    const onGo = vi.fn();
    window.history.replaceState(null, "", "/settings");
    const openEvents: SettingsTarget[] = [];
    let locEvents = 0;
    const onOpen = (e: Event) => openEvents.push((e as CustomEvent<SettingsTarget>).detail);
    const onLoc = () => {
      locEvents += 1;
    };
    window.addEventListener(SETTINGS_OPEN_EVENT, onOpen);
    window.addEventListener(LOCATION_CHANGE_EVENT, onLoc);
    try {
      render(<ConnectionsHome onGo={onGo} />);

      const remoteDoor = screen.getByTestId("connections-door-remote");
      expect(remoteDoor.tagName).toBe("BUTTON");
      fireEvent.click(remoteDoor);
      expect(onGo).toHaveBeenCalledWith("connections", "connections-computers");

      const serversDoor = screen.getByTestId("connections-door-model-servers");
      expect(serversDoor.getAttribute("href")).toBe("/settings?section=connections-accounts&focus=endpoints");
      fireEvent.click(serversDoor);
      expect(window.location.search).toBe("?section=connections-accounts&focus=endpoints");
      expect(openEvents).toEqual([{ section: "connections-accounts", focus: "endpoints" }]);
      expect(locEvents).toBeGreaterThanOrEqual(1);
    } finally {
      window.removeEventListener(SETTINGS_OPEN_EVENT, onOpen);
      window.removeEventListener(LOCATION_CHANGE_EVENT, onLoc);
    }
  });

  it("useFocusRef reacts to SETTINGS_OPEN_EVENT even when the target card is already mounted", async () => {
    window.history.replaceState(null, "", "/settings#connections-accounts");
    const scrollSpy = vi.fn();
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      value: scrollSpy,
      writable: true,
      configurable: true,
    });
    function MountedCard() {
      const ref = useFocusRef<HTMLDivElement>("endpoints");
      return <div ref={ref} data-testid="mounted-endpoints-card" />;
    }
    render(<MountedCard />);
    expect(scrollSpy).not.toHaveBeenCalled();

    // Card is already mounted — firing SETTINGS_OPEN_EVENT with focus="endpoints" scrolls & flashes it!
    await act(async () => {
      window.dispatchEvent(
        new CustomEvent<SettingsTarget>(SETTINGS_OPEN_EVENT, {
          detail: { section: "connections-accounts", focus: "endpoints" },
        }),
      );
      await new Promise((r) => window.requestAnimationFrame(() => r(undefined)));
    });
    expect(scrollSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("mounted-endpoints-card").classList.contains("ring-2")).toBe(true);
  });
});

/* ------------------------------------------------------------------ B10 */
describe("B10 — Single-hop query-preserving redirects, pinned-redirect highlight, and Help catalog", () => {
  it("redirects /integrations, /lessons, and /ltm in a single hop forwarding query params", async () => {
    await expect(
      IntegrationsPage({ searchParams: Promise.resolve({ focus: "endpoints" }) }),
    ).rejects.toThrow("NEXT_REDIRECT:");
    expect(H.redirectCalls.at(-1)).toBe("/settings?focus=endpoints&section=connections-accounts");

    await expect(
      LessonsPage({ searchParams: Promise.resolve({ q: "tax" }) }),
    ).rejects.toThrow("NEXT_REDIRECT:");
    expect(H.redirectCalls.at(-1)).toBe("/memory?q=tax&scope=lessons");

    await expect(
      LtmPage({ searchParams: Promise.resolve({ view: "graph" }) }),
    ).rejects.toThrow("NEXT_REDIRECT:");
    expect(H.redirectCalls.at(-1)).toBe("/memory?view=graph&scope=longterm");
  });

  it("highlights pinned RELOCATED routes in AppSidebar when pathname + query match the canonical target", async () => {
    expect(matchesRelocated("/connections", "/settings", "?section=connections-accounts")).toBe(true);
    expect(matchesRelocated("/connections", "/settings", "?section=connections-secrets")).toBe(false);
    expect(matchesRelocated("/connections", "/settings", "", "#connections-accounts")).toBe(true);
    expect(matchesRelocated("/kanban", "/sessions", "?view=board")).toBe(true);
    expect(matchesRelocated("/kanban", "/sessions", "")).toBe(false);

    window.localStorage.setItem(PIN_KEY, JSON.stringify(["/connections", "/kanban"]));
    H.pathname = "/settings";
    window.history.replaceState(null, "", "/settings?section=connections-accounts");

    const { rerender } = render(<AppSidebar />);
    const pins = await screen.findByTestId("sidebar-pins");
    const connPin = within(pins).getByRole("link", { name: /Connections/i });
    const boardPin = within(pins).getByRole("link", { name: /Board/i });
    await waitFor(() => expect(connPin.getAttribute("aria-current")).toBe("page"));
    expect(boardPin.getAttribute("aria-current")).toBeNull();

    // Navigate to /sessions?view=board -> Board pin lights up, Connections turns off.
    H.pathname = "/sessions";
    window.history.replaceState(null, "", "/sessions?view=board");
    rerender(<AppSidebar />);
    await waitFor(() => expect(boardPin.getAttribute("aria-current")).toBe("page"));
    expect(connPin.getAttribute("aria-current")).toBeNull();
  });

  it("AppSidebar updates active pin on same-pathname query transitions via Navigation API and SettingsHome section changes", async () => {
    window.localStorage.setItem(PIN_KEY, JSON.stringify(["/connections", "/kanban"]));

    // 1. Same-pathname Navigation API transition: /sessions -> /sessions?view=board (pathname unchanged!)
    const fakeNav = new EventTarget();
    Object.defineProperty(window, "navigation", { value: fakeNav, configurable: true, writable: true });
    try {
      H.pathname = "/sessions";
      window.history.replaceState(null, "", "/sessions");
      render(<AppSidebar />);
      const pins = await screen.findByTestId("sidebar-pins");
      const boardPin = within(pins).getByRole("link", { name: /Board/i });
      expect(boardPin.getAttribute("aria-current")).toBeNull();

      act(() => {
        window.history.replaceState(null, "", "/sessions?view=board");
        fakeNav.dispatchEvent(new Event("currententrychange"));
      });
      await waitFor(() => expect(boardPin.getAttribute("aria-current")).toBe("page"));

      act(() => {
        window.history.replaceState(null, "", "/sessions");
        fakeNav.dispatchEvent(new Event("currententrychange"));
      });
      await waitFor(() => expect(boardPin.getAttribute("aria-current")).toBeNull());
    } finally {
      Reflect.deleteProperty(window, "navigation");
    }

    cleanup();

    // 2. SettingsHome.goTo() / syncHash() clears lingering ?section= query and updates AppSidebar pin highlight!
    H.pathname = "/settings";
    H.responses["/settings/schema"] = {
      groups: [
        { id: "models", label: "Models", description: "Models" },
        { id: "connections", label: "Connections", description: "Connections" },
      ],
      settings: [
        { key: "default_model", label: "Default model", group: "models", section: "", type: "string" },
        { key: "lan_access", label: "LAN", group: "connections", section: "", type: "bool" },
      ],
    };
    H.responses["/settings/values?device_id=test"] = { values: {} };
    window.history.replaceState(null, "", "/settings?section=connections-accounts");

    render(
      <>
        <AppSidebar />
        <SettingsHome />
      </>,
    );

    const pins2 = await screen.findByTestId("sidebar-pins");
    const connPin2 = within(pins2).getByRole("link", { name: /Connections/i });
    await waitFor(() => expect(connPin2.getAttribute("aria-current")).toBe("page"));

    // Click "Another computer" in ConnectionsHome (invokes SettingsHome.goTo("connections", "connections-computers"))!
    const remoteDoor = await screen.findByTestId("connections-door-remote", {}, NET);
    fireEvent.click(remoteDoor);

    // syncHash must strip lingering ?section=connections-accounts and replace with #connections-computers!
    await waitFor(() => {
      expect(window.location.search).toBe("");
      expect(window.location.hash).toBe("#connections-computers");
      expect(connPin2.getAttribute("aria-current")).toBeNull();
    });
  });

  it("HelpPage SUBSYSTEMS stays aligned with canonical SURFACES routes and labels", () => {
    H.responses["/helpdocs"] = { docs: [] };
    render(<HelpPage />);

    // Direct canonical links for relocated surfaces (no redirect hop) + modern surfaces included.
    const allLinks = screen.getAllByRole("link");
    const byHref = new Map<string, string[]>();
    for (const a of allLinks) {
      const href = a.getAttribute("href") ?? "";
      const list = byHref.get(href) ?? [];
      list.push(a.textContent ?? "");
      byHref.set(href, list);
    }
    expect(byHref.get("/plugins")?.some((t) => t.includes("Plug-ins"))).toBe(true);
    expect(byHref.get("/improvements")?.some((t) => t.includes("Improvements"))).toBe(true);
    expect(byHref.get("/reflex")?.some((t) => t.includes("Rules"))).toBe(true);
    expect(byHref.get("/memory")?.some((t) => t.includes("Memory"))).toBe(true);
    expect(byHref.get("/settings?section=connections-accounts")?.some((t) => t.includes("Connections"))).toBe(true);
    expect(screen.queryByText("Memory & long-term memory")).toBeNull();
    expect(screen.queryByText("Connections & secrets")).toBeNull();
  });
});
