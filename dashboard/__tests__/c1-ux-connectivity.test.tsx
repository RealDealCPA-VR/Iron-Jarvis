/**
 * Cycle 1 Track 1D (`feat/c1-dashboard-ux`) — comprehensive unit & integration
 * pins for ease-of-use and connectivity fixes across all four deliverable groups:
 *
 *  1. Paired Phone & Sleep/Wake Continuity (DaemonBanner, ReviewLine, api,
 *     v1806Client deliverables helpers, useEvents heartbeat/wake/1008/cold-start,
 *     useRunStream status-verified reconnect).
 *  2. Plug-ins, Custom Tools, Scaffold, Local Tool Keys & Build › Code
 *     Passthrough (PluginsExtras, PluginsList, PluginAddBox, JarvisTools).
 *  3. Chat › Code Swarm discoverability, Office Audit decoding & Save as skill
 *     (sessionTeam, HarnessTeam, HarnessSessionRail, useChatStream,
 *     SaveAsSkillButton, HarnessMessageRow).
 *  4. Notifications, Fleet, Peers, Browser, Clients, ExtensionSettings,
 *     Settings/nav aliases, and VOCABULARY.md plain-English alignment.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";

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
    daemonChecking: false,
    daemonProvided: false,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    puts: [] as { path: string; body: unknown }[],
    patches: [] as { path: string; body: unknown }[],
    dels: [] as string[],
    phoneSignedOutCalls: [] as { status: number; body: unknown }[],
    passthroughFail: false,
    passthroughOn: false,
    sessionStatus: "running",
    recentBrowserErrors: [
      { at: "2026-12-26T10:00:00Z", code: "WS_STALE", message: "Socket timed out after sleep" },
    ],
  };
});

vi.mock("@/lib/phoneDoor", () => ({
  onPhoneDoor: () => H.phoneDoor,
  apiBase: () => (H.phoneDoor ? "https://phone.ts.net/api" : "http://127.0.0.1:8787"),
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: H.daemonOnline,
    unauthorized: false,
    requestError: false,
    health: { version: "1.806.1", providers: [] },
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
  isPhoneRefused: (err: unknown) =>
    Boolean(
      err &&
        typeof err === "object" &&
        ((err as { body?: { code?: unknown } }).body?.code === "phone_refused"),
    ),
  phoneSignedOut: (status: number, body: unknown) => {
    H.phoneSignedOutCalls.push({ status, body });
    return status === 401;
  },
  ijToken: () => "",
  setIjToken: () => {},
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  onNetworkError: () => () => {},
  wsUrl: (p: string) => `ws://127.0.0.1:8787${p}`,
  sseUrl: (p: string) => `http://127.0.0.1:8787${p}`,
  get: vi.fn(async (path: string) => {
    H.gets.push(path);
    if (path === "/plugins") {
      return {
        plugins: [
          {
            kind: "extension",
            id: "broken-ext",
            name: "Broken Ext",
            origin: "yours",
            on: true,
            switch: true,
            place: "/tools",
            state: "needs_auth",
            reason: "Token expired",
          },
        ],
        kinds: [{ kind: "extension", more: false }],
        skills_elsewhere: 0,
        skills_place: "/skills",
        unreadable: [],
      };
    }
    if (path === "/plugins/custom-tools") {
      return {
        directory: "C:/Users/Test/.ironjarvis/custom-tools",
        tools: [
          {
            name: "tax_calc",
            id: "tax_calc",
            permission_key: "custom_script:tax_calc",
            script_id: "tax_calc.py",
            script_file: "tax_calc.py",
            runtime: "python",
            description: "Quick tax helper",
            risk_class: "read",
            reversibility: "readonly",
            reach_hosts: [],
            timeout_s: 30,
          },
        ],
        errors: [],
      };
    }
    if (path === "/plugins/passthrough-preview") {
      return {
        enabled: H.passthroughOn,
        included: [{ name: "docs-ext" }],
        skipped: [{ name: "gmail-ext", reason: "uses saved vault secret" }],
      };
    }
    if (path === "/settings") {
      if (H.passthroughFail) throw new H.MockApiError("Settings unreadable", 500);
      return { settings: { mcp_passthrough_to_harnesses: H.passthroughOn } };
    }
    if (path === "/settings/values") {
      return {
        values: {
          night_review_notice: true,
          night_review_phone: false,
          remote_asks: false,
          quick_ask_notice: false,
          walkaway_notices: true,
          quiet_hours_enabled: false,
          quiet_hours_start: "22:00",
          quiet_hours_end: "08:00",
        },
      };
    }
    if (path === "/settings/schema") return { settings: [] };
    if (path === "/improvements/night/phone") return { to: [], left_out: [] };
    if (path === "/mcpserver/tokens") {
      return {
        endpoint_url: "http://127.0.0.1:8787/mcp",
        tokens: [
          {
            id: "tok_wm",
            label: "Desktop Helper",
            capabilities: ["workmap", "browser"],
            local_only: false,
            created_at: "2026-12-20T00:00:00Z",
            last_used_at: "2026-12-25T12:00:00Z",
            use_count: 4,
          },
        ],
      };
    }
    if (path.startsWith("/sessions/")) {
      return { session: { id: "s1", status: H.sessionStatus }, transcript: [] };
    }
    if (path.startsWith("/phone/sessions/")) {
      return {
        thread_id: "thr_phone",
        summary_line: "Checked by Iron Jarvis: Q4.xlsx opens cleanly.",
        summary_tone: "quiet",
        checks: [{ id: "c1", file: "Q4.xlsx", result: "passed", detail: "12 formulas checked" }],
        deliverables: [{ name: "Q4.xlsx", rel_path: "out/Q4.xlsx", kind: "xlsx", result: "passed" }],
        workspace_files: [{ name: "Q4.xlsx", rel_path: "out/Q4.xlsx", size_bytes: 2048 }],
      };
    }
    if (path.startsWith("/build/folders/team")) {
      return { team: null };
    }
    if (path === "/clients") {
      return { clients: [], waiting: [], declined: [], noticing: false };
    }
    if (path === "/browser/status") {
      return {
        access: "read_only",
        connected: true,
        paired: true,
        host_permission: true,
        recent_errors: H.recentBrowserErrors,
      };
    }
    if (path === "/peers") {
      return {
        this_name: "laptop",
        network: { applied: false, saved: false, addresses: [] },
        switches: [],
        peers: [
          {
            name: "studio",
            their_name: "studio",
            address: "http://192.168.1.50:8787",
            status: "offline",
            allows: {},
            they_allow: { allows: [] },
            code_folders: [],
          },
        ],
      };
    }
    if (path === "/fs/drives") return { drives: [{ path: "C:\\", label: "C:" }] };
    if (path.startsWith("/fs/list")) return { path: "C:\\", parent: null, entries: [] };
    if (path === "/comm/channels") return { channels: [] };
    if (path === "/comm/channel-types") {
      return {
        types: [{ type: "telegram", fields: [{ key: "token", label: "Bot token", secret: true }] }],
      };
    }
    return {};
  }),
  post: vi.fn(async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    if (path === "/plugins/custom-tools/starter") {
      return { created: true, path: "C:/Users/Test/.ironjarvis/custom-tools/starter_tool.py" };
    }
    if (path === "/plugins/custom-tools/tax_calc/test") {
      return { ok: true, output: "tax=42.00", stdout: "computed" };
    }
    if (path === "/plugins/scaffold") {
      return {
        folder: "C:/proj",
        name: "My Proj",
        manifest: {
          name: "My Proj",
          units: [{ kind: "tool", name: "my_tool", path: "tool.py" }],
        },
        warnings: ["Missing README.md"],
        written: false,
        manifest_path: null,
      };
    }
    if (path === "/mcpserver/tokens") {
      const b = body as { label: string; capabilities: string[]; local_only?: boolean; expires_in_days?: number };
      return {
        id: "tok_created",
        label: b.label,
        token: "test-placeholder-token-once",
        capabilities: b.capabilities,
        local_only: b.local_only !== false,
        created_at: "2026-12-26T00:00:00Z",
        endpoint_url: "http://127.0.0.1:8787/mcp",
      };
    }
    if (path === "/mcpserver/tokens/tok_wm/rotate") {
      return {
        id: "tok_wm",
        label: "Desktop Helper",
        token: "test-placeholder-rotated-once",
        capabilities: ["workmap", "browser"],
        local_only: false,
        created_at: "2026-12-26T00:00:00Z",
      };
    }
    if (path === "/skills/capture-from-turn") {
      return {
        ok: true,
        mode: "proposal",
        saved_directly: false,
        skill_name: "reconcile-q4",
        slug: "reconcile-q4",
        description: "Reconcile Q4",
        clean: true,
      };
    }
    return {};
  }),
  put: vi.fn(async (path: string, body: unknown) => {
    H.puts.push({ path, body });
    return { ok: true, policy: body };
  }),
  patch: vi.fn(async (path: string, body: unknown) => {
    H.patches.push({ path, body });
    return { ok: true, said: "Updated address." };
  }),
  del: vi.fn(async (path: string) => {
    H.dels.push(path);
    return { revoked: true };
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
  useRouter: () => ({ replace: () => {}, push: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/chat",
}));

vi.mock("framer-motion", () => ({
  AnimatePresence: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  m: {
    div: ({ children, ...rest }: React.HTMLAttributes<HTMLDivElement>) => <div {...rest}>{children}</div>,
  },
}));

import { DaemonBanner, tokenPathForPlatform } from "@/components/DaemonBanner";
import { ReviewLine } from "@/components/chat/ReviewLine";
import { SaveAsSkillButton } from "@/components/chat/SaveAsSkillButton";
import { PluginsExtras } from "@/components/plugins/PluginsExtras";
import { PluginsList } from "@/components/plugins/PluginsList";
import { JarvisToolsChip } from "@/components/buildCode/JarvisTools";
import { TeamControl } from "@/components/harness/HarnessTeam";
import { SessionRail } from "@/components/harness/HarnessSessionRail";
import { teamChipWords } from "@/lib/sessionTeam";
import { sseEventFrom } from "@/lib/useChatStream";
import { EventsHub, EventsProvider, HEARTBEAT_STALE_MS, useEvents } from "@/lib/useEvents";
import { useRunStream } from "@/lib/useRunStream";
import { BellNotices } from "@/components/settings/BellNotices";
import { OtherComputers } from "@/components/settings/OtherComputers";
import { YourBrowserCard } from "@/components/browser/YourBrowserCard";
import { ClientList } from "@/components/clients/ClientList";
import { YourClients } from "@/components/memory/YourClients";
import { ExtensionSettings } from "@/components/tools/ExtensionSettings";
import { CLOUD_SERVER_PRESETS, ModelServerAddForm, ModelServerEditForm } from "@/components/fleet/ModelServersPanel";
import { LOCAL_SERVER_PRESETS } from "@/lib/localServerPresets";
import { NAV } from "@/lib/nav";
import { CONTROLLED_IN_SECTION } from "@/components/settings/SettingsHome";
import {
  decodeOfficeAudit,
  formatExternalScopeLabel,
  getPhoneSessionDeliverables,
  officeAuditToCheckedMark,
  phoneDeliverableDownloadUrl,
} from "@/lib/v1806Client";

function openDisclosure(el: HTMLElement) {
  (el as HTMLDetailsElement).open = true;
  fireEvent(el, new Event("toggle"));
}

beforeEach(() => {
  H.phoneDoor = false;
  H.daemonOnline = true;
  H.daemonChecking = false;
  H.daemonProvided = false;
  H.gets = [];
  H.posts = [];
  H.puts = [];
  H.patches = [];
  H.dels = [];
  H.phoneSignedOutCalls = [];
  H.passthroughFail = false;
  H.passthroughOn = false;
  H.sessionStatus = "running";
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("Group 1: Paired Phone & Sleep/Wake Continuity", () => {
  it("DaemonBanner renders phone-accurate offline guidance (never CLI) and OS-localized token paths", () => {
    H.phoneDoor = true;
    H.daemonOnline = false;
    render(<DaemonBanner />);
    const offline = screen.getByTestId("daemon-banner-phone-offline");
    expect(offline.textContent).toContain("Tailscale");
    expect(screen.queryByText(/uv run ironjarvis serve/i)).toBeNull();

    expect(tokenPathForPlatform("MacIntel")).toContain("Library/Application Support/Iron Jarvis/token.txt");
    expect(tokenPathForPlatform("Linux x86_64")).toContain(".config/Iron Jarvis/token.txt");
    expect(tokenPathForPlatform("Win32")).toContain("%APPDATA%\\Iron Jarvis\\token.txt");
  });

  it("ReviewLine shows inline PC-only notice on paired phone instead of navigating away", () => {
    H.phoneDoor = true;
    render(<ReviewLine line={{ night: "2026-12-26", made: 2, href: "/improvements" }} />);
    expect(screen.getByTestId("review-line-pc-only").textContent).toContain("Open this on your PC");
    expect(screen.queryByTestId("review-line-open")).toBeNull();
  });

  it("v1806Client fetches phone session deliverables and builds safe download URLs", async () => {
    H.phoneDoor = true;
    const res = await getPhoneSessionDeliverables("thr_phone");
    expect(res.summary_line).toContain("Q4.xlsx");
    expect(phoneDeliverableDownloadUrl("thr_phone", "out/Q4.xlsx", true)).toBe(
      "https://phone.ts.net/api/phone/sessions/thr_phone/deliverables/file?rel_path=out%2FQ4.xlsx&download=1",
    );
  });

  it("EventsHub ignores ping frames, reconnects on heartbeat staleness, and handles phone close 1008", async () => {
    vi.useFakeTimers();
    const sockets: FakeWS[] = [];
    class FakeWS {
      static OPEN = 1;
      static CONNECTING = 0;
      readyState = 1;
      url: string;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: ((ev?: { code?: number }) => void) | null = null;
      onerror: (() => void) | null = null;
      closed = false;
      constructor(url: string) {
        this.url = url;
        sockets.push(this);
      }
      close() {
        this.closed = true;
        this.readyState = 3;
      }
    }
    vi.stubGlobal("WebSocket", FakeWS);

    const received: unknown[] = [];
    const hub = new EventsHub();
    const unsub = hub.subscribe({ frame: (e) => received.push(e) });
    expect(sockets).toHaveLength(1);
    sockets[0].onopen?.();
    // Ping frame is silently ignored and does not emit to subscribers.
    sockets[0].onmessage?.({ data: JSON.stringify({ type: "ping", ts: "2026-12-26T00:00:00Z" }) });
    expect(received).toHaveLength(0);

    // Silence past HEARTBEAT_STALE_MS forces reconnect.
    vi.advanceTimersByTime(HEARTBEAT_STALE_MS + 100);
    expect(sockets).toHaveLength(2);
    expect(sockets[0].closed).toBe(true);

    // On a paired phone, close code 1008 probes auth and stops infinite retry on 401.
    H.phoneDoor = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        status: 401,
        json: async () => ({ code: "phone_signed_out" }),
      })),
    );
    sockets[1].onopen?.();
    sockets[1].onclose?.({ code: 1008 });
    await vi.waitFor(() => expect(H.phoneSignedOutCalls.length).toBeGreaterThan(0));
    vi.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(2); // did NOT retry infinitely!
    unsub();
  });

  it("EventsProvider gates cold-start WS connect while DaemonProvider is still checking", () => {
    const sockets: unknown[] = [];
    class FakeWS {
      constructor(public url: string) {
        sockets.push(this);
      }
      close() {}
    }
    vi.stubGlobal("WebSocket", FakeWS);
    H.daemonProvided = true;
    H.daemonOnline = false;
    H.daemonChecking = true;

    const { rerender } = render(
      <EventsProvider>
        <div />
      </EventsProvider>,
    );
    expect(sockets).toHaveLength(0);

    // Once DaemonProvider finishes checking and is online, EventsProvider connects.
    H.daemonOnline = true;
    H.daemonChecking = false;
    rerender(
      <EventsProvider>
        <div />
      </EventsProvider>,
    );
    expect(sockets).toHaveLength(1);
  });

  it("useRunStream verifies session status on SSE error and reconnects when still running", async () => {
    vi.useFakeTimers();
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

    const { result } = renderHook(() => useRunStream());
    act(() => result.current.start("s1"));
    expect(sources).toHaveLength(1);
    act(() => sources[0].emit("error", {}));
    await act(async () => {
      await Promise.resolve();
      vi.advanceTimersByTime(1_100);
    });
    expect(sources).toHaveLength(2); // reconnected because status === "running"
    expect(result.current.active).toBe(true);

    // Now mark session completed -> next error permanently stops.
    H.sessionStatus = "completed";
    act(() => sources[1].emit("error", {}));
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.active).toBe(false);
  });
});

describe("Group 2: Plug-ins, Custom Tools, Scaffold, Local Tool Keys & Passthrough", () => {
  it("PluginsExtras shows directory/Open/Starter/Test, Scaffold units+warnings+Inspect, honest passthrough error/preview, plain-English scopes, snippets & ConfirmButton Revoke", async () => {
    const inspected: string[] = [];
    render(<PluginsExtras onInspectTarget={(f) => inspected.push(f)} />);

    // Custom script tools drawer
    openDisclosure(screen.getByTestId("plugins-custom-tools-drawer"));
    expect((await screen.findByTestId("plugins-custom-tools-dir")).textContent).toContain("custom-tools");

    fireEvent.click(screen.getByTestId("plugins-custom-tools-open-dir"));
    await waitFor(() =>
      expect(H.posts).toContainEqual({
        path: "/documents/open",
        body: { path: "C:/Users/Test/.ironjarvis/custom-tools" },
      }),
    );

    fireEvent.click(screen.getByTestId("plugins-custom-tools-starter"));
    await waitFor(() =>
      expect(H.posts.some((p) => p.path === "/plugins/custom-tools/starter")).toBe(true),
    );

    fireEvent.click(screen.getByTestId("plugins-custom-tool-test-tax_calc"));
    expect((await screen.findByTestId("plugins-custom-tool-test-result-tax_calc")).textContent).toContain("tax=42.00");

    // Scaffold preview reads manifest.units fallback, shows warnings, and wires "Inspect & add"
    fireEvent.change(screen.getByTestId("plugins-scaffold-folder"), { target: { value: "C:/proj" } });
    fireEvent.click(screen.getByTestId("plugins-scaffold-preview"));
    expect((await screen.findByTestId("plugins-scaffold-units")).textContent).toContain("my_tool");
    expect(screen.getByTestId("plugins-scaffold-warnings").textContent).toContain("Missing README.md");
    fireEvent.click(screen.getByTestId("plugins-scaffold-inspect-add"));
    expect(inspected).toEqual(["C:/proj"]);

    // Passthrough disclosure: honest error disables checkbox when read fails
    H.passthroughFail = true;
    openDisclosure(screen.getByTestId("plugins-passthrough-drawer"));
    await screen.findByTestId("plugins-passthrough-error");
    expect((screen.getByTestId("plugins-mcp-passthrough-toggle") as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByTestId("plugins-passthrough-preview").textContent).toContain("docs-ext");
    expect(screen.getByTestId("plugins-passthrough-preview").textContent).toContain("gmail-ext");

    // Local tool keys: maps workmap -> Work record, offers Local only checkbox + snippets + Rotate
    openDisclosure(screen.getByTestId("plugins-local-keys-drawer"));
    const keysList = await screen.findByTestId("plugins-keys-list");
    expect(keysList.textContent).toContain("Work record");
    expect(keysList.textContent).not.toContain("workmap");
    expect(formatExternalScopeLabel("workmap")).toBe("Work record");

    // Toggle Local only off (e.g. for Browser scope) and create key
    const localOnlyBox = screen.getByTestId("plugins-key-local-only") as HTMLInputElement;
    expect(localOnlyBox.checked).toBe(true);
    fireEvent.click(localOnlyBox);
    expect(localOnlyBox.checked).toBe(false);
    fireEvent.change(screen.getByTestId("plugins-key-label-input"), { target: { value: "Cursor MCP" } });
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));

    await screen.findByTestId("plugins-key-once-banner");
    expect(screen.getByTestId("plugins-key-endpoint-url").textContent).toContain("/mcp");
    fireEvent.click(screen.getByTestId("plugins-key-snippet-tab-curl"));
    expect(screen.getByTestId("plugins-key-snippet-code").textContent).toContain("curl");
    expect(H.posts).toContainEqual({
      path: "/mcpserver/tokens",
      body: { label: "Cursor MCP", capabilities: ["memory", "office"], local_only: false },
    });

    // Rotate key shows rotated secret once
    fireEvent.click(screen.getByTestId("plugins-key-rotate-tok_wm"));
    expect((await screen.findByTestId("plugins-key-once-value")).textContent).toBe("test-placeholder-rotated-once");
  });

  it("JarvisToolsChip surfaces Build › Code extension passthrough status + Manage link", async () => {
    H.passthroughOn = true;
    render(
      <JarvisToolsChip
        session={{
          id: "s1",
          tool: "claude",
          title: "Fix",
          folder: "C:/repo",
          folderName: "repo",
          jarvisTools: { memory: false, browser: false, handoff: false, delegate: false },
        } as never}
        toolName="Claude Code"
        onChanged={() => {}}
        onInfo={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("code-jarvis-tools"));
    const row = await screen.findByTestId("code-jarvis-tools-passthrough");
    await waitFor(() => expect(row.textContent).toContain("on"));
    expect(screen.getByTestId("code-jarvis-tools-manage-extensions").getAttribute("href")).toBe("/plugins");
  });

  it("PluginsList surfaces inline MCP diagnostics/Retry/Sign in and closes Export modal on Escape", async () => {
    render(<PluginsList />);
    const diag = await screen.findByTestId("plugin-ext-status-broken-ext");
    expect(diag.textContent).toContain("Needs sign-in");
    expect(diag.textContent).toContain("Token expired");
    expect(screen.getByTestId("plugin-ext-signin-broken-ext").getAttribute("href")).toContain("/tools?server=broken-ext");

    fireEvent.click(screen.getByTestId("plugin-ext-retry-broken-ext"));
    await waitFor(() =>
      expect(H.posts.some((p) => p.path === "/mcp/servers/broken-ext/reload?detail=1")).toBe(true),
    );

    // Export dialog uses <Modal>: nested FilePickerModal stays a sibling so
    // pressing Escape closes only file-picker while keeping plugins-export-dialog open!
    fireEvent.click(screen.getByTestId("plugins-export-open"));
    await screen.findByTestId("plugins-export-dialog");
    fireEvent.click(screen.getByTestId("plugins-export-dir-choose"));
    await screen.findByTestId("file-picker");
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("file-picker")).toBeNull());
    expect(screen.getByTestId("plugins-export-dialog")).toBeTruthy();
    // Pressing Escape again now closes the Export modal cleanly.
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("plugins-export-dialog")).toBeNull());
  });
});

describe("Group 3: Chat › Code Swarm, Office Audit & Save as skill", () => {
  it("teamChipWords shows Swarm · N in Swarm mode and HarnessTeam shows disabled Swarm toggle at 0 workers", async () => {
    expect(teamChipWords(3, "swarm")).toBe("Swarm · 3");
    expect(teamChipWords(3, "standard")).toBe("Team · 3");
    expect(teamChipWords(0, "swarm")).toBe("Team");

    render(
      <TeamControl
        threadId="t1"
        folder="C:/repo"
        noFolder={false}
        team={null}
        teamSetup={null}
        leadWords="Claude Sonnet"
        models={[]}
        localOnly={false}
        onView={() => {}}
      />,
    );
    const chip = await screen.findByTestId("harness-team");
    fireEvent.click(chip);
    const swarmBtn = (await screen.findByTestId("team-mode-swarm")) as HTMLButtonElement;
    expect(swarmBtn.disabled).toBe(true);
    expect(screen.getByTestId("harness-team-mode-hint").textContent).toContain("Add a worker to turn on Swarm");
  });

  it("SessionRail surfaces Mode: Swarm + Open Swarm trigger", () => {
    const onOpenSwarm = vi.fn();
    render(
      <SessionRail
        view={{
          id: "t1",
          title: "Swarm run",
          folder: "C:/repo",
          folderName: "repo",
          noFolder: false,
          mode: "act",
          messages: [],
          sessionId: "build:t1",
          setup: { approvalMode: "approve_for_me", localOnly: false, team: { workers: ["w1"], reviewer: "", mode: "swarm" } },
          team: { lead: { provider: "anthropic", model: "sonnet", label: "Sonnet" }, workers: [{ name: "w1", provider: "openai", model: "gpt", label: "GPT", state: "ready" }], reviewer: null, mode: "swarm" },
          hasSwarm: true,
        } as never}
        messages={[]}
        modelWords="Sonnet"
        refreshKey={0}
        onOpenChanges={() => {}}
        onOpenSwarm={onOpenSwarm}
      />,
    );
    expect(screen.getByTestId("session-rail-mode").textContent).toContain("Mode: Swarm");
    fireEvent.click(screen.getByTestId("session-rail-open-swarm"));
    expect(onOpenSwarm).toHaveBeenCalledTimes(1);
  });

  it("useChatStream decodes done_frame.office_audit separating leak_warnings and Excel-only unverified_formulas", () => {
    const ev = sseEventFrom("done", {
      reply: "Done",
      office_audit: {
        ok: true,
        files_checked: 1,
        formulas_checked: 10,
        formula_errors: ["Sheet1!B2: uncomputed formula blank (function FILTER needs Excel)"],
        unverified_formulas: ["Sheet1!C2: XLOOKUP"],
        structural_issues: [],
        leak_warnings: [],
        summary_line: "Verified (2 formulas calculate when opened in Excel)",
      },
    });
    expect(ev?.type).toBe("done");
    if (ev?.type === "done") {
      expect(ev.office_audit?.formulaErrors).toEqual([]);
      expect(ev.office_audit?.unverifiedFormulas).toHaveLength(2);
      expect(ev.checked?.tone).toBe("quiet");
    }

    const leaky = decodeOfficeAudit({
      ok: false,
      files_checked: 1,
      leak_warnings: ["Possible client name leak"],
      formula_errors: [],
    });
    expect(leaky?.leakWarnings).toEqual(["Possible client name leak"]);
    const mark = officeAuditToCheckedMark(leaky!);
    expect(mark.tone).toBe("warn");
    expect(mark.checks[0].label).toBe("Privacy warning");
  });

  it("SaveAsSkillButton hides at idle via static hover wrapper, dims without tool steps, and links Improvements", async () => {
    const { rerender } = render(
      <SaveAsSkillButton
        threadId="thr_1"
        turnId="turn_1"
        hasToolSteps={true}
        hoverClass="group-hover/msg:opacity-100"
      />,
    );
    const wrapWithTools = screen.getByTestId("reply-save-as-skill-wrap");
    expect(wrapWithTools.className).toContain("opacity-0");
    expect(wrapWithTools.className).toContain("group-hover/msg:opacity-100");
    expect(screen.getByTestId("reply-save-as-skill").className).not.toContain("opacity-45");

    rerender(
      <SaveAsSkillButton
        threadId="thr_1"
        turnId="turn_1"
        hasToolSteps={false}
        hoverClass="group-hover/msg:opacity-100"
      />,
    );
    const wrapNoTools = screen.getByTestId("reply-save-as-skill-wrap");
    expect(wrapNoTools.className).toContain("opacity-0");
    expect(wrapNoTools.className).toContain("group-hover/msg:opacity-100");
    expect(screen.getByTestId("reply-save-as-skill").className).toContain("opacity-45");

    rerender(<SaveAsSkillButton threadId="thr_1" turnId="turn_1" hasToolSteps={false} />);
    expect(screen.queryByTestId("reply-save-as-skill-wrap")).toBeNull();
    const btn = screen.getByTestId("reply-save-as-skill");
    expect(btn.getAttribute("data-has-tools")).toBe("false");
    expect(btn.className).toContain("opacity-45");
    fireEvent.click(btn);
    const link = await screen.findByTestId("reply-save-as-skill-link");
    expect(link.getAttribute("href")).toBe("/improvements");
    expect(link.textContent).toBe("Improvements");
  });
});

describe("Group 4: Notifications, Fleet, Peers, Browser, Clients, ExtensionSettings & Nav", () => {
  it("BellNotices renders walkaway_notices toggle and quiet_hours controls", async () => {
    render(<BellNotices />);
    const walkSw = await screen.findByTestId("bell-switch-walkaway_notices");
    expect(walkSw.getAttribute("aria-checked")).toBe("true");
    fireEvent.click(walkSw);
    await waitFor(() =>
      expect(H.puts).toContainEqual({
        path: "/settings/values",
        body: { values: { walkaway_notices: false } },
      }),
    );

    const qhToggle = screen.getByTestId("bell-switch-quiet_hours_enabled");
    fireEvent.click(qhToggle);
    await waitFor(() =>
      expect(H.puts).toContainEqual({
        path: "/settings/values",
        body: { values: { quiet_hours_enabled: true, quiet_hours_start: "22:00", quiet_hours_end: "08:00" } },
      }),
    );
  });

  it("ModelServerEditForm shows detected stream placeholder + collapsible per-model model_streams editor; local presets stay local-only (Track 1B keys) and cloud presets fill without auto-fetching", async () => {
    const localIds = LOCAL_SERVER_PRESETS.map((p) => p.id);
    expect(localIds).toEqual(["lmstudio", "llamacpp", "vllm", "omlx"]);
    expect(CLOUD_SERVER_PRESETS.map((p) => p.id)).toEqual(["deepseek", "glm"]);

    const { unmount } = render(<ModelServerAddForm onSaved={() => {}} />);
    const postsBefore = H.posts.length;
    fireEvent.click(screen.getByTestId("cloud-server-deepseek"));
    expect((screen.getByPlaceholderText("http://localhost:1234/v1") as HTMLInputElement).value).toBe(
      "https://api.deepseek.com/v1",
    );
    expect(H.posts.length).toBe(postsBefore);
    unmount();

    render(
      <ModelServerEditForm
        nodeId="n1"
        initialLabel="Local Box"
        initialBaseUrl="http://localhost:8080/v1"
        detectedStreams={4}
        modelNames={["qwen3:32b"]}
        onSaved={() => {}}
        onCancel={() => {}}
      />,
    );
    const input = screen.getByTestId("model-server-edit-max-streams-n1") as HTMLInputElement;
    expect(input.placeholder).toBe("Auto (4 detected)");

    openDisclosure(screen.getByTestId("model-server-model-streams-n1"));
    fireEvent.change(screen.getByTestId("model-server-model-stream-n1-qwen3:32b"), {
      target: { value: "6" },
    });
    fireEvent.click(screen.getByTestId("model-server-edit-save-n1"));
    await waitFor(() =>
      expect(H.patches).toContainEqual({
        path: "/fleet/nodes/n1",
        body: { model_streams: { "qwen3:32b": 6 } },
      }),
    );
  });

  it("OtherComputers warns clearly before joining when net.applied===false and supports PATCH /peers/{name}/address", async () => {
    render(<OtherComputers />);
    fireEvent.click(await screen.findByTestId("other-computers-use-code"));
    expect(screen.getByTestId("other-computers-no-answers").getAttribute("role")).toBe("alert");

    fireEvent.click(screen.getByTestId("peer-update-address-studio"));
    fireEvent.change(screen.getByTestId("peer-update-address-input-studio"), {
      target: { value: "http://192.168.1.99:8787" },
    });
    fireEvent.submit(screen.getByTestId("peer-update-address-form-studio"));
    await waitFor(() =>
      expect(H.patches).toContainEqual({
        path: "/peers/studio/address",
        body: { address: "http://192.168.1.99:8787" },
      }),
    );
  });

  it("YourBrowserCard renders collapsible recent_errors history", async () => {
    render(<YourBrowserCard />);
    const history = await screen.findByTestId("browser-recent-errors");
    expect(history.textContent).toContain("WS_STALE");
    expect(history.textContent).toContain("Socket timed out after sleep");
  });

  it("ClientList has folder picker + Settings link when !noticing, and YourClients has Add a client empty-state link", async () => {
    render(<ClientList />);
    expect(await screen.findByTestId("client-add-folder-choose")).toBeTruthy();
    expect(screen.getByTestId("client-noticing-off-link").textContent).toContain("Settings");
    cleanup();

    render(<YourClients />);
    const addLink = await screen.findByTestId("your-clients-add-link");
    expect(addLink.getAttribute("href")).toBe("/clients");
  });

  it("ExtensionSettings shows 60-of-N cap note and collapsible resource limits", async () => {
    const tools = Array.from({ length: 75 }, (_, i) => `tool_${i}`);
    render(<ExtensionSettings name="mega" policy={{}} toolNames={tools} />);
    expect(screen.getByTestId("extension-pin-cap-mega").textContent).toBe(
      "Showing 60 of 75 — filter to see more",
    );
    openDisclosure(screen.getByTestId("extension-resource-limits-mega"));
    fireEvent.change(screen.getByTestId("extension-resource-timeout-mega"), { target: { value: "45" } });
    fireEvent.click(screen.getByTestId("extension-settings-save-mega"));
    await waitFor(() =>
      expect(H.puts).toContainEqual({
        path: "/mcp/servers/mega/policy",
        body: { resource_timeout_s: 45 },
      }),
    );
  });

  it("nav.ts and SettingsHome.tsx make profile.office_style searchable", () => {
    const you = NAV.flatMap((g) => g.items).find((item) => item.href === "/you");
    expect(you?.aliases).toEqual(
      expect.arrayContaining(["office style", "spreadsheet formatting", "deliverable"]),
    );
    expect(CONTROLLED_IN_SECTION["profile.office_style"]).toBe("memory-profile");
  });
});
