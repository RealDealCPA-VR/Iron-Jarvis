/**
 * Cycle 4 Track 4D (`doer-c4-ux`) — Comprehensive UX & Frontend Hardening Pins.
 *
 * Covers all 10 verified Cycle 4 findings:
 *   1. C4-D1 (P1): `?detail=1` on `POST /mcp/servers/{name}/reload` in ToolsPage, DirectoryPage & PluginsList.
 *   2. C4-D2 (P1): `rotateExternalToken(id, opts)` & calm inline expiry choice for expired keys in PluginsExtras.
 *   3. C4-D3 (P1): PluginsExtras honest keys load-error Retry + empty-state suppression, CUSTOM_TOOLS_RELOADED_EVENT listener, and isolated post-mint/rotate refresh errors.
 *   4. C4-D4 (P1): `useRunStream` wake recovery (`ij-power-resume`, `ij-service-ready`, `online`) after sleep/retry exhaustion, quiet after `done`/`stop`.
 *   5. C4-D5 (P1): `useChatStream` (`streamSSE`) paired-phone 401 `phoneSignedOut` redirect & `PHONE_REFUSED_WORDS` fallback (with exact export surface preserved).
 *   6. C4-D6 (P2): `SwarmPane` expanded overlay wrapped in shared `<Modal>` + `CommandPalette` `Ctrl+K` guarded by `hasOpenModal()`.
 *   7. C4-D7 (P2): `LocalServerRows` `showEmptyState` prop (Checking / non-0 error / No other local model servers) wired from `ModelServersPanel` (`/fleet`), keeping `ConnectionsPage` quiet-when-empty.
 *   8. C4-D8 (P2): `onTabListKeyDown` `idx === -1` clamp + WAI-ARIA keyboard nav & `role="tabpanel"` across all 6 remaining tablists (`SessionBoard`, `CodingBoard`, `AgentsModal`, `MissionOutput`, `ProjectWork`, `CreativePage`).
 *   9. C4-D9 (P2): Mobile 390px wrapping on `/plugins` (`PluginAddBox` & `PluginsList`).
 *  10. C4-D10 (P2): `/fleet` `VOCABULARY.md` tooltip (`How much this model can hold at once`) & zero spaced em-dashes across `PluginsExtras`, `ConnectorSetupModal`, `WebhooksPanel`, and `SwarmPane`.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

const H = vi.hoisted(() => ({
  gets: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  puts: [] as { path: string; body: unknown }[],
  patches: [] as { path: string; body: unknown }[],
  dels: [] as string[],
  phoneDoor: false,
  phoneSignedOutCalls: [] as { status: number; body: unknown }[],
  redirects: [] as string[],
  mcpServers: [] as Record<string, unknown>[],
  connectors: [] as Record<string, unknown>[],
  reloadResponse: {
    ok: false,
    tools_loaded: 0,
    last_error: "exit code 1",
    reason: "It needs BRAVE_API_KEY and none was given",
    fix: "Add BRAVE_API_KEY in Settings, then Retry",
    stderr_tail: "Error: BRAVE_API_KEY is not set",
  } as Record<string, unknown>,
  pluginsRows: [] as Record<string, unknown>[],
  pluginsKits: [] as Record<string, unknown>[],
  pluginsScreens: [] as Record<string, unknown>[],
  customToolsResponse: {
    directory: "C:\\Users\\Test\\.ironjarvis\\custom_tools",
    tools: [] as Record<string, unknown>[],
    errors: [] as Record<string, unknown>[],
  },
  tokensError: null as { message: string; status: number } | null,
  tokensFailNext: false,
  tokensResponse: {
    endpoint_url: "http://127.0.0.1:8787/mcp",
    tokens: [] as Record<string, unknown>[],
  },
  passthroughPreview: {
    enabled: true,
    included: [{ name: "docs", type: "http" }],
    skipped: [{ name: "vault-mcp", reason: "requires local vault key" }],
  },
  sessionHandler: null as ((path: string) => Promise<unknown>) | null,
  localServersHandler: null as (() => Promise<unknown>) | null,
  fleetSnapshots: [] as Record<string, unknown>[],
  webhooks: [] as Record<string, unknown>[],
  swarmSnapshot: null as Record<string, unknown> | null,
  codingBoardData: {
    cards: [] as Record<string, unknown>[],
    truncated: false,
  },
  creativeItems: [] as Record<string, unknown>[],
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
  usePathname: () => "/plugins",
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

vi.mock("framer-motion", async () => {
  const { createElement, Fragment } = await import("react");
  const MOTION_ONLY = new Set([
    "initial",
    "animate",
    "exit",
    "transition",
    "variants",
    "layout",
    "layoutId",
    "whileHover",
    "whileTap",
    "whileFocus",
    "drag",
  ]);
  const tagCache = new Map<string, (props: Record<string, unknown>) => unknown>();
  const tagFor = (tag: string) => {
    let comp = tagCache.get(tag);
    if (!comp) {
      comp = (props: Record<string, unknown>) => {
        const rest: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(props)) if (!MOTION_ONLY.has(k)) rest[k] = v;
        return createElement(tag, rest);
      };
      tagCache.set(tag, comp);
    }
    return comp;
  };
  return {
    get m() {
      return (this as unknown as { motion: unknown }).motion;
    },
    AnimatePresence: ({ children }: { children?: unknown }) =>
      createElement(Fragment, null, children as never),
    motion: new Proxy({} as Record<string, unknown>, {
      get: (_t, tag) => tagFor(String(tag)),
    }),
  };
});

vi.mock("@/lib/phoneDoor", () => ({
  onPhoneDoor: () => H.phoneDoor,
  apiBase: () => "http://127.0.0.1:8787",
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    API_BASE: "http://127.0.0.1:8787",
    ijToken: () => "test-tok",
    sseUrl: (p: string) => `http://127.0.0.1:8787${p}`,
    wsUrl: (p: string) => `ws://127.0.0.1:8787${p}`,
    onPhoneDoor: () => H.phoneDoor,
    phoneSignedOut: (status: number, body: unknown, go?: (to: string) => void) => {
      H.phoneSignedOutCalls.push({ status, body });
      return actual.phoneSignedOut(status, body, go ?? ((to: string) => H.redirects.push(to)));
    },
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      if (path === "/mcp/servers") return { servers: H.mcpServers };
      if (path === "/mcp/catalog") return { catalog: [] };
      if (path === "/tools/custom") return { tools: [] };
      if (path === "/connectors") return { connectors: H.connectors, categories: ["Developer"] };
      if (path.startsWith("/plugins/custom-tools")) return H.customToolsResponse;
      if (path.startsWith("/plugins/passthrough-preview")) return H.passthroughPreview;
      if (path === "/plugins/kits") return { kits: H.pluginsKits };
      if (path === "/plugins/screens") return { screens: H.pluginsScreens };
      if (path.startsWith("/plugins")) {
        return {
          plugins: H.pluginsRows,
          kits: H.pluginsKits,
          screens: H.pluginsScreens,
          kinds: [],
          unreadable: [],
          truncated: [],
          skills_elsewhere: 0,
          skills_place: "/skills",
          projects: [],
        };
      }
      if (path === "/mcpserver/tokens") {
        if (H.tokensFailNext) {
          H.tokensFailNext = false;
          throw new actual.ApiError("Temporary refresh outage", 503);
        }
        if (H.tokensError) {
          throw new actual.ApiError(H.tokensError.message, H.tokensError.status);
        }
        return H.tokensResponse;
      }
      if (path === "/settings") {
        return { settings: { mcp_passthrough_to_harnesses: true } };
      }
      if (path.startsWith("/settings/values")) {
        return { values: { mcp_passthrough_to_harnesses: true } };
      }
      if (path.startsWith("/settings/schema")) {
        return { settings: [] };
      }
      if (path.startsWith("/sessions/") && H.sessionHandler) {
        return H.sessionHandler(path);
      }
      if (path === "/sessions") return { sessions: [] };
      if (path === "/connections/local-servers") {
        if (H.localServersHandler) return H.localServersHandler();
        return { servers: [] };
      }
      if (path === "/fleet") {
        return {
          nodes: H.fleetSnapshots,
        };
      }
      if (path === "/fleet/usage") return { nodes: [] };
      if (path === "/webhooks") return { webhooks: H.webhooks };
      if (path.includes("/swarm")) return H.swarmSnapshot ?? { active: false };
      if (path.startsWith("/board/coding")) return H.codingBoardData;
      if (path.startsWith("/creative/items")) return { items: H.creativeItems, count: H.creativeItems.length };
      if (path === "/fs/drives") return { drives: [] };
      if (path === "/agents/faces") return { faces: {} };
      if (path === "/projects") return { projects: [] };
      if (path === "/chat/threads") return { threads: [] };
      if (path === "/skills") return { skills: [] };
      if (path === "/reviews") return { reviews: [] };
      if (path.startsWith("/approvals")) return { approvals: [] };
      if (path.startsWith("/missions")) return { missions: [] };
      return {};
    }),
    post: vi.fn(async (path: string, body?: unknown) => {
      H.posts.push({ path, body });
      if (path.includes("/reload?detail=1")) return H.reloadResponse;
      if (path === "/plugins/custom-tools/reload") {
        return { registered: [], updated: [], removed: [], unchanged: [], errors: [], total: 1 };
      }
      if (path === "/mcpserver/tokens") {
        const b = (body ?? {}) as { label?: string; capabilities?: string[]; local_only?: boolean };
        return {
          id: "tok_new",
          label: b.label ?? "New key",
          token: "test-placeholder-c4-created",
          capabilities: b.capabilities ?? ["memory"],
          local_only: b.local_only !== false,
          created_at: "2026-12-27T00:00:00Z",
          endpoint_url: "http://127.0.0.1:8787/mcp",
        };
      }
      if (path.endsWith("/rotate")) {
        const id = decodeURIComponent(path.split("/")[3] || "tok_rot");
        return {
          id,
          label: id === "tok_exp" ? "Expired helper" : "Active helper",
          token: "test-placeholder-c4-rotated",
          capabilities: ["memory"],
          local_only: true,
          created_at: "2026-12-27T00:00:00Z",
          endpoint_url: "http://127.0.0.1:8787/mcp",
        };
      }
      return { ok: true };
    }),
    put: vi.fn(async (path: string, body?: unknown) => {
      H.puts.push({ path, body });
      return { ok: true };
    }),
    patch: vi.fn(async (path: string, body?: unknown) => {
      H.patches.push({ path, body });
      return { ok: true };
    }),
    del: vi.fn(async (path: string) => {
      H.dels.push(path);
      return { ok: true };
    }),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    health: { status: "ok", version: "1.809.0", providers: {} },
    refresh: vi.fn(),
    epoch: 0,
  }),
}));

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => {},
}));

vi.mock("@/components/RemoteChip", () => ({
  RemoteChip: () => null,
}));

vi.mock("@/components/agents/world/WorldBoard", () => ({
  WorldBoard: () => <div data-testid="mock-world-board">World board</div>,
}));

import { ApiError } from "@/lib/api";
import { __resetApiCache } from "@/lib/apiCache";
import {
  CUSTOM_TOOLS_RELOADED_EVENT,
  rotateExternalToken,
} from "@/lib/v1806Client";
import { MAX_RUN_STREAM_RETRIES, useRunStream } from "@/lib/useRunStream";
import { streamSSE } from "@/lib/useChatStream";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import { Modal, hasOpenModal } from "@/components/Modal";
import ToolsPage from "@/components/settings/pages/ToolsPage";
import DirectoryPage from "@/components/settings/pages/DirectoryPage";
import { PluginsList } from "@/components/plugins/PluginsList";
import { PluginAddBox } from "@/components/plugins/PluginAddBox";
import { PluginsExtras } from "@/components/plugins/PluginsExtras";
import { ConnectorSetupModal, type ConnectorSetupItem } from "@/components/plugins/ConnectorSetupModal";
import { WebhooksPanel } from "@/components/reflex/WebhooksPanel";
import { SwarmPane } from "@/components/buildCode/SwarmPane";
import { CommandPalette } from "@/components/CommandPalette";
import { LocalServerRows } from "@/components/connections/LocalServerRows";
import { ModelServersPanel } from "@/components/fleet/ModelServersPanel";
import FleetPage from "@/app/fleet/page";
import BoardPage from "@/components/sessions/SessionBoard";
import { CodingBoard } from "@/components/kanban/CodingBoard";
import { AgentsPanel } from "@/components/agents/AgentsModal";
import { MissionOutput } from "@/components/agents/mission/MissionOutput";
import { ProjectWork } from "@/components/agents/mission/ProjectWork";
import CreativePage from "@/app/creative/page";
import type { MissionLiveStore } from "@/lib/useMission";

const DASH = join(__dirname, "..");
const readSrc = (rel: string) => readFileSync(join(DASH, rel), "utf8").replace(/\r\n/g, "\n");

function openDisclosure(el: HTMLElement) {
  (el as HTMLDetailsElement).open = true;
  fireEvent(el, new Event("toggle"));
}

function closeDisclosure(el: HTMLElement) {
  (el as HTMLDetailsElement).open = false;
  fireEvent(el, new Event("toggle"));
}

beforeEach(() => {
  H.gets = [];
  H.posts = [];
  H.puts = [];
  H.patches = [];
  H.dels = [];
  H.phoneDoor = false;
  H.phoneSignedOutCalls = [];
  H.redirects = [];
  H.mcpServers = [];
  H.connectors = [];
  H.reloadResponse = {
    ok: false,
    tools_loaded: 0,
    last_error: "exit code 1",
    reason: "It needs BRAVE_API_KEY and none was given",
    fix: "Add BRAVE_API_KEY in Settings, then Retry",
    stderr_tail: "Error: BRAVE_API_KEY is not set",
  };
  H.pluginsRows = [];
  H.pluginsKits = [];
  H.pluginsScreens = [];
  H.customToolsResponse = {
    directory: "C:\\Users\\Test\\.ironjarvis\\custom_tools",
    tools: [],
    errors: [],
  };
  H.tokensError = null;
  H.tokensFailNext = false;
  H.tokensResponse = {
    endpoint_url: "http://127.0.0.1:8787/mcp",
    tokens: [],
  };
  H.sessionHandler = null;
  H.localServersHandler = null;
  H.fleetSnapshots = [];
  H.webhooks = [];
  H.swarmSnapshot = null;
  H.codingBoardData = { cards: [], truncated: false };
  H.creativeItems = [];
  __resetApiCache();
  window.history.replaceState({}, "", "/");
  window.localStorage.clear();
  window.sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.body.style.overflow = "";
});

/* ========================================================================== */
/*  1. C4-D1: POST /mcp/servers/{name}/reload?detail=1 on all 3 Retry flows   */
/* ========================================================================== */

describe("C4-D1 (P1): Retry appends ?detail=1 on ToolsPage, DirectoryPage, and PluginsList", () => {
  it("ToolsPage Retry posts /reload?detail=1 and surfaces reason, fix, and stderr_tail", async () => {
    H.mcpServers = [
      {
        name: "brave",
        transport: "stdio",
        enabled: true,
        state: "failed",
        tools_loaded: 0,
        tool_names: [],
        last_error: "exit code 1",
        reason: "It needs BRAVE_API_KEY",
      },
    ];
    render(<ToolsPage />);
    await screen.findByTestId("mcp-state-brave");
    fireEvent.click(within(document.querySelector('[data-pack-row="brave"]') as HTMLElement).getByRole("button", { name: /Retry/ }));

    const fail = await screen.findByTestId("mcp-test-fail-brave");
    expect(H.posts.map((p) => p.path)).toContain("/mcp/servers/brave/reload?detail=1");
    expect(H.posts.some((p) => p.path === "/mcp/servers/brave/reload")).toBe(false);
    expect(fail.textContent).toContain("It needs BRAVE_API_KEY and none was given");
    expect(screen.getByTestId("mcp-test-fix-brave").textContent).toContain("Add BRAVE_API_KEY");
    expect(screen.getByTestId("mcp-test-stderr-brave").textContent).toContain("Error: BRAVE_API_KEY is not set");
  });

  it("DirectoryPage Retry posts /reload?detail=1 and surfaces reason, fix, and stderr_tail", async () => {
    H.connectors = [
      {
        id: "github",
        name: "GitHub",
        category: "Developer",
        description: "Issues and PRs",
        connect_via: "mcp",
        connected: true,
        status: "failed",
        detail: "GITHUB_TOKEN is missing",
        reason: "It needs GITHUB_TOKEN",
        tools_loaded: 0,
        tool_names: [],
        fields: [],
        scopes: [],
      },
    ];
    render(<DirectoryPage />);
    fireEvent.click(await screen.findByTestId("connector-retry-github"));

    const fail = await screen.findByTestId("connector-test-fail-github");
    expect(H.posts.map((p) => p.path)).toContain("/mcp/servers/github/reload?detail=1");
    expect(H.posts.some((p) => p.path === "/mcp/servers/github/reload")).toBe(false);
    expect(fail.textContent).toContain("It needs BRAVE_API_KEY and none was given");
    expect(fail.textContent).toContain("Add BRAVE_API_KEY");
    expect(screen.getByTestId("connector-test-stderr-github").textContent).toContain("Error: BRAVE_API_KEY is not set");
  });

  it("PluginsList Retry posts /reload?detail=1 and surfaces reason and fix in plugins-note", async () => {
    H.pluginsRows = [
      {
        kind: "extension",
        id: "jira/main",
        name: "Jira",
        origin: "mcp",
        on: true,
        switch: true,
        place: "/tools",
        state: "failed",
        reason: "Connection refused",
      },
    ];
    render(<PluginsList />);
    fireEvent.click(await screen.findByTestId("plugin-ext-retry-jira/main"));

    const note = await screen.findByTestId("plugins-note");
    expect(H.posts).toContainEqual({
      path: "/mcp/servers/jira%2Fmain/reload?detail=1",
      body: {},
    });
    expect(note.textContent).toContain("It needs BRAVE_API_KEY and none was given");
    expect(note.textContent).toContain("Add BRAVE_API_KEY");
  });
});

/* ========================================================================== */
/*  2. C4-D2: rotateExternalToken opts + PluginsExtras expired-key expiry UI  */
/* ========================================================================== */

describe("C4-D2 (P1): Expired Local tool keys offer inline expiry choice on Rotate", () => {
  it("rotateExternalToken sends {} by default, {expires_in_days} or {clear_expiry:true} when supplied", async () => {
    await rotateExternalToken("tok_a");
    await rotateExternalToken("tok_exp", { expires_in_days: 90 });
    await rotateExternalToken("tok_exp", { clear_expiry: true });
    expect(H.posts).toEqual([
      { path: "/mcpserver/tokens/tok_a/rotate", body: {} },
      { path: "/mcpserver/tokens/tok_exp/rotate", body: { expires_in_days: 90 } },
      { path: "/mcpserver/tokens/tok_exp/rotate", body: { clear_expiry: true } },
    ]);
  });

  it("keeps 1-click Rotate for active keys and opens an inline expiry picker for expired keys", async () => {
    H.tokensResponse = {
      endpoint_url: "http://127.0.0.1:8787/mcp",
      tokens: [
        {
          id: "tok_act",
          label: "Active helper",
          capabilities: ["memory"],
          local_only: true,
          created_at: "2026-12-01T00:00:00Z",
          last_used_at: null,
          expired: false,
        },
        {
          id: "tok_exp",
          label: "Expired helper",
          capabilities: ["memory"],
          local_only: true,
          created_at: "2026-11-01T00:00:00Z",
          last_used_at: null,
          expires_at: "2026-12-01T00:00:00Z",
          expired: true,
        },
      ],
    };

    render(<PluginsExtras />);
    openDisclosure(screen.getByTestId("plugins-local-keys-drawer"));

    // Active key: 1-click Rotate posts {} immediately without showing any expiry picker
    fireEvent.click(await screen.findByTestId("plugins-key-rotate-tok_act"));
    await waitFor(() =>
      expect(H.posts).toContainEqual({ path: "/mcpserver/tokens/tok_act/rotate", body: {} }),
    );
    expect(screen.queryByTestId("plugins-key-rotate-expiry-tok_act")).toBeNull();

    // Expired key: clicking Rotate opens inline expiry choice WITHOUT posting yet
    const postsBefore = H.posts.length;
    fireEvent.click(screen.getByTestId("plugins-key-rotate-tok_exp"));
    const chooser = await screen.findByTestId("plugins-key-rotate-expiry-tok_exp");
    expect(H.posts.length).toBe(postsBefore);

    // Choose 90 days and confirm -> posts { expires_in_days: 90 }
    fireEvent.change(within(chooser).getByTestId("plugins-key-rotate-expiry-select-tok_exp"), {
      target: { value: "90" },
    });
    fireEvent.click(within(chooser).getByTestId("plugins-key-rotate-confirm-tok_exp"));
    await waitFor(() =>
      expect(H.posts).toContainEqual({
        path: "/mcpserver/tokens/tok_exp/rotate",
        body: { expires_in_days: 90 },
      }),
    );
    expect(await screen.findByTestId("plugins-key-once-value")).toHaveTextContent("test-placeholder-c4-rotated");

    // Choose Never expires -> posts { clear_expiry: true }
    fireEvent.click(screen.getByTestId("plugins-key-rotate-tok_exp"));
    const chooser2 = await screen.findByTestId("plugins-key-rotate-expiry-tok_exp");
    fireEvent.change(within(chooser2).getByTestId("plugins-key-rotate-expiry-select-tok_exp"), {
      target: { value: "never" },
    });
    fireEvent.click(within(chooser2).getByTestId("plugins-key-rotate-confirm-tok_exp"));
    await waitFor(() =>
      expect(H.posts).toContainEqual({
        path: "/mcpserver/tokens/tok_exp/rotate",
        body: { clear_expiry: true },
      }),
    );
  });
});

/* ========================================================================== */
/*  3. C4-D3: PluginsExtras error retry, reload listener, refresh isolation   */
/* ========================================================================== */

describe("C4-D3 (P1): PluginsExtras honest load errors, custom-tools event sync, and post-mint refresh isolation", () => {
  it("keeps keysLoaded false on load error, suppresses false empty state, and recovers via Retry or reopen", async () => {
    H.tokensError = { message: "Vault offline", status: 503 };
    render(<PluginsExtras />);
    const drawer = screen.getByTestId("plugins-local-keys-drawer");
    openDisclosure(drawer);

    const errBox = await screen.findByTestId("plugins-keys-error");
    expect(errBox.textContent).toContain("Vault offline");
    // Must NEVER display the false empty state while load failed
    expect(screen.queryByTestId("plugins-keys-empty")).toBeNull();

    // Collapsing and reopening retries automatically because keysLoaded stayed false
    const callsBeforeReopen = H.gets.filter((g) => g === "/mcpserver/tokens").length;
    closeDisclosure(drawer);
    openDisclosure(drawer);
    await waitFor(() => expect(H.gets.filter((g) => g === "/mcpserver/tokens").length).toBeGreaterThan(callsBeforeReopen));
    const retryBtn = await screen.findByTestId("plugins-keys-retry");

    // Backend recovers -> clicking Retry clears error and shows honest empty state
    H.tokensError = null;
    fireEvent.click(retryBtn);
    await waitFor(() => expect(screen.queryByTestId("plugins-keys-error")).toBeNull());
    expect(await screen.findByTestId("plugins-keys-empty")).toHaveTextContent("No local tool keys yet.");
  });

  it("listens to CUSTOM_TOOLS_RELOADED_EVENT: reloads immediately if open, resets scriptsLoaded if closed", async () => {
    H.customToolsResponse = {
      directory: "C:\\tools",
      tools: [
        {
          id: "t1",
          name: "alpha_tool",
          permission_key: "custom:alpha_tool",
          script_id: "alpha",
          script_file: "alpha.py",
          runtime: "python",
          description: "Alpha",
          risk_class: "low",
          reversibility: "reversible",
          reach_hosts: [],
          timeout_s: 15,
        },
      ],
      errors: [],
    };
    render(<PluginsExtras />);
    const drawer = screen.getByTestId("plugins-custom-tools-drawer");
    openDisclosure(drawer);
    expect(await screen.findByText("alpha_tool")).toBeTruthy();
    expect(H.gets.filter((g) => g === "/plugins/custom-tools").length).toBe(1);

    // External kit mutation while OPEN -> immediately reloads list
    H.customToolsResponse = {
      ...H.customToolsResponse,
      tools: [
        ...H.customToolsResponse.tools,
        {
          id: "t2",
          name: "beta_tool",
          permission_key: "custom:beta_tool",
          script_id: "beta",
          script_file: "beta.py",
          runtime: "python",
          description: "Beta",
          risk_class: "low",
          reversibility: "reversible",
          reach_hosts: [],
          timeout_s: 15,
        },
      ],
    };
    act(() => {
      window.dispatchEvent(new CustomEvent(CUSTOM_TOOLS_RELOADED_EVENT));
    });
    expect(await screen.findByText("beta_tool")).toBeTruthy();
    expect(H.gets.filter((g) => g === "/plugins/custom-tools").length).toBe(2);

    // Self-triggered Reload inside PluginsExtras must NOT double-fetch listCustomScriptTools
    fireEvent.click(screen.getByTestId("plugins-custom-tools-reload"));
    await waitFor(() => expect(H.gets.filter((g) => g === "/plugins/custom-tools").length).toBe(3));
    expect(H.gets.filter((g) => g === "/plugins/custom-tools").length).toBe(3);

    // Collapse drawer -> external reload event resets scriptsLoaded without fetching while closed
    closeDisclosure(drawer);
    act(() => {
      window.dispatchEvent(new CustomEvent(CUSTOM_TOOLS_RELOADED_EVENT));
    });
    expect(H.gets.filter((g) => g === "/plugins/custom-tools").length).toBe(3);
    // Reopening now fetches fresh scripts!
    openDisclosure(drawer);
    await waitFor(() => expect(H.gets.filter((g) => g === "/plugins/custom-tools").length).toBe(4));
  });

  it("post-create and post-rotate list refresh failures show refresh-only warning without contradicting minted key banner", async () => {
    H.tokensResponse = {
      endpoint_url: "http://127.0.0.1:8787/mcp",
      tokens: [
        {
          id: "tok_existing",
          label: "Existing",
          capabilities: ["memory"],
          local_only: true,
          created_at: "2026-12-01T00:00:00Z",
          last_used_at: null,
          expired: false,
        },
      ],
    };
    render(<PluginsExtras />);
    openDisclosure(screen.getByTestId("plugins-local-keys-drawer"));
    await screen.findByTestId("plugins-key-rotate-tok_existing");

    // 1. Create succeeds, follow-up listExternalTokens fails -> banner intact + refresh-only warning
    H.tokensFailNext = true;
    fireEvent.change(screen.getByTestId("plugins-key-label-input"), { target: { value: "My Client" } });
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));

    expect(await screen.findByTestId("plugins-key-once-value")).toHaveTextContent("test-placeholder-c4-created");
    const createNote = await screen.findByTestId("plugins-keys-note");
    expect(createNote.textContent).toMatch(/Key created, but the saved list could not be refreshed/i);
    expect(createNote.textContent).not.toMatch(/Could not create/i);

    // 2. Rotate succeeds, follow-up listExternalTokens fails -> banner intact + refresh-only warning
    H.tokensFailNext = true;
    fireEvent.click(screen.getByTestId("plugins-key-rotate-tok_existing"));

    expect(await screen.findByTestId("plugins-key-once-value")).toHaveTextContent("test-placeholder-c4-rotated");
    const rotateNote = await screen.findByTestId("plugins-keys-note");
    expect(rotateNote.textContent).toMatch(/Key rotated, but the saved list could not be refreshed/i);
    expect(rotateNote.textContent).not.toMatch(/Could not rotate/i);
  });

  it("first-key creation with failing refresh hides 'No local tool keys yet.' and refreshes on drawer reopen", async () => {
    H.tokensResponse = {
      endpoint_url: "http://127.0.0.1:8787/mcp",
      tokens: [],
    };
    render(<PluginsExtras />);
    const drawer = screen.getByTestId("plugins-local-keys-drawer");
    openDisclosure(drawer);
    expect(await screen.findByTestId("plugins-keys-empty")).toBeTruthy();

    // First key created, but post-create listExternalTokens fails:
    // minted key banner must NOT sit above a false "No local tool keys yet." line!
    H.tokensFailNext = true;
    fireEvent.change(screen.getByTestId("plugins-key-label-input"), { target: { value: "First key" } });
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));

    expect(await screen.findByTestId("plugins-key-once-value")).toHaveTextContent("test-placeholder-c4-created");
    expect(await screen.findByTestId("plugins-keys-note")).toHaveTextContent(
      /Key created, but the saved list could not be refreshed/i,
    );
    expect(screen.queryByTestId("plugins-keys-empty")).toBeNull();

    // Collapsing and reopening retries loadKeys() because keysLoaded was reset to false
    H.tokensResponse = {
      endpoint_url: "http://127.0.0.1:8787/mcp",
      tokens: [
        {
          id: "tok_new",
          label: "First key",
          capabilities: ["memory"],
          local_only: true,
          created_at: "2026-12-27T00:00:00Z",
          last_used_at: null,
          expired: false,
        },
      ],
    };
    const callsBeforeReopen = H.gets.filter((g) => g === "/mcpserver/tokens").length;
    closeDisclosure(drawer);
    openDisclosure(drawer);
    await waitFor(() =>
      expect(H.gets.filter((g) => g === "/mcpserver/tokens").length).toBeGreaterThan(callsBeforeReopen),
    );
    expect(await screen.findByTestId("plugins-key-rotate-tok_new")).toBeTruthy();
  });
});

/* ========================================================================== */
/*  4. C4-D4: useRunStream sleep/wake recovery                                */
/* ========================================================================== */

describe("C4-D4 (P1): useRunStream resumes active sessions on ij-power-resume, ij-service-ready, and online", () => {
  type FakeES = {
    url: string;
    readyState: number;
    closed: boolean;
    emit: (type: string, data?: string) => void;
    close: () => void;
  };

  function installFakeEventSource() {
    const sources: FakeES[] = [];
    class MockEventSource {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 2;
      url: string;
      readyState = 1;
      closed = false;
      private listeners = new Map<string, Set<(e: Event) => void>>();
      constructor(url: string) {
        this.url = url;
        sources.push(this);
      }
      addEventListener(type: string, fn: (e: Event) => void) {
        let set = this.listeners.get(type);
        if (!set) {
          set = new Set();
          this.listeners.set(type, set);
        }
        set.add(fn);
      }
      emit(type: string, data = "") {
        const set = this.listeners.get(type);
        if (!set) return;
        for (const fn of set) fn({ data } as unknown as Event);
      }
      close() {
        this.closed = true;
        this.readyState = 2;
      }
    }
    vi.stubGlobal("EventSource", MockEventSource as unknown as typeof EventSource);
    return sources;
  }

  it("resumes an active session after >23s retry exhaustion on ij-power-resume, online, and ij-service-ready, and stays quiet after done/stop", async () => {
    vi.useFakeTimers();
    const sources = installFakeEventSource();
    let sessionStatus = "running";
    H.sessionHandler = async () => ({ session: { status: sessionStatus } });

    const { result } = renderHook(() => useRunStream());
    act(() => {
      result.current.start("sess/wake");
    });
    expect(result.current.active).toBe(true);
    expect(sources).toHaveLength(1);
    expect(sources[0].url).toBe("http://127.0.0.1:8787/sessions/sess%2Fwake/stream");

    // Exhaust all MAX_RUN_STREAM_RETRIES (simulating >23s OS sleep)
    for (let i = 0; i < MAX_RUN_STREAM_RETRIES; i++) {
      await act(async () => {
        sources[sources.length - 1].emit("error");
        await Promise.resolve();
        await Promise.resolve();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(9_000);
      });
    }
    // One more error hits retry cap -> stream pauses (active=false)
    await act(async () => {
      sources[sources.length - 1].emit("error");
      await Promise.resolve();
    });
    expect(result.current.active).toBe(false);
    const countAfterSleep = sources.length;

    // Wake via ij-power-resume -> probes GET /sessions/sess%2Fwake, sees running, reopens stream!
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current.active).toBe(true);
    expect(sources).toHaveLength(countAfterSleep + 1);
    await act(async () => {
      sources[sources.length - 1].emit("token", JSON.stringify({ text: "resumed!" }));
      await vi.advanceTimersByTimeAsync(32);
    });
    expect(result.current.text).toContain("resumed!");

    // Wake via ij-service-ready(resume) force-reopens even an open half-dead EventSource
    const beforeServiceReady = sources.length;
    await act(async () => {
      window.dispatchEvent(new CustomEvent("ij-service-ready", { detail: { reason: "resume" } }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sources).toHaveLength(beforeServiceReady + 1);
    expect(sources[beforeServiceReady - 1].closed).toBe(true);

    // Wake via online when closed reopens cleanly
    sources[sources.length - 1].close();
    const beforeOnline = sources.length;
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sources).toHaveLength(beforeOnline + 1);

    // Terminal `done` clears activeSessionIdRef -> wake events do NOT probe or reopen
    await act(async () => {
      sources[sources.length - 1].emit("done");
    });
    expect(result.current.active).toBe(false);
    const getsAfterDone = H.gets.length;
    const sourcesAfterDone = sources.length;
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      window.dispatchEvent(new CustomEvent("ij-service-ready", { detail: { reason: "resume" } }));
      window.dispatchEvent(new Event("online"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(H.gets.length).toBe(getsAfterDone);
    expect(sources.length).toBe(sourcesAfterDone);

    // Explicit stop() also clears activeSessionIdRef -> wake events stay quiet
    sessionStatus = "running";
    act(() => {
      result.current.start("sess_stopped");
    });
    act(() => {
      result.current.stop();
    });
    const getsAfterStop = H.gets.length;
    const sourcesAfterStop = sources.length;
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(H.gets.length).toBe(getsAfterStop);
    expect(sources.length).toBe(sourcesAfterStop);
  });

  it("closes half-open EventSource on ij-power-resume so transient 503 allows plain ij-service-ready/online to recover, and stops permanently on 404", async () => {
    const sources = installFakeEventSource();
    let mode: "running" | "503" | "404" = "running";
    H.sessionHandler = async () => {
      if (mode === "503") throw new ApiError("Daemon restarting", 503);
      if (mode === "404") throw new ApiError("Session not found", 404);
      return { session: { status: "running" } };
    };

    const { result } = renderHook(() => useRunStream());
    act(() => {
      result.current.start("sess_halfopen");
    });
    expect(result.current.active).toBe(true);
    expect(sources).toHaveLength(1);
    expect(sources[0].readyState).toBe(1); // still OPEN (half-open after OS sleep)

    // First wake probe hits transient 503 while daemon is still restarting ->
    // dead pre-sleep EventSource MUST be closed and active flips false,
    // without deadlocking subsequent plain ij-service-ready or online events.
    mode = "503";
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sources[0].closed).toBe(true);
    expect(result.current.active).toBe(false);
    expect(sources).toHaveLength(1);

    // Daemon finishes booting and fires plain ij-service-ready (no reason:"resume") -> recovers!
    mode = "running";
    await act(async () => {
      window.dispatchEvent(new Event("ij-service-ready"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current.active).toBe(true);
    expect(sources).toHaveLength(2);

    // Another transient failure on ij-power-resume followed by plain `online` also recovers!
    mode = "503";
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sources[1].closed).toBe(true);
    expect(result.current.active).toBe(false);
    mode = "running";
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current.active).toBe(true);
    expect(sources).toHaveLength(3);

    // Terminal 404 on wake stops cleanly and clears activeSessionIdRef (no further wake probes!)
    mode = "404";
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current.active).toBe(false);
    const getsAfter404 = H.gets.length;
    mode = "running";
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      window.dispatchEvent(new Event("ij-service-ready"));
      window.dispatchEvent(new Event("online"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(H.gets.length).toBe(getsAfter404);
    expect(sources).toHaveLength(3);
  });
});

/* ========================================================================== */
/*  5. C4-D5: useChatStream (streamSSE) paired-phone 401 redirect & refusal   */
/* ========================================================================== */

describe("C4-D5 (P1): streamSSE paired-phone 401 phoneSignedOut redirect & PHONE_REFUSED_WORDS fallback", () => {
  it("calls phoneSignedOut and returns cleanly without yielding error on phone-door 401 phone_signed_out", async () => {
    H.phoneDoor = true;
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ code: "phone_signed_out", detail: "Switched off on PC" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const events = [];
    for await (const ev of streamSSE("/chat/stream", { message: "hello" })) {
      events.push(ev);
    }
    expect(H.phoneSignedOutCalls).toHaveLength(1);
    expect(H.redirects).toEqual(["/"]);
    expect(events).toEqual([]);
  });

  it("applies PHONE_REFUSED_WORDS fallback on phone-door 403 code=phone_refused without detail", async () => {
    H.phoneDoor = true;
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ code: "phone_refused" }), {
        status: 403,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const events = [];
    for await (const ev of streamSSE("/chat/stream", { message: "hello" })) {
      events.push(ev);
    }
    expect(H.redirects).toEqual([]);
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      type: "error",
      status: 403,
      code: "phone_refused",
      detail: "Open this on your PC.",
    });
  });

  it("does NOT call phoneSignedOut when off the phone door (desktop loopback) and preserves exact export surface", async () => {
    H.phoneDoor = false;
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ code: "phone_signed_out", detail: "Unauthorized" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const events = [];
    for await (const ev of streamSSE("/chat/stream", { message: "hello" })) {
      events.push(ev);
    }
    expect(H.phoneSignedOutCalls).toHaveLength(0);
    expect(H.redirects).toEqual([]);
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ type: "error", status: 401, detail: "Unauthorized" });

    // Export surface contract pin (must match opt-frontend-v1803.test.tsx)
    const mod = await import("@/lib/useChatStream");
    expect(Object.keys(mod).sort()).toEqual([
      "PRIOR_ARGS_SUMMARY_MAX",
      "PRIOR_OUTPUT_HEAD_MAX",
      "PRIOR_TOOL_RESULTS_CHARS",
      "PRIOR_TOOL_RESULTS_MAX",
      "STREAM_PREP_MS",
      "STREAM_STALL_MS",
      "StreamError",
      "decodePriorToolResults",
      "decodeSSE",
      "prepDetail",
      "sseEventFrom",
      "stallDetail",
      "stepsFromTools",
      "streamSSE",
      "upsertTool",
      "useChatStream",
      "useLiveText",
      "useLiveThinking",
    ]);
  });
});

/* ========================================================================== */
/*  6. C4-D6: SwarmPane shared <Modal> & CommandPalette Ctrl+K modal guard    */
/* ========================================================================== */

describe("C4-D6 (P2): SwarmPane uses shared <Modal> and CommandPalette Ctrl+K is guarded by hasOpenModal()", () => {
  const SAMPLE_SWARM = {
    active: true,
    source: "antigravity",
    title: "Release Polish",
    live: true,
    members: [
      { name: "coordinator", state: "working", model: "claude" },
      { name: "doer", state: "waiting", model: "claude" },
    ],
    messages: [
      { seq: 1, agent: "coordinator", text: "@doer start", mentions: ["doer"], time: "10:00:00", done: false },
    ],
    head: 1,
  };

  it("expanding SwarmPane registers with Modal stack, blocks CommandPalette Ctrl+K, and unblocks after Escape", async () => {
    H.swarmSnapshot = SAMPLE_SWARM;
    render(
      <>
        <CommandPalette />
        <SwarmPane sessionId="app_c4_swarm" visible />
      </>,
    );
    await screen.findByTestId("swarm-hive-svg");
    expect(hasOpenModal()).toBe(false);

    // Expand Swarm -> portals via <Modal>, sets hasOpenModal() === true, clean colon label
    fireEvent.click(screen.getByTestId("swarm-expand-toggle"));
    const backdrop = await screen.findByTestId("swarm-expanded-backdrop");
    expect(backdrop.parentElement).toBe(document.body);
    expect(hasOpenModal()).toBe(true);
    const dlg = within(backdrop).getByRole("dialog");
    expect(dlg.getAttribute("aria-label")).toBe("Release Polish: Swarm");
    expect(dlg.getAttribute("aria-label")).not.toContain(" — ");

    // Pressing Ctrl+K or Meta+K while Swarm Modal is open MUST NOT open CommandPalette
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(screen.queryByRole("dialog", { name: "Search Iron Jarvis" })).toBeNull();
    fireEvent.keyDown(window, { key: "k", metaKey: true });
    expect(screen.queryByRole("dialog", { name: "Search Iron Jarvis" })).toBeNull();

    // Closing Swarm Modal via Escape clears hasOpenModal() -> Ctrl+K opens CommandPalette normally
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("swarm-expanded-backdrop")).toBeNull());
    expect(hasOpenModal()).toBe(false);

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(await screen.findByRole("dialog", { name: "Search Iron Jarvis" })).toBeTruthy();
  });

  it("blocks Ctrl+K while any generic <Modal> is open", () => {
    render(
      <>
        <CommandPalette />
        <Modal label="Generic dialog" onClose={() => {}}>
          <p>Inside modal</p>
        </Modal>
      </>,
    );
    expect(hasOpenModal()).toBe(true);
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(screen.queryByRole("dialog", { name: "Search Iron Jarvis" })).toBeNull();
  });
});

/* ========================================================================== */
/*  7. C4-D7: LocalServerRows showEmptyState & /fleet ModelServersPanel       */
/* ========================================================================== */

describe("C4-D7 (P2): LocalServerRows showEmptyState renders checking, error, and empty states on /fleet only", () => {
  it("stays quiet (returns null) when showEmptyState is omitted (ConnectionsPage default)", async () => {
    H.localServersHandler = async () => ({ servers: [] });
    const { container } = render(<LocalServerRows />);
    await waitFor(() => expect(H.gets).toContain("/connections/local-servers"));
    expect(container.innerHTML).toBe("");
  });

  it("renders 'Checking this PC…', non-0 error, and empty state when showEmptyState is true", async () => {
    // 1. Pending -> Checking this PC…
    let resolvePending!: (v: unknown) => void;
    H.localServersHandler = () => new Promise((r) => { resolvePending = r; });
    render(<LocalServerRows showEmptyState />);
    expect(screen.getByTestId("local-servers-checking").textContent).toBe("Checking this PC…");

    // 2. Empty response -> No other local model servers found running on this PC.
    await act(async () => {
      resolvePending({ servers: [] });
      await Promise.resolve();
    });
    expect(await screen.findByTestId("local-servers-empty")).toHaveTextContent(
      "No other local model servers found running on this PC.",
    );

    cleanup();
    __resetApiCache();

    // 3. Non-0 error -> inline role="alert" error message
    H.localServersHandler = async () => {
      throw new ApiError("Probe timed out", 500);
    };
    render(<LocalServerRows showEmptyState />);
    const err = await screen.findByTestId("local-servers-error");
    expect(err.getAttribute("role")).toBe("alert");
    expect(err.textContent).toContain("Probe timed out");

    cleanup();
    __resetApiCache();

    // 4. Offline error (status === 0) -> honest offline message, NEVER false empty claim
    H.localServersHandler = async () => {
      throw new ApiError("Iron Jarvis is not running.", 0);
    };
    render(<LocalServerRows showEmptyState />);
    const offline = await screen.findByTestId("local-servers-offline");
    expect(offline.textContent).toBe("Cannot check this PC while Iron Jarvis is offline.");
    expect(screen.queryByTestId("local-servers-empty")).toBeNull();
  });

  it("ModelServersPanel (fleet variant) passes showEmptyState so expanding Auto-detect is never blank", async () => {
    H.localServersHandler = async () => ({ servers: [] });
    render(<ModelServersPanel variant="fleet" onChanged={() => {}} />);
    openDisclosure(screen.getByTestId("fleet-auto-detect"));
    expect(await screen.findByTestId("local-servers-empty")).toHaveTextContent(
      "No other local model servers found running on this PC.",
    );
  });
});

/* ========================================================================== */
/*  8. C4-D8: tabListKeyDown idx === -1 clamp & all 6 remaining tablists      */
/* ========================================================================== */

describe("C4-D8 (P2): tabListKeyDown idx === -1 clamp and WAI-ARIA keyboard nav on all 6 remaining tablists", () => {
  it("clamps idx === -1 in onTabListKeyDown so single-item ArrowLeft never passes undefined", () => {
    const selected: string[] = [];
    const makeEv = (key: string) =>
      ({
        key,
        preventDefault: vi.fn(),
        currentTarget: { closest: () => null },
      }) as unknown as React.KeyboardEvent<HTMLElement>;

    // Single-key list with missing current value: must select "only", never undefined!
    onTabListKeyDown(makeEv("ArrowLeft"), ["only"] as const, "missing" as never, (k) => selected.push(k));
    onTabListKeyDown(makeEv("ArrowRight"), ["only"] as const, "missing" as never, (k) => selected.push(k));
    expect(selected).toEqual(["only", "only"]);

    // Multi-key list with missing current clamps to index 0 -> ArrowLeft wraps to last, ArrowRight to second
    const multi: string[] = [];
    onTabListKeyDown(makeEv("ArrowLeft"), ["a", "b", "c"] as const, "missing" as never, (k) => multi.push(k));
    onTabListKeyDown(makeEv("ArrowRight"), ["a", "b", "c"] as const, "missing" as never, (k) => multi.push(k));
    expect(multi).toEqual(["c", "b"]);
  });

  function assertTablistA11y(tablistName: string) {
    const tablist = screen.getByRole("tablist", { name: tablistName });
    const tabs = within(tablist).getAllByRole("tab");
    expect(tabs.length).toBeGreaterThanOrEqual(2);
    const activeBefore = tabs.find((t) => t.getAttribute("aria-selected") === "true")!;
    expect(activeBefore).toBeTruthy();
    expect(activeBefore.getAttribute("tabindex")).toBe("0");
    for (const t of tabs) {
      if (t !== activeBefore) expect(t.getAttribute("tabindex")).toBe("-1");
      expect(t.id).toBeTruthy();
      expect(t.getAttribute("aria-controls")).toBeTruthy();
    }
    const panelId = activeBefore.getAttribute("aria-controls")!;
    const panel = document.getElementById(panelId);
    expect(panel).toBeTruthy();
    expect(panel!.getAttribute("role")).toBe("tabpanel");
    expect(panel!.getAttribute("aria-labelledby")).toBe(activeBefore.id);

    // ArrowRight moves selection and focus to the next tab (wrapping around)
    const startIdx = tabs.indexOf(activeBefore);
    const expectedNextId = tabs[(startIdx + 1) % tabs.length].id;
    const prevId = activeBefore.id;
    activeBefore.focus();
    fireEvent.keyDown(activeBefore, { key: "ArrowRight" });

    // Re-query live DOM (supports view-swapping tablists like SessionBoard)
    const nextTab = document.getElementById(expectedNextId)!;
    const prevTab = document.getElementById(prevId)!;
    expect(nextTab).toBeTruthy();
    expect(nextTab.getAttribute("aria-selected")).toBe("true");
    expect(nextTab.getAttribute("tabindex")).toBe("0");
    expect(prevTab.getAttribute("tabindex")).toBe("-1");
    expect(document.activeElement).toBe(nextTab);
    const nextPanel = document.getElementById(nextTab.getAttribute("aria-controls")!);
    expect(nextPanel).toBeTruthy();
    expect(nextPanel!.getAttribute("role")).toBe("tabpanel");
    expect(nextPanel!.getAttribute("aria-labelledby")).toBe(nextTab.id);
  }

  it("wires WAI-ARIA tablist + tabpanel on SessionBoard (Board view)", async () => {
    render(<BoardPage />);
    await screen.findByRole("tablist", { name: "Board view" });
    assertTablistA11y("Board view");
  });

  it("wires WAI-ARIA tablist + tabpanel on CodingBoard (Lane phone picker)", async () => {
    render(<CodingBoard />);
    await screen.findByRole("tablist", { name: "Lane" });
    assertTablistA11y("Lane");
  });

  it("wires WAI-ARIA tablist + tabpanel on AgentsModal / AgentsPanel", async () => {
    render(
      <AgentsPanel
        roster={[]}
        dynamic={[]}
        remotes={[]}
        models={[]}
        selected={null}
        onSelect={() => {}}
        onAgentsChanged={() => {}}
        onRemotesChanged={() => {}}
      />,
    );
    await screen.findByRole("tablist", { name: "Agents" });
    assertTablistA11y("Agents");
  });

  it("wires WAI-ARIA tablist + tabpanel on MissionOutput (Output views)", () => {
    const emptyLive = { coordinator: "", coordinatorPhase: "", members: {}, latest: null };
    const store: MissionLiveStore = {
      get: () => emptyLive,
      subscribe: () => () => {},
    };
    render(
      <MissionOutput
        view={null}
        liveStore={store}
        objective="Test objective"
        onChanged={() => {}}
        onOpen={() => {}}
      />,
    );
    assertTablistA11y("Output views");
  });

  it("wires WAI-ARIA tablist + tabpanel on ProjectWork", () => {
    render(<ProjectWork projectId="p1" waiting={[]} completed={[]} />);
    assertTablistA11y("Project work");
  });

  it("wires WAI-ARIA tablist + tabpanel on CreativePage (Creative view)", async () => {
    render(<CreativePage />);
    await screen.findByRole("tablist", { name: "Creative view" });
    assertTablistA11y("Creative view");
  });
});

/* ========================================================================== */
/*  9. C4-D9: Mobile 390px wrapping on /plugins (PluginAddBox & PluginsList)  */
/* ========================================================================== */

describe("C4-D9 (P2): Mobile 390px wrapping classes on PluginAddBox and PluginsList", () => {
  it("PluginAddBox form wraps below sm and input uses min-w-0 flex-1", () => {
    render(<PluginAddBox onAdded={() => {}} />);
    const input = screen.getByTestId("plugin-inspect-input");
    const form = input.closest("form") as HTMLFormElement;
    expect(form.className).toContain("flex-wrap");
    expect(form.className).toContain("sm:flex-nowrap");
    expect(input.className).toContain("min-w-0");
    expect(input.className).toContain("flex-1");
  });

  it("PluginsList rows, right controls, and kit action buttons all wrap cleanly without shrink-0 overflow", async () => {
    H.pluginsRows = [
      {
        kind: "extension",
        id: "notion",
        name: "Notion Workspace",
        origin: "mcp",
        on: true,
        switch: true,
        place: "/tools",
      },
    ];
    H.pluginsKits = [
      {
        id: "tax-kit",
        name: "Tax Kit",
        version: "1.0.0",
        description: "Tax helpers",
        reach: "sealed",
        can_check_updates: true,
        has_previous_version: true,
      },
    ];
    H.pluginsScreens = [
      { kit_id: "tax-kit", name: "Tax Screen", kind: "saved_html", sandbox: "allow-scripts" },
    ];

    render(<PluginsList />);
    const row = await screen.findByTestId("plugin-row-extension");
    expect(row.className).toContain("flex-wrap");
    const placeLink = within(row).getByTestId("plugin-place");
    const rightCluster = placeLink.parentElement as HTMLElement;
    expect(rightCluster.className).toContain("flex-wrap");

    const kitRow = screen.getByTestId("plugin-kit-tax-kit");
    const openScreenBtn = within(kitRow).getByTestId("plugin-open-screen-tax-kit");
    const kitActions = openScreenBtn.parentElement as HTMLElement;
    expect(kitActions.className).toContain("flex-wrap");
    expect(kitActions.className).not.toContain("shrink-0");
  });
});

/* ========================================================================== */
/*  10. C4-D10: /fleet VOCABULARY.md tooltip & zero spaced em-dashes          */
/* ========================================================================== */

describe("C4-D10 (P2): /fleet plain-English context tooltip and zero spaced em-dashes on v1.806-v1.809 UI", () => {
  it("renders 'How much this model can hold at once' tooltip on /fleet and never 'Context window'", async () => {
    H.fleetSnapshots = [
      {
        node: {
          id: "local-ollama",
          label: "Ollama (this PC)",
          base_url: "http://127.0.0.1:11434",
          kind: "ollama",
        },
        online: true,
        reachable: true,
        models: [
          {
            id: "qwen3:8b",
            context_length: 131072,
            size_vram: 5_000_000_000,
          },
        ],
      },
    ];
    render(<FleetPage />);
    const ctxEl = await screen.findByTitle("How much this model can hold at once");
    expect(ctxEl.textContent).toMatch(/ctx/i);
    expect(readSrc("app/fleet/page.tsx")).not.toContain('title="Context window"');
  });

  it("replaces spaced em-dashes in PluginsExtras, ConnectorSetupModal, WebhooksPanel, and SwarmPane", async () => {
    // 1. PluginsExtras (passthrough skipped + minted key banner)
    render(<PluginsExtras />);
    openDisclosure(screen.getByTestId("plugins-passthrough-drawer"));
    const preview = await screen.findByTestId("plugins-passthrough-preview");
    expect(preview.textContent).toContain("vault-mcp: requires local vault key");
    expect(preview.textContent).not.toContain(" — ");

    openDisclosure(screen.getByTestId("plugins-local-keys-drawer"));
    fireEvent.change(await screen.findByTestId("plugins-key-label-input"), { target: { value: "CLI" } });
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));
    const banner = await screen.findByTestId("plugins-key-once-banner");
    expect(banner.textContent).toContain('Key ready for “CLI”. Copy it now (shown once).');
    expect(banner.textContent).not.toContain(" — ");
    cleanup();

    // 2. ConnectorSetupModal (api_key helper line)
    const apiKeyItem: ConnectorSetupItem = {
      id: "brave",
      name: "Brave",
      category: "Search",
      group: "popular",
      glyph: "B",
      blurb: "Web search",
      unlocks: "Search the web",
      maker: "Brave",
      kind_label: "Web service",
      verified: true,
      verified_note: "Official",
      connect_via: "api_key",
      hosted: false,
      hosted_url: "",
      connected: false,
      fields: [],
      needs: "",
      scopes: [],
      provider: "",
      docs_url: "",
    };
    render(<ConnectorSetupModal item={apiKeyItem} onClose={() => {}} onConnected={() => {}} />);
    const dlg = await screen.findByTestId("popular-connect-dialog");
    expect(dlg.textContent).toContain("Stored encrypted. Never shown again.");
    expect(dlg.textContent).not.toContain(" — ");
    cleanup();

    // 3. WebhooksPanel (direction options, intro line, blocked/failed delivery, empty outbound events)
    H.webhooks = [
      {
        slug: "blocked-hook",
        direction: "outbound",
        target_url: "https://example.com/blocked",
        event_types_json: "[]",
        enabled: true,
        last_delivery: { ok: false, blocked: true, error: "host not allowed" },
      },
      {
        slug: "failed-hook",
        direction: "outbound",
        target_url: "https://example.com/failed",
        event_types_json: '["session.completed"]',
        enabled: true,
        last_delivery: { ok: false, status_code: 502, error: "bad gateway" },
      },
    ];
    render(<WebhooksPanel />);
    const blockedLine = await screen.findByTestId("webhook-last-delivery-blocked-hook");
    expect(blockedLine.textContent).toContain("Last delivery: Blocked: host not allowed");
    expect(blockedLine.textContent).not.toContain(" — ");
    const failedLine = screen.getByTestId("webhook-last-delivery-failed-hook");
    expect(failedLine.textContent).toContain("Last delivery: Failed (502): bad gateway");
    expect(failedLine.textContent).not.toContain(" — ");
    expect(screen.getByText("none: nothing is sent")).toBeTruthy();

    fireEvent.click(screen.getAllByRole("button", { name: /add webhook/i })[0]);
    const dirSelect = await screen.findByLabelText("Direction");
    expect(dirSelect.textContent).toContain("Receive: another app tells Iron Jarvis something happened");
    expect(dirSelect.textContent).toContain("Send: tell another app when something finishes");
    expect(dirSelect.textContent).not.toContain(" — ");

    // Source pin: none of the four audited files retain the reported spaced em-dash strings
    expect(readSrc("components/plugins/PluginsExtras.tsx")).not.toContain(" — copy it now");
    expect(readSrc("components/plugins/PluginsExtras.tsx")).not.toContain("</span> — {item.reason}");
    expect(readSrc("components/plugins/ConnectorSetupModal.tsx")).not.toContain("Stored encrypted —");
    expect(readSrc("components/reflex/WebhooksPanel.tsx")).not.toContain("Receive —");
    expect(readSrc("components/reflex/WebhooksPanel.tsx")).not.toContain("Send —");
    expect(readSrc("components/reflex/WebhooksPanel.tsx")).not.toContain("none — nothing is sent");
    expect(readSrc("components/buildCode/SwarmPane.tsx")).not.toContain(" — Swarm");
  });
});
