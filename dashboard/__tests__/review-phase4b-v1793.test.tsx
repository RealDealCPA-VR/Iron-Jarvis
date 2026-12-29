/**
 * Phase 4B (v1.793.0) comprehensive frontend regression tests:
 *  1. Unified <ConnectorSetupModal /> (inline OAuthAppForm, synced folders, hosted MCP),
 *     <SkillBundles /> on /skills, and lazy SourcesDoor + Skills link on /plugins.
 *  2. Unified <ModelServersPanel /> & <ModelServerEditForm /> across /fleet and ConnectionsPage.
 *  3. Unified Goals section on /autonomy with live /improvements badge and Settings › Standing grants link.
 *  4. /reflex Rules | Watchers | Webhooks tabs + /sentinels and /webhooks RELOCATED redirects.
 *  5. Lazy AnotherJarvisCard in OtherComputers (0 extra initial fetches) & lazy SelfDevPanel on /improvements.
 *  6. Unified <ProjectWorkspaceTabs /> parity + components/projects/ directory removal.
 */

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type React from "react";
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
  return {
    FakeApiError,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    patches: [] as { path: string; body: unknown }[],
    puts: [] as { path: string; body: unknown }[],
    dels: [] as string[],
    responses: {} as Record<string, unknown>,
    postResponses: {} as Record<string, unknown>,
    patchResponses: {} as Record<string, unknown>,
    redirects: [] as string[],
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => "",
  wsUrl: (p: string) => `ws://127.0.0.1:8787${p}`,
  sseUrl: (p: string) => `http://127.0.0.1:8787${p}`,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn(async (path: string) => {
    H.gets.push(path);
    const val = H.responses[path];
    if (val instanceof Error) throw val;
    if (typeof val === "function") return (val as () => unknown)();
    return val !== undefined ? JSON.parse(JSON.stringify(val)) : {};
  }),
  post: vi.fn(async (path: string, body?: unknown) => {
    H.posts.push({ path, body });
    const val = H.postResponses[path];
    if (val instanceof Error) throw val;
    if (typeof val === "function") return (val as (b: unknown) => unknown)(body);
    return val !== undefined ? JSON.parse(JSON.stringify(val)) : { ok: true };
  }),
  patch: vi.fn(async (path: string, body?: unknown) => {
    H.patches.push({ path, body });
    const val = H.patchResponses[path];
    if (val instanceof Error) throw val;
    if (typeof val === "function") return (val as (b: unknown) => unknown)(body);
    return val !== undefined ? JSON.parse(JSON.stringify(val)) : { ok: true };
  }),
  put: vi.fn(async (path: string, body?: unknown) => {
    H.puts.push({ path, body });
    return { ok: true };
  }),
  del: vi.fn(async (path: string) => {
    H.dels.push(path);
    return { ok: true };
  }),
  api: vi.fn(async (path: string) => {
    H.gets.push(path);
    return {};
  }),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn(), prefetch: vi.fn() }),
  useSearchParams: () => new URLSearchParams(typeof window !== "undefined" ? window.location.search : ""),
  usePathname: () => (typeof window !== "undefined" ? window.location.pathname : "/"),
  redirect: (to: string) => {
    H.redirects.push(to);
    throw new Error(`NEXT_REDIRECT:${to}`);
  },
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children?: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    unauthorized: false,
    requestError: false,
    checking: false,
    health: { default_provider: "anthropic", providers: [] },
    refresh: vi.fn(),
  }),
}));

vi.mock("@/lib/daemonEpoch", () => ({ useDaemonEpoch: () => 0 }));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ data: { models: [] }, models: [], usable: [], error: null, loading: false, reload: () => {} }),
}));
vi.mock("@/lib/useReviews", () => ({
  useReviews: () => ({ reviews: {}, loading: false, reload: vi.fn() }),
}));
vi.mock("@/lib/useDocumentVisible", () => ({ useDocumentVisible: () => true }));
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("@/components/kanban/KanbanBoard", () => ({
  KanbanBoard: ({ projectId }: { projectId: string }) => <div data-testid={`kanban-board-${projectId}`} />,
}));
vi.mock("@/components/kanban/CodingBoard", () => ({
  CodingBoard: ({ projectId }: { projectId: string }) => <div data-testid={`coding-board-${projectId}`} />,
}));
vi.mock("@/components/project/ProjectTasks", () => ({
  ProjectTasks: ({ projectId, bare }: { projectId: string; bare?: boolean }) => (
    <div data-testid="project-tasks-stub" data-project={projectId} data-bare={String(!!bare)} />
  ),
}));
vi.mock("@/components/work/WhereThingsStand", () => ({
  ProjectOpenItems: ({ projectId }: { projectId: string }) => <div data-testid={`open-items-${projectId}`} />,
}));
vi.mock("@/components/improvements/ImprovementsInbox", () => ({
  ImprovementsInbox: () => <div data-testid="improvements-inbox-stub" />,
}));
vi.mock("@/components/StandingGrants", () => ({
  GrantRow: () => null,
  StandingGrants: () => <section data-testid="standing-grants-stub"><h2>Standing grants</h2></section>,
}));
vi.mock("@/components/autonomy/HandsOffCard", () => ({ HandsOffCard: () => null }));
vi.mock("@/components/connections/RestHookups", () => ({ RestHookups: () => null }));
vi.mock("@/components/connections/IronProxyCard", () => ({ IronProxyCard: () => null }));

import { ConnectorSetupModal, type ConnectorSetupItem } from "@/components/plugins/ConnectorSetupModal";
import { PluginsList } from "@/components/plugins/PluginsList";
import SkillsPage from "@/app/skills/page";
import FleetPage from "@/app/fleet/page";
import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import AutonomyPage from "@/app/autonomy/page";
import ReflexPage from "@/app/reflex/page";
import { OtherComputers } from "@/components/settings/OtherComputers";
import ImprovementsPage from "@/app/improvements/page";
import { ModelServerEditForm } from "@/components/fleet/ModelServersPanel";
import { ProjectWorkspaceTabs, type ProjectWorkspaceTab } from "@/components/project/ProjectWorkspaceTabs";
import { LOCATION_CHANGE_EVENT } from "@/lib/relocated";
import { openModelServers } from "./helpers/modelServersFold";

const ROOT = process.cwd();
const readSrc = (rel: string) => readFileSync(join(ROOT, rel), "utf8").replace(/\r\n/g, "\n");

beforeEach(() => {
  H.gets = [];
  H.posts = [];
  H.patches = [];
  H.puts = [];
  H.dels = [];
  H.responses = {};
  H.postResponses = {};
  H.patchResponses = {};
  H.redirects = [];
  window.history.replaceState({}, "", "/");
  window.open = vi.fn();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

/* ============================================================ Track 1 */

describe("Phase 4B Track 1 — Unified ConnectorSetupModal, Skills bundles, & Plug-ins", () => {
  it("configures an OAuth app in place via OAuthAppForm inside ConnectorSetupModal without leaving /plugins", async () => {
    const onClose = vi.fn();
    const onConnected = vi.fn();
    const dropboxItem: ConnectorSetupItem = {
      id: "dropbox",
      name: "Dropbox",
      category: "Storage",
      group: "popular",
      glyph: "D",
      blurb: "Search and read Dropbox files.",
      unlocks: "Search your Dropbox folders.",
      maker: "Dropbox",
      kind_label: "Connection",
      verified: false,
      verified_note: "",
      connect_via: "oauth",
      hosted: false,
      hosted_url: "",
      connected: false,
      fields: [],
      needs: "Register a Dropbox app first.",
      scopes: ["Files"],
      provider: "dropbox",
      docs_url: "",
      synced_folders: [{ label: "Dropbox Local", path: "/home/user/Dropbox" }],
    };

    render(<ConnectorSetupModal item={dropboxItem} onClose={onClose} onConnected={onConnected} />);
    const dialog = screen.getByTestId("popular-connect-dialog");
    // Inline OAuthAppForm is shown right inside the modal instead of bouncing to /settings.
    const form = within(dialog).getByTestId("oauth-app-modal-dropbox");
    expect(screen.queryByTestId("popular-connect-submit")).toBeNull();

    fireEvent.change(within(form).getByTestId("oauth-app-modal-dropbox-id"), {
      target: { value: "demo-app-id-42" },
    });
    await act(async () => {
      fireEvent.click(within(form).getByTestId("oauth-app-modal-dropbox-save"));
    });

    await waitFor(() =>
      expect(H.posts.some((p) => p.path === "/secrets")).toBe(true),
    );
    // Needs amber banner clears immediately and is replaced by a quiet confirmation note.
    expect(screen.queryByText("Register a Dropbox app first.")).toBeNull();
    expect(await screen.findByTestId("popular-oauth-saved-note")).toBeTruthy();
    // Needs gate clears immediately so the user can press Connect in the same modal.
    const connectBtn = await screen.findByTestId("popular-connect-submit");
    await act(async () => {
      fireEvent.click(connectBtn);
    });
    await waitFor(() =>
      expect(H.posts.some((p) => p.path === "/connectors/dropbox/connect")).toBe(true),
    );
    expect(onClose).toHaveBeenCalled();
  });

  it("ConnectorSetupModal preserves typed values on same-item re-render, requires API key, and trims/omits blank fields", async () => {
    const onClose = vi.fn();
    const onConnected = vi.fn();
    const makeItem = (): ConnectorSetupItem => ({
      id: "acme_api",
      name: "Acme API",
      category: "Tools",
      group: "popular",
      glyph: "A",
      blurb: "Connect Acme.",
      unlocks: "Search Acme records.",
      maker: "Acme",
      kind_label: "Connection",
      verified: true,
      verified_note: "Verified",
      connect_via: "api_key",
      hosted: false,
      hosted_url: "",
      connected: false,
      fields: [],
      needs: "",
      scopes: [],
      provider: "acme_api",
      docs_url: "",
    });

    const { rerender } = render(
      <ConnectorSetupModal item={makeItem()} onClose={onClose} onConnected={onConnected} />,
    );
    const keyInput = screen.getByLabelText("Acme API API key") as HTMLInputElement;
    expect(keyInput.required).toBe(true);
    fireEvent.change(keyInput, { target: { value: "  demo-key-99  " } });

    // Parent poll re-renders with a fresh object reference for the SAME item.id — typed value stays intact.
    rerender(<ConnectorSetupModal item={makeItem()} onClose={onClose} onConnected={onConnected} />);
    expect((screen.getByLabelText("Acme API API key") as HTMLInputElement).value).toBe("  demo-key-99  ");

    await act(async () => {
      fireEvent.click(screen.getByTestId("popular-connect-submit"));
    });
    expect(H.posts).toContainEqual({
      path: "/connectors/acme_api/connect",
      body: { values: { key: "demo-key-99" } },
    });

    // Optional blank fields on an MCP connector are omitted from the submitted payload.
    H.posts = [];
    const mcpItem: ConnectorSetupItem = {
      ...makeItem(),
      id: "acme_mcp",
      name: "Acme MCP",
      connect_via: "mcp",
      fields: [
        { name: "token", label: "Token", kind: "secret" },
        { name: "region", label: "Region", kind: "env", optional: true },
      ],
    };
    rerender(<ConnectorSetupModal item={mcpItem} onClose={onClose} onConnected={onConnected} />);
    fireEvent.change(screen.getByLabelText("Token"), { target: { value: "  tok-1  " } });
    fireEvent.change(screen.getByLabelText("Region"), { target: { value: "   " } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("popular-connect-submit"));
    });
    expect(H.posts).toContainEqual({
      path: "/connectors/acme_mcp/connect",
      body: { values: { token: "tok-1" } },
    });
  });

  it("connects a local synced folder from ConnectorSetupModal via POST /ltm/sources", async () => {
    const onClose = vi.fn();
    const onConnected = vi.fn();
    const item: ConnectorSetupItem = {
      id: "google_drive",
      name: "Google Drive",
      category: "Storage",
      group: "popular",
      glyph: "G",
      blurb: "Drive files.",
      unlocks: "Read Drive files.",
      maker: "Google",
      kind_label: "Connection",
      verified: false,
      verified_note: "",
      connect_via: "oauth",
      hosted: false,
      hosted_url: "",
      connected: false,
      fields: [],
      needs: "Needs Google app",
      scopes: [],
      provider: "google_drive",
      docs_url: "",
      synced_folders: [{ label: "My Drive", path: "/Users/me/Google Drive" }],
    };

    render(<ConnectorSetupModal item={item} onClose={onClose} onConnected={onConnected} />);
    await act(async () => {
      fireEvent.click(screen.getByTestId("popular-use-local-google_drive"));
    });
    expect(H.posts).toContainEqual({
      path: "/ltm/sources",
      body: { name: "my_drive", kind: "markdown", path: "/Users/me/Google Drive" },
    });
    expect(onClose).toHaveBeenCalled();
  });

  it("mounts <SkillBundles /> directly on /skills and keeps /templates pointing cleanly to /skills", async () => {
    H.responses["/skills"] = { skills: [], counts: {} };
    H.responses["/templates/skill-bundles"] = {
      github_warning: "Read before loading.",
      bundles: [
        {
          id: "accounting",
          name: "Accounting",
          blurb: "Month-end close.",
          order: 1,
          loaded: 0,
          skills: [{ name: "close-check", description: "Close checklist.", state: "not_loaded" }],
        },
      ],
    };

    render(<SkillsPage />);
    expect(await screen.findByTestId("skill-bundles")).toBeTruthy();
    expect(screen.queryByTestId("skills-starter-pointer")).toBeNull();

    const templatesSrc = readSrc("app/templates/page.tsx");
    expect(templatesSrc).not.toContain("<SkillBundles");
    expect(templatesSrc).toContain('href="/skills"');
  });

  it("/plugins exposes a quiet Skills link and lazily mounts SourcesDoor with 0 initial import fetches", async () => {
    H.responses["/plugins"] = {
      plugins: [],
      kinds: [{ kind: "extension", more: false }],
      skills_elsewhere: 0,
      skills_place: "/skills",
      unreadable: [],
      popular: [],
    };
    H.responses["/mcp/import/sources"] = { sources: [] };

    render(<PluginsList />);
    const skillsLink = await screen.findByTestId("plugins-open-skills");
    expect(skillsLink.getAttribute("href")).toBe("/skills");
    expect(H.gets).not.toContain("/mcp/import/sources");

    const drawer = screen.getByTestId("plugins-import-drawer") as HTMLDetailsElement;
    drawer.open = true;
    fireEvent(drawer, new Event("toggle"));
    await waitFor(() => expect(H.gets).toContain("/mcp/import/sources"));
  });
});

/* ============================================================ Track 2 */

describe("Phase 4B Track 2 — Unified ModelServersPanel CRUD on /fleet & ConnectionsPage", () => {
  it("adds a keyed model server inline on /fleet (POST /fleet/nodes → /secrets → PATCH → /detect → /verify) with 0 initial auto-detect fetch", async () => {
    H.responses["/fleet"] = { nodes: [], sampling: { active: true, interval: 2 }, code_route: {}, error: "" };
    H.responses["/fleet/usage"] = {};
    H.responses["/connections/local-servers"] = { servers: [] };
    H.postResponses["/fleet/nodes"] = { node: { id: "vllm-box", label: "vLLM Box" } };
    H.postResponses["/fleet/nodes/vllm-box/verify"] = { tool_use: true, model: "qwen3" };

    render(<FleetPage />);
    expect(await screen.findByTestId("model-servers-panel")).toBeTruthy();
    expect(H.gets).not.toContain("/connections/local-servers");

    fireEvent.click(screen.getByTestId("fleet-add-toggle"));
    const form = screen.getByTestId("model-server-add-form");
    fireEvent.change(within(form).getByLabelText("Server address"), {
      target: { value: "http://192.168.1.30:8000/v1" },
    });
    fireEvent.change(within(form).getByTestId("model-server-add-key"), {
      target: { value: "local-box-key-val" },
    });
    await act(async () => {
      fireEvent.submit(form);
    });

    expect(H.posts.map((p) => p.path)).toEqual([
      "/fleet/nodes",
      "/secrets",
      "/fleet/nodes/vllm-box/detect",
      "/fleet/nodes/vllm-box/verify",
    ]);
    expect(H.patches).toContainEqual({
      path: "/fleet/nodes/vllm-box",
      body: { api_key_name: "endpoint_vllm-box_key" },
    });
  });

  it("edits URL and name via PATCH /fleet/nodes/{id} on both /fleet and ConnectionsPage", async () => {
    const fleetRow = {
      node: {
        id: "lab-ollama",
        label: "Lab Ollama",
        base_url: "http://192.168.1.20:11434",
        kind: "ollama",
        source: "user",
        enabled: true,
        routable: true,
        default_model: "qwen3",
        api_key_name: "",
        tool_use: true,
        vision: false,
        protocol: "openai",
      },
      status: "online",
      evidence: "direct",
      latency_ms: 10,
      error: "",
      metrics_supported: false,
      metrics_reason: "",
      metrics: null,
      rates: null,
      models: [],
      children: [],
      sampled_at: 1,
      checked: true,
    };
    H.responses["/fleet"] = { nodes: [fleetRow], sampling: { active: true, interval: 2 }, code_route: {}, error: "" };
    H.responses["/fleet/usage"] = {};
    H.responses["/connections"] = {
      connections: [
        {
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
        },
      ],
    };
    H.responses["/routing/quality"] = { bar: 0.75, min_samples: 3, rows: [] };

    // 1. Edit URL on /fleet
    const { unmount } = render(<FleetPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Rename this model server" }));
    const fleetEdit = screen.getByTestId("model-server-edit-form-lab-ollama");
    fireEvent.change(within(fleetEdit).getByLabelText("Server address"), {
      target: { value: "http://192.168.1.99:11434" },
    });
    await act(async () => {
      fireEvent.click(within(fleetEdit).getByTestId("model-server-edit-save-lab-ollama"));
    });
    expect(H.patches).toContainEqual({
      path: "/fleet/nodes/lab-ollama",
      body: { base_url: "http://192.168.1.99:11434" },
    });
    expect(H.posts.some((p) => p.path === "/fleet/nodes/lab-ollama/detect")).toBe(true);
    unmount();

    // 2. Edit URL on ConnectionsPage
    H.patches = [];
    H.posts = [];
    render(<ConnectionsPage />);
    const card = (await screen.findByText("Model servers on your network")).closest("#conn-card-custom") as HTMLElement;
    await openModelServers(card);
    fireEvent.click(await within(card).findByTestId("endpoint-row-edit-lab-ollama"));
    const connEdit = within(card).getByTestId("model-server-edit-form-lab-ollama");
    fireEvent.change(within(connEdit).getByLabelText("Server address"), {
      target: { value: "http://192.168.1.88:11434" },
    });
    await act(async () => {
      fireEvent.click(within(connEdit).getByTestId("model-server-edit-save-lab-ollama"));
    });
    expect(H.patches).toContainEqual({
      path: "/fleet/nodes/lab-ollama",
      body: { base_url: "http://192.168.1.88:11434" },
    });
  });

  it("ModelServerEditForm shows required-address error on blank URL and never writes /secrets when PATCH refuses", async () => {
    const onSaved = vi.fn();
    const onCancel = vi.fn();
    render(
      <ModelServerEditForm
        nodeId="lab-box"
        initialLabel="Lab Box"
        initialBaseUrl="https://models.example.com/v1"
        onSaved={onSaved}
        onCancel={onCancel}
      />,
    );

    // 1. Clearing Server address shows a validation error instead of silently closing.
    fireEvent.change(screen.getByLabelText("Server address"), { target: { value: "   " } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("model-server-edit-save-lab-box"));
    });
    expect(screen.getByRole("alert").textContent).toContain("Server address is required.");
    expect(onCancel).not.toHaveBeenCalled();
    expect(H.patches).toEqual([]);
    expect(H.posts).toEqual([]);

    // 2. Invalid URL + API key: PATCH runs BEFORE POST /secrets so a 400 refusal leaves the vault untouched.
    H.patchResponses["/fleet/nodes/lab-box"] = new H.FakeApiError(
      "That key would travel unencrypted — use https://.",
      400,
    );
    fireEvent.change(screen.getByLabelText("Server address"), {
      target: { value: "http://203.0.113.7:8000/v1" },
    });
    fireEvent.change(screen.getByLabelText("New API key (optional)"), {
      target: { value: "demo-replacement-key" },
    });
    await act(async () => {
      fireEvent.click(screen.getByTestId("model-server-edit-save-lab-box"));
    });
    expect(H.patches).toEqual([
      {
        path: "/fleet/nodes/lab-box",
        body: { base_url: "http://203.0.113.7:8000/v1", api_key_name: "endpoint_lab-box_key" },
      },
    ]);
    expect(H.posts.filter((p) => p.path === "/secrets")).toEqual([]);
    expect(screen.getByRole("alert").textContent).toContain("unencrypted");
  });
});

/* ============================================================ Track 3 */

describe("Phase 4B Track 3 — Unified Goals on /autonomy", () => {
  it("renders both /goals and /autonomy/goals in ONE unified Goals section with filters and links", async () => {
    H.responses["/autonomy/status"] = {
      enabled: true,
      level: "act_low_risk",
      kill_switch: false,
      dry_run: false,
      active_goals: 1,
      pending_proposals: 2,
      actions_today: 0,
      tokens_today: 0,
      max_actions_per_day: 20,
      max_tokens_per_day: 100000,
    };
    H.responses["/proposals?status=pending"] = {
      proposals: [
        { id: "p1", title: "Tidy receipts", rationale: "Found 3 files", risk: "low", status: "pending", created_at: new Date().toISOString() },
        { id: "p2", title: "Draft summary", rationale: "Weekly digest", risk: "low", status: "pending", created_at: new Date().toISOString() },
      ],
    };
    H.responses["/autonomy/briefing"] = { text: "All quiet.", active_goals: 1, recent_actions: 0, pending_proposals: 2, pushed: null };
    H.responses["/goals"] = {
      goals: [
        {
          id: "g1",
          name: "Weekly supplier check",
          contract_text: "Check supplier invoices weekly.",
          state: "active",
          budget: { max_dollars: 5 },
          spent: { tokens: 10, dollars: 0.01, wallclock_s: 2, iterations: 1 },
          verifier: { kind: "manual", checks: [] },
        },
      ],
    };
    H.responses["/autonomy/goals"] = {
      goals: [
        {
          id: "s1",
          text: "Keep Downloads tidy",
          category: "files",
          priority: 3,
          autonomy_level: "suggest",
          status: "active",
          actions_taken: 0,
          action_budget: 10,
          tokens_spent: 0,
          spend_budget: 50000,
        },
      ],
    };
    H.responses["/rehearsals?kind=goal"] = { rehearsals: [] };

    render(<AutonomyPage />);
    const unified = await screen.findByTestId("autonomy-unified-goals");
    expect(await within(unified).findByTestId("goal-card-g1")).toBeTruthy();
    expect(await within(unified).findByTestId("simple-goal-s1")).toBeTruthy();
    expect(unified.textContent).not.toContain("Goals made in Chat are different");

    // Links to /improvements (with badge count) and Settings › Standing grants.
    expect(screen.getByTestId("autonomy-improvements-link").getAttribute("href")).toBe("/improvements");
    expect((await screen.findByTestId("autonomy-improvements-count")).textContent).toBe("2");
    expect(screen.getByTestId("autonomy-grants-settings-link").getAttribute("href")).toBe(
      "/settings?section=permissions-grants",
    );
  });
});

/* ============================================================ Track 4 */

describe("Phase 4B Track 4 — /reflex Rules | Watchers | Webhooks tabs & redirects", () => {
  it("switches between Rules, Watchers, and Webhooks tabs without fetching /sentinels on default Rules view", async () => {
    H.responses["/reflex/rules"] = { rules: [] };
    H.responses["/workflows"] = { workflows: [] };
    H.responses["/agents/remote"] = { agents: [] };
    H.responses["/webhooks"] = { webhooks: [] };
    H.responses["/projects"] = { projects: [] };
    H.responses["/triggers"] = {};
    H.responses["/starts"] = { schedules: [] };
    H.responses["/sentinels"] = { enabled: true, sentinels: [] };
    H.responses["/agents"] = { builtin: ["builder"], dynamic: [] };
    H.responses["/rehearsals?kind=rule"] = { rehearsals: [] };

    window.history.replaceState({}, "", "/reflex");
    render(<ReflexPage />);
    expect(await screen.findByRole("tab", { name: "Rules" })).toBeTruthy();
    expect(H.gets).not.toContain("/sentinels");

    // Switch to Watchers tab — dispatches LOCATION_CHANGE_EVENT so pinned sidebar items sync.
    const locSpy = vi.fn();
    window.addEventListener(LOCATION_CHANGE_EVENT, locSpy);
    fireEvent.click(screen.getByRole("tab", { name: "Watchers" }));
    expect(await screen.findByTestId("watchers-panel")).toBeTruthy();
    expect(window.location.search).toBe("?view=watchers");
    expect(H.gets).toContain("/sentinels");
    expect(locSpy).toHaveBeenCalled();

    // Switch to Webhooks tab & click embedded "Most people want Rules instead →" CTA.
    fireEvent.click(screen.getByRole("tab", { name: "Webhooks" }));
    expect(await screen.findByTestId("webhooks-panel")).toBeTruthy();
    expect(window.location.search).toBe("?view=webhooks");
    const cta = await screen.findByRole("button", { name: "Most people want Rules instead →" });
    fireEvent.click(cta);
    expect(screen.getByRole("tab", { name: "Rules" }).getAttribute("aria-selected")).toBe("true");
    expect(document.getElementById("reflex-view-panel-rules")?.getAttribute("role")).toBe("tabpanel");

    // Browser Back/Forward to /reflex (no ?view=) resets cleanly back to Rules.
    fireEvent.click(screen.getByRole("tab", { name: "Watchers" }));
    expect(await screen.findByTestId("watchers-panel")).toBeTruthy();
    window.history.replaceState({}, "", "/reflex");
    await act(async () => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(screen.getByRole("tab", { name: "Rules" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.queryByTestId("watchers-panel")).toBeNull();
    window.removeEventListener(LOCATION_CHANGE_EVENT, locSpy);
  });

  it("redirects /sentinels → /reflex?view=watchers and /webhooks → /reflex?view=webhooks preserving query params", async () => {
    const sentinelsMod = await import("@/app/sentinels/page");
    await expect(
      sentinelsMod.default({ searchParams: Promise.resolve({ focus: "folder" }) }),
    ).rejects.toThrow("NEXT_REDIRECT:");
    expect(H.redirects.at(-1)).toBe("/reflex?focus=folder&view=watchers");

    const webhooksMod = await import("@/app/webhooks/page");
    await expect(
      webhooksMod.default({ searchParams: Promise.resolve({ slug: "hook1" }) }),
    ).rejects.toThrow("NEXT_REDIRECT:");
    expect(H.redirects.at(-1)).toBe("/reflex?slug=hook1&view=webhooks");
  });
});

/* ============================================================ Track 5 */

describe("Phase 4B Track 5 — Lazy AnotherJarvisCard in OtherComputers & lazy SelfDevPanel in /improvements", () => {
  it("OtherComputers fires 0 GET /agents/task-door on initial mount and lazily mounts AnotherJarvisCard on toggle", async () => {
    H.responses["/peers"] = {
      peers: [],
      network: { saved: false, applied: false, urls: [], host: "127.0.0.1", port: 8787 },
      code: null,
    };
    H.responses["/agents/task-door"] = { enabled: false, caller: "", url: "", reachable: null };

    render(<OtherComputers />);
    const disclosure = (await screen.findByTestId("other-computers-manual-tunnel")) as HTMLDetailsElement;
    expect(disclosure.open).toBe(false);
    expect(H.gets).not.toContain("/agents/task-door");
    expect(screen.queryByTestId("another-jarvis")).toBeNull();

    disclosure.open = true;
    fireEvent(disclosure, new Event("toggle"));
    expect(await screen.findByTestId("another-jarvis")).toBeTruthy();
    expect(screen.queryByTestId("another-jarvis-pair-instead")).toBeNull();
    expect(H.gets).toContain("/agents/task-door");
  });

  it("ImprovementsPage fires 0 GET /self-dev on initial mount and lazily mounts SelfDevPanel on toggle", async () => {
    H.responses["/self-dev"] = { enabled: false, repo_root: null, available: false, reason: "off" };

    render(<ImprovementsPage />);
    const disclosure = (await screen.findByTestId("improvements-self-dev-disclosure")) as HTMLDetailsElement;
    expect(disclosure.open).toBe(false);
    expect(H.gets).not.toContain("/self-dev");
    expect(screen.queryByTestId("self-dev-panel")).toBeNull();

    disclosure.open = true;
    fireEvent(disclosure, new Event("toggle"));
    expect(await screen.findByTestId("self-dev-panel")).toBeTruthy();
    expect(H.gets).toContain("/self-dev");
  });
});

/* ============================================================ Track 6 */

describe("Phase 4B Track 6 — Unified ProjectWorkspaceTabs & components/projects/ removal", () => {
  it("deleted the duplicate components/projects/ folder and moved ProjectCodingSessions to components/project/", () => {
    expect(existsSync(join(ROOT, "components", "projects"))).toBe(false);
    expect(existsSync(join(ROOT, "components", "project", "ProjectCodingSessions.tsx"))).toBe(true);
  });

  it("renders tasks (including ProjectSchedules), board (with ProjectCodingSessions), media, and activity via ProjectWorkspaceTabs", async () => {
    H.responses["/schedules"] = {
      schedules: [
        {
          name: "nightly-sync",
          kind: "task",
          project_id: "proj_1",
          enabled: true,
          cron: "0 9 * * *",
          payload_json: JSON.stringify({ task: "Sync reports", project_id: "proj_1" }),
          last_status: "ok",
          next_run: null,
        },
      ],
    };
    H.responses["/sessions?project_id=proj_1"] = {
      sessions: [{ id: "s1", project_id: "proj_1", task: "Review ledger", status: "completed", created_at: new Date().toISOString() }],
    };
    H.responses["/creative/items?project_id=proj_1&limit=200"] = {
      items: [{ name: "img1", media: "image", filename: "chart.png", url: "/creative/file/chart.png" }],
    };

    const codingItems = [
      { id: "cs1", view: "build_code", title: "Fix parser", tool: "Codex", state: "working", updated_at: new Date().toISOString() },
    ];

    const { rerender } = render(
      <ProjectWorkspaceTabs
        projectId="proj_1"
        hasRoot
        tab="tasks"
        onChooseTab={() => {}}
        sessions={[]}
        reloadSessions={() => {}}
        codingSessions={codingItems}
      />,
    );
    expect(await screen.findByTestId("project-schedules")).toBeTruthy();
    expect(screen.getByTestId("project-tasks-stub")).toBeTruthy();

    const switchTo = (next: ProjectWorkspaceTab) =>
      rerender(
        <ProjectWorkspaceTabs
          projectId="proj_1"
          hasRoot
          tab={next}
          onChooseTab={() => {}}
          sessions={[]}
          reloadSessions={() => {}}
          codingSessions={codingItems}
        />,
      );

    switchTo("board");
    expect(await screen.findByTestId("project-coding-sessions")).toBeTruthy();
    expect(screen.getByTestId("coding-board-proj_1")).toBeTruthy();
    expect(await screen.findByTestId("kanban-board-proj_1")).toBeTruthy();

    switchTo("media");
    expect(await screen.findByAltText("chart.png")).toBeTruthy();

    switchTo("activity");
    expect(await screen.findByTestId("open-items-proj_1")).toBeTruthy();
    expect(await screen.findByText("Review ledger")).toBeTruthy();
  });

  it("never leaks Project A's media into Project B when switching projectId (keyed panes)", async () => {
    H.responses["/creative/items?project_id=proj_a&limit=200"] = {
      items: [{ name: "a-img", media: "image", filename: "secret-a.png", url: "/creative/file/secret-a.png" }],
    };
    H.responses["/creative/items?project_id=proj_b&limit=200"] = new H.FakeApiError("unavailable", 500);

    const { rerender } = render(
      <ProjectWorkspaceTabs
        projectId="proj_a"
        hasRoot
        tab="media"
        onChooseTab={() => {}}
        sessions={[]}
        reloadSessions={() => {}}
      />,
    );
    expect(await screen.findByAltText("secret-a.png")).toBeTruthy();

    rerender(
      <ProjectWorkspaceTabs
        projectId="proj_b"
        hasRoot
        tab="media"
        onChooseTab={() => {}}
        sessions={[]}
        reloadSessions={() => {}}
      />,
    );
    expect(screen.queryByAltText("secret-a.png")).toBeNull();
  });
});
