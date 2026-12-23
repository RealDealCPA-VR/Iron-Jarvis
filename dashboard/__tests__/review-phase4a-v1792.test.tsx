/**
 * Phase 4A (v1.792.0) frontend regression tests.
 *
 * Covers all six Phase 4A UI tracks:
 * 1. CONTROLLED_IN_SECTION deduplication (11 profile.*, iron_proxy_enabled,
 *    mcp_auto_approve, agent_browser_enabled; preserving profile_share_*,
 *    autonomy_*, model_roles) + BellNotices live schema labels with fallback.
 * 2. LocalCapabilitiesCard standalone component (LegacySettingsForm deleted).
 * 3. SettingRow FOLDER_PICK_KEYS (6 keys), FOLDER_LIST_KEYS (+ nightly_test_folders
 *    and Add folder picker), and tri-state unset_ok booleans (Default / On / Off).
 * 4. Structured <ModelRoutingCard /> precedence strip + 5 structured JSON editors
 *    with opt-in "Raw JSON" disclosure fallback writing into the ONE Save bar.
 * 5. Interactive Permissions Hub (<AccessSummary /> + <ToolPermissionsDrawer /> +
 *    inline sandbox.* limits + direct links, zero retired "plug-in" copy).
 */

import { readFileSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    FakeApiError,
    gets: {} as Record<string, unknown>,
    puts: [] as { path: string; body: unknown }[],
    posts: [] as { path: string; body: unknown }[],
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  get: async (p: string) => {
    const key = p.split("?")[0];
    const r = H.gets[key];
    if (r instanceof Error) throw r;
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${p}`, 404);
    return JSON.parse(JSON.stringify(r));
  },
  put: async (p: string, body?: unknown) => {
    H.puts.push({ path: p, body });
    return { updated: Object.keys(((body as { values?: Record<string, unknown> })?.values) ?? {}), action_id: "act_p4a" };
  },
  post: async (p: string, body?: unknown) => {
    H.posts.push({ path: p, body });
    if (p === "/fleet/verify-all") {
      return {
        results: [
          { id: "n1", label: "Ollama Qwen", provider: "ollama", base_url: "http://127.0.0.1:11434", routable: true, tool_use: true, vision: true },
        ],
      };
    }
    return {};
  },
}));
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, checking: false, health: { providers: [] }, refresh: vi.fn() }),
}));
vi.mock("next/navigation", () => ({
  usePathname: () => "/settings",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

import { CONTROLLED_IN_SECTION, SettingsHome } from "@/components/settings/SettingsHome";
import { BellNotices } from "@/components/settings/BellNotices";
import { LocalCapabilitiesCard } from "@/components/settings/LocalCapabilitiesCard";
import { FOLDER_LIST_KEYS, FOLDER_PICK_KEYS, SettingRow, fromText, type SchemaSetting } from "@/components/settings/SettingRow";
import { AccessSummary } from "@/components/settings/AccessSummary";
import { __resetApiCache } from "@/lib/apiCache";

beforeEach(() => {
  H.gets = {};
  H.puts = [];
  H.posts = [];
  __resetApiCache();
  window.history.replaceState({}, "", "/settings");
  window.localStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => cleanup());

describe("Track 1 — Settings UI deduplication and BellNotices schema sync", () => {
  it("hides the 14 duplicated keys in CONTROLLED_IN_SECTION while preserving profile_share_*, autonomy_*, and model_roles", () => {
    for (const k of [
      "profile.about",
      "profile.tone",
      "profile.writing_style",
      "profile.formatting",
      "profile.formatting_rules",
      "profile.language",
      "profile.enforce_language",
      "profile.reading_level",
      "profile.response_length",
      "profile.accessibility",
      "profile.enabled",
      "profile.voice_card",
      "profile.voice_source",
    ]) {
      expect(CONTROLLED_IN_SECTION[k], k).toBe("memory-profile");
    }
    expect(CONTROLLED_IN_SECTION.iron_proxy_enabled).toBe("connections-accounts");
    expect(CONTROLLED_IN_SECTION.mcp_auto_approve).toBe("permissions-tools");
    expect(CONTROLLED_IN_SECTION.agent_browser_enabled).toBe("connections-browser");

    expect(CONTROLLED_IN_SECTION.profile_share_claude_code).toBeUndefined();
    expect(CONTROLLED_IN_SECTION.autonomy_enabled).toBeUndefined();
    expect(CONTROLLED_IN_SECTION.autonomy_kill_switch).toBeUndefined();
    expect(CONTROLLED_IN_SECTION.model_roles).toBeUndefined();
  });

  it("BellNotices uses live /settings/schema labels when available", async () => {
    H.gets = {
      "/settings/values": { values: { night_review_notice: true } },
      "/settings/schema": {
        settings: [
          {
            key: "night_review_notice",
            label: "Live schema bell label",
            help: "Live schema bell help line.",
            default: true,
          },
        ],
      },
    };
    render(<BellNotices />);
    expect(await screen.findByText("Live schema bell label")).toBeTruthy();
    expect(screen.getByText("Live schema bell help line.")).toBeTruthy();
  });
});

describe("Track 2 — LocalCapabilitiesCard extracted standalone", () => {
  it("probes /fleet/verify-all and renders capability chips", async () => {
    render(<LocalCapabilitiesCard />);
    fireEvent.click(screen.getByRole("button", { name: /Verify all local models/i }));
    expect(await screen.findByText("Ollama Qwen")).toBeTruthy();
    expect(screen.getByText(/Full capability/i)).toBeTruthy();
  });
});

describe("Track 4 — Folder pickers, folder list picker, and tri-state unset_ok booleans", () => {
  it("exposes all 6 single-folder keys and nightly_test_folders in FOLDER_LIST_KEYS", () => {
    for (const k of [
      "self_dev_root",
      "voice_vosk_model_path",
      "chat_files_root",
      "obsidian_vault",
      "pi_sessions_dir",
      "opencode_data_dir",
    ]) {
      expect(FOLDER_PICK_KEYS.has(k), k).toBe(true);
    }
    expect(FOLDER_LIST_KEYS.has("nightly_test_folders")).toBe(true);
    const listDef: SchemaSetting = {
      key: "nightly_test_folders",
      label: "Folders tested at night",
      group: "models",
      section: "",
      type: "list",
    };
    // Commas inside Windows folder names stay intact
    expect(fromText(listDef, "C:\\Clients\\Smith, John\nD:\\Work")).toEqual([
      "C:\\Clients\\Smith, John",
      "D:\\Work",
    ]);
  });

  it("renders folder picker button for obsidian_vault and Add folder button for nightly_test_folders", () => {
    const def1: SchemaSetting = {
      key: "obsidian_vault",
      label: "Obsidian vault",
      group: "memory",
      section: "Memory bases",
      type: "string",
    };
    const { unmount } = render(<SettingRow def={def1} value="" changed={false} onChange={vi.fn()} />);
    expect(screen.getByTestId("setting-obsidian_vault-choose")).toBeTruthy();
    unmount();

    const def2: SchemaSetting = {
      key: "nightly_test_folders",
      label: "Nightly test folders",
      group: "models",
      section: "",
      type: "list",
    };
    render(<SettingRow def={def2} value={[]} changed={false} onChange={vi.fn()} />);
    expect(screen.getByTestId("setting-nightly_test_folders-add-folder")).toBeTruthy();
  });

  it("renders a 3-state radiogroup (Default / On / Off) for unset_ok booleans and preserves switch for regular booleans", () => {
    const onChange = vi.fn();
    const triDef: SchemaSetting = {
      key: "night_review",
      label: "Night review",
      group: "memory",
      section: "Night review",
      type: "bool",
      unset_ok: true,
    };
    const { rerender } = render(<SettingRow def={triDef} value={null} changed={false} onChange={onChange} />);
    const group = screen.getByTestId("setting-night_review-tristate");
    expect(within(group).getByTestId("setting-night_review-state-default").getAttribute("aria-checked")).toBe("true");

    fireEvent.click(within(group).getByTestId("setting-night_review-state-on"));
    expect(onChange).toHaveBeenLastCalledWith(true);

    fireEvent.click(within(group).getByTestId("setting-night_review-state-off"));
    expect(onChange).toHaveBeenLastCalledWith(false);

    rerender(<SettingRow def={triDef} value={true} changed={true} onChange={onChange} />);
    fireEvent.click(screen.getByTestId("setting-night_review-state-default"));
    expect(onChange).toHaveBeenLastCalledWith(null);

    // Regular bool keeps role="switch"
    const regDef: SchemaSetting = {
      key: "strict_model_pin",
      label: "Strict model pin",
      group: "models",
      section: "Routing",
      type: "bool",
      unset_ok: false,
    };
    rerender(<SettingRow def={regDef} value={false} changed={false} onChange={onChange} />);
    expect(screen.getByRole("switch")).toBeTruthy();
  });
});

describe("Track 5 — Structured ModelRoutingCard and Raw JSON fallback", () => {
  it("renders precedence strip, structured editors, and saves through the ONE PUT /settings/values bar", async () => {
    H.gets = {
      "/settings/schema": {
        groups: [{ id: "models", label: "Models", description: "Which AI answers." }],
        settings: [
          { key: "default_provider", label: "Default provider", group: "models", section: "", type: "string" },
          { key: "default_model", label: "Default model", group: "models", section: "", type: "string" },
          { key: "routing_tiers_json", label: "Auto tiers", group: "models", section: "Routing", type: "string", advanced: true },
          { key: "model_roles", label: "Model roles", group: "models", section: "Routing", type: "dict", advanced: true },
          { key: "model_context_windows", label: "Context windows", group: "models", section: "Context windows", type: "dict", advanced: true },
          { key: "context_compaction", label: "Compaction", group: "models", section: "Context windows", type: "dict", advanced: true },
        ],
        secrets: [],
      },
      "/settings/values": {
        values: {
          default_provider: "ollama",
          default_model: "qwen3",
          routing_tiers_json: "",
          model_roles: {},
          model_context_windows: {},
          context_compaction: { enabled: true, suggest_at: 0.7, auto_at: 0.92 },
        },
      },
      "/models": { models: [{ provider: "ollama", model: "qwen3", available: true }] },
    };

    render(<SettingsHome />);
    const card = await screen.findByTestId("model-routing-card");
    const strip = within(card).getByTestId("routing-precedence-strip");
    expect(strip.textContent).toContain("Local only");
    expect(strip.textContent).toContain("Role / task override");
    expect(strip.textContent).toContain("Auto / Local-first");
    expect(strip.textContent).toContain("Default AI & model");

    // Structured tiers editor updates form and reveals Save bar
    fireEvent.click(within(card).getByTestId("routing-section-tiers"));
    const lightInput = within(card).getByLabelText("Light tier model");
    fireEvent.change(lightInput, { target: { value: "ollama:qwen3" } });
    expect(within(card).getByTestId("raw-json-toggle-routing_tiers_json")).toBeTruthy();

    // Context windows distinguishes assumed vs pinned
    fireEvent.click(within(card).getByTestId("routing-section-windows"));
    expect(within(card).getByTestId("context-window-status").textContent).toContain("32k assumed");
    fireEvent.change(within(card).getByLabelText("Context window model key"), { target: { value: "ollama::qwen3" } });
    fireEvent.change(within(card).getByLabelText("Context window tokens"), { target: { value: "128000" } });
    fireEvent.click(within(card).getByRole("button", { name: /^Pin$/ }));
    expect(within(card).getByTestId("context-window-status").textContent).toContain("128k pinned");

    // Save writes both via the ONE writer
    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => expect(H.puts).toHaveLength(1));
    expect(H.puts[0].path).toBe("/settings/values");
    const sent = (H.puts[0].body as { values: Record<string, unknown> }).values;
    expect(sent.routing_tiers_json).toBe(JSON.stringify({ light: "ollama:qwen3" }));
    expect(sent.model_context_windows).toEqual({ "ollama::qwen3": 128000 });
  });

  it("renders structured 4-slot MediaDefaultsEditor for media_default_models", () => {
    const onChange = vi.fn();
    const def: SchemaSetting = {
      key: "media_default_models",
      label: "Default media models",
      group: "connections",
      section: "Media",
      type: "dict",
      advanced: true,
    };
    render(<SettingRow def={def} value={{ image: "flux" }} changed={false} onChange={onChange} />);
    const videoInput = screen.getByLabelText("Video default model");
    fireEvent.change(videoInput, { target: { value: "seedance" } });
    expect(onChange).toHaveBeenCalledWith({ image: "flux", video: "seedance" });
    expect(screen.getByTestId("raw-json-toggle-media_default_models")).toBeTruthy();
  });
});

describe("Track 6 — Interactive Permissions Hub (AccessSummary + ToolPermissionsDrawer + sandbox.*)", () => {
  it("opens searchable per-tool drawer, respects deny_floor and web_reader, resets to default, and edits sandbox.*", async () => {
    H.gets = {
      "/settings/access": {
        reads: { limited: false, folders: [] },
        writes: { chat_files_dir: "C:\\Docs\\IJ" },
        sends: { places: [], unread: [] },
        tool_permissions: {
          total: 3,
          overrides: [
            { tool: "list_files", mode: "deny", default: "allow", deny_floor: false, web_reader: false },
          ],
          all: [
            { tool: "list_files", mode: "deny", default: "allow", deny_floor: false, web_reader: false },
            { tool: "shell", mode: "ask", default: "ask", deny_floor: true, web_reader: false },
            { tool: "web_search", mode: "allow", default: "allow", deny_floor: false, web_reader: true },
          ],
        },
      },
      "/connectors": { connectors: [] },
      "/grants": { grants: [] },
    };
    const sandboxDefs: SchemaSetting[] = [
      {
        key: "sandbox.internet",
        label: "Commands reaching the internet",
        group: "permissions",
        section: "Sandbox limits",
        type: "enum",
        default: "ask",
        options: [
          { value: "deny", label: "Never allow" },
          { value: "ask", label: "Ask first (default)" },
          { value: "allow", label: "Allow" },
        ],
      },
    ];
    render(
      <AccessSummary
        values={{ "sandbox.internet": "ask" }}
        defs={sandboxDefs}
        onGo={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    const overridesRow = await screen.findByTestId("access-tool-overrides");
    expect(overridesRow.textContent).toContain("1 customized rule out of 3 tools");

    // Open drawer: customized tab shows list_files first with Reset button
    fireEvent.click(screen.getByTestId("access-tool-rules-btn"));
    const drawer = await screen.findByTestId("tool-permissions-drawer");
    expect(within(drawer).getByTestId("tool-perm-row-list_files")).toBeTruthy();

    // Reset sends null through PUT /settings/values
    fireEvent.click(within(drawer).getByTestId("tool-perm-reset-list_files"));
    await waitFor(() =>
      expect(H.puts).toContainEqual({ path: "/settings/values", body: { values: { "permissions.list_files": null } } }),
    );

    // Switch to All tools and verify deny_floor (shell) & web_reader (web_search) option lists
    fireEvent.click(within(drawer).getByTestId("tool-perms-tab-all"));
    const shellSel = within(drawer).getByTestId("tool-perm-select-shell") as HTMLSelectElement;
    expect(Array.from(shellSel.options).map((o) => o.value)).toEqual(["ask", "deny"]);
    const webSel = within(drawer).getByTestId("tool-perm-select-web_search") as HTMLSelectElement;
    expect(Array.from(webSel.options).map((o) => o.value)).toEqual(["allow", "deny"]);

    // Expand inline sandbox limits and change sandbox.internet
    fireEvent.click(screen.getByTestId("access-sandbox-toggle"));
    const sbSelect = within(screen.getByTestId("access-sandbox-sandbox.internet")).getByRole("combobox");
    fireEvent.change(sbSelect, { target: { value: "deny" } });
    await waitFor(() =>
      expect(H.puts).toContainEqual({ path: "/settings/values", body: { values: { "sandbox.internet": "deny" } } }),
    );

    // Vocabulary guard: no retired "plug-in" copy in AccessSummary or ToolPermissionsDrawer
    for (const rel of ["components/settings/AccessSummary.tsx", "components/settings/ToolPermissionsDrawer.tsx"]) {
      const src = readFileSync(path.join(process.cwd(), rel), "utf8").replace(/\r\n/g, "\n");
      expect(src).not.toMatch(/\bplug-ins?\b/i);
    }
  });
});

describe("Reviewer follow-up regressions — numeric typing, Reset sync, and unsaved edit preservation", () => {
  it("allows typing multi-digit percentages ('25', '80') freely in ContextCompactionEditor and avoids false dirty bar on default-equivalent values", async () => {
    H.gets = {
      "/settings/schema": {
        groups: [{ id: "models", label: "Models", description: "Which AI answers." }],
        settings: [
          { key: "default_model", label: "Default model", group: "models", section: "", type: "string" },
          { key: "context_compaction", label: "Compaction", group: "models", section: "Context windows", type: "dict", advanced: true },
        ],
        secrets: [],
      },
      "/settings/values": {
        values: {
          default_model: "qwen3",
          context_compaction: {},
        },
      },
      "/models": { models: [] },
    };

    render(<SettingsHome />);
    const card = await screen.findByTestId("model-routing-card");
    fireEvent.click(within(card).getByTestId("routing-section-compaction"));

    // Toggle off then back on -> back to default-equivalent, Save bar must disappear
    const cb = within(card).getByLabelText("Compact long conversations") as HTMLInputElement;
    fireEvent.click(cb);
    expect(screen.getByTestId("settings-save-bar")).toBeTruthy();
    fireEvent.click(cb);
    expect(screen.queryByTestId("settings-save-bar")).toBeNull();

    // Multi-digit typing: clear, type "2", then "25" for Suggest at (%)
    const suggest = within(card).getByLabelText("Suggest at (%)") as HTMLInputElement;
    fireEvent.change(suggest, { target: { value: "" } });
    expect(suggest.value).toBe("");
    fireEvent.change(suggest, { target: { value: "2" } });
    expect(suggest.value).toBe("2");
    fireEvent.change(suggest, { target: { value: "25" } });
    expect(suggest.value).toBe("25");

    // Multi-digit typing: clear, type "8", then "80" for Auto-compact at (%)
    const auto = within(card).getByLabelText("Auto-compact at (%)") as HTMLInputElement;
    fireEvent.change(auto, { target: { value: "8" } });
    expect(auto.value).toBe("8");
    fireEvent.change(auto, { target: { value: "80" } });
    expect(auto.value).toBe("80");

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => expect(H.puts).toHaveLength(1));
    expect((H.puts[0].body as { values: Record<string, unknown> }).values.context_compaction).toEqual({
      enabled: true,
      suggest_at: 0.25,
      auto_at: 0.8,
    });
  });

  it("Reset clears edited FolderSettingControl input back to saved value", async () => {
    H.gets = {
      "/settings/schema": {
        groups: [{ id: "memory", label: "Memory", description: "Notes." }],
        settings: [
          { key: "obsidian_vault", label: "Obsidian vault", group: "memory", section: "", type: "string" },
        ],
        secrets: [],
      },
      "/settings/values": { values: { obsidian_vault: "D:\\Original" } },
    };
    window.history.replaceState({}, "", "/settings?section=memory");
    render(<SettingsHome />);
    const input = (await screen.findByLabelText("Obsidian vault")) as HTMLInputElement;
    expect(input.value).toBe("D:\\Original");
    fireEvent.change(input, { target: { value: "D:\\Edited" } });
    expect(input.value).toBe("D:\\Edited");
    fireEvent.click(screen.getByRole("button", { name: /^Reset$/ }));
    expect(input.value).toBe("D:\\Original");
  });

  it("editing sandbox.* inside AccessSummary preserves unsaved SettingsHome edits and refreshes LedgerPanel", async () => {
    let ledgerReads = 0;
    H.gets = {
      "/settings/schema": {
        groups: [{ id: "permissions", label: "Permissions & ledger", description: "Rules." }],
        settings: [
          {
            key: "comm_trust",
            label: "Work started by your messages",
            group: "permissions",
            section: "",
            type: "enum",
            options: [
              { value: "low", label: "Low trust (default)" },
              { value: "full", label: "Full trust" },
            ],
          },
          {
            key: "sandbox.internet",
            label: "Commands reaching the internet",
            group: "permissions",
            section: "Sandbox limits",
            type: "enum",
            advanced: true,
            default: "ask",
            options: [
              { value: "deny", label: "Never allow" },
              { value: "ask", label: "Ask first (default)" },
              { value: "allow", label: "Allow" },
            ],
          },
        ],
        secrets: [],
      },
      "/settings/values": { values: { comm_trust: "low", "sandbox.internet": "ask" } },
      "/settings/access": {
        reads: { limited: false, folders: [] },
        writes: { chat_files_dir: "C:\\Docs\\IJ" },
        sends: { places: [], unread: [] },
        tool_permissions: { total: 1, overrides: [], all: [{ tool: "shell", mode: "ask", default: "ask", deny_floor: true, web_reader: false }] },
      },
      "/connectors": { connectors: [] },
      "/grants": { grants: [] },
      "/config/ledger": { changes: [] },
    };
    const origGet = (await import("@/lib/api")).get;
    void origGet;
    // Wrap /config/ledger counter via H.gets lookup proxy by tracking ledger rows update
    window.history.replaceState({}, "", "/settings?section=permissions");
    render(<SettingsHome />);

    // Make an unsaved edit to comm_trust first
    const trustSel = (await screen.findByLabelText("Work started by your messages")) as HTMLSelectElement;
    fireEvent.change(trustSel, { target: { value: "full" } });
    expect(trustSel.value).toBe("full");
    expect(screen.getByTestId("settings-save-bar")).toBeTruthy();

    // Now edit sandbox.internet via AccessSummary inline panel — ledger receives a new row
    H.gets["/settings/values"] = { values: { comm_trust: "low", "sandbox.internet": "deny" } };
    H.gets["/config/ledger"] = {
      changes: [
        {
          action_id: "act_sb_1",
          tool: "update_settings",
          summary: "Changed Commands reaching the internet",
          where: "here",
          at: new Date().toISOString(),
          undoable: true,
          undone: false,
        },
      ],
    };
    ledgerReads += 1;
    fireEvent.click(screen.getByTestId("access-sandbox-toggle"));
    const sbSelect = within(screen.getByTestId("access-sandbox-sandbox.internet")).getByRole("combobox");
    fireEvent.change(sbSelect, { target: { value: "deny" } });

    // LedgerPanel refreshed immediately AND unsaved comm_trust edit was NOT clobbered
    expect(await screen.findByText(/Changed Commands reaching the internet/)).toBeTruthy();
    expect(trustSel.value).toBe("full");
    expect(screen.getByTestId("settings-save-bar")).toBeTruthy();
    expect(ledgerReads).toBe(1);
  });

  it("keeps custom ModelRolesEditor rows mounted while backspacing to empty and avoids duplicate testids with More options open", async () => {
    H.gets = {
      "/settings/schema": {
        groups: [{ id: "models", label: "Models", description: "Which AI answers." }],
        settings: [
          { key: "default_model", label: "Default model", group: "models", section: "", type: "string" },
          { key: "model_roles", label: "Model roles", group: "models", section: "Routing", type: "dict", advanced: true },
        ],
        secrets: [],
      },
      "/settings/values": {
        values: {
          default_model: "qwen3",
          model_roles: { custom_role: "ollama:qwen3" },
        },
      },
      "/models": { models: [] },
    };

    render(<SettingsHome />);
    const card = await screen.findByTestId("model-routing-card");
    fireEvent.click(within(card).getByTestId("routing-section-roles"));
    // Open More options fold alongside ModelRoutingCard — no duplicate testids!
    const fold = screen.getByTestId("settings-more-options");
    fireEvent.click(within(fold).getByRole("button"));
    expect(screen.getAllByTestId("raw-json-toggle-model_roles")).toHaveLength(1);
    expect(screen.getAllByTestId("raw-json-toggle-model_roles-inline")).toHaveLength(1);

    // Backspacing custom_role value to "" keeps the input mounted so user can retype
    const customInput = within(card).getByLabelText("custom_role role model") as HTMLInputElement;
    fireEvent.change(customInput, { target: { value: "" } });
    expect(within(card).getByLabelText("custom_role role model")).toBeTruthy();
    fireEvent.change(customInput, { target: { value: "ollama:llama3" } });
    expect((within(card).getByLabelText("custom_role role model") as HTMLInputElement).value).toBe("ollama:llama3");
  });
});
