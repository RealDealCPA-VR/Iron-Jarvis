/**
 * v1.764.0: the "Model servers on your network" card folds its server list.
 * Folded it is as tall as its neighbours: header, state, actions, one count line
 * and "Show servers". This browser remembers the choice. The "what answers your
 * chats right now" sentence is said ONCE, on the card, never again in a row.
 *
 * Real page; only the network seams are mocked (as model-server-add-keyed-v17411).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

/* ------------------------------------------------------------------ mocks */

const hooks = vi.hoisted(() => {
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
    responses: {} as Record<string, unknown>,
    posts: [] as { path: string; body: unknown }[],
    /** Answers for POST …/verify, taken in order (an Error is thrown). */
    verify: [] as unknown[],
    /** A read's error by path (status 0 = the daemon is not answering). */
    errors: {} as Record<string, { status: number; message: string }>,
    /** What answers chats by default (the daemon's health). */
    defaultProvider: "mock",
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: hooks.FakeApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => null,
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn((p: string) => Promise.resolve(hooks.responses[p] ?? {})),
  post: vi.fn((p: string, body?: unknown) => {
    hooks.posts.push({ path: p, body });
    if (p === "/fleet/nodes") return Promise.resolve({ node: { id: "box", label: "box" } });
    if (p.endsWith("/verify")) {
      const next = hooks.verify.shift() ?? { tool_use: true };
      return next instanceof Error ? Promise.reject(next) : Promise.resolve(next);
    }
    return Promise.resolve({ ok: true });
  }),
  put: vi.fn(() => Promise.resolve({})),
  patch: vi.fn(() => Promise.resolve({})),
  del: vi.fn(() => Promise.resolve({})),
}));
vi.mock("@/lib/useApi", () => {
  const read = (p: string | null) => ({
    data: p ? (hooks.responses[p] ?? null) : null,
    error: p ? (hooks.errors[p] ?? null) : null,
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
    health: { default_provider: hooks.defaultProvider, providers: [] },
    refresh: () => {},
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: () => {}, push: () => {}, refresh: () => {}, prefetch: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/",
}));
vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: React.ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("framer-motion", async () => {
  const { createElement, Fragment } = await import("react");
  const strip = (tag: string) => (props: Record<string, unknown>) => {
    const rest: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(props)) {
      if (!["initial", "animate", "exit", "transition", "variants", "layout", "whileHover", "whileTap"].includes(k)) rest[k] = v;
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
vi.mock("@/components/connections/IronProxyCard", () => ({ IronProxyCard: () => null }));
vi.mock("@/components/connections/EnvelopeCard", () => ({
  EnvelopeRowControls: () => null,
  MeasuredEndpoints: () => null,
}));
vi.mock("@/components/BrandGlyph", () => ({ ProviderMark: () => null, BrandGlyph: () => null }));

import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import { HIDE_SERVERS, MODEL_SERVERS_OPEN_KEY, MODEL_SERVERS_TITLE, SHOW_SERVERS } from "@/lib/modelServers";
import { openModelServers } from "./helpers/modelServersFold";

function customRow(over: Record<string, unknown> = {}) {
  return {
    provider: "custom",
    display_name: "Custom endpoint",
    method: "api_key",
    supports_oauth: false,
    supports_api_key: true,
    oauth_help: "",
    connected: false,
    status: "disconnected",
    account: "",
    source: "",
    scopes: [],
    ...over,
  };
}

function node(id: string, source = "user") {
  return {
    node: {
      id,
      label: id === "custom" ? "Custom endpoint" : `Box ${id}`,
      base_url: `http://192.168.1.${id.length}:8000/v1`,
      source,
      routable: true,
      default_model: "glm",
      tool_use: true,
    },
  };
}

const WORDS =
  "Your own model server is what answers your chats right now. Jarvis will use Claude (your Claude Code sign-in) instead.";
const IMPACT = {
  affected: true,
  current: { provider: "custom", label: "Your own model server" },
  replacement: { provider: "claude-cli", model: "", label: "Claude (your Claude Code sign-in)", demo: false },
  demo: false,
  words: WORDS,
};

function seed(row: Record<string, unknown>, nodes: unknown[]) {
  hooks.responses["/connections"] = { connections: [row] };
  hooks.responses["/routing/quality"] = { bar: 0.75, min_samples: 3, rows: [] };
  hooks.responses["/fleet"] = { nodes };
  hooks.responses["/integrations"] = { integrations: [] };
}

async function card() {
  render(<ConnectionsPage />);
  return (await screen.findByText(MODEL_SERVERS_TITLE)).closest("#conn-card-custom") as HTMLElement;
}

beforeEach(() => {
  hooks.responses = {};
  hooks.posts = [];
  hooks.verify = [];
  hooks.errors = {};
  hooks.defaultProvider = "mock";
  window.localStorage.clear();
});
afterEach(() => cleanup());

describe("v1.764.0: the model-server card folds its list", () => {
  it("is folded by default: one count line and Show servers, no rows and no add press", async () => {
    seed(customRow({ connected: true, status: "connected", source: "vault" }), [node("a"), node("b"), node("c")]);
    const c = await card();
    const toggle = await within(c).findByTestId("model-servers-toggle");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(within(c).getByTestId("model-servers-count").textContent).toBe("3 model servers");
    expect(toggle.textContent).toContain(SHOW_SERVERS);
    expect(within(c).queryAllByTestId("endpoint-row")).toHaveLength(0);
    expect(within(c).queryByRole("button", { name: /Add another model server/ })).toBeNull();
    // The key's own actions stay on the folded card.
    expect(within(c).getByRole("button", { name: /^Test$/ })).toBeInTheDocument();
    expect(within(c).getByText("Disconnect")).toBeInTheDocument();
    expect(window.localStorage.getItem(MODEL_SERVERS_OPEN_KEY)).toBeNull();
  });

  it("one server reads in the singular", async () => {
    seed(customRow(), [node("a")]);
    const c = await card();
    expect((await within(c).findByTestId("model-servers-count")).textContent).toBe("1 model server");
  });

  it("Show servers opens the list in place, with every row and the add press; Hide folds it; the browser remembers", async () => {
    seed(customRow(), [node("a"), node("b")]);
    const c = await card();
    fireEvent.click(await within(c).findByTestId("model-servers-toggle"));
    expect(within(c).getByTestId("model-servers-toggle").getAttribute("aria-expanded")).toBe("true");
    expect(within(c).getByTestId("model-servers-toggle").textContent).toContain(HIDE_SERVERS);
    expect(within(c).getAllByTestId("endpoint-row")).toHaveLength(2);
    expect(within(c).getByRole("button", { name: /Add another model server/ })).toBeInTheDocument();
    expect(window.localStorage.getItem(MODEL_SERVERS_OPEN_KEY)).toBe("1");
    fireEvent.click(within(c).getByTestId("model-servers-toggle"));
    expect(within(c).queryAllByTestId("endpoint-row")).toHaveLength(0);
    expect(window.localStorage.getItem(MODEL_SERVERS_OPEN_KEY)).toBeNull();
  });

  it("a browser that left it open finds it open", async () => {
    window.localStorage.setItem(MODEL_SERVERS_OPEN_KEY, "1");
    seed(customRow(), [node("a")]);
    const c = await card();
    expect(await within(c).findByTestId("endpoint-row")).toBeInTheDocument();
    expect(within(c).getByTestId("model-servers-toggle").getAttribute("aria-expanded")).toBe("true");
  });

  it("with no server yet there is no fold: the add press stands on the card", async () => {
    seed(customRow(), []);
    const c = await card();
    expect(await within(c).findByRole("button", { name: /Add a model server/ })).toBeInTheDocument();
    expect(within(c).queryByTestId("model-servers-toggle")).toBeNull();
  });

  it("the 'what answers your chats right now' sentence is said once, on the card, not again in the default's row", async () => {
    hooks.defaultProvider = "custom";
    hooks.responses["/fleet/default-after-removal?leaving=custom"] = IMPACT;
    seed(customRow({ connected: true, status: "connected", source: "vault" }), [node("custom", "config"), node("b")]);
    const c = await card();
    expect(await within(c).findByTestId("conn-default-impact")).toHaveTextContent(WORDS);
    fireEvent.click(within(c).getByTestId("model-servers-toggle"));
    await within(c).findAllByTestId("endpoint-row");
    await waitFor(() => expect(within(c).getAllByText(WORDS)).toHaveLength(1));
    expect(within(c).queryByTestId("endpoint-default-impact-custom")).toBeNull();
    // The row still asks the stronger question before Delete.
    const row = within(c).getAllByTestId("endpoint-row").find((r) => r.textContent?.includes("Custom endpoint")) as HTMLElement;
    fireEvent.click(within(row).getByRole("button", { name: /^Delete$/ }));
    expect(within(row).getByRole("button", { name: /Delete the default\?/ })).toBeInTheDocument();
  });

  it("connected through its own keyless server (no actions row), the default's row keeps the one sentence", async () => {
    hooks.defaultProvider = "custom";
    hooks.responses["/fleet/default-after-removal?leaving=custom"] = IMPACT;
    seed(
      customRow({ connected: true, status: "connected", source: "your model server at http://192.168.1.6:8000/v1" }),
      [node("custom", "config")],
    );
    const c = await card();
    fireEvent.click(await within(c).findByTestId("model-servers-toggle"));
    expect(await within(c).findByTestId("endpoint-default-impact-custom")).toHaveTextContent(WORDS);
    expect(within(c).getAllByText(WORDS)).toHaveLength(1);
  });
});
