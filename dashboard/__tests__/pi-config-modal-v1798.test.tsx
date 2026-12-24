/**
 * v1.798.0 — Pi Config Modal, lib/piConfig decoders & Build › Code integration.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    body?: unknown;
    constructor(message: string, status = 0, body?: unknown) {
      super(message);
      this.status = status;
      this.body = body;
      this.name = "ApiError";
    }
  }
  return {
    gets: {} as Record<string, unknown>,
    getCalls: [] as string[],
    puts: [] as { path: string; body: unknown }[],
    putReply: {} as Record<string, unknown>,
    posts: [] as { path: string; body: unknown }[],
    postReply: {} as Record<string, unknown>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  get: (path: string) => {
    H.getCalls.push(path);
    const r = H.gets[path];
    if (r === undefined) return Promise.reject(new H.FakeApiError(`unmocked GET ${path}`, 404));
    const v = typeof r === "function" ? (r as (p: string) => unknown)(path) : r;
    if (v instanceof Error) return Promise.reject(v);
    return Promise.resolve(v);
  },
  put: (path: string, body?: unknown) => {
    H.puts.push({ path, body });
    const r = H.putReply[path];
    const v = typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r;
    if (v instanceof Error) return Promise.reject(v);
    return Promise.resolve(v ?? { ok: true, reloaded: true, config: null });
  },
  post: (path: string, body?: unknown) => {
    H.posts.push({ path, body });
    const r = H.postReply[path];
    const v = typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r;
    if (v instanceof Error) return Promise.reject(v);
    return Promise.resolve(v ?? { ok: true });
  },
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("@/lib/buildWatching", () => ({
  LOOKING_BEAT_MS: 60_000,
  noteLooking: () => {},
  stopLooking: () => {},
}));

vi.mock("@/components/RemoteChip", () => ({
  RemoteChip: ({ testId }: { testId?: string }) => <span data-testid={testId ?? "remote-chip"} />,
}));

import {
  decodePiConfig,
  decodePiSyncResult,
  isValidPiBaseUrl,
} from "@/lib/piConfig";
import { PiConfigModal } from "@/components/buildCode/PiConfigModal";
import { ModelPicker } from "@/components/buildCode/ModelPicker";
import { StartComposer } from "@/components/buildCode/StartComposer";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { decodeCodingTools } from "@/lib/buildApp";

const SAMPLE_PI_CONFIG = {
  agent_dir: "C:\\Users\\test\\.pi\\agent",
  providers: [
    {
      id: "custom-local",
      baseUrl: "http://127.0.0.1:8080/v1",
      api: "openai-completions",
      hasApiKey: true,
      apiKeyEnv: "LOCAL_KEY_ENV",
      models: [
        {
          id: "qwen3-coder",
          name: "Qwen3 Coder",
          reasoning: true,
          input: ["text", "image"],
          contextWindow: 131072,
          maxTokens: 16384,
        },
      ],
    },
  ],
  settings: {
    defaultProvider: "custom-local",
    defaultModel: "qwen3-coder",
    defaultThinkingLevel: "medium",
    compaction: { enabled: true },
    packages: ["npm:@pi/example-tools"],
  },
  resources: {
    extensions: ["git-guard.ts"],
    skills: ["refactor-check.md"],
    prompts: ["review.md"],
    hasAppendSystem: true,
  },
  localEngines: [
    {
      id: "omlx",
      label: "oMLX",
      baseUrl: "http://127.0.0.1:8000/v1",
      api: "openai-completions",
      models: [{ id: "mlx-qwen3-32b", name: "Qwen3 32B" }],
    },
    {
      id: "vllm",
      label: "vLLM",
      baseUrl: "http://127.0.0.1:8001/v1",
      api: "openai-completions",
      models: [
        { id: "deepseek-r1", name: "DeepSeek R1" },
        { id: "llama-4", name: "Llama 4" },
      ],
    },
  ],
};

const TOOLS_RAW = {
  harnesses: [
    {
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      signed_in: true,
      modes: [{ id: "ask", label: "Ask first", dangerous: false }],
      models: [{ id: "sonnet", label: "Sonnet" }],
      efforts: ["low", "high"],
    },
    {
      id: "pi",
      label: "Pi",
      installed: true,
      signed_in: true,
      own_sign_in: true,
      modes: [{ id: "ask", label: "Ask first", dangerous: false }],
      models: [{ id: "qwen3-coder", label: "Qwen3 Coder" }],
      efforts: ["low", "medium", "high"],
    },
  ],
};

const TOOLS = decodeCodingTools(TOOLS_RAW);

beforeEach(() => {
  localStorage.clear();
  H.gets = {};
  H.getCalls = [];
  H.puts = [];
  H.putReply = {};
  H.posts = [];
  H.postReply = {};
});

afterEach(() => {
  cleanup();
});

describe("lib/piConfig pure decoders and validation", () => {
  it("decodes PiConfig cleanly and never retains raw apiKey values", () => {
    const poisoned = {
      ...SAMPLE_PI_CONFIG,
      providers: [
        {
          ...SAMPLE_PI_CONFIG.providers[0],
          apiKey: "should-never-appear-in-decoded-output",
        },
      ],
    };
    const decoded = decodePiConfig(poisoned)!;
    expect(decoded.agent_dir).toBe("C:\\Users\\test\\.pi\\agent");
    expect(decoded.providers).toHaveLength(1);
    expect(decoded.providers[0].hasApiKey).toBe(true);
    expect(decoded.providers[0].apiKeyEnv).toBe("LOCAL_KEY_ENV");
    expect("apiKey" in decoded.providers[0]).toBe(false);
    expect(decoded.localEngines.map((e) => e.id)).toEqual(["omlx", "vllm"]);
    expect(decoded.resources.hasAppendSystem).toBe(true);
  });

  it("validates http/https base URLs and rejects unsafe schemes, whitespace, or embedded credentials", () => {
    expect(isValidPiBaseUrl("http://127.0.0.1:8000/v1")).toBe(true);
    expect(isValidPiBaseUrl("https://api.example.com/v1")).toBe(true);
    expect(isValidPiBaseUrl("file:///etc/passwd")).toBe(false);
    expect(isValidPiBaseUrl("javascript:alert(1)")).toBe(false);
    expect(isValidPiBaseUrl("ftp://example.com")).toBe(false);
    expect(isValidPiBaseUrl("http://user:pass@127.0.0.1:8000/v1")).toBe(false);
    expect(isValidPiBaseUrl("http://127.0.0.1:8000/v1 with space")).toBe(false);
    expect(isValidPiBaseUrl("")).toBe(false);
  });

  it("decodes sync-local response for array/numeric synced and integer/boolean reloaded counts", () => {
    expect(decodePiSyncResult({ ok: true, synced: ["omlx", "vllm"], reloaded: 2, config: null })).toEqual({
      ok: true,
      synced: ["omlx", "vllm"],
      syncedCount: 2,
      reloaded: true,
      reloadedCount: 2,
      config: null,
    });
    expect(decodePiSyncResult({ ok: true, synced: 1, reloaded: 0, config: null })).toEqual({
      ok: true,
      synced: [],
      syncedCount: 1,
      reloaded: false,
      reloadedCount: 0,
      config: null,
    });
  });

  it("preserves nullable contextWindow/maxTokens and object-shaped packages on decode", () => {
    const decoded = decodePiConfig({
      ...SAMPLE_PI_CONFIG,
      providers: [
        {
          ...SAMPLE_PI_CONFIG.providers[0],
          models: [{ id: "m-null", name: "Null Limits", reasoning: false, input: ["text"], contextWindow: null, maxTokens: null }],
        },
      ],
      settings: {
        ...SAMPLE_PI_CONFIG.settings,
        packages: ["npm:@pi/a", { source: "git:example/custom", extensions: ["x.ts"] }],
      },
    })!;
    expect(decoded.providers[0].models[0].contextWindow).toBeNull();
    expect(decoded.providers[0].models[0].maxTokens).toBeNull();
    expect(decoded.settings.packages).toEqual([
      "npm:@pi/a",
      { source: "git:example/custom", extensions: ["x.ts"] },
    ]);
  });
});

describe("PiConfigModal", () => {
  it("renders nothing when closed, loads config on open, and never exposes raw secrets", async () => {
    H.gets["/build/app/pi/config"] = SAMPLE_PI_CONFIG;
    const { rerender } = render(<PiConfigModal open={false} onClose={() => {}} />);
    expect(screen.queryByTestId("pi-config-modal")).toBeNull();
    expect(H.getCalls).toHaveLength(0);

    rerender(<PiConfigModal open onClose={() => {}} />);
    await screen.findByTestId("pi-config-agent-dir");
    expect(screen.getByTestId("pi-config-agent-dir").textContent).toContain(".pi\\agent");
    expect(screen.getByTestId("pi-provider-key-saved-0").textContent).toContain("Saved");
    const keyInput = screen.getByTestId("pi-provider-apikey-0") as HTMLInputElement;
    expect(keyInput.type).toBe("password");
    expect(keyInput.value).toBe("");
    expect(screen.getByTestId("pi-local-engine-omlx").textContent).toContain("oMLX");
    expect(screen.getByTestId("pi-local-engine-vllm").textContent).toContain("vLLM");
  });

  it("syncs local engines (single and all), updates config, and notifies onSaved", async () => {
    H.gets["/build/app/pi/config"] = SAMPLE_PI_CONFIG;
    const updatedConfig = {
      ...SAMPLE_PI_CONFIG,
      providers: [
        ...SAMPLE_PI_CONFIG.providers,
        {
          id: "omlx",
          baseUrl: "http://127.0.0.1:8000/v1",
          api: "openai-completions",
          hasApiKey: false,
          apiKeyEnv: "",
          models: [
            {
              id: "mlx-qwen3-32b",
              name: "Qwen3 32B",
              reasoning: false,
              input: ["text"],
              contextWindow: 128000,
              maxTokens: 16384,
            },
          ],
        },
      ],
    };
    H.postReply["/build/app/pi/sync-local"] = {
      ok: true,
      synced: ["omlx"],
      reloaded: true,
      config: updatedConfig,
    };
    const onSaved = vi.fn();
    render(<PiConfigModal open onClose={() => {}} onSaved={onSaved} />);
    await screen.findByTestId("pi-config-sync-omlx");

    fireEvent.click(screen.getByTestId("pi-config-sync-omlx"));
    await screen.findByTestId("pi-config-status");
    expect(H.posts[0]).toEqual({ path: "/build/app/pi/sync-local", body: { engineIds: ["omlx"] } });
    expect(screen.getByTestId("pi-config-status").textContent).toContain("Synced omlx and reloaded Pi.");
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("pi-provider-card-1")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("pi-config-sync-all"));
    await waitFor(() => expect(H.posts).toHaveLength(2));
    expect(H.posts[1]).toEqual({ path: "/build/app/pi/sync-local", body: {} });
    expect(onSaved).toHaveBeenCalledTimes(2);
  });

  it("edits providers, models, and settings, omits unchanged apiKey, validates bad URLs, and saves with reload", async () => {
    H.gets["/build/app/pi/config"] = SAMPLE_PI_CONFIG;
    H.putReply["/build/app/pi/config"] = (body: unknown) => ({
      ok: true,
      reloaded: true,
      config: {
        ...SAMPLE_PI_CONFIG,
        providers: ((body as { providers: unknown[] }).providers ?? []).map((p) => ({
          ...(p as Record<string, unknown>),
          hasApiKey: true,
        })),
        settings: (body as { settings: unknown }).settings,
      },
    });
    const onSaved = vi.fn();
    render(<PiConfigModal open onClose={() => {}} onSaved={onSaved} />);
    await screen.findByTestId("pi-provider-card-0");

    // Add a new provider with an invalid URL first -> blocked client-side before PUT.
    fireEvent.click(screen.getByTestId("pi-config-add-provider"));
    fireEvent.change(screen.getByTestId("pi-provider-id-1"), { target: { value: "strata" } });
    fireEvent.change(screen.getByTestId("pi-provider-url-1"), { target: { value: "ftp://bad-scheme" } });
    fireEvent.click(screen.getByTestId("pi-config-save"));
    expect(screen.getByTestId("pi-config-error").textContent).toContain("http:// or https://");
    expect(H.puts).toHaveLength(0);

    // Fix URL, pick API format, add a new key (fake non-credential test token), and add a model.
    fireEvent.change(screen.getByTestId("pi-provider-url-1"), { target: { value: "http://127.0.0.1:9000/v1" } });
    fireEvent.change(screen.getByTestId("pi-provider-api-1"), { target: { value: "anthropic-messages" } });
    fireEvent.change(screen.getByTestId("pi-provider-apikey-1"), { target: { value: "pi-example-token-001" } });
    fireEvent.click(screen.getByTestId("pi-provider-add-model-1"));
    fireEvent.change(screen.getByTestId("pi-model-id-1-0"), { target: { value: "strata-coder" } });
    fireEvent.change(screen.getByTestId("pi-model-name-1-0"), { target: { value: "Strata Coder" } });
    fireEvent.click(screen.getByTestId("pi-model-reasoning-1-0"));
    fireEvent.click(screen.getByTestId("pi-model-vision-1-0"));

    // Switch to Settings tab and update settings + packages.
    fireEvent.click(screen.getByTestId("pi-config-tab-settings"));
    fireEvent.change(screen.getByTestId("pi-settings-default-provider"), { target: { value: "strata" } });
    fireEvent.change(screen.getByTestId("pi-settings-default-model"), { target: { value: "strata-coder" } });
    fireEvent.change(screen.getByTestId("pi-settings-thinking"), { target: { value: "high" } });
    fireEvent.click(screen.getByTestId("pi-settings-compaction")); // toggle off
    fireEvent.change(screen.getByTestId("pi-settings-package-input"), { target: { value: "git:example/pi-extra" } });
    fireEvent.click(screen.getByTestId("pi-settings-package-add"));

    // Inspect Extensions & Skills tab (read-only).
    fireEvent.click(screen.getByTestId("pi-config-tab-resources"));
    expect(screen.getByTestId("pi-resource-append-system").textContent).toContain("Present");
    expect(screen.getByTestId("pi-resources-extensions").textContent).toContain("git-guard.ts");
    expect(screen.getByTestId("pi-resources-skills").textContent).toContain("refactor-check.md");
    expect(screen.getByTestId("pi-resources-prompts").textContent).toContain("review.md");

    // Save & Reload!
    fireEvent.click(screen.getByTestId("pi-config-save"));
    await screen.findByTestId("pi-config-status");
    expect(H.puts).toHaveLength(1);
    expect(H.puts[0].path).toBe("/build/app/pi/config");
    const body = H.puts[0].body as {
      providers: Array<Record<string, unknown>>;
      settings: Record<string, unknown>;
      reload: boolean;
    };
    expect(body.reload).toBe(true);
    // Provider 0 had no new apiKey entered -> apiKey omitted to preserve saved key!
    expect("apiKey" in body.providers[0]).toBe(false);
    // Provider 1 had a newly entered key -> included in PUT, and model flags encoded!
    expect(body.providers[1].apiKey).toBe("pi-example-token-001");
    expect(body.providers[1].api).toBe("anthropic-messages");
    expect(body.providers[1].models).toEqual([
      {
        id: "strata-coder",
        name: "Strata Coder",
        reasoning: true,
        input: ["text", "image"],
        contextWindow: 128000,
        maxTokens: 16384,
      },
    ]);
    expect(body.settings).toEqual({
      defaultProvider: "strata",
      defaultModel: "strata-coder",
      defaultThinkingLevel: "high",
      compaction: { enabled: false },
      packages: ["npm:@pi/example-tools", "git:example/pi-extra"],
    });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("closes on Escape and backdrop click, and surfaces save errors cleanly", async () => {
    H.gets["/build/app/pi/config"] = SAMPLE_PI_CONFIG;
    H.putReply["/build/app/pi/config"] = new H.FakeApiError("Invalid provider URL", 400);
    const onClose = vi.fn();
    render(<PiConfigModal open onClose={onClose} />);
    await screen.findByTestId("pi-config-save");

    fireEvent.click(screen.getByTestId("pi-config-save"));
    await screen.findByTestId("pi-config-error");
    expect(screen.getByTestId("pi-config-error").textContent).toContain("Invalid provider URL");

    // Escape closes.
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);

    // Backdrop click closes.
    fireEvent.click(screen.getByTestId("pi-config-modal"));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("supports clearing a saved raw API key, clearing apiKeyEnv, max/custom thinking levels, roving tab focus, and stale-load cancellation", async () => {
    const rawKeyConfig = {
      ...SAMPLE_PI_CONFIG,
      providers: [
        {
          ...SAMPLE_PI_CONFIG.providers[0],
          id: "raw-key-prov",
          hasApiKey: true,
          apiKeyEnv: "",
        },
        {
          ...SAMPLE_PI_CONFIG.providers[0],
          id: "env-key-prov",
          hasApiKey: true,
          apiKeyEnv: "OPENAI_API_KEY",
        },
      ],
      settings: {
        ...SAMPLE_PI_CONFIG.settings,
        defaultThinkingLevel: "max",
      },
    };
    H.gets["/build/app/pi/config"] = rawKeyConfig;
    H.putReply["/build/app/pi/config"] = { ok: true, reloaded: 1, config: rawKeyConfig };

    render(<PiConfigModal open onClose={() => {}} />);
    await screen.findByTestId("pi-provider-key-clear-0");

    // 1) Click Clear beside raw saved key -> shows "Will clear"; also expand provider 1 and clear its apiKeyEnv.
    fireEvent.click(screen.getByTestId("pi-provider-key-clear-0"));
    expect(screen.getByTestId("pi-provider-key-clearing-0")).toBeInTheDocument();
    // Expand provider 1 (starts collapsed) and clear its env var to "".
    fireEvent.click(within(screen.getByTestId("pi-provider-card-1")).getByText("env-key-prov"));
    fireEvent.change(screen.getByTestId("pi-provider-apikeyenv-1"), { target: { value: "" } });

    // 2) Roving tablist focus with ArrowRight -> moves to Settings tab AND focuses it; verify "max" thinking level!
    const provTab = screen.getByTestId("pi-config-tab-providers");
    provTab.focus();
    fireEvent.keyDown(provTab, { key: "ArrowRight" });
    const settingsTab = screen.getByTestId("pi-config-tab-settings");
    expect(settingsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(settingsTab);
    const thinkingSelect = screen.getByTestId("pi-settings-thinking") as HTMLSelectElement;
    expect(thinkingSelect.value).toBe("max");
    expect(Array.from(thinkingSelect.options).some((o) => o.value === "max")).toBe(true);

    // Save -> BOTH provider 0 (explicit Clear) and provider 1 (cleared env var) send clearApiKey: true!
    fireEvent.click(screen.getByTestId("pi-config-save"));
    await screen.findByTestId("pi-config-status");
    const body = H.puts[0].body as { providers: Array<Record<string, unknown>>; settings: Record<string, unknown> };
    expect(body.providers[0].clearApiKey).toBe(true);
    expect("apiKey" in body.providers[0]).toBe(false);
    expect(body.providers[1].clearApiKey).toBe(true);
    expect(body.providers[1].apiKeyEnv).toBe("");
    expect(body.settings.defaultThinkingLevel).toBe("max");

    // 3) Stale load guard: closing before an in-flight GET settles must ignore the stale response.
    cleanup();
    let resolveStale!: (v: unknown) => void;
    H.gets["/build/app/pi/config"] = () =>
      new Promise((res) => {
        resolveStale = res;
      });
    const { rerender } = render(<PiConfigModal open onClose={() => {}} />);
    expect(screen.getByTestId("pi-config-loading")).toBeInTheDocument();
    rerender(<PiConfigModal open={false} onClose={() => {}} />);
    resolveStale(rawKeyConfig);
    await Promise.resolve();
    expect(screen.queryByTestId("pi-config-modal")).toBeNull();
  });
});

describe("Quiet Configure Pi triggers in ModelPicker, StartComposer, and BuildCodeView", () => {
  it("ModelPicker renders toolConfigAction only for Pi and leaves other tools untouched", () => {
    const onOpen = vi.fn();
    render(
      <ModelPicker
        tools={TOOLS}
        value={{ tool: "claude-code", model: "sonnet", effort: "" }}
        testId="mp"
        onChange={() => {}}
        toolConfigAction={(t) =>
          t.id === "pi" ? { label: "Configure Pi", testId: "mp-cfg-pi", onOpen } : null
        }
      />,
    );
    fireEvent.click(screen.getByTestId("mp-tool"));
    // Claude Code selected -> no Configure Pi button!
    expect(screen.queryByTestId("mp-cfg-pi")).toBeNull();
    // Browse Pi -> Configure Pi appears quietly in panel; clicking closes panel and invokes callback!
    fireEvent.click(screen.getByTestId("mp-tool-pi"));
    const btn = screen.getByTestId("mp-cfg-pi");
    expect(btn.textContent).toContain("Configure Pi");
    fireEvent.click(btn);
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("mp-tool-menu")).toBeNull();
  });

  it("StartComposer opens PiConfigModal from ModelPicker and calls onConfigSaved after save", async () => {
    H.gets["/build/app/pi/config"] = SAMPLE_PI_CONFIG;
    H.putReply["/build/app/pi/config"] = { ok: true, reloaded: true, config: SAMPLE_PI_CONFIG };
    const onConfigSaved = vi.fn();
    render(
      <StartComposer
        tools={TOOLS}
        toolsError={null}
        onConfigSaved={onConfigSaved}
        onStarted={() => {}}
      />,
    );
    // Modal is NOT shown by default.
    expect(screen.queryByTestId("pi-config-modal")).toBeNull();

    // Open picker, select Pi, click Configure Pi -> opens PiConfigModal.
    fireEvent.click(screen.getByTestId("code-start-tool"));
    fireEvent.click(screen.getByTestId("code-start-tool-pi"));
    fireEvent.click(screen.getByTestId("code-start-configure-pi"));
    await screen.findByTestId("pi-config-modal");
    await screen.findByTestId("pi-config-save");
    fireEvent.click(screen.getByTestId("pi-config-save"));
    await waitFor(() => expect(onConfigSaved).toHaveBeenCalledTimes(1));
  });

  it("BuildCodeView exposes Configure Pi in Pi session ⋯ menu (never in Claude Code) and refreshes tools on save", async () => {
    const sess = (id: string, harness: string) => ({
      id,
      harness,
      folder: "C:\\work\\shop",
      title: `Session ${id}`,
      account: "",
      model: "",
      effort: "",
      mode: "ask",
      harness_session_id: "",
      created_at: "2026-10-31T09:00:00Z",
      updated_at: "2026-10-31T09:00:00Z",
      archived_at: null,
      last_error: "",
    });
    H.gets = {
      "/build/app/harnesses": TOOLS_RAW,
      "/build/app/sessions": { sessions: [sess("s-pi", "pi"), sess("s-claude", "claude-code")] },
      "/build/app/sessions/s-pi": {
        session: sess("s-pi", "pi"),
        events: [],
        running: null,
        pending: [],
        queued: [],
        queue_held: false,
      },
      "/build/app/sessions/s-claude": {
        session: sess("s-claude", "claude-code"),
        events: [],
        running: null,
        pending: [],
        queued: [],
        queue_held: false,
      },
      "/build/app/sessions/s-pi/changes": { changes: [], folder: "C:\\work\\shop" },
      "/build/app/sessions/s-claude/changes": { changes: [], folder: "C:\\work\\shop" },
      "/build/app/disk?folder=C%3A%5Cwork%5Cshop": { sessions: [] },
      "/editor/options": { editors: [], preferred: "" },
      "/peers": { peers: [] },
      "/build/app/pi/config": SAMPLE_PI_CONFIG,
    };
    H.putReply["/build/app/pi/config"] = { ok: true, reloaded: true, config: SAMPLE_PI_CONFIG };

    render(<BuildCodeView initialSession="s-claude" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-session-more");

    // Claude Code session -> NO Configure Pi row in ⋯ menu.
    fireEvent.click(screen.getByTestId("code-session-more"));
    expect(screen.queryByTestId("code-configure-pi")).toBeNull();
    fireEvent.click(screen.getByTestId("code-session-more"));

    // Switch to Pi session -> Configure Pi appears quietly in ⋯ menu and refreshes /build/app/harnesses on save!
    fireEvent.click(screen.getByTestId("code-row-s-pi"));
    await waitFor(() =>
      expect(screen.getByTestId("code-session")).toHaveAttribute("data-session", "s-pi"),
    );
    fireEvent.click(screen.getByTestId("code-session-more"));
    fireEvent.click(screen.getByTestId("code-configure-pi"));
    await screen.findByTestId("pi-config-save");
    const harnessReadsBefore = H.getCalls.filter((p) => p === "/build/app/harnesses").length;
    fireEvent.click(screen.getByTestId("pi-config-save"));
    await waitFor(() =>
      expect(H.getCalls.filter((p) => p === "/build/app/harnesses").length).toBeGreaterThan(harnessReadsBefore),
    );
  });
});
