/**
 * Cycle 3 Track 3D (`feat/c3-ux`) — comprehensive runtime unit & integration
 * pins covering all 12 verified dashboard/UX findings:
 *
 *   1. C3-D1 (P1): WebhooksPanel inbound /test surfaces `!res.ok || res.secret_missing` as warning/error.
 *   2. C3-D2 (P1): WebhooksPanel outbound signing hint documents body-only X-IronJarvis-Signature (no Timestamp).
 *   3. C3-D3 (P1): PluginsExtras Claude snippet uses PASTE_YOUR_KEY_HERE + note, collapsible snippets persist when tokens exist, SNIPPET_TABS a11y.
 *   4. C3-D4 (P1): PluginAddBox handles `needs_sign_in` with `/tools?server=` link & dispatches `notifyCustomToolsReloaded()` (plus PluginsList remove/undo).
 *   5. C3-D5 (P1): LocalServerRows `onChanged` callback wired in ModelServersPanel & ConnectionsPage to refresh `/fleet`.
 *   6. C3-D6 (P1): useMission gates `running` on loaded non-terminal view & recovers from EventSource.CLOSED with bounded backoff + wake listeners.
 *   7. C3-D7 (P1): NotificationsPage passes `refreshKey` to BellNotices on save/delete, and BellNotices subscribes to `useRecordChanged("setting")`.
 *   8. C3-D8 (P1): Shared `<Modal>` wraps Chat SendToComputer, ConnectorSetupModal, PluginScreenFrame; inline SendToComputer omits role="dialog"; `hasOpenModal()` guards NavDrawer & CommandPalette Escape; NavDrawer focus entry/restore.
 *   9. C3-D9 (P2): FleetPage replaces retired "VRAM" tooltips with plain memory tooltips.
 *  10. C3-D10 (P2): Autonomy ask-history table is wrapped in `overflow-x-auto`.
 *  11. C3-D11 (P2): `encodeURIComponent` on `/skills/${selected}` and `/sessions/${sessionId}/stream`.
 *  12. C3-D12 (P2): Explicit `aria-label` on icon-only buttons & `onTabListKeyDown` + `aria-controls`/`tabpanel` across all 8 tablists.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { readSrc } from "./helpers/dashGuard";

const H = vi.hoisted(() => {
  class MockApiError extends Error {
    status: number;
    body?: unknown;
    constructor(message: string, status = 500, body?: unknown) {
      super(message);
      this.status = status;
      this.body = body;
      this.name = "ApiError";
    }
  }
  return {
    MockApiError,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    puts: [] as { path: string; body: unknown }[],
    dels: [] as string[],
    webhooks: [] as Record<string, unknown>[],
    webhookTestResponse: {} as Record<string, unknown>,
    tokensMeta: {
      endpoint_url: "http://127.0.0.1:8787/mcp",
      bridge_command: "C:\\Users\\Test\\.ironjarvis\\bridge\\ironjarvis-bridge.exe",
      bridge_args: ["http://127.0.0.1:8787/mcp"],
      tokens: [] as Record<string, unknown>[],
    },
    inspectResponse: {
      target: "notion",
      detected_kind: "extension",
      supported: true,
      id: "notion/team",
      name: "Notion",
      what_it_is: "Hosted Notion extension",
      gives: ["Search pages"],
      needs: [],
      installs_packages: 0,
      reach: { level: "may_reach", hosts: ["mcp.notion.com"] },
      logins: "oauth",
      warnings: [],
    },
    addPluginResponse: {
      added: true,
      kind: "extension",
      id: "notion/team",
      name: "Notion",
      needs_sign_in: true,
    } as Record<string, unknown>,
    pluginsListData: {
      plugins: [],
      kinds: [{ kind: "extension", more: false }],
      skills_elsewhere: 0,
      skills_place: "/skills",
      unreadable: [],
      kits: [
        {
          id: "calc-kit",
          name: "Calc Kit",
          version: "1.0.0",
          description: "Custom calculator script.",
          enabled: true,
          units: [{ kind: "tool", name: "calc", path: "tools/calc.py" }],
          reach: "sealed",
          has_previous_version: true,
          can_check_updates: false,
        },
      ],
      screens: [],
      popular: [],
    } as Record<string, unknown>,
    localServers: { servers: [] as Record<string, unknown>[] },
    fleetSnapshots: [] as Record<string, unknown>[],
    connectionsList: [] as Record<string, unknown>[],
    missionHandler: null as ((path: string) => Promise<unknown>) | null,
    channelsList: [] as Record<string, unknown>[],
    phoneTargets: { to: [] as { name: string; service: string }[], left_out: [] as { name: string; service: string }[] },
    settingsValues: {
      night_review_notice: true,
      night_review_phone: false,
      remote_asks: false,
      quick_ask_notice: false,
    } as Record<string, unknown>,
    skillsList: [] as Record<string, unknown>[],
    autonomyGoals: [] as Record<string, unknown>[],
    autonomyAskStats: {} as Record<string, { asked: number; approved: number; denied: number; timed_out: number }>,
    swarmSnapshot: null as Record<string, unknown> | null,
    routerReplaces: [] as string[],
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.MockApiError,
  API_BASE: "http://127.0.0.1:8787",
  apiBase: () => "http://127.0.0.1:8787",
  onPhoneDoor: () => false,
  PHONE_REFUSED_WORDS: "Open this on your PC.",
  isPhoneRefused: () => false,
  phoneSignedOut: () => false,
  ijToken: () => "",
  setIjToken: () => {},
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  onNetworkError: () => () => {},
  wsUrl: (p: string) => `ws://127.0.0.1:8787${p}`,
  sseUrl: (p: string) => `http://127.0.0.1:8787${p}`,
  api: vi.fn(async () => ({})),
  get: vi.fn(async (path: string) => {
    H.gets.push(path);
    if (path.includes("/mission") && H.missionHandler) return H.missionHandler(path);
    if (path === "/webhooks") return { webhooks: H.webhooks };
    if (path === "/mcpserver/tokens") return JSON.parse(JSON.stringify(H.tokensMeta));
    if (path === "/plugins" || path.startsWith("/plugins?")) return JSON.parse(JSON.stringify(H.pluginsListData));
    if (path === "/connections/local-servers") return JSON.parse(JSON.stringify(H.localServers));
    if (path === "/connections") return { connections: H.connectionsList };
    if (path === "/routing/quality") return { bar: 0.7, min_samples: 3, rows: [] };
    if (path === "/fleet") return { nodes: H.fleetSnapshots };
    if (path === "/fleet/usage") return { nodes: [] };
    if (path === "/comm/channels") return { channels: H.channelsList };
    if (path === "/comm/channel-types") {
      return {
        types: [
          {
            type: "slack",
            label: "Slack",
            fields: [{ key: "webhook_url", label: "Webhook URL", secret: true }],
          },
        ],
      };
    }
    if (path === "/improvements/night/phone") return JSON.parse(JSON.stringify(H.phoneTargets));
    if (path === "/settings/values") return { values: { ...H.settingsValues } };
    if (path === "/settings/schema") return { settings: [] };
    if (path === "/skills") return { skills: H.skillsList };
    if (path.startsWith("/skills/learning")) return { pending: [], stats: [] };
    if (path.startsWith("/skills/curator")) return null;
    if (path.startsWith("/skills/")) return { name: decodeURIComponent(path.slice("/skills/".length)), instructions: "Demo skill" };
    if (path === "/autonomy/status") return { paused: false, spent_today_usd: 0, daily_budget_usd: 10 };
    if (path === "/autonomy/goals") return { goals: [] };
    if (path === "/goals") return { goals: H.autonomyGoals };
    if (path.startsWith("/goals/")) {
      const id = decodeURIComponent(path.slice("/goals/".length));
      const found = H.autonomyGoals.find((g) => g.id === id) ?? { id };
      return { goal: { ...found, ask_stats: H.autonomyAskStats } };
    }
    if (path === "/improvements/proposals") return { proposals: [] };
    if (path === "/sessions" || path.startsWith("/sessions?")) return { sessions: [] };
    if (path === "/projects") return { projects: [] };
    if (path === "/agents") return { builtin: [], dynamic: [] };
    if (path === "/models") return { models: [] };
    if (path === "/mcp/import/sources") return { sources: [], empty: [] };
    if (path === "/files/drives") return { drives: ["C:\\"] };
    if (path.startsWith("/files/browse")) return { path: "C:\\", parent: null, entries: [] };
    if (path.startsWith("/plugins/") && path.includes("/screen?")) return { html: "<p>Mini app</p>" };
    if (path.includes("/swarm")) return H.swarmSnapshot ?? { active: false };
    if (path.startsWith("/peers/")) {
      return {
        peer: "desk",
        title: "Budget",
        messages: 2,
        sent_messages: 2,
        left_out: 0,
        files: [],
        total_bytes: 0,
        outside: 0,
        folder_name: "",
        local_only: false,
        refusal: "",
        plain_http: "",
      };
    }
    return {};
  }),
  post: vi.fn(async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    if (path.startsWith("/webhooks/") && path.endsWith("/test")) return H.webhookTestResponse;
    if (path === "/mcpserver/tokens") {
      const b = body as { label: string; capabilities: string[]; local_only?: boolean };
      const created = {
        id: "tok_c3",
        label: b.label,
        token: "test-placeholder-c3-once-value",
        capabilities: b.capabilities,
        local_only: b.local_only !== false,
        created_at: "2026-12-26T00:00:00Z",
        endpoint_url: H.tokensMeta.endpoint_url,
        bridge_command: H.tokensMeta.bridge_command,
        bridge_args: H.tokensMeta.bridge_args,
      };
      H.tokensMeta.tokens = [
        ...H.tokensMeta.tokens,
        {
          id: created.id,
          label: created.label,
          capabilities: created.capabilities,
          local_only: created.local_only,
          created_at: created.created_at,
          last_used_at: null,
          use_count: 0,
          expires_at: null,
          expired: false,
        },
      ];
      return created;
    }
    if (path === "/plugins/inspect") return H.inspectResponse;
    if (path === "/plugins/add") return H.addPluginResponse;
    if (path.endsWith("/remove")) return { removed: true, undo_id: "calc-kit__undo1" };
    if (path.startsWith("/plugins/undo/")) return { restored: true };
    if (path.endsWith("/rollback")) return { version: "0.9.0" };
    if (path.startsWith("/connections/local-servers/") && path.endsWith("/connect")) {
      return { ok: true, detail: "llama.cpp added as a model server." };
    }
    if (path === "/comm/channels") {
      H.phoneTargets = { to: [{ name: "alerts", service: "slack" }], left_out: [] };
      H.channelsList = [{ name: "alerts", type: "slack", builtin: false, last_test_ok: true }];
      return { ok: true };
    }
    if (path.startsWith("/comm/channels/") && path.endsWith("/test")) {
      return { ok: true, detail: "Delivered" };
    }
    if (path.endsWith("/share")) {
      return { content: "Transcript", mode: "full", format: "markdown", title: "Chat", messages: 1 };
    }
    return { ok: true };
  }),
  put: vi.fn(async (path: string, body: unknown) => {
    H.puts.push({ path, body });
    return { ok: true };
  }),
  patch: vi.fn(async () => ({ ok: true })),
  del: vi.fn(async (path: string) => {
    H.dels.push(path);
    if (path.startsWith("/comm/channels/")) {
      H.phoneTargets = { to: [], left_out: [] };
      H.channelsList = [];
    }
    return { ok: true };
  }),
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    unauthorized: false,
    requestError: false,
    health: { version: "1.808.0", providers: [], default_provider: "ollama" },
    checking: false,
    starting: false,
    epoch: 0,
    refresh: () => {},
    provided: true,
  }),
  DaemonProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("@/lib/useDocumentVisible", () => ({
  useDocumentVisible: () => true,
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    replace: (url: string) => {
      H.routerReplaces.push(url);
      window.history.replaceState({}, "", url);
    },
    push: () => {},
    refresh: () => {},
    prefetch: () => {},
  }),
  useSearchParams: () => new URLSearchParams(window.location.search),
  usePathname: () => "/chat",
}));

vi.mock("framer-motion", () => ({
  AnimatePresence: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  m: {
    div: ({ children, ...rest }: React.HTMLAttributes<HTMLDivElement>) => <div {...rest}>{children}</div>,
    aside: ({ children, ...rest }: React.HTMLAttributes<HTMLElement>) => <aside {...rest}>{children}</aside>,
  },
}));

import { WebhooksPanel } from "@/components/reflex/WebhooksPanel";
import { PluginsExtras, buildClientSnippet } from "@/components/plugins/PluginsExtras";
import { PluginAddBox } from "@/components/plugins/PluginAddBox";
import { PluginsList } from "@/components/plugins/PluginsList";
import { CUSTOM_TOOLS_RELOADED_EVENT } from "@/lib/v1806Client";
import { LocalServerRows } from "@/components/connections/LocalServerRows";
import { ModelServersPanel } from "@/components/fleet/ModelServersPanel";
import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import { MAX_MISSION_STREAM_RETRIES, useMission } from "@/lib/useMission";
import { useRunStream } from "@/lib/useRunStream";
import { BellNotices } from "@/components/settings/BellNotices";
import NotificationsPage from "@/components/settings/pages/NotificationsPage";
import { __resetRecordChanged, emitRecordChanged } from "@/lib/recordChanged";
import { Modal, hasOpenModal } from "@/components/Modal";
import { SendToComputer } from "@/components/chat/SendToComputer";
import { ConnectorSetupModal, type ConnectorSetupItem } from "@/components/plugins/ConnectorSetupModal";
import { PluginScreenFrame } from "@/components/plugins/PluginScreenFrame";
import { NavDrawer } from "@/components/Sidebar";
import { CommandPalette } from "@/components/CommandPalette";
import FleetPage from "@/app/fleet/page";
import AutonomyPage from "@/app/autonomy/page";
import SkillsPage from "@/app/skills/page";
import { FilePickerModal } from "@/components/FilePickerModal";
import { ShareChatDialog } from "@/components/chat/ShareChatDialog";
import { PopularPlugins } from "@/components/plugins/PopularPlugins";
import EverythingPage from "@/app/everything/page";
import SessionsPage from "@/app/sessions/page";
import { MemorySurface } from "@/components/memory/MemorySurface";
import { AddPack } from "@/components/tools/AddPack";
import { SwarmPane } from "@/components/buildCode/SwarmPane";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";

function openDisclosure(el: HTMLElement) {
  (el as HTMLDetailsElement).open = true;
  fireEvent(el, new Event("toggle"));
}

beforeEach(() => {
  H.gets = [];
  H.posts = [];
  H.puts = [];
  H.dels = [];
  H.webhooks = [];
  H.webhookTestResponse = {};
  H.tokensMeta = {
    endpoint_url: "http://127.0.0.1:8787/mcp",
    bridge_command: "C:\\Users\\Test\\.ironjarvis\\bridge\\ironjarvis-bridge.exe",
    bridge_args: ["http://127.0.0.1:8787/mcp"],
    tokens: [],
  };
  H.localServers = { servers: [] };
  H.fleetSnapshots = [];
  H.connectionsList = [];
  H.missionHandler = null;
  H.channelsList = [];
  H.phoneTargets = { to: [], left_out: [] };
  H.settingsValues = {
    night_review_notice: true,
    night_review_phone: false,
    remote_asks: false,
    quick_ask_notice: false,
  };
  H.skillsList = [];
  H.autonomyGoals = [];
  H.autonomyAskStats = {};
  H.swarmSnapshot = null;
  H.routerReplaces = [];
  __resetRecordChanged();
  window.history.replaceState({}, "", "/");
  window.sessionStorage.clear();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.style.overflow = "";
});

/* ========================================================================== */
/*  1 & 2. C3-D1 + C3-D2: WebhooksPanel missing Vault secret & outbound hint  */
/* ========================================================================== */

describe("C3-D1 & C3-D2 (P1): WebhooksPanel secret_missing handling and outbound signing hint", () => {
  it("renders res.error as warning when inbound /test returns secret_missing, and green only when ok", async () => {
    H.webhooks = [
      { slug: "gh-in", direction: "inbound", target_url: null, event_types_json: "[]", enabled: true },
    ];
    H.webhookTestResponse = {
      ok: false,
      direction: "inbound",
      handler_active: true,
      has_secret: false,
      secret_missing: true,
      error: "Stored secret 'gh_secret' was not found in Vault.",
    };

    render(<WebhooksPanel />);
    fireEvent.click(await screen.findByTestId("webhook-test-gh-in"));

    const result = await screen.findByTestId("webhook-test-result-gh-in");
    expect(result.textContent).toBe("Stored secret 'gh_secret' was not found in Vault.");
    expect(result.textContent).not.toContain("Ready (signing secret set)");
    expect(result.className).toContain("text-tone-warn");
    expect(result.className).not.toContain("text-tone-success");

    // Defensive: even if a response sets ok: true alongside secret_missing: true, treat as failure.
    H.webhookTestResponse = {
      ok: true,
      direction: "inbound",
      handler_active: true,
      has_secret: false,
      secret_missing: true,
      error: "Vault entry missing.",
    };
    fireEvent.click(screen.getByTestId("webhook-test-gh-in"));
    await waitFor(() => expect(screen.getByTestId("webhook-test-result-gh-in").textContent).toBe("Vault entry missing."));
    expect(screen.getByTestId("webhook-test-result-gh-in").className).toContain("text-tone-warn");

    // Omitted ok alongside error must surface res.error in warning tone (never "Ready")
    H.webhookTestResponse = {
      direction: "inbound",
      error: "Vault unavailable.",
    };
    fireEvent.click(screen.getByTestId("webhook-test-gh-in"));
    await waitFor(() =>
      expect(screen.getByTestId("webhook-test-result-gh-in").textContent).toBe("Vault unavailable."),
    );
    expect(screen.getByTestId("webhook-test-result-gh-in").textContent).not.toContain("Ready");
    expect(screen.getByTestId("webhook-test-result-gh-in").className).toContain("text-tone-warn");

    // Anti-vacuity: healthy inbound secret reports green Ready.
    H.webhookTestResponse = {
      ok: true,
      direction: "inbound",
      handler_active: true,
      has_secret: true,
      secret_missing: false,
    };
    fireEvent.click(screen.getByTestId("webhook-test-gh-in"));
    await waitFor(() =>
      expect(screen.getByTestId("webhook-test-result-gh-in").textContent).toBe("Ready (signing secret set)."),
    );
    expect(screen.getByTestId("webhook-test-result-gh-in").className).toContain("text-tone-success");
  });

  it("outbound signing hint documents body-only X-IronJarvis-Signature without X-IronJarvis-Timestamp; inbound keeps both and Secret name label", async () => {
    render(<WebhooksPanel />);
    fireEvent.click((await screen.findAllByRole("button", { name: /add webhook/i }))[0]);

    // Default inbound branch: both headers + Secret name label
    const hint = await screen.findByTestId("webhooks-signing-hint");
    expect(hint.textContent).toContain("X-IronJarvis-Signature");
    expect(hint.textContent).toContain("X-IronJarvis-Timestamp");
    expect(screen.getByLabelText(/^Secret name/)).toBeTruthy();

    // Switch to outbound: only X-IronJarvis-Signature (canonical JSON body), no X-IronJarvis-Timestamp
    fireEvent.change(screen.getByLabelText("Direction"), { target: { value: "outbound" } });
    expect(hint.textContent).toContain("X-IronJarvis-Signature");
    expect(hint.textContent).toContain("HMAC-SHA256");
    expect(hint.textContent).not.toContain("X-IronJarvis-Timestamp");
    expect(screen.getByLabelText(/^Secret name/)).toBeTruthy();
  });
});

/* ========================================================================== */
/*  3. C3-D3: Local Tool Key Claude snippet, persistence after Done, tab a11y */
/* ========================================================================== */

describe("C3-D3 (P1): Local Tool Key Claude snippet, persistent snippets disclosure, and SNIPPET_TABS a11y", () => {
  it("emits PASTE_YOUR_KEY_HERE for Claude Desktop + calm note, keeps collapsible snippets after Done, and wires arrow keys + tabpanel", async () => {
    const claudeSnippet = buildClientSnippet("claude", "http://127.0.0.1:8787/mcp", {
      bridgeCommand: "ironjarvis-bridge",
      bridgeArgs: ["http://127.0.0.1:8787/mcp"],
    });
    expect(claudeSnippet).toContain('"PASTE_YOUR_KEY_HERE"');
    expect(claudeSnippet).not.toContain("${IRONJARVIS_LOCAL_KEY}");

    render(<PluginsExtras />);
    openDisclosure(screen.getByTestId("plugins-local-keys-drawer"));

    fireEvent.change(await screen.findByTestId("plugins-key-label-input"), { target: { value: "Claude local" } });
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));

    const code = await screen.findByTestId("plugins-key-snippet-code");
    expect(code.textContent).toContain("PASTE_YOUR_KEY_HERE");
    expect(screen.getByTestId("plugins-key-claude-note").textContent).toMatch(/literal key value/i);

    // Tablist a11y: aria-controls, tabpanel id, roving tabIndex, ArrowRight/ArrowLeft navigation
    const claudeTab = screen.getByTestId("plugins-key-snippet-tab-claude");
    const cursorTab = screen.getByTestId("plugins-key-snippet-tab-cursor");
    const panel = screen.getByTestId("plugins-key-snippet-panel");
    expect(claudeTab.getAttribute("tabindex")).toBe("0");
    expect(cursorTab.getAttribute("tabindex")).toBe("-1");
    expect(panel.getAttribute("role")).toBe("tabpanel");
    expect(panel.id).toBe(claudeTab.getAttribute("aria-controls"));
    expect(panel.getAttribute("aria-labelledby")).toBe(claudeTab.id);

    claudeTab.focus();
    fireEvent.keyDown(claudeTab, { key: "ArrowRight" });
    expect(cursorTab.getAttribute("aria-selected")).toBe("true");
    expect(cursorTab.getAttribute("tabindex")).toBe("0");
    expect(claudeTab.getAttribute("tabindex")).toBe("-1");
    expect(document.activeElement).toBe(cursorTab);
    expect(screen.queryByTestId("plugins-key-claude-note")).toBeNull();
    expect(screen.getByTestId("plugins-key-snippet-panel").id).toBe(cursorTab.getAttribute("aria-controls"));

    fireEvent.keyDown(cursorTab, { key: "ArrowLeft" });
    expect(claudeTab.getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(claudeTab);

    // Clicking Done dismisses the one-time key banner, yet keeps a quiet collapsible Address + Snippets block
    fireEvent.click(screen.getByTestId("plugins-key-dismiss"));
    expect(screen.queryByTestId("plugins-key-once-banner")).toBeNull();
    const disclosure = await screen.findByTestId("plugins-key-snippets-disclosure");
    openDisclosure(disclosure);
    expect(within(disclosure).getByTestId("plugins-key-endpoint-url").textContent).toBe("http://127.0.0.1:8787/mcp");
    expect(within(disclosure).getByTestId("plugins-key-snippet-code").textContent).toContain("PASTE_YOUR_KEY_HERE");
  });
});

/* ========================================================================== */
/*  4. C3-D4: PluginAddBox needs_sign_in + notifyCustomToolsReloaded          */
/* ========================================================================== */

describe("C3-D4 (P1): PluginAddBox needs_sign_in link and notifyCustomToolsReloaded on add/remove/undo", () => {
  it("shows sign-in link to /tools?server=... when needs_sign_in is true and notifies custom tools reloaded", async () => {
    let reloadedCount = 0;
    const onReload = () => {
      reloadedCount += 1;
    };
    window.addEventListener(CUSTOM_TOOLS_RELOADED_EVENT, onReload);
    try {
      const onAdded = vi.fn();
      render(<PluginAddBox onAdded={onAdded} />);
      fireEvent.change(screen.getByTestId("plugin-inspect-input"), { target: { value: "notion" } });
      fireEvent.click(screen.getByTestId("plugin-inspect-submit"));
      await screen.findByTestId("plugin-inspect-card");

      fireEvent.click(screen.getByTestId("plugin-confirm-add"));
      const link = await screen.findByTestId("plugin-added-signin-link");
      expect(link.getAttribute("href")).toBe("/tools?server=notion%2Fteam");
      expect(screen.getByTestId("plugin-added-msg").textContent).toContain("Notion");
      expect(reloadedCount).toBe(1);
    } finally {
      window.removeEventListener(CUSTOM_TOOLS_RELOADED_EVENT, onReload);
    }
  });

  it("dispatches notifyCustomToolsReloaded after kit remove and undo in PluginsList", async () => {
    let reloadedCount = 0;
    const onReload = () => {
      reloadedCount += 1;
    };
    window.addEventListener(CUSTOM_TOOLS_RELOADED_EVENT, onReload);
    try {
      render(<PluginsList />);
      fireEvent.click(await screen.findByTestId("plugin-remove-calc-kit"));
      await screen.findByTestId("plugins-undo-banner");
      expect(reloadedCount).toBe(1);

      fireEvent.click(screen.getByTestId("plugins-undo-btn"));
      await waitFor(() => expect(reloadedCount).toBe(2));
    } finally {
      window.removeEventListener(CUSTOM_TOOLS_RELOADED_EVENT, onReload);
    }
  });
});

/* ========================================================================== */
/*  5. C3-D5: LocalServerRows onChanged -> ModelServersPanel & ConnectionsPage */
/* ========================================================================== */

describe("C3-D5 (P1): LocalServerRows 1-click connect refreshes /fleet in ModelServersPanel and ConnectionsPage", () => {
  const LLAMA_ROW = {
    key: "llamacpp",
    name: "llama.cpp",
    label: "llama.cpp (on this PC)",
    base_url: "http://127.0.0.1:8080/v1",
    running: true,
    models: 1,
    slot: "taken",
    fleet_node_id: null,
    can_add_as_fleet: true,
  };

  it("invokes onChanged callback on LocalServerRows and through ModelServersPanel (fleet variant)", async () => {
    H.localServers = { servers: [LLAMA_ROW] };
    const directChanged = vi.fn();
    render(<LocalServerRows onChanged={directChanged} />);
    fireEvent.click(await screen.findByRole("button", { name: "Add llama.cpp as a model server" }));
    await waitFor(() => expect(directChanged).toHaveBeenCalledTimes(1));

    cleanup();
    const fleetChanged = vi.fn();
    render(<ModelServersPanel variant="fleet" onChanged={fleetChanged} />);
    openDisclosure(screen.getByTestId("fleet-auto-detect"));
    fireEvent.click(await screen.findByRole("button", { name: "Add llama.cpp as a model server" }));
    await waitFor(() => expect(fleetChanged).toHaveBeenCalledTimes(1));
  });

  it("reloads GET /fleet inside ConnectionsPage when LocalServerRows connects a server", async () => {
    H.localServers = { servers: [LLAMA_ROW] };
    H.connectionsList = [
      {
        provider: "custom",
        label: "Your own model server",
        connected: false,
        auth_modes: ["custom"],
        configured_fields: [],
      },
    ];
    H.fleetSnapshots = [];

    render(<ConnectionsPage />);
    const btn = await screen.findByRole("button", { name: "Add llama.cpp as a model server" });
    const fleetGetsBefore = H.gets.filter((p) => p === "/fleet").length;
    expect(fleetGetsBefore).toBeGreaterThan(0);

    fireEvent.click(btn);
    await waitFor(() => {
      const fleetGetsAfter = H.gets.filter((p) => p === "/fleet").length;
      // Both ConnectionsPage's fleetData AND ConnectionsServersPanel's reloadEndpoints refresh /fleet
      expect(fleetGetsAfter).toBeGreaterThanOrEqual(fleetGetsBefore + 2);
    });
  });
});

/* ========================================================================== */
/*  6. C3-D6: useMission completed gate + CLOSED backoff + wake recovery      */
/* ========================================================================== */

describe("C3-D6 (P1): useMission gates premature EventSource and recovers on CLOSED / wake", () => {
  function installMissionEventSource() {
    const sources: FakeMissionES[] = [];
    class FakeMissionES {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 2;
      readyState = 1;
      closed = false;
      listeners = new Map<string, Set<(e: unknown) => void>>();
      onerror: ((ev?: unknown) => void) | null = null;
      constructor(public url: string) {
        sources.push(this);
      }
      addEventListener(name: string, cb: (e: unknown) => void) {
        if (!this.listeners.has(name)) this.listeners.set(name, new Set());
        this.listeners.get(name)!.add(cb);
      }
      close() {
        this.closed = true;
        this.readyState = 2;
      }
      emit(name: string, data: unknown) {
        for (const cb of this.listeners.get(name) ?? []) cb({ data: JSON.stringify(data) });
      }
      failClosed() {
        this.readyState = 2;
        this.onerror?.(new Event("error"));
      }
    }
    vi.stubGlobal("EventSource", FakeMissionES);
    return sources;
  }

  function missionPayload(status: string) {
    return {
      found: true,
      session: {
        id: "m_1",
        status,
        objective: "Audit quarterly report",
        agent_type: "supervisor",
        created_at: "2026-12-26T10:00:00Z",
        updated_at: "2026-12-26T10:01:00Z",
      },
      members: [],
      activity: [],
      deliverable: { text: "", files: [] },
    };
  }

  it("never opens EventSource for a completed mission (even while initial GET is in flight)", async () => {
    const sources = installMissionEventSource();
    let resolveMission!: (v: unknown) => void;
    H.missionHandler = () => new Promise((r) => (resolveMission = r));

    const { result } = renderHook(() => useMission("m_done"));
    // Initial GET still in flight -> view is null -> running must be false, 0 EventSources opened
    expect(result.current.running).toBe(false);
    expect(sources).toHaveLength(0);

    await act(async () => {
      resolveMission(missionPayload("completed"));
      await Promise.resolve();
    });

    await waitFor(() => expect(result.current.view?.session.status).toBe("completed"));
    expect(result.current.running).toBe(false);
    expect(sources).toHaveLength(0);
  });

  it("reconnects on EventSource.CLOSED with bounded backoff and wakes immediately on ij-service-ready / online", async () => {
    vi.useFakeTimers();
    const sources = installMissionEventSource();
    H.missionHandler = async () => missionPayload("running");

    const { result } = renderHook(() => useMission("m_live"));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current.running).toBe(true);
    expect(sources).toHaveLength(1);

    // First CLOSED error schedules reconnect at 1000ms
    act(() => {
      sources[0].failClosed();
    });
    expect(sources).toHaveLength(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(999);
    });
    expect(sources).toHaveLength(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(sources).toHaveLength(2);

    // Exhaust remaining retries up to MAX_MISSION_STREAM_RETRIES -> stops auto-retrying
    for (let i = 1; i < MAX_MISSION_STREAM_RETRIES; i++) {
      act(() => {
        sources[sources.length - 1].failClosed();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(8_000);
      });
    }
    const countAtCap = sources.length;
    expect(countAtCap).toBe(1 + MAX_MISSION_STREAM_RETRIES);
    act(() => {
      sources[sources.length - 1].failClosed();
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(16_000);
    });
    expect(sources).toHaveLength(countAtCap);

    // online event wakes and reconnects immediately
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await Promise.resolve();
    });
    expect(sources).toHaveLength(countAtCap + 1);

    // ij-service-ready(resume) force-reconnects even an OPEN half-dead EventSource
    const beforeResume = sources.length;
    await act(async () => {
      window.dispatchEvent(new CustomEvent("ij-service-ready", { detail: { reason: "resume" } }));
      await Promise.resolve();
    });
    expect(sources).toHaveLength(beforeResume + 1);
    expect(sources[beforeResume - 1].closed).toBe(true);
  });

  it("switching id from a running mission to a completed mission never opens a premature EventSource for the completed id", async () => {
    const sources = installMissionEventSource();
    H.missionHandler = async (path: string) =>
      path.includes("m_done") ? missionPayload("completed") : missionPayload("running");

    const { result, rerender } = renderHook(({ id }: { id: string }) => useMission(id), {
      initialProps: { id: "m_live" },
    });
    await waitFor(() => expect(result.current.running).toBe(true));
    expect(sources.map((s) => s.url)).toEqual(["http://127.0.0.1:8787/sessions/m_live/stream"]);

    rerender({ id: "m_done" });
    await waitFor(() => expect(result.current.view?.session.status).toBe("completed"));
    expect(result.current.running).toBe(false);
    // Zero EventSources were ever opened for m_done (not even on Render 1 before reset effect ran)
    expect(sources.some((s) => s.url.includes("m_done"))).toBe(false);
    expect(sources[0].closed).toBe(true);
  });
});

/* ========================================================================== */
/*  7. C3-D7: BellNotices refreshKey from NotificationsPage + recordChanged   */
/* ========================================================================== */

describe("C3-D7 (P1): BellNotices reloads on NotificationsPage save/delete and setting recordChanged", () => {
  it("refreshes BellNotices destinations on channel save and delete without page reload", async () => {
    render(<NotificationsPage />);
    expect(await screen.findByText("No destination to send it to yet. Add one above.")).toBeTruthy();

    // Add a Slack destination -> BellNotices refreshes and shows "Goes to: alerts (Slack)."
    fireEvent.click(screen.getAllByRole("button", { name: /add destination/i })[0]);
    fireEvent.click(await screen.findByRole("radio", { name: /slack/i }));
    fireEvent.change(screen.getByLabelText("Destination name"), { target: { value: "alerts" } });
    fireEvent.change(screen.getByLabelText(/Webhook URL/i), { target: { value: "https://hooks.example.test/abc" } });
    const submitBtn = screen
      .getAllByRole("button", { name: /add destination/i })
      .find((el) => (el as HTMLButtonElement).type === "submit")!;
    fireEvent.click(submitBtn);

    expect(await screen.findByText("Goes to: alerts (Slack).")).toBeTruthy();

    // Delete the destination -> BellNotices refreshes back to no destinations
    const deleteBtn = await screen.findByTestId("channel-delete-alerts");
    fireEvent.click(deleteBtn);
    fireEvent.click(await screen.findByRole("button", { name: /Delete\?/i }));

    expect(await screen.findByText("No destination to send it to yet. Add one above.")).toBeTruthy();
  });

  it("reloads BellNotices when a setting recordChanged event is emitted", async () => {
    H.settingsValues = { night_review_phone: false };
    render(<BellNotices />);
    const sw = await screen.findByTestId("bell-switch-night_review_phone");
    expect(sw.getAttribute("aria-checked")).toBe("false");

    H.settingsValues = { night_review_phone: true };
    act(() => {
      emitRecordChanged("night_review_phone", "landed", "chg-1");
    });

    await waitFor(() => expect(screen.getByTestId("bell-switch-night_review_phone").getAttribute("aria-checked")).toBe("true"));
  });
});

/* ========================================================================== */
/*  8. C3-D8: Unified <Modal>, inline SendToComputer, hasOpenModal, NavDrawer */
/* ========================================================================== */

describe("C3-D8 (P1): Unified Modal portals, inline SendToComputer role, hasOpenModal, and NavDrawer focus", () => {
  const SAMPLE_CONNECTOR: ConnectorSetupItem = {
    id: "notion",
    name: "Notion",
    category: "Productivity",
    group: "popular",
    glyph: "N",
    blurb: "Search Notion",
    unlocks: "Search pages",
    maker: "Notion",
    kind_label: "Hosted extension",
    verified: true,
    verified_note: "Official",
    connect_via: "mcp",
    hosted: true,
    hosted_url: "https://mcp.notion.com/mcp",
    connected: false,
    fields: [],
    needs: "",
    scopes: [],
    provider: "",
    docs_url: "",
  };

  it("portals ConnectorSetupModal and PluginScreenFrame into document.body and obeys LIFO Escape stacking", async () => {
    const closeConnector = vi.fn();
    const closeScreen = vi.fn();

    expect(hasOpenModal()).toBe(false);
    const { rerender } = render(
      <div data-testid="clipped-card" className="card-surface overflow-hidden">
        <ConnectorSetupModal item={SAMPLE_CONNECTOR} onClose={closeConnector} onConnected={() => {}} />
        <PluginScreenFrame
          screen={{ kit_id: "calc", name: "Calc Screen", kind: "saved_html", sandbox: "allow-scripts" }}
          onClose={closeScreen}
        />
      </div>,
    );

    expect(hasOpenModal()).toBe(true);
    const card = screen.getByTestId("clipped-card");
    const connectorDlg = screen.getByTestId("popular-connect-dialog");
    const screenDlg = screen.getByTestId("plugin-screen-dialog");
    expect(card.contains(connectorDlg)).toBe(false);
    expect(card.contains(screenDlg)).toBe(false);
    expect(connectorDlg.parentElement).toBe(document.body);
    expect(screenDlg.parentElement).toBe(document.body);

    // Escape closes ONLY the topmost stacked modal (PluginScreenFrame), leaving ConnectorSetupModal open
    fireEvent.keyDown(document, { key: "Escape" });
    expect(closeScreen).toHaveBeenCalledTimes(1);
    expect(closeConnector).toHaveBeenCalledTimes(0);

    // Unmount top modal -> Escape now closes ConnectorSetupModal
    rerender(
      <div data-testid="clipped-card" className="card-surface overflow-hidden">
        <ConnectorSetupModal item={SAMPLE_CONNECTOR} onClose={closeConnector} onConnected={() => {}} />
      </div>,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(closeConnector).toHaveBeenCalledTimes(1);

    cleanup();
    expect(hasOpenModal()).toBe(false);
  });

  it("omits role='dialog' on inline SendToComputer mounts while Chat wraps SendToComputer in Modal", async () => {
    const { rerender } = render(<SendToComputer kind="code" inline peer="desk" threadId="s1" onClose={() => {}} />);
    await screen.findByTestId("send-to-messages");
    const card = screen.getByTestId("send-to-computer");
    expect(card.getAttribute("role")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();

    // Standalone (no inline/inModal) keeps role="dialog" for backward compatibility
    rerender(<SendToComputer kind="code" peer="desk" threadId="s1" onClose={() => {}} />);
    expect(screen.getByRole("dialog")).toBe(screen.getByTestId("send-to-computer"));

    // Chat page wraps SendToComputer in <Modal> and BuildCodeView/HarnessSession pass inline
    const chatSrc = readSrc("app/chat/page.tsx");
    expect(chatSrc).toMatch(/<Modal[\s\S]{0,200}<SendToComputer\s+inModal/);
    expect(readSrc("components/buildCode/BuildCodeView.tsx")).toMatch(/<SendToComputer\s+kind="code"\s+inline/);
    expect(readSrc("components/harness/HarnessSession.tsx")).toMatch(/<SendToComputer\s+kind="code"\s+inline/);
  });

  it("NavDrawer moves focus in, restores focus to opener, and ignores Escape while a Modal sits on top", async () => {
    const closeModal = vi.fn();
    const { rerender } = render(
      <>
        <button type="button" data-testid="nav-opener">
          Open menu
        </button>
        <NavDrawer />
      </>,
    );
    const opener = screen.getByTestId("nav-opener");
    opener.focus();
    expect(document.activeElement).toBe(opener);

    act(() => {
      window.dispatchEvent(new Event("ij:toggle-nav"));
    });
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    expect(drawer.contains(document.activeElement)).toBe(true);

    // Mount a Modal on top of NavDrawer -> Escape closes only the Modal, NOT NavDrawer
    rerender(
      <>
        <button type="button" data-testid="nav-opener">
          Open menu
        </button>
        <NavDrawer />
        <Modal label="Top modal" onClose={closeModal}>
          <button type="button">Inside modal</button>
        </Modal>
      </>,
    );
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.getByRole("dialog", { name: "Navigation" })).toBeTruthy();

    // Unmount Modal -> Escape closes NavDrawer and restores focus to opener
    rerender(
      <>
        <button type="button" data-testid="nav-opener">
          Open menu
        </button>
        <NavDrawer />
      </>,
    );
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Navigation" })).toBeNull());
    expect(document.activeElement).toBe(opener);
  });

  it("CommandPalette ignores Escape while a Modal sits on top, then closes on Escape once Modal unmounts", async () => {
    const closeModal = vi.fn();
    const { rerender } = render(
      <>
        <CommandPalette />
        <Modal label="Confirm action" onClose={closeModal}>
          <button type="button">OK</button>
        </Modal>
      </>,
    );

    act(() => {
      window.dispatchEvent(new Event("ij:open-palette"));
    });
    expect(await screen.findByRole("dialog", { name: "Search Iron Jarvis" })).toBeTruthy();

    // Escape while Modal is mounted must NOT close CommandPalette
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.getByRole("dialog", { name: "Search Iron Jarvis" })).toBeTruthy();

    // Unmount Modal -> Escape closes CommandPalette
    rerender(<CommandPalette />);
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Search Iron Jarvis" })).toBeNull());
  });
});

/* ========================================================================== */
/*  9. C3-D9: VOCABULARY.md — zero "VRAM" tooltips on /fleet                  */
/* ========================================================================== */

describe("C3-D9 (P2): FleetPage uses plain memory tooltips instead of retired VRAM", () => {
  it("renders 'Memory used while loaded' and 'Time until Ollama unloads this model from memory'", async () => {
    const futureIso = new Date(Date.now() + 15 * 60 * 1000).toISOString();
    H.fleetSnapshots = [
      {
        node: {
          id: "n1",
          label: "Local Ollama",
          base_url: "http://127.0.0.1:11434",
          kind: "ollama",
        },
        online: true,
        reachable: true,
        models: [
          {
            id: "qwen3:14b",
            size_vram: 8_589_934_592,
            expires_at: futureIso,
          },
        ],
      },
    ];

    render(<FleetPage />);
    expect(await screen.findByTitle("Memory used while loaded")).toBeTruthy();
    expect(screen.getByTitle("Time until Ollama unloads this model from memory")).toBeTruthy();
    expect(readSrc("app/fleet/page.tsx")).not.toMatch(/title="[^"]*VRAM[^"]*"/);
  });
});

/* ========================================================================== */
/*  10. C3-D10: Autonomy ask-history table wrapped in overflow-x-auto         */
/* ========================================================================== */

describe("C3-D10 (P2): Autonomy ask-history table wraps in overflow-x-auto for 390px screens", () => {
  it("wraps ask-history table inside a container with overflow-x-auto", async () => {
    H.autonomyGoals = [
      {
        id: "g1",
        name: "Nightly check",
        objective: "Check folders",
        state: "active",
        schedule_kind: "interval",
        interval_minutes: 60,
        last_run_at: null,
        iterations: 1,
        trust_tier: "ask",
      },
    ];
    H.autonomyAskStats = {
      write_file: { asked: 3, approved: 2, denied: 1, timed_out: 0 },
    };

    render(<AutonomyPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Ask history" }));
    const table = await screen.findByTestId("ask-history-g1");
    expect(table.parentElement?.className).toContain("overflow-x-auto");
  });
});

/* ========================================================================== */
/*  11. C3-D11: encodeURIComponent in skills/page.tsx & useRunStream.ts       */
/* ========================================================================== */

describe("C3-D11 (P2): URL-encodes dynamic path segments in SkillsPage and useRunStream", () => {
  it("encodes selected skill name in GET /skills/{selected}", async () => {
    H.skillsList = [
      {
        name: "tax/review #1",
        description: "Review tax files",
        source: "user",
      },
    ];

    render(<SkillsPage />);
    fireEvent.click(await screen.findByText("tax/review #1"));
    await waitFor(() => expect(H.gets).toContain("/skills/tax%2Freview%20%231"));
    expect(H.gets).not.toContain("/skills/tax/review #1");
  });

  it("encodes sessionId in useRunStream EventSource URL", () => {
    const urls: string[] = [];
    class CaptureES {
      constructor(url: string) {
        urls.push(url);
      }
      addEventListener() {}
      close() {}
    }
    vi.stubGlobal("EventSource", CaptureES);

    const { result } = renderHook(() => useRunStream());
    act(() => {
      result.current.start("sess/1 #2");
    });
    expect(urls).toEqual(["http://127.0.0.1:8787/sessions/sess%2F1%20%232/stream"]);
  });
});

/* ========================================================================== */
/*  12. C3-D12: Explicit aria-labels & shared onTabListKeyDown + tabpanels    */
/* ========================================================================== */

describe("C3-D12 (P2): Icon-only aria-labels and shared tablist keyboard/tabpanel a11y", () => {
  it("provides explicit aria-label on FilePickerModal, ShareChatDialog, and SetupCard icon buttons", async () => {
    render(<FilePickerModal open onClose={() => {}} onPick={() => {}} title="Pick folder" />);
    expect((await screen.findByRole("button", { name: "Close" })).getAttribute("aria-label")).toBe("Close");
    cleanup();

    render(<ShareChatDialog threadId="t1" title="My chat" onClose={() => {}} />);
    expect((await screen.findByRole("button", { name: "Close" })).getAttribute("aria-label")).toBe("Close");
    cleanup();

    // SetupCard Pause/Resume/Edit buttons carry explicit aria-label matching title
    const setupSrc = readSrc("components/agents/SetupCard.tsx");
    expect(setupSrc).toContain('aria-label={`Resume "${agent.name}"`}');
    expect(setupSrc).toContain('aria-label={`Give "${agent.name}" a day off`}');
    expect(setupSrc).toContain('aria-label={`Edit the persona of "${agent.name}"`}');
  });

  it("onTabListKeyDown wraps ArrowRight/ArrowLeft and jumps on Home/End", () => {
    const keys = ["a", "b", "c"] as const;
    const selected: string[] = [];
    const makeEv = (key: string) =>
      ({
        key,
        preventDefault: vi.fn(),
        currentTarget: { closest: () => null },
      }) as unknown as React.KeyboardEvent<HTMLElement>;

    onTabListKeyDown(makeEv("ArrowRight"), keys, "c", (k) => selected.push(k));
    onTabListKeyDown(makeEv("ArrowLeft"), keys, "a", (k) => selected.push(k));
    onTabListKeyDown(makeEv("End"), keys, "a", (k) => selected.push(k));
    onTabListKeyDown(makeEv("Home"), keys, "c", (k) => selected.push(k));
    onTabListKeyDown(makeEv("Enter"), keys, "a", (k) => selected.push(k));
    expect(selected).toEqual(["a", "c", "c", "a"]);
  });

  it("wires ArrowRight/ArrowLeft, roving tabIndex, and aria-controls/tabpanel across all tablists", async () => {
    // 1. PopularPlugins
    const popularItems: ConnectorSetupItem[] = [
      {
        id: "notion",
        name: "Notion",
        category: "Productivity",
        group: "popular",
        glyph: "N",
        blurb: "Notes",
        unlocks: "",
        maker: "Notion",
        kind_label: "Extension",
        verified: true,
        verified_note: "",
        connect_via: "mcp",
        hosted: true,
        hosted_url: "https://mcp.notion.com/mcp",
        connected: false,
        fields: [],
        needs: "",
        scopes: [],
        provider: "",
        docs_url: "",
      },
      {
        id: "qbo",
        name: "QuickBooks",
        category: "Practice",
        group: "practice",
        glyph: "Q",
        blurb: "Books",
        unlocks: "",
        maker: "Intuit",
        kind_label: "Connection",
        verified: false,
        verified_note: "",
        connect_via: "oauth",
        hosted: false,
        hosted_url: "",
        connected: false,
        fields: [],
        needs: "",
        scopes: [],
        provider: "qbo",
        docs_url: "",
      },
    ];
    render(<PopularPlugins items={popularItems} onConnected={() => {}} />);
    const popTab = screen.getByTestId("popular-tab-popular");
    const pracTab = screen.getByTestId("popular-tab-practice");
    expect(screen.getByTestId("popular-plugins-grid").getAttribute("role")).toBe("tabpanel");
    expect(popTab.getAttribute("aria-controls")).toBe("popular-panel-popular");
    popTab.focus();
    fireEvent.keyDown(popTab, { key: "ArrowRight" });
    expect(pracTab.getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(pracTab);
    expect(screen.getByTestId("popular-plugins-grid").id).toBe("popular-panel-practice");
    cleanup();

    // 2. EverythingPage
    render(<EverythingPage />);
    const dirTab = screen.getByRole("tab", { name: "Directory" });
    const statusTab = screen.getByRole("tab", { name: "Status" });
    expect(dirTab.getAttribute("tabindex")).toBe("0");
    expect(statusTab.getAttribute("tabindex")).toBe("-1");
    dirTab.focus();
    fireEvent.keyDown(dirTab, { key: "ArrowRight" });
    expect(statusTab.getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(statusTab);
    cleanup();

    // 3. SessionsPage
    render(<SessionsPage />);
    const listTab = screen.getByRole("tab", { name: "List" });
    const boardTab = screen.getByRole("tab", { name: "Board" });
    expect(document.getElementById(listTab.getAttribute("aria-controls")!)?.getAttribute("role")).toBe("tabpanel");
    listTab.focus();
    fireEvent.keyDown(listTab, { key: "ArrowRight" });
    expect(boardTab.getAttribute("aria-selected")).toBe("true");
    expect(document.getElementById(boardTab.getAttribute("aria-controls")!)?.getAttribute("role")).toBe("tabpanel");
    cleanup();

    // 4. AutonomyPage goals filter
    render(<AutonomyPage />);
    const allTab = await screen.findByTestId("goals-filter-all");
    const autoTab = screen.getByTestId("goals-filter-autonomous");
    expect(screen.getByTestId("autonomy-unified-goals").getAttribute("role")).toBe("tabpanel");
    expect(allTab.getAttribute("aria-controls")).toBe("goals-filter-panel-all");
    allTab.focus();
    fireEvent.keyDown(allTab, { key: "ArrowRight" });
    expect(autoTab.getAttribute("aria-selected")).toBe("true");
    expect(screen.getByTestId("autonomy-unified-goals").id).toBe("goals-filter-panel-autonomous");
    cleanup();

    // 5. MemorySurface
    const { rerender: rerenderMemory } = render(<MemorySurface />);
    const workingTab = screen.getByRole("tab", { name: /Working/i });
    const lessonsTab = screen.getByRole("tab", { name: /What I've learned/i });
    expect(document.getElementById(workingTab.getAttribute("aria-controls")!)?.getAttribute("role")).toBe("tabpanel");
    workingTab.focus();
    fireEvent.keyDown(workingTab, { key: "ArrowRight" });
    expect(H.routerReplaces).toContain("/memory?scope=lessons");
    expect(document.activeElement).toBe(lessonsTab);
    rerenderMemory(<MemorySurface />);
    expect(screen.getByRole("tab", { name: /What I've learned/i }).getAttribute("aria-selected")).toBe("true");
    expect(
      document.getElementById(screen.getByRole("tab", { name: /What I've learned/i }).getAttribute("aria-controls")!)?.getAttribute("role"),
    ).toBe("tabpanel");
    cleanup();

    // 6. AddPack
    render(<AddPack onAdded={() => {}} />);
    const sourcesTab = screen.getByTestId("add-pack-door-sources");
    const pasteTab = screen.getByTestId("add-pack-door-paste");
    expect(document.getElementById(sourcesTab.getAttribute("aria-controls")!)?.getAttribute("role")).toBe("tabpanel");
    sourcesTab.focus();
    fireEvent.keyDown(sourcesTab, { key: "ArrowRight" });
    expect(pasteTab.getAttribute("aria-selected")).toBe("true");
    expect(document.getElementById(pasteTab.getAttribute("aria-controls")!)?.getAttribute("role")).toBe("tabpanel");
    cleanup();

    // 7. SwarmPane (initial subTab is "graph"; ArrowRight wraps to "overview")
    H.swarmSnapshot = {
      active: true,
      title: "Demo swarm",
      members: [{ name: "coordinator", state: "working", role: "coordinator" }],
      messages: [{ seq: 1, agent: "coordinator", text: "Hello", time: "2026-12-26T10:00:00Z" }],
    };
    render(<SwarmPane sessionId="s1" visible />);
    const graphTab = await screen.findByTestId("swarm-subtab-graph");
    const overviewTab = screen.getByTestId("swarm-subtab-overview");
    expect(document.getElementById(graphTab.getAttribute("aria-controls")!)?.getAttribute("role")).toBe("tabpanel");
    graphTab.focus();
    fireEvent.keyDown(graphTab, { key: "ArrowRight" });
    expect(overviewTab.getAttribute("aria-selected")).toBe("true");
    expect(document.getElementById(overviewTab.getAttribute("aria-controls")!)?.getAttribute("role")).toBe("tabpanel");
  });
});
