/**
 * Cycle 2 Track 2D (`feat/c2-ux`) — comprehensive runtime unit & integration
 * pins covering all 16 verified dashboard/UX findings:
 *
 *   1. C2-06 (P0): useRunStream treats "active" as live and retries probe on 0/5xx (stops fast on 4xx).
 *   2. C2-07 (P0): ExtensionSettings reads/saves `resource_chars` with bounds 1000..200000 and 1..600.
 *   3. C2-24 (P1): EventsProvider calls forceReconnect() on ij-service-ready(resume) & ij-power-resume.
 *   4. C2-29 (P1): testCustomScriptTool sends `{ arguments }` and PluginsExtras offers optional JSON args input.
 *   5. C2-30 (P1): PluginsList Retry calls `/mcp/servers/{id}/reload` + reads health fields; ToolsPage focuses `?server=`.
 *   6. C2-31 (P1): Chat tool grouping recognizes `source === "custom_script"` / `permission_key` past 100-tool cap & renders Custom tools.
 *   7. C2-32 (P1): Phone Deliverables supports `size_bytes ?? size`, hides downloads on `local_only`, and shows `truncated` note.
 *   8. C2-34 (P1): Local Tool Keys curl snippet uses POST JSON-RPC initialize; Claude Desktop uses stdio bridge command/args.
 *   9. C2-35 (P1): LocalServerRows decodes `fleet_node_id` & `can_add_as_fleet`, shows ready badge & 1-click fleet add.
 *  10. C2-36 (P1): Fleet streamsSource maps model_config/node_config/manual -> custom and probed_slots/detected/probed -> detected.
 *  11. C2-37 (P1): Stacked <Modal> Escape closes only the topmost modal and stops propagation.
 *  12. C2-51 (P2): WebhooksPanel signing secret hint + headers, compact last_delivery status, and Test button.
 *  13. C2-52 (P2): getMcpPassthroughPreview reads `type ?? transport` and forwards folder/project/local_only query params.
 *  14. C2-53 (P2): YourBrowserCard disconnect history shows ×count (>1) and human-readable timestamp with raw ISO in title.
 *  15. C2-54 (P2): BellNotices aligns fallback end "07:00", surfaces ApiError.message, distinct Save hours note, and walkaway_local_ping.
 *  16. C2-55 (P2): ClientList `&focus=notice_clients`, Everything matching tabpanel ids, DaemonBanner 390px flex-wrap/padding.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";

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
    phoneDoor: false,
    daemonOnline: true,
    daemonUnauthorized: false,
    daemonRequestError: false,
    daemonChecking: false,
    daemonProvided: false,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    puts: [] as { path: string; body: unknown }[],
    dels: [] as string[],
    sessionProbe: async (_path: string): Promise<unknown> => ({
      session: { id: "s1", status: "active" },
      transcript: [],
    }),
    pluginsResponse: {
      plugins: [
        {
          kind: "extension",
          id: "jira/main",
          name: "Jira",
          origin: "yours",
          on: true,
          switch: true,
          place: "/tools",
          state: "failed",
          last_error: "Process exited with code 1",
        },
        {
          kind: "extension",
          id: "m365",
          name: "Microsoft 365",
          origin: "yours",
          on: true,
          switch: true,
          place: "/tools",
          state: "needs_sign_in",
          reason: "OAuth token expired",
          needs_sign_in: true,
        },
      ],
      kinds: [{ kind: "extension", more: false }],
      skills_elsewhere: 0,
      skills_place: "/skills",
      unreadable: [],
    } as Record<string, unknown>,
    reloadResponse: { ok: true, tools_loaded: 4, last_error: "" } as Record<string, unknown>,
    mcpServers: [
      { name: "healthy-ext", command: "npx", tools_loaded: 3, state: "ok" },
      { name: "broken-ext", command: "npx", tools_loaded: 0, state: "failed", last_error: "OAuth expired" },
    ] as Record<string, unknown>[],
    localServers: { servers: [] as Record<string, unknown>[] },
    fleetSnapshots: [] as Record<string, unknown>[],
    webhooks: [] as Record<string, unknown>[],
    webhookTestResponse: {
      ok: true,
      direction: "outbound",
      signed: true,
      blocked: false,
      status_code: 200,
      error: "",
    } as Record<string, unknown>,
    browserRecentErrors: [] as Record<string, unknown>[],
    settingsValues: {
      night_review_notice: true,
      night_review_phone: false,
      remote_asks: false,
      quick_ask_notice: false,
      walkaway_notices: true,
      walkaway_local_ping: false,
      quiet_hours_enabled: false,
    } as Record<string, unknown>,
    putError: null as Error | null,
    passthroughPreview: {
      enabled: true,
      included: [{ name: "docs-ext", type: "http" }],
      skipped: [{ name: "m365", reason: "locked extension" }],
    } as Record<string, unknown>,
    tokensMeta: {
      endpoint_url: "http://127.0.0.1:8787/mcp",
      bridge_path: "C:\\Users\\Test\\.ironjarvis\\bridge\\ironjarvis-bridge.exe",
      bridge_command: "C:\\Users\\Test\\.ironjarvis\\bridge\\ironjarvis-bridge.exe",
      bridge_args: ["http://127.0.0.1:8787/mcp"],
      tokens: [],
    } as Record<string, unknown>,
    chatTools: [] as Record<string, unknown>[],
    phoneDeliverables: {
      thread_id: "thr_c2",
      local_only: true,
      truncated: true,
      summary_line: "Checked by Iron Jarvis: 1 file ready.",
      summary_tone: "quiet",
      checks: [{ id: "chk_1", file: "Tax.xlsx", result: "passed", detail: "Opens cleanly" }],
      deliverables: [{ name: "Tax.xlsx", rel_path: "out/Tax.xlsx", kind: "xlsx", result: "passed" }],
      workspace_files: [{ name: "notes.txt", rel_path: "out/notes.txt", size: 2048 }],
    } as Record<string, unknown>,
  };
});

vi.mock("@/lib/phoneDoor", () => ({
  onPhoneDoor: () => H.phoneDoor,
  apiBase: () => (H.phoneDoor ? "https://phone.ts.net/api" : "http://127.0.0.1:8787"),
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: H.daemonOnline,
    unauthorized: H.daemonUnauthorized,
    requestError: H.daemonRequestError,
    health: { version: "1.807.2", providers: [] },
    checking: H.daemonChecking,
    starting: H.daemonChecking && !H.daemonOnline,
    epoch: 0,
    refresh: () => {},
    provided: H.daemonProvided,
  }),
  DaemonProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock("@/lib/api", () => ({
  ApiError: H.MockApiError,
  API_BASE: "http://127.0.0.1:8787",
  apiBase: () => (H.phoneDoor ? "https://phone.ts.net/api" : "http://127.0.0.1:8787"),
  onPhoneDoor: () => H.phoneDoor,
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
  get: vi.fn(async (path: string) => {
    H.gets.push(path);
    if (path.startsWith("/sessions/")) return H.sessionProbe(path);
    if (path === "/plugins") return H.pluginsResponse;
    if (path === "/plugins/custom-tools") {
      return {
        directory: "C:/home/custom-tools",
        tools: [
          {
            name: "hello_tool",
            id: "hello_tool",
            permission_key: "custom_script:hello_tool",
            script_id: "hello_tool.py",
            script_file: "hello_tool.py",
            runtime: "python",
            description: "Greet cleanly",
            risk_class: "read",
            reversibility: "readonly",
            reach_hosts: [],
            timeout_s: 30,
          },
        ],
        errors: [],
      };
    }
    if (path.startsWith("/plugins/passthrough-preview")) return H.passthroughPreview;
    if (path === "/mcpserver/tokens") return H.tokensMeta;
    if (path === "/mcp/servers") return { servers: H.mcpServers };
    if (path === "/mcp/catalog") return { catalog: [] };
    if (path === "/tools/custom") return { tools: [] };
    if (path === "/tools") return { tools: H.chatTools };
    if (path === "/connections/local-servers") return H.localServers;
    if (path === "/fleet") return { nodes: H.fleetSnapshots };
    if (path === "/fleet/usage") return { nodes: [] };
    if (path === "/webhooks") return { webhooks: H.webhooks };
    if (path === "/browser/status") {
      return {
        access: "read_only",
        connected: true,
        paired: true,
        host_permission: true,
        recent_errors: H.browserRecentErrors,
      };
    }
    if (path === "/settings") return { settings: { mcp_passthrough_to_harnesses: true } };
    if (path === "/settings/values") return { values: { ...H.settingsValues } };
    if (path === "/settings/schema") return { settings: [] };
    if (path === "/improvements/night/phone") return { to: [], left_out: [] };
    if (path === "/clients") return { clients: [], waiting: [], declined: [], noticing: false };
    if (path.startsWith("/phone/sessions/") && path.endsWith("/deliverables")) {
      return H.phoneDeliverables;
    }
    if (path === "/chat/threads") {
      return {
        threads: [{ id: "thr_c2", title: "Tax review", updated_at: "2026-12-26T10:00:00Z" }],
      };
    }
    if (path === "/chat/threads/thr_c2") {
      return {
        id: "thr_c2",
        title: "Tax review",
        messages: [{ role: "user", content: "Check Tax.xlsx" }],
      };
    }
    if (path === "/agents/mentionable") return { agents: [] };
    if (path === "/projects") return { projects: [] };
    if (path === "/models") return { models: [] };
    if (path === "/personas") return { personas: [] };
    return {};
  }),
  post: vi.fn(async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    if (path.endsWith("/reload?detail=1")) return H.reloadResponse;
    if (path === "/plugins/custom-tools/hello_tool/test") {
      const args = (body as { arguments?: Record<string, unknown> })?.arguments ?? {};
      return { ok: true, output: `Hello ${String(args.text ?? "world")}` };
    }
    if (path === "/mcpserver/tokens") {
      const b = body as { label: string; capabilities: string[]; local_only?: boolean };
      return {
        id: "tok_c2",
        label: b.label,
        token: "test-placeholder-c2-token-once",
        capabilities: b.capabilities,
        local_only: b.local_only !== false,
        created_at: "2026-12-26T00:00:00Z",
        endpoint_url: H.tokensMeta.endpoint_url,
        bridge_path: H.tokensMeta.bridge_path,
        bridge_command: H.tokensMeta.bridge_command,
        bridge_args: H.tokensMeta.bridge_args,
      };
    }
    if (path.startsWith("/connections/local-servers/") && path.endsWith("/connect")) {
      return { ok: true, detail: "llama.cpp added as a model server." };
    }
    if (path.startsWith("/webhooks/") && path.endsWith("/test")) {
      return H.webhookTestResponse;
    }
    return { ok: true };
  }),
  put: vi.fn(async (path: string, body: unknown) => {
    H.puts.push({ path, body });
    if (H.putError) throw H.putError;
    return { ok: true, policy: body };
  }),
  patch: vi.fn(async () => ({ ok: true })),
  del: vi.fn(async (path: string) => {
    H.dels.push(path);
    return { ok: true };
  }),
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: () => {}, push: () => {}, refresh: () => {}, prefetch: () => {} }),
  useSearchParams: () => new URLSearchParams(window.location.search),
  usePathname: () => "/chat",
}));

vi.mock("framer-motion", () => ({
  AnimatePresence: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  m: {
    div: ({ children, ...rest }: React.HTMLAttributes<HTMLDivElement>) => <div {...rest}>{children}</div>,
  },
}));

vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import { ACTIVE_SESSION_STATUSES, MAX_RUN_STREAM_RETRIES, useRunStream } from "@/lib/useRunStream";
import { ExtensionSettings, policyPatch } from "@/components/tools/ExtensionSettings";
import { EventsHub, EventsProvider } from "@/lib/useEvents";
import {
  getMcpPassthroughPreview,
  getPhoneSessionDeliverables,
  passthroughItemTransport,
  testCustomScriptTool,
  workspaceFileSizeBytes,
} from "@/lib/v1806Client";
import { PluginsExtras, buildClientSnippet } from "@/components/plugins/PluginsExtras";
import { PluginsList } from "@/components/plugins/PluginsList";
import ToolsPage from "@/components/settings/pages/ToolsPage";
import { categorizeTool, groupChatTools, isCustomScriptTool } from "@/lib/chatToolGroups";
import ChatPage from "@/app/chat/page";
import { LocalServerRows, decodeLocalServers } from "@/components/connections/LocalServerRows";
import FleetPage from "@/app/fleet/page";
import { Modal } from "@/components/Modal";
import { WebhooksPanel } from "@/components/reflex/WebhooksPanel";
import { YourBrowserCard } from "@/components/browser/YourBrowserCard";
import { BellNotices } from "@/components/settings/BellNotices";
import { CONTROLLED_IN_SECTION } from "@/components/settings/SettingsHome";
import { ClientList } from "@/components/clients/ClientList";
import EverythingPage from "@/app/everything/page";
import { DaemonBanner } from "@/components/DaemonBanner";

function openDisclosure(el: HTMLElement) {
  (el as HTMLDetailsElement).open = true;
  fireEvent(el, new Event("toggle"));
}

beforeEach(() => {
  H.phoneDoor = false;
  H.daemonOnline = true;
  H.daemonUnauthorized = false;
  H.daemonRequestError = false;
  H.daemonChecking = false;
  H.daemonProvided = false;
  H.gets = [];
  H.posts = [];
  H.puts = [];
  H.dels = [];
  H.putError = null;
  H.sessionProbe = async () => ({ session: { id: "s1", status: "active" }, transcript: [] });
  H.reloadResponse = { ok: true, tools_loaded: 4, last_error: "" };
  H.localServers = { servers: [] };
  H.fleetSnapshots = [];
  H.webhooks = [];
  H.browserRecentErrors = [];
  H.chatTools = [];
  H.settingsValues = {
    night_review_notice: true,
    night_review_phone: false,
    remote_asks: false,
    quick_ask_notice: false,
    walkaway_notices: true,
    walkaway_local_ping: false,
    quiet_hours_enabled: false,
  };
  window.history.replaceState({}, "", "/");
  window.sessionStorage.clear();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("C2-06 (P0): useRunStream handles 'active' status and transient probe errors", () => {
  function installFakeEventSource() {
    const sources: FakeES[] = [];
    class FakeES {
      listeners = new Map<string, Set<(e: unknown) => void>>();
      closed = false;
      constructor(public url: string) {
        sources.push(this);
      }
      addEventListener(name: string, cb: (e: unknown) => void) {
        if (!this.listeners.has(name)) this.listeners.set(name, new Set());
        this.listeners.get(name)!.add(cb);
      }
      close() {
        this.closed = true;
      }
      emit(name: string, data: unknown) {
        for (const cb of this.listeners.get(name) ?? []) cb({ data: JSON.stringify(data) });
      }
    }
    vi.stubGlobal("EventSource", FakeES);
    return sources;
  }

  it("includes 'active' in ACTIVE_SESSION_STATUSES and reconnects live runs on SSE error", async () => {
    expect(ACTIVE_SESSION_STATUSES.has("active")).toBe(true);
    vi.useFakeTimers();
    const sources = installFakeEventSource();

    const { result } = renderHook(() => useRunStream());
    act(() => result.current.start("s1"));
    expect(sources).toHaveLength(1);

    act(() => sources[0].emit("error", {}));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_050);
    });
    expect(sources).toHaveLength(2);
    expect(result.current.active).toBe(true);
  });

  it("retries probe with bounded exponential backoff on status 0 / 5xx and stops immediately on 4xx", async () => {
    vi.useFakeTimers();
    const sources = installFakeEventSource();
    let calls = 0;
    H.sessionProbe = async () => {
      calls += 1;
      if (calls === 1) throw new H.MockApiError("Network dropped", 0);
      if (calls === 2) throw new H.MockApiError("Service restarting", 503);
      throw new H.MockApiError("Session not found", 404);
    };

    const { result } = renderHook(() => useRunStream());
    act(() => result.current.start("s1"));
    expect(sources).toHaveLength(1);

    // Attempt 0: status 0 -> retries after 1000ms
    act(() => sources[0].emit("error", {}));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(sources).toHaveLength(1);
    expect(result.current.active).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600);
    });
    expect(sources).toHaveLength(2);

    // Attempt 1: status 503 -> retries after 2000ms (not yet at 1000ms)
    act(() => sources[1].emit("error", {}));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_500);
    });
    expect(sources).toHaveLength(2);
    expect(result.current.active).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600);
    });
    expect(sources).toHaveLength(3);

    // Attempt 2: status 404 -> permanent stop immediately
    act(() => sources[2].emit("error", {}));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(sources).toHaveLength(3);
    expect(result.current.active).toBe(false);
    expect(MAX_RUN_STREAM_RETRIES).toBe(5);
  });

  it("stops cleanly once transient probe failures exceed MAX_RUN_STREAM_RETRIES", async () => {
    vi.useFakeTimers();
    const sources = installFakeEventSource();
    H.sessionProbe = async () => {
      throw new H.MockApiError("Network offline", 0);
    };

    const { result } = renderHook(() => useRunStream());
    act(() => result.current.start("s1"));
    for (let i = 0; i < MAX_RUN_STREAM_RETRIES; i += 1) {
      expect(result.current.active).toBe(true);
      act(() => sources[sources.length - 1].emit("error", {}));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(8_500);
      });
    }
    expect(sources).toHaveLength(MAX_RUN_STREAM_RETRIES + 1);
    // One more drop hits retry cap and stops permanently
    act(() => sources[sources.length - 1].emit("error", {}));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(sources).toHaveLength(MAX_RUN_STREAM_RETRIES + 1);
    expect(result.current.active).toBe(false);
  });
});

describe("C2-07 (P0): ExtensionSettings resource_chars & aligned McpPolicyBody bounds", () => {
  it("reads resource_chars, aligns min/max bounds, and PUTs resource_chars (not resource_max_chars)", async () => {
    expect(policyPatch({ resource_chars: 10000 }, { resource_chars: 25000 })).toEqual({
      resource_chars: 25000,
    });
    render(
      <ExtensionSettings
        name="docs"
        policy={{ resource_chars: 12000, resource_timeout_s: 45 }}
        toolNames={[]}
      />,
    );
    openDisclosure(screen.getByTestId("extension-resource-limits-docs"));
    const timeoutInput = screen.getByTestId("extension-resource-timeout-docs") as HTMLInputElement;
    const charsInput = screen.getByTestId("extension-resource-chars-docs") as HTMLInputElement;

    expect(timeoutInput.value).toBe("45");
    expect(timeoutInput.min).toBe("1");
    expect(timeoutInput.max).toBe("600");

    expect(charsInput.value).toBe("12000");
    expect(charsInput.min).toBe("1000");
    expect(charsInput.max).toBe("200000");

    fireEvent.change(charsInput, { target: { value: "50000" } });
    fireEvent.click(screen.getByTestId("extension-settings-save-docs"));
    await waitFor(() => expect(H.puts).toHaveLength(1));
    expect(H.puts[0]).toEqual({
      path: "/mcp/servers/docs/policy",
      body: { resource_chars: 50000 },
    });
    expect(H.puts[0].body).not.toHaveProperty("resource_max_chars");
  });
});

describe("C2-24 (P1): EventsProvider force-reconnects half-open socket on sleep resume", () => {
  it("calls forceReconnect on ij-service-ready(reason='resume') and ij-power-resume, but not plain ready while open", () => {
    const sockets: FakeWS[] = [];
    class FakeWS {
      static OPEN = 1;
      static CONNECTING = 0;
      readyState = 1;
      closed = false;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      constructor(public url: string) {
        sockets.push(this);
      }
      close() {
        this.closed = true;
        this.readyState = 3;
      }
    }
    vi.stubGlobal("WebSocket", FakeWS);

    const hub = new EventsHub();
    const forceSpy = vi.spyOn(hub, "forceReconnect");
    const reconnectSpy = vi.spyOn(hub, "reconnectNow");

    render(
      <EventsProvider hub={hub}>
        <div />
      </EventsProvider>,
    );
    expect(sockets).toHaveLength(1);
    act(() => sockets[0].onopen?.());

    // Plain ij-service-ready while already connected calls reconnectNow() (no-op)
    act(() => {
      window.dispatchEvent(new Event("ij-service-ready"));
    });
    expect(reconnectSpy).toHaveBeenCalledTimes(1);
    expect(forceSpy).toHaveBeenCalledTimes(0);
    expect(sockets).toHaveLength(1);

    // ij-service-ready with detail.reason === "resume" tears down half-open socket via forceReconnect()
    act(() => {
      window.dispatchEvent(new CustomEvent("ij-service-ready", { detail: { reason: "resume" } }));
    });
    expect(forceSpy).toHaveBeenCalledTimes(1);
    expect(sockets[0].closed).toBe(true);
    expect(sockets).toHaveLength(2);
    act(() => sockets[1].onopen?.());

    // Direct ij-power-resume also triggers forceReconnect()
    act(() => {
      window.dispatchEvent(new Event("ij-power-resume"));
    });
    expect(forceSpy).toHaveBeenCalledTimes(2);
    expect(sockets[1].closed).toBe(true);
    expect(sockets).toHaveLength(3);
  });
});

describe("C2-29 & C2-34 & C2-52 (P1/P2): Custom Script Test args, Local Tool Keys snippets & Passthrough preview", () => {
  it("testCustomScriptTool sends { arguments } and PluginsExtras validates optional JSON args", async () => {
    await testCustomScriptTool("hello_tool", { text: "Direct" });
    expect(H.posts).toContainEqual({
      path: "/plugins/custom-tools/hello_tool/test",
      body: { arguments: { text: "Direct" } },
    });

    H.posts = [];
    render(<PluginsExtras />);
    openDisclosure(screen.getByTestId("plugins-custom-tools-drawer"));
    const argsInput = await screen.findByTestId("plugins-custom-tool-args-hello_tool");
    const testBtn = screen.getByTestId("plugins-custom-tool-test-hello_tool");

    // Clicking Test directly with blank args defaults to {}
    fireEvent.click(testBtn);
    expect((await screen.findByTestId("plugins-custom-tool-test-result-hello_tool")).textContent).toContain(
      "Hello world",
    );
    expect(H.posts).toContainEqual({
      path: "/plugins/custom-tools/hello_tool/test",
      body: { arguments: {} },
    });

    // Invalid JSON gives clean inline parse feedback without posting
    H.posts = [];
    fireEvent.change(argsInput, { target: { value: "{bad json" } });
    fireEvent.click(testBtn);
    expect((await screen.findByTestId("plugins-custom-tool-test-result-hello_tool")).textContent).toMatch(
      /Invalid JSON arguments/i,
    );
    expect(H.posts).toHaveLength(0);

    // Non-object JSON gives clean feedback without posting
    fireEvent.change(argsInput, { target: { value: '["not-an-object"]' } });
    fireEvent.click(testBtn);
    expect((await screen.findByTestId("plugins-custom-tool-test-result-hello_tool")).textContent).toMatch(
      /JSON object/i,
    );
    expect(H.posts).toHaveLength(0);

    // Valid JSON object posts `{ arguments: { text: "Iron Jarvis" } }`
    fireEvent.change(argsInput, { target: { value: '{"text": "Iron Jarvis"}' } });
    fireEvent.click(testBtn);
    await waitFor(() =>
      expect(screen.getByTestId("plugins-custom-tool-test-result-hello_tool").textContent).toContain(
        "Hello Iron Jarvis",
      ),
    );
    expect(H.posts).toContainEqual({
      path: "/plugins/custom-tools/hello_tool/test",
      body: { arguments: { text: "Iron Jarvis" } },
    });
  });

  it("buildClientSnippet emits POST JSON-RPC initialize for curl and stdio bridge command/args for Claude Desktop", async () => {
    const curlSnippet = buildClientSnippet("curl", "http://127.0.0.1:8787/mcp");
    expect(curlSnippet).toContain("-X POST");
    expect(curlSnippet).toContain("Content-Type: application/json");
    expect(curlSnippet).toContain("Accept: application/json, text/event-stream");
    expect(curlSnippet).toContain('"method":"initialize"');

    const claudeSnippet = buildClientSnippet("claude", "http://127.0.0.1:8787/mcp", {
      bridgeCommand: "C:\\Users\\Test\\.ironjarvis\\bridge\\ironjarvis-bridge.exe",
      bridgeArgs: ["http://127.0.0.1:8787/mcp"],
    });
    const parsed = JSON.parse(claudeSnippet) as {
      mcpServers: { "iron-jarvis": Record<string, unknown> };
    };
    const entry = parsed.mcpServers["iron-jarvis"];
    expect(entry.command).toBe("C:\\Users\\Test\\.ironjarvis\\bridge\\ironjarvis-bridge.exe");
    expect(entry.args).toEqual(["http://127.0.0.1:8787/mcp"]);
    expect(entry.env).toEqual({ IRONJARVIS_MCP_TOKEN: "PASTE_YOUR_KEY_HERE" });
    expect(entry).not.toHaveProperty("url");
    expect(entry).not.toHaveProperty("headers");

    // Also verifies launchArgv fallback
    const fromLaunch = JSON.parse(
      buildClientSnippet("claude", "http://127.0.0.1:8787/mcp", {
        launchArgv: ["python", "-m", "iron_jarvis.mcpserver.stdio_shim", "http://127.0.0.1:8787/mcp"],
      }),
    ) as { mcpServers: { "iron-jarvis": { command: string; args: string[] } } };
    expect(fromLaunch.mcpServers["iron-jarvis"].command).toBe("python");
    expect(fromLaunch.mcpServers["iron-jarvis"].args).toEqual([
      "-m",
      "iron_jarvis.mcpserver.stdio_shim",
      "http://127.0.0.1:8787/mcp",
    ]);

    // End-to-end inside PluginsExtras Local tool keys drawer
    render(<PluginsExtras />);
    openDisclosure(screen.getByTestId("plugins-local-keys-drawer"));
    fireEvent.change(await screen.findByTestId("plugins-key-label-input"), { target: { value: "Claude" } });
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));
    const code = await screen.findByTestId("plugins-key-snippet-code");
    expect(code.textContent).toContain("ironjarvis-bridge.exe");
    expect(code.textContent).toContain('"command"');
    expect(code.textContent).not.toContain('"headers"');

    fireEvent.click(screen.getByTestId("plugins-key-snippet-tab-curl"));
    expect(screen.getByTestId("plugins-key-snippet-code").textContent).toContain("-X POST");
    expect(screen.getByTestId("plugins-key-snippet-code").textContent).toContain('"method":"initialize"');
  });

  it("getMcpPassthroughPreview forwards folder/project/local_only and maps type ?? transport", async () => {
    const preview = await getMcpPassthroughPreview({
      folder: "C:/repo",
      project: "proj_1",
      local_only: true,
    });
    expect(H.gets).toContain("/plugins/passthrough-preview?folder=C%3A%2Frepo&project=proj_1&local_only=true");
    expect(preview.included[0].type).toBe("http");
    expect(preview.included[0].transport).toBe("http");
    expect(passthroughItemTransport({ name: "a", type: "stdio" })).toBe("stdio");
    expect(passthroughItemTransport({ name: "b", transport: "sse" })).toBe("sse");

    render(<PluginsExtras />);
    openDisclosure(screen.getByTestId("plugins-passthrough-drawer"));
    const previewBox = await screen.findByTestId("plugins-passthrough-preview");
    expect(previewBox.textContent).toContain("docs-ext (http)");
  });
});

describe("C2-30 (P1): PluginsList /reload + inline health banner & ToolsPage ?server= focus", () => {
  it("PluginsList displays health fields and posts Retry to /mcp/servers/{encoded}/reload", async () => {
    H.reloadResponse = { ok: false, tools_loaded: 0, last_error: "Connection refused" };
    render(<PluginsList />);
    const jiraStatus = await screen.findByTestId("plugin-ext-status-jira/main");
    expect(jiraStatus.textContent).toContain("Not connected");
    expect(jiraStatus.textContent).toContain("Process exited with code 1");

    const m365Status = screen.getByTestId("plugin-ext-status-m365");
    expect(m365Status.textContent).toContain("Needs sign-in");
    expect(m365Status.textContent).toContain("OAuth token expired");
    expect(screen.getByTestId("plugin-ext-signin-m365").getAttribute("href")).toBe("/tools?server=m365");

    fireEvent.click(screen.getByTestId("plugin-ext-retry-jira/main"));
    await waitFor(() =>
      expect(H.posts).toContainEqual({
        path: "/mcp/servers/jira%2Fmain/reload?detail=1",
        body: {},
      }),
    );
    expect(H.posts.some((p) => p.path.endsWith("/retry"))).toBe(false);
    expect((await screen.findByTestId("plugins-note")).textContent).toContain("Connection refused");
  });

  it("ToolsPage reads ?server= and scrolls to, focuses, and highlights that extension row", async () => {
    window.history.replaceState({}, "", "/settings?section=permissions-tools&server=broken-ext");
    const scrolled: Element[] = [];
    const focused: Element[] = [];
    Element.prototype.scrollIntoView = function () {
      scrolled.push(this);
    };
    const origFocus = HTMLElement.prototype.focus;
    HTMLElement.prototype.focus = function () {
      focused.push(this);
      origFocus.call(this);
    };
    try {
      render(<ToolsPage />);
      const brokenRow = await waitFor(() => {
        const el = document.querySelector('[data-pack-row="broken-ext"]');
        if (!el) throw new Error("waiting for broken-ext row");
        return el as HTMLElement;
      });
      await waitFor(() => expect(brokenRow.getAttribute("data-server-focused")).toBe("true"));
      expect(scrolled).toContain(brokenRow);
      expect(focused).toContain(brokenRow);
      const healthyRow = document.querySelector('[data-pack-row="healthy-ext"]') as HTMLElement;
      expect(healthyRow.getAttribute("data-server-focused")).toBeNull();
    } finally {
      HTMLElement.prototype.focus = origFocus;
    }
  });

  it("ToolsPage clears ?server= highlight ring after 3000ms even if /mcp/servers refreshes within 3s", async () => {
    vi.useFakeTimers();
    window.history.replaceState({}, "", "/settings?section=permissions-tools&server=broken-ext");
    Element.prototype.scrollIntoView = vi.fn();

    const { rerender } = render(<ToolsPage />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    const brokenRow = document.querySelector('[data-pack-row="broken-ext"]') as HTMLElement;
    expect(brokenRow).toBeTruthy();
    expect(brokenRow.getAttribute("data-server-focused")).toBe("true");

    // Trigger a /mcp/servers refresh within 3s (new servers array identity via Retry + rerender)
    const mcpGetsBefore = H.gets.filter((p) => p === "/mcp/servers").length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
      fireEvent.click(screen.getByTestId("mcp-retry-broken-ext"));
      await vi.advanceTimersByTimeAsync(50);
      rerender(<ToolsPage />);
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(H.gets.filter((p) => p === "/mcp/servers").length).toBeGreaterThan(mcpGetsBefore);
    // Still highlighted right after the refresh (< 3000ms elapsed)
    expect(brokenRow.getAttribute("data-server-focused")).toBe("true");

    // Advance past the 3000ms window -> highlight MUST clear (not stick permanently)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_600);
    });
    expect(brokenRow.getAttribute("data-server-focused")).toBeNull();
  });
});

describe("C2-31 & C2-32 (P1): Chat custom script tools grouping & Phone Deliverables modal", () => {
  it("groups bare-named custom script tools under 'custom' ahead of the 100-tool cap", () => {
    const builtins = Array.from({ length: 110 }, (_, i) => ({
      name: `tool_${i}`,
      description: `Built-in tool ${i}`,
    }));
    const bySource = { name: "hello_tool", description: "Starter", source: "custom_script" };
    const byPermKey = {
      name: "invoice_sum",
      description: "Sum invoices",
      permission_key: "custom_script:invoice_sum",
    };
    const legacy = { name: "custom_script:legacy_fn", description: "Legacy" };

    expect(isCustomScriptTool(bySource)).toBe(true);
    expect(isCustomScriptTool(byPermKey)).toBe(true);
    expect(isCustomScriptTool(legacy)).toBe(true);
    expect(isCustomScriptTool(builtins[0])).toBe(false);
    expect(categorizeTool(bySource)).toBe("custom");
    expect(categorizeTool(byPermKey)).toBe("custom");

    const groups = groupChatTools([...builtins, bySource, byPermKey, legacy]);
    expect(groups[0].cat).toBe("custom");
    expect(groups[0].tools.map((t) => t.name)).toEqual([
      "hello_tool",
      "invoice_sum",
      "custom_script:legacy_fn",
    ]);
    const totalVisible = groups.reduce((acc, g) => acc + g.tools.length, 0);
    expect(totalVisible).toBe(100);
  });

  it("renders Custom tools inside Chat's Tools menu even past 100 built-in tools, and handles Local-only Phone Deliverables honestly", async () => {
    H.phoneDoor = true;
    H.chatTools = [
      ...Array.from({ length: 105 }, (_, i) => ({ name: `builtin_${i}`, description: "Built-in" })),
      { name: "hello_tool", description: "Starter greeting", source: "custom_script" },
    ];
    window.history.replaceState({}, "", "/chat?thread=thr_c2");
    render(<ChatPage />);

    // C2-31: open Tools menu -> Custom tools renders hello_tool past the 100-tool cap
    fireEvent.click(await screen.findByTestId("composer-tools"));
    const customSection = await screen.findByTestId("composer-custom-tools");
    expect(customSection.textContent).toContain("Custom tools");
    expect(screen.getByTestId("composer-custom-tool-hello_tool")).toBeTruthy();

    // C2-32: Phone Deliverables modal hides <a download> on local_only, formats size, and notes truncation
    const delivBtn = await screen.findByTestId("chat-phone-deliverables-btn");
    fireEvent.click(delivBtn);
    const localNotice = await screen.findByTestId("phone-deliverables-local-only");
    expect(localNotice.textContent).toMatch(/Local only/i);
    expect(screen.getByTestId("phone-deliverables-truncated").textContent).toMatch(/newest files/i);
    expect(screen.getByTestId("phone-workspace-file-size-0").textContent).toBe("2.0 KB");
    expect(screen.queryByTestId("phone-deliverable-download-0")).toBeNull();
    expect(screen.queryByTestId("phone-workspace-file-download-0")).toBeNull();
    expect(document.querySelectorAll('a[download]')).toHaveLength(0);

    // Helper normalizes `size` -> `size_bytes`
    expect(workspaceFileSizeBytes({ name: "a.txt", rel_path: "a.txt", size: 512 })).toBe(512);
    expect(workspaceFileSizeBytes({ name: "a.txt", rel_path: "a.txt", size: 512, size_bytes: 1024 })).toBe(1024);
    const res = await getPhoneSessionDeliverables("thr_c2");
    expect(res.workspace_files[0].size_bytes).toBe(2048);

    // Anti-vacuity: when local_only is false, <a download> links DO render
    cleanup();
    H.phoneDeliverables = {
      ...H.phoneDeliverables,
      local_only: false,
      truncated: false,
    };
    render(<ChatPage />);
    fireEvent.click(await screen.findByTestId("chat-phone-deliverables-btn"));
    expect(await screen.findByTestId("phone-deliverable-download-0")).toBeTruthy();
    expect(screen.getByTestId("phone-workspace-file-download-0")).toBeTruthy();
    expect(screen.queryByTestId("phone-deliverables-local-only")).toBeNull();
    expect(screen.queryByTestId("phone-deliverables-truncated")).toBeNull();
  });
});

describe("C2-35 (P1): LocalServerRows decodes fleet_node_id & can_add_as_fleet", () => {
  it("marks already-added fleet servers as ready and offers 1-click connect when can_add_as_fleet is true", async () => {
    const decoded = decodeLocalServers({
      servers: [
        {
          key: "lmstudio",
          name: "LM Studio",
          label: "LM Studio (on this PC)",
          base_url: "http://localhost:1234/v1",
          running: true,
          models: 2,
          slot: "taken",
          fleet_node_id: "node_lms",
          can_add_as_fleet: false,
        },
        {
          key: "llamacpp",
          name: "llama.cpp",
          label: "llama.cpp (on this PC)",
          base_url: "http://localhost:8080/v1",
          running: true,
          models: 1,
          slot: "taken",
          fleet_node_id: "",
          can_add_as_fleet: true,
        },
      ],
    });
    expect(decoded[0].fleet_node_id).toBe("node_lms");
    expect(decoded[0].can_add_as_fleet).toBe(false);
    expect(decoded[1].fleet_node_id).toBeNull();
    expect(decoded[1].can_add_as_fleet).toBe(true);

    H.localServers = { servers: decoded as unknown as Record<string, unknown>[] };
    render(<LocalServerRows />);

    const lmsRow = await screen.findByTestId("local-server-row-lmstudio");
    expect(lmsRow.textContent).toContain("Detected · ready to use");
    expect(within(lmsRow).queryByTestId("local-server-taken-lmstudio")).toBeNull();
    expect(within(lmsRow).queryByRole("button")).toBeNull();

    const llamaRow = screen.getByTestId("local-server-row-llamacpp");
    const addBtn = within(llamaRow).getByRole("button", { name: "Add llama.cpp as a model server" });
    fireEvent.click(addBtn);
    await waitFor(() =>
      expect(H.posts).toContainEqual({
        path: "/connections/local-servers/llamacpp/connect",
        body: undefined,
      }),
    );
    expect(llamaRow.textContent).toContain("Detected · ready to use");
  });
});

describe("C2-36 (P1): Fleet streamsSource maps backend enum values accurately", () => {
  it("maps model_config & node_config to (custom), probed_slots to (detected), and default to (auto)", async () => {
    const mkSnap = (
      id: string,
      source: string,
      opts: { max_streams?: number | null; total_slots?: number | null } = {},
    ) => ({
      node: {
        id,
        label: `Server ${id}`,
        base_url: `http://127.0.0.1:808${id.slice(-1)}/v1`,
        kind: "llamacpp",
        max_streams: opts.max_streams ?? null,
      },
      online: true,
      reachable: true,
      effective_max_streams: 4,
      effective_max_streams_source: source,
      total_slots: opts.total_slots ?? null,
      models: [],
    });

    H.fleetSnapshots = [
      mkSnap("n1", "model_config", { max_streams: null, total_slots: 8 }),
      mkSnap("n2", "node_config", { max_streams: null }),
      mkSnap("n3", "probed_slots", { max_streams: null, total_slots: 4 }),
      mkSnap("n4", "default", { max_streams: null, total_slots: null }),
    ];

    render(<FleetPage />);
    expect((await screen.findByTestId("fleet-node-streams-n1")).textContent).toContain("(custom)");
    expect(screen.getByTestId("fleet-node-streams-n2").textContent).toContain("(custom)");
    expect(screen.getByTestId("fleet-node-streams-n3").textContent).toContain("(detected)");
    expect(screen.getByTestId("fleet-node-streams-n4").textContent).toContain("(auto)");
  });
});

describe("C2-37 (P1): Stacked Modal Escape closes only the topmost dialog", () => {
  it("closes inner modal first without closing outer, then closes outer on second Escape", () => {
    const onCloseOuter = vi.fn();
    const onCloseInner = vi.fn();
    const { rerender } = render(
      <>
        <Modal label="Outer dialog" onClose={onCloseOuter} testId="outer-modal">
          <p>Outer</p>
        </Modal>
        <Modal label="Inner dialog" onClose={onCloseInner} testId="inner-modal">
          <p>Inner</p>
        </Modal>
      </>,
    );

    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCloseInner).toHaveBeenCalledTimes(1);
    expect(onCloseOuter).toHaveBeenCalledTimes(0);

    // Once inner unmounts, Escape now closes outer
    rerender(
      <Modal label="Outer dialog" onClose={onCloseOuter} testId="outer-modal">
        <p>Outer</p>
      </Modal>,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCloseOuter).toHaveBeenCalledTimes(1);
  });

  it("does not close outer modal when topmost inner modal is busy", () => {
    const onCloseOuter = vi.fn();
    const onCloseInner = vi.fn();
    render(
      <>
        <Modal label="Outer dialog" onClose={onCloseOuter}>
          <p>Outer</p>
        </Modal>
        <Modal label="Inner busy dialog" onClose={onCloseInner} busy>
          <p>Inner</p>
        </Modal>
      </>,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCloseInner).toHaveBeenCalledTimes(0);
    expect(onCloseOuter).toHaveBeenCalledTimes(0);
  });
});

describe("C2-51 (P2): WebhooksPanel signing clarity, last_delivery & Test button", () => {
  it("explains signing requirement + headers, displays last_delivery, and calls POST /webhooks/{slug}/test", async () => {
    H.webhooks = [
      {
        slug: "deploy-out",
        direction: "outbound",
        target_url: "https://example.com/hook",
        event_types_json: '["session.completed"]',
        enabled: true,
        last_delivery: {
          at: "2026-12-26T10:00:00Z",
          ok: false,
          status_code: 502,
          error: "Bad Gateway",
          blocked: false,
        },
      },
      {
        slug: "gh-in",
        direction: "inbound",
        target_url: null,
        event_types_json: "[]",
        enabled: true,
      },
    ];
    render(<WebhooksPanel />);

    // Open Add form -> verify signing secret requirement + header names
    fireEvent.click(screen.getAllByRole("button", { name: /add webhook/i })[0]);
    const hint = await screen.findByTestId("webhooks-signing-hint");
    expect(hint.textContent).toContain("X-IronJarvis-Signature");
    expect(hint.textContent).toContain("X-IronJarvis-Timestamp");

    // Row renders compact last_delivery failure
    const delivery = await screen.findByTestId("webhook-last-delivery-deploy-out");
    expect(delivery.textContent).toContain("Failed");
    expect(delivery.textContent).toContain("502");
    expect(delivery.textContent).toContain("Bad Gateway");

    // Clicking Test calls POST /webhooks/deploy-out/test
    fireEvent.click(screen.getByTestId("webhook-test-deploy-out"));
    await waitFor(() =>
      expect(H.posts).toContainEqual({
        path: "/webhooks/deploy-out/test",
        body: {},
      }),
    );
    expect((await screen.findByTestId("webhook-test-result-deploy-out")).textContent).toContain(
      "Test delivered (HTTP 200)",
    );
  });
});

describe("C2-53 (P2): YourBrowserCard disconnect history ×count & human-readable time", () => {
  it("shows ×count when count > 1 and formats ISO timestamps with raw ISO in title", async () => {
    const iso = "2026-12-26T10:00:00Z";
    H.browserRecentErrors = [
      { at: iso, detail: "Socket timed out", count: 40 },
      { at: iso, detail: "Single drop", count: 1 },
    ];
    render(<YourBrowserCard />);
    const history = await screen.findByTestId("browser-recent-errors");
    const counts = within(history).getAllByTestId("browser-error-count");
    expect(counts).toHaveLength(1);
    expect(counts[0].textContent).toBe("×40");

    const times = within(history).getAllByTestId("browser-error-at");
    expect(times[0].getAttribute("title")).toBe(iso);
    expect(times[0].textContent).not.toBe(iso);
  });
});

describe("C2-54 (P2): BellNotices defaults, 400 errors, Save hours copy & walkaway_local_ping", () => {
  it("defaults qhEnd to 07:00, gives Save hours distinct confirmation when off, surfaces 400 errors, and includes walkaway_local_ping", async () => {
    expect(CONTROLLED_IN_SECTION["walkaway_local_ping"]).toBe("connections-notifications");

    render(<BellNotices />);
    const endInput = (await screen.findByTestId("bell-quiet-hours-end")) as HTMLInputElement;
    expect(endInput.value).toBe("07:00");

    // Save hours while Quiet hours is OFF gives window-saved copy (never "Quiet hours turned off.")
    fireEvent.click(screen.getByTestId("bell-quiet-hours-save"));
    const status = await screen.findByRole("status");
    expect(status.textContent).toContain("Quiet hours window saved");
    expect(status.textContent).not.toContain("turned off");

    // walkaway_local_ping switch lives on phone card, defaults off, and saves cleanly
    const localPing = screen.getByTestId("bell-switch-walkaway_local_ping");
    expect(screen.getByTestId("phone-notices").contains(localPing)).toBe(true);
    expect(localPing.getAttribute("aria-checked")).toBe("false");
    fireEvent.click(localPing);
    await waitFor(() =>
      expect(H.puts).toContainEqual({
        path: "/settings/values",
        body: { values: { walkaway_local_ping: true } },
      }),
    );

    // Backend 400 ApiError.message is surfaced verbatim
    H.putError = new H.MockApiError("Quiet hours start must be HH:MM (00:00-23:59).", 400);
    fireEvent.click(screen.getByTestId("bell-quiet-hours-save"));
    expect(await screen.findByText("Quiet hours start must be HH:MM (00:00-23:59).")).toBeTruthy();
  });
});

describe("C2-55 (P2): Navigation, ARIA tabpanel ids & 390px DaemonBanner polish", () => {
  it("ClientList noticing-off link includes &focus=notice_clients", async () => {
    render(<ClientList />);
    const notice = await screen.findByTestId("client-noticing-off-link");
    const link = within(notice).getByRole("link");
    expect(link.getAttribute("href")).toBe("/settings?section=memory&focus=notice_clients");
  });

  it("Everything tabs match role='tabpanel' ids for both Directory and Status", async () => {
    render(<EverythingPage />);
    const dirTab = screen.getByRole("tab", { name: "Directory" });
    const dirPanel = screen.getByTestId("everything-directory");
    expect(dirPanel.getAttribute("role")).toBe("tabpanel");
    expect(dirPanel.id).toBe("everything-panel-directory");
    expect(dirTab.getAttribute("aria-controls")).toBe(dirPanel.id);

    const statusTab = screen.getByRole("tab", { name: "Status" });
    fireEvent.click(statusTab);
    const statusPanel = await screen.findByTestId("everything-status");
    expect(statusPanel.getAttribute("role")).toBe("tabpanel");
    expect(statusPanel.id).toBe("everything-panel-status");
    expect(statusTab.getAttribute("aria-controls")).toBe(statusPanel.id);
  });

  it("DaemonBanner offline, auth, and error rows use flex-wrap and px-4 sm:px-6 for 390px screens", () => {
    // 1. Offline banner row
    H.daemonOnline = false;
    H.daemonUnauthorized = false;
    H.daemonRequestError = false;
    const { rerender, container } = render(<DaemonBanner />);
    const offlineRow = screen.getByTestId("daemon-banner-offline").firstElementChild as HTMLElement;
    expect(offlineRow.className).toContain("flex-wrap");
    expect(offlineRow.className).toContain("px-4");
    expect(offlineRow.className).toContain("sm:px-6");

    // 2. Auth banner row (online + unauthorized)
    H.daemonOnline = true;
    H.daemonUnauthorized = true;
    H.daemonRequestError = false;
    rerender(<DaemonBanner />);
    const authAlert = container.querySelector('[role="alert"]') as HTMLElement;
    expect(authAlert).toBeTruthy();
    const authRow = authAlert.firstElementChild as HTMLElement;
    expect(authRow.className).toContain("flex-wrap");
    expect(authRow.className).toContain("px-4");
    expect(authRow.className).toContain("sm:px-6");

    // 3. Error banner row (online + requestError)
    H.daemonOnline = true;
    H.daemonUnauthorized = false;
    H.daemonRequestError = true;
    rerender(<DaemonBanner />);
    const errAlert = container.querySelector('[role="alert"]') as HTMLElement;
    expect(errAlert).toBeTruthy();
    const errRow = errAlert.firstElementChild as HTMLElement;
    expect(errRow.className).toContain("flex-wrap");
    expect(errRow.className).toContain("px-4");
    expect(errRow.className).toContain("sm:px-6");
  });
});
