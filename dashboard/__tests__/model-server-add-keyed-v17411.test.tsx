/**
 * v1.741.1: the "Model servers on your network" card, connected with a saved
 * API key (the daemon's source "vault"), showed only Default, Test and
 * Disconnect: the list of saved servers and "Add another model server" were
 * gone, so a second server could not be added from the page. It now shows
 * the key's actions and, below them, the list and the add button. A keyed
 * cloud card keeps its actions alone.
 *
 * Real page; only the network seams are mocked (as model-connections-v13540).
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
    health: { default_provider: "mock", providers: [] },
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
import { MODEL_SERVERS_TITLE } from "@/lib/modelServers";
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

function seed(row: Record<string, unknown>, nodes: unknown[] = []) {
  hooks.responses["/connections"] = { connections: [row] };
  hooks.responses["/routing/quality"] = { bar: 0.75, min_samples: 3, rows: [] };
  hooks.responses["/fleet"] = { nodes };
  hooks.responses["/integrations"] = { integrations: [] };
}

const SAVED_NODE = {
  node: {
    id: "lab",
    label: "Spark",
    base_url: "http://192.168.1.20:8000/v1",
    source: "user",
    routable: true,
    default_model: "glm",
    api_key_name: "endpoint_lab_key",
    tool_use: true,
  },
};

async function card() {
  render(<ConnectionsPage />);
  const c = (await screen.findByText(MODEL_SERVERS_TITLE)).closest("#conn-card-custom") as HTMLElement;
  await openModelServers(c);
  return c;
}

beforeEach(() => {
  hooks.responses = {};
  hooks.posts = [];
  hooks.verify = [];
  hooks.errors = {};
});
afterEach(() => cleanup());

describe("v1.741.1: a model-server card connected with a saved key still adds another server", () => {
  it("shows the key actions AND the server list and add button", async () => {
    seed(customRow({ connected: true, status: "connected", source: "vault" }), [SAVED_NODE]);
    const c = await card();
    // The key's own actions stay.
    expect(within(c).getByRole("button", { name: /^Test$/ })).toBeInTheDocument();
    expect(within(c).getByText("Disconnect")).toBeInTheDocument();
    // The list and the add door are there too (they used to vanish).
    expect(await within(c).findByTestId("endpoint-row")).toBeInTheDocument();
    expect(within(c).getByRole("button", { name: /Add another model server/ })).toBeInTheDocument();
  });

  it("adding from that card saves a NEW server and never touches the keyed one", async () => {
    seed(customRow({ connected: true, status: "connected", source: "vault" }), [SAVED_NODE]);
    const c = await card();
    fireEvent.click(within(c).getByRole("button", { name: /Add another model server/ }));
    fireEvent.change(within(c).getByPlaceholderText("http://localhost:1234/v1"), {
      target: { value: "http://box:1234/v1" },
    });
    fireEvent.click(within(c).getByRole("button", { name: /Save model server/ }));
    await waitFor(() =>
      expect(hooks.posts.find((p) => p.path === "/fleet/nodes")?.body).toMatchObject({
        base_url: "http://box:1234/v1",
        routable: true,
      }),
    );
    // No settings write, no rename of the saved row: the first server is kept.
    expect(hooks.posts.some((p) => p.path === "/settings")).toBe(false);
  });

  it("a keyed cloud card (not the model-server card) keeps only its actions", async () => {
    hooks.responses["/connections"] = {
      connections: [
        {
          provider: "openai",
          display_name: "OpenAI",
          method: "api_key",
          supports_oauth: false,
          supports_api_key: true,
          oauth_help: "",
          connected: true,
          status: "connected",
          account: "",
          source: "vault",
          scopes: [],
        },
      ],
    };
    hooks.responses["/routing/quality"] = { bar: 0.75, min_samples: 3, rows: [] };
    hooks.responses["/fleet"] = { nodes: [] };
    hooks.responses["/integrations"] = { integrations: [] };
    render(<ConnectionsPage />);
    const c = (await screen.findByText("OpenAI")).closest("#conn-card-openai") as HTMLElement;
    expect(within(c).getByText("Disconnect")).toBeInTheDocument();
    expect(within(c).queryByRole("button", { name: /^Connect$/ })).toBeNull();
  });
});
