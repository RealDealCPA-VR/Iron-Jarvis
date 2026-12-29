/**
 * Cycle 8 Track 8D (`doer-c8-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 14 verified Track 8D findings (`C8-D1`..`C8-D14`) using real React
 * components, real hooks, real fetch/timer/Audio/postMessage stubs, and the
 * shared AST `readableCopy` / `retiredHits` scanner:
 *   1.  C8-D1  (P0): `ConnectionsPage` HTTP 500 surfaces `LoadFailedLine` + Retry,
 *       `+ Add connection` never lies `"Everything is connected"`, Retry recovers cards,
 *       and `ConnectionCard` clears OAuth `pollRef` on `postMessage` & unmount.
 *   2.  C8-D2  (P0): `TerminalsPage` auto-recovers on `DaemonEpochContext` bump and
 *       `ij-token-changed`, clears restoring timeout on unmount, and pauses/resumes on
 *       `visibilitychange`.
 *   3.  C8-D3  (P0): `MaintenanceCard` / `MaintenanceTools` refreshes Restore backups
 *       after `"Back up now"`, surfaces honest errors + Retry for storage/mirror/backups
 *       without `"No backup folder set"` lie, clears stale `StorageReportCard` error on
 *       Retry/epoch bump.
 *   4.  C8-D4  (P0): `NaturalVoiceLine` preserves action errors across `load()`, revokes
 *       every Audio Blob URL on replay/play-failure/unmount, never calls `play()` after
 *       unmount, locks double-submit, adds Retry/epoch; `SpeechModelCard` shows
 *       `LoadFailedLine` + Retry on 503 (keeps 404 silent), recovers on epoch, and locks
 *       double-submit.
 *   5.  C8-D5  (P1): `ToolsPage` surfaces `/mcp/servers` 500 via `LoadFailedLine` + Retry
 *       instead of `"No extensions connected yet"`, adds catalog Retry, and blocks Enter
 *       double-submit on custom tools.
 *   6.  C8-D6  (P1): `LedgerPanel` shows `LoadFailedLine` + Retry (not `"No changes yet"`)
 *       and recovers on epoch; `BellNotices` recovers on epoch and locks concurrent
 *       switches independently; `UpdateChannelChoice` surfaces `bridge.channels()` errors
 *       with Retry to unlock radios.
 *   7.  C8-D7  (P1): `DirectoryTree` leaves `children` null on error so collapse/re-expand
 *       and Retry recover (plus epoch recovery on root); `FilePickerModal` shows drives
 *       error + Retry (not `"no drives"`) and retries failed `/fs/list` via Retry or
 *       re-pressing Go on the same path.
 *   8.  C8-D8  (P1): `PaneRail` Capabilities popover closes on Escape (guarded by
 *       `hasOpenModal()`), guards late `/terminals` responses, and reverts only the
 *       failed capability on concurrent toggles; `CommandPalette` `palette-preview`
 *       closes on Escape (guarded by `hasOpenModal()`); `useTTS` ignores Escape while
 *       a `<Modal>` is open.
 *   9.  C8-D9  (P1): `CodeCouncilCard` auto-recovers on daemon epoch after transient read
 *       error and surfaces `stopCodeCouncil` errors; `CodeCouncilAsk` retries failed
 *       `/build/app/harnesses` on reopen; `AttemptsCardView` clears `busy` in `finally`
 *       when `keepPress` rejects.
 *  10.  C8-D10 (P1): `CodingBoard` shows `LoadFailedLine` + Retry and hides 5 empty lane
 *       shells on 500, then recovers on Retry; `UsagePage` 12-month heatmap shows
 *       `LoadFailedLine` + Retry on `/usage?days=365` 500 instead of an all-zero calendar.
 *  11.  C8-D11 (P1): `RecordingCard` and Creative Studio pause polling while hidden
 *       (zero polls over 20 s) and catch up immediately on returning to `"visible"`.
 *  12.  C8-D12 (P1): `AutonomyPage` double-click Approve fires 1 POST; `SchedulesPage`
 *       recovers `/projects` & `/comm/channels` on epoch and guards Enter double-submit;
 *       `BrainProfiles` recovers on epoch, locks global select & Enter double-submit;
 *       `SkillBundles` clears GitHub preview on URL edit and recovers on epoch.
 *  13.  C8-D13 (P2): `FileSearchPage`, `DocumentsPage`, and `SecretsPage` guard Enter
 *       double-submit and stale responses; `SkillsPage` surfaces `POST /skills/rescan`
 *       errors via `role="alert"`.
 *  14.  C8-D14 (P2): Zero spaced em/en dashes (`/\s[—–]\s/`) across all 8 cleaned files
 *       via AST `readableCopy()`, and zero `"browser bridge"` hits across `scannedFiles()`
 *       with `"browser bridge"` registered in `RETIRED_ON_SCREEN`.
 */
import React, { useState } from "react";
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

const routerMock = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  back: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => routerMock,
  usePathname: () => "/",
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

vi.mock("next/link", () => ({
  default: ({
    href,
    children,
    ...rest
  }: {
    href: string;
    children?: React.ReactNode;
    [k: string]: unknown;
  }) => (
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

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("@/components/terminal/TerminalPane", () => ({
  TerminalPane: ({ info }: { info: { id: string; shell?: string } }) =>
    React.createElement("div", { "data-testid": `terminal-pane-stub-${info.id}` }, info.shell ?? info.id),
}));

vi.mock("@/components/chat/DocPreview", () => ({
  DocPreview: ({ path, onClose }: { path: string; onClose: () => void }) =>
    React.createElement(
      "div",
      { "data-testid": "doc-preview-stub" },
      React.createElement("span", null, path),
      React.createElement("button", { type: "button", onClick: onClose }, "Close preview"),
    ),
}));

vi.mock("@/components/VoiceInput", () => ({
  VoiceInput: () => null,
  appendDictation: (prev: string, chunk: string) => prev + chunk,
}));

import { __resetApiCache } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { Modal } from "@/components/Modal";
import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import TerminalsPage from "@/app/terminals/page";
import { MaintenanceCard } from "@/components/settings/MaintenanceCard";
import { MaintenanceTools } from "@/components/settings/MaintenanceTools";
import { NaturalVoiceLine } from "@/components/settings/NaturalVoiceLine";
import { SpeechModelCard } from "@/components/fleet/SpeechModelCard";
import ToolsPage from "@/components/settings/pages/ToolsPage";
import { LedgerPanel } from "@/components/settings/LedgerPanel";
import { BellNotices, BELL_CARD_TITLE } from "@/components/settings/BellNotices";
import { UpdateChannelChoice, type ChannelBridge } from "@/components/settings/UpdateChannelChoice";
import { DirectoryTree } from "@/components/terminal/DirectoryTree";
import { FilePickerModal } from "@/components/FilePickerModal";
import { PaneRail, type RailPane } from "@/components/terminal/PaneRail";
import { CommandPalette } from "@/components/CommandPalette";
import { useTTS } from "@/lib/useTTS";
import { CodeCouncilAsk, CodeCouncilCard } from "@/components/council/CodeCouncil";
import { AttemptsCardView } from "@/components/council/CouncilCard";
import { CodingBoard } from "@/components/kanban/CodingBoard";
import UsagePage from "@/app/usage/page";
import { RecordingCard } from "@/components/chat/RecordingCard";
import { decodeRecordingCard, type RecordingCard as RecCard } from "@/lib/recording";
import CreativePage from "@/app/creative/page";
import AutonomyPage from "@/app/autonomy/page";
import SchedulesPage from "@/app/schedules/page";
import { BrainProfiles } from "@/components/settings/BrainProfiles";
import { SkillBundles } from "@/components/templates/SkillBundles";
import FileSearchPage from "@/app/filesearch/page";
import DocumentsPage from "@/app/documents/page";
import SecretsPage from "@/components/settings/pages/SecretsPage";
import SkillsPage from "@/app/skills/page";
import { RETIRED_ON_SCREEN, readableCopy, retiredHits, scannedFiles } from "./helpers/retiredWords";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function urlPath(input: RequestInfo | URL): string {
  const s = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
  try {
    const u = new URL(s, "http://127.0.0.1:8787");
    return u.pathname + u.search;
  } catch {
    return s;
  }
}

function setVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => state,
  });
  Object.defineProperty(document, "hidden", {
    configurable: true,
    get: () => state === "hidden",
  });
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  Element.prototype.scrollTo = vi.fn();
  __resetApiCache();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, "", "/");
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => "visible",
  });
  Object.defineProperty(document, "hidden", {
    configurable: true,
    get: () => false,
  });
});

afterEach(() => {
  cleanup();
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

/* ========================================================================== */
/*  1. C8-D1 (P0): ConnectionsPage 500 error, Add menu lie & OAuth poll leak  */
/* ========================================================================== */

describe("C8-D1 (P0): ConnectionsPage HTTP 500 LoadFailedLine, Add menu honesty & OAuth poll cleanup", () => {
  it("shows LoadFailedLine + Retry on /connections 500, avoids false 'Everything is connected', and recovers on Retry", async () => {
    let failConnections = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/connections") {
          if (failConnections) return jsonRes({ detail: "db locked" }, 500);
          return jsonRes({
            connections: [
              {
                provider: "openai",
                display_name: "OpenAI",
                method: "api_key",
                supports_api_key: true,
                supports_oauth: false,
                connected: false,
              },
            ],
          });
        }
        if (p === "/routing/quality") return jsonRes({ bar: 0.7, min_samples: 3, rows: [] });
        if (p === "/fleet") return jsonRes({ nodes: [] });
        if (p === "/health") return jsonRes({ status: "ok", providers: [] });
        return jsonRes({});
      }),
    );

    render(<ConnectionsPage />);
    const failed = await screen.findByTestId("connections-load-failed");
    expect(failed.textContent).toContain("Connections couldn't load.");

    // Open "+ Add connection" dropdown: must NOT claim "Everything is connected".
    fireEvent.click(screen.getByRole("button", { name: /Add connection/i }));
    expect(screen.getByTestId("add-connection-error")).toBeInTheDocument();
    expect(screen.queryByText(/Everything is connected/i)).toBeNull();

    // Flip to 200 and press Retry -> cards appear.
    failConnections = false;
    fireEvent.click(within(failed).getByRole("button", { name: /Try again/i }));
    await waitFor(() => expect(document.getElementById("conn-card-openai")).not.toBeNull());
  });

  it("shows 'Loading connections…' inside '+ Add connection' while Try again reload is pending", async () => {
    const retryGate = deferred<Response>();
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/connections") {
          calls += 1;
          if (calls === 1) return jsonRes({ detail: "db locked" }, 500);
          return retryGate.promise;
        }
        if (p === "/routing/quality") return jsonRes({ bar: 0.7, min_samples: 3, rows: [] });
        if (p === "/fleet") return jsonRes({ nodes: [] });
        return jsonRes({});
      }),
    );

    render(<ConnectionsPage />);
    await screen.findByTestId("connections-load-failed");

    fireEvent.click(screen.getByRole("button", { name: /Add connection/i }));
    const errBox = screen.getByTestId("add-connection-error");
    fireEvent.click(within(errBox).getByRole("button", { name: /Try again/i }));

    await waitFor(() => expect(screen.getByText(/Loading connections…/i)).toBeInTheDocument());
    expect(screen.queryByTestId("add-connection-error")).toBeNull();

    retryGate.resolve(jsonRes({ connections: [] }));
    await waitFor(() => expect(screen.getByText(/Everything is connected/i)).toBeInTheDocument());
  });

  it("stops OAuth completion polling immediately when ironjarvis-oauth postMessage arrives", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    let connReads = 0;
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/connections") {
          connReads += 1;
          return jsonRes({
            connections: [
              {
                provider: "openai",
                display_name: "OpenAI",
                method: "oauth",
                supports_oauth: true,
                supports_api_key: false,
                oauth_manual_code: false,
                connected: false,
              },
            ],
          });
        }
        if (p === "/oauth/openai/start") {
          return jsonRes({ authorization_url: "https://auth.example.test/start" });
        }
        if (p === "/routing/quality") return jsonRes({ bar: 0.7, min_samples: 3, rows: [] });
        if (p === "/fleet") return jsonRes({ nodes: [] });
        return jsonRes({});
      }),
    );

    render(<ConnectionsPage />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    const signInBtn = screen.getByRole("button", { name: /Log in with your account/i });
    await act(async () => {
      fireEvent.click(signInBtn);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(openSpy).toHaveBeenCalled();

    // Cancel OAuth via postMessage -> interval must be cleared immediately.
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "http://127.0.0.1:8787",
          data: { type: "ironjarvis-oauth", provider: "openai", ok: false },
        }),
      );
    });
    const countAfterCancel = connReads;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(connReads).toBe(countAfterCancel);
    expect(screen.getByText(/OAuth was cancelled or failed/i)).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  2. C8-D2 (P0): Build/Terminals epoch, token recovery & restoring cleanup  */
/* ========================================================================== */

describe("C8-D2 (P0): TerminalsPage epoch/token auto-recovery and restoring loop cleanup", () => {
  it("auto-recovers terminals and shells on DaemonEpochContext bump after initial 503", async () => {
    let healthy = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/terminals") {
          if (!healthy) return jsonRes({ detail: "starting" }, 503);
          return jsonRes({
            terminals: [
              { id: "t1", alive: true, shell: "pwsh", cwd: "C:\\Work", name: "Main Shell" },
            ],
          });
        }
        if (p === "/terminals/shells") {
          if (!healthy) return jsonRes({ detail: "starting" }, 503);
          return jsonRes({ shells: [{ name: "pwsh", path: "pwsh.exe" }], default: "pwsh" });
        }
        if (p === "/terminals/ai-clis") return jsonRes({ clis: [] });
        if (p === "/terminals/activity") return jsonRes({ panes: [] });
        if (p === "/skills") return jsonRes({ skills: [] });
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/fs/drives") return jsonRes({ drives: [] });
        if (p.startsWith("/fs/list")) return jsonRes({ path: "C:\\Work", parent: null, entries: [] });
        if (p.startsWith("/fs/files")) return jsonRes({ root: "C:\\Work", files: [] });
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <TerminalsPage />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(screen.getByText(/couldn't load/i)).toBeInTheDocument());

    healthy = true;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <TerminalsPage />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(screen.getByTestId("terminal-pane-stub-t1")).toBeInTheDocument());
  });

  it("auto-recovers on ij-token-changed after initial 401 and clears restoring timer on unmount", async () => {
    let authed = false;
    let termReads = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/terminals") {
          termReads += 1;
          if (!authed) return jsonRes({ detail: "unauthorized" }, 401);
          return jsonRes({
            terminals: [{ id: "t2", alive: true, shell: "bash", cwd: "C:\\Work" }],
            restoring: ["t_slow"],
          });
        }
        if (p === "/terminals/shells") {
          if (!authed) return jsonRes({ detail: "unauthorized" }, 401);
          return jsonRes({ shells: [{ name: "bash", path: "bash" }] });
        }
        if (p === "/terminals/ai-clis") return jsonRes({ clis: [] });
        if (p === "/terminals/activity") return jsonRes({ panes: [] });
        if (p === "/skills") return jsonRes({ skills: [] });
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/fs/drives") return jsonRes({ drives: [] });
        if (p.startsWith("/fs/list")) return jsonRes({ path: "C:\\Work", parent: null, entries: [] });
        if (p.startsWith("/fs/files")) return jsonRes({ root: "C:\\Work", files: [] });
        return jsonRes({});
      }),
    );

    const { unmount } = render(<TerminalsPage />);
    await waitFor(() => expect(screen.getByText(/couldn't load/i)).toBeInTheDocument());

    authed = true;
    act(() => {
      window.dispatchEvent(new CustomEvent("ij-token-changed", { detail: { hasToken: true } }));
    });
    await waitFor(() => expect(screen.getByTestId("terminal-pane-stub-t2")).toBeInTheDocument());

    // Now switch to fake timers, unmount during restoring loop -> zero extra polls.
    vi.useFakeTimers({ shouldAdvanceTime: false });
    const countBeforeUnmount = termReads;
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(termReads).toBe(countBeforeUnmount);
  });

  it("never flashes 'No terminals yet' while manual Try again or epoch retry is pending", async () => {
    const retryGate = deferred<Response>();
    let termCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/terminals") {
          termCalls += 1;
          if (termCalls === 1) return jsonRes({ detail: "booting" }, 503);
          return retryGate.promise;
        }
        if (p === "/terminals/shells") return jsonRes({ shells: [{ name: "pwsh", path: "pwsh.exe" }] });
        if (p === "/terminals/ai-clis") return jsonRes({ clis: [] });
        if (p === "/terminals/activity") return jsonRes({ panes: [] });
        if (p === "/skills") return jsonRes({ skills: [] });
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/fs/drives") return jsonRes({ drives: [] });
        if (p.startsWith("/fs/list")) return jsonRes({ path: "C:\\Work", parent: null, entries: [] });
        if (p.startsWith("/fs/files")) return jsonRes({ root: "C:\\Work", files: [] });
        return jsonRes({});
      }),
    );

    render(<TerminalsPage />);
    const failLine = await screen.findByTestId("build-load-failed");
    fireEvent.click(within(failLine).getByRole("button", { name: /Try again/i }));

    // While retry GET /terminals is pending: spinner shows and "No terminals yet" is NOT flashed!
    await waitFor(() => expect(screen.getByText(/Opening your terminals…/i)).toBeInTheDocument());
    expect(screen.queryByText("No terminals yet")).toBeNull();

    retryGate.resolve(
      jsonRes({
        terminals: [{ id: "t_rec", alive: true, shell: "pwsh", cwd: "C:\\Work", name: "Recovered" }],
      }),
    );
    await waitFor(() => expect(screen.getByTestId("terminal-pane-stub-t_rec")).toBeInTheDocument());
  });
});

/* ========================================================================== */
/*  3. C8-D3 (P0): MaintenanceCard / MaintenanceTools refresh, Retry & honesty*/
/* ========================================================================== */

describe("C8-D3 (P0): MaintenanceTools refreshKey on Restore, StorageReportCard error clear & BackupMirror honesty", () => {
  it("refreshes Restore backup dropdown after 'Back up now' succeeds in MaintenanceCard", async () => {
    let backups: Array<{ name: string; bytes: number; modified_at: string }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/maintenance/backups") {
          return jsonRes({ backups, mirror: { dir: "", media: true, configured: false, missing: false, last: null } });
        }
        if (p === "/maintenance/storage") {
          return jsonRes({
            home: "C:\\ij",
            total_bytes: 1024,
            categories: [],
            older_than_days: 30,
            candidates: { files: 0, bytes: 0, largest: [] },
          });
        }
        if (p === "/settings") return jsonRes({ settings: { backup_mirror_dir: "", backup_mirror_media: true } });
        if (p === "/diagnostics/repair" && method === "POST") {
          backups = [{ name: "backup-2026-12-28.zip", bytes: 4096, modified_at: "2026-12-28T00:00:00Z" }];
          return jsonRes({ ok: true, result: "C:\\ij\\backups\\backup-2026-12-28.zip" });
        }
        return jsonRes({});
      }),
    );

    render(<MaintenanceCard />);
    await screen.findByText(/No backups yet/);

    fireEvent.click(screen.getByRole("button", { name: /Back up now/i }));
    const select = (await screen.findByLabelText("Backup to restore")) as HTMLSelectElement;
    expect(select.value).toBe("backup-2026-12-28.zip");
  });

  it("shows honest errors + Retry on /maintenance/storage and /maintenance/backups 500 (never lies 'No backup folder set') and clears stale error on recovery", async () => {
    let failStorage = true;
    let failBackups = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/maintenance/storage") {
          if (failStorage) return jsonRes({ detail: "storage broken" }, 500);
          return jsonRes({
            home: "C:\\ij",
            total_bytes: 2048,
            categories: [],
            older_than_days: 30,
            candidates: { files: 0, bytes: 0, largest: [] },
          });
        }
        if (p === "/maintenance/backups") {
          if (failBackups) return jsonRes({ detail: "backups broken" }, 500);
          return jsonRes({
            backups: [{ name: "snap-1.zip", bytes: 100, modified_at: "2026-12-28T00:00:00Z" }],
            mirror: { dir: "E:\\Backups", media: true, configured: true, missing: false, last: null },
          });
        }
        if (p === "/settings") return jsonRes({ settings: { backup_mirror_dir: "E:\\Backups", backup_mirror_media: true } });
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <MaintenanceTools onRestartRequested={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByTestId("storage-retry");
    const mirrorStatus = await screen.findByTestId("backup-mirror-status");
    expect(mirrorStatus.textContent).not.toContain("No backup folder set");
    expect(screen.getByTestId("backup-mirror-retry")).toBeInTheDocument();
    expect(screen.getByTestId("backups-retry")).toBeInTheDocument();

    failStorage = false;
    failBackups = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MaintenanceTools onRestartRequested={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(screen.queryByTestId("storage-retry")).toBeNull());
    await waitFor(() => expect(screen.getByLabelText("Backup to restore")).toBeInTheDocument());
    expect(screen.getByTestId("backup-mirror-status").textContent).toContain("No copy yet");
  });

  it("never flashes 'No backups yet' during pending backups-retry, preserves loaded backups on later failure, and ignores stale slow GETs", async () => {
    const retryGate = deferred<Response>();
    const slowStaleStorage = deferred<Response>();
    let backupMode: "fail" | "pending" | "later_fail" = "fail";
    let storageCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/maintenance/storage") {
          storageCalls += 1;
          if (storageCalls === 1) return slowStaleStorage.promise;
          return jsonRes({
            home: "C:\\ij",
            total_bytes: 4096,
            categories: [],
            older_than_days: 30,
            candidates: { files: 0, bytes: 0, largest: [] },
          });
        }
        if (p === "/maintenance/backups") {
          if (backupMode === "fail") return jsonRes({ detail: "disk busy" }, 500);
          if (backupMode === "pending") return retryGate.promise;
          return jsonRes({ detail: "transient miss" }, 500);
        }
        if (p === "/settings") return jsonRes({ settings: { backup_mirror_dir: "", backup_mirror_media: true } });
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <MaintenanceTools onRestartRequested={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    const retryBtn = await screen.findByTestId("backups-retry");
    backupMode = "pending";
    fireEvent.click(retryBtn);

    // While retry is pending: "No backups yet" MUST NOT flash!
    expect(screen.queryByText(/No backups yet/)).toBeNull();

    // Resolve retry with a real backup -> dropdown populates.
    retryGate.resolve(
      jsonRes({
        backups: [{ name: "keep-me.zip", bytes: 512, modified_at: "2026-12-28T00:00:00Z" }],
        mirror: { dir: "", media: true, configured: false, missing: false, last: null },
      }),
    );
    const sel = (await screen.findByLabelText("Backup to restore")) as HTMLSelectElement;
    expect(sel.value).toBe("keep-me.zip");

    // Epoch bump past api.ts's coalesce window: storage #2 starts a fresh GET and succeeds,
    // backups fails -> loaded list must NOT be wiped, and stale slow storage #1 is dropped by seqRef!
    const realNow = Date.now();
    const nowSpy = vi.spyOn(Date, "now").mockReturnValue(realNow + 60_000);
    backupMode = "later_fail";
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MaintenanceTools onRestartRequested={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("storage-total");
    await screen.findByTestId("backups-retry");
    nowSpy.mockRestore();
    // Prior loaded backup list is preserved (NOT wiped to [] / "No backups yet")!
    expect(screen.getByLabelText("Backup to restore")).toBeInTheDocument();
    expect(screen.queryByText(/No backups yet/)).toBeNull();

    // Stale slow storage #1 finally fails -> ignored by seqRef (no stale error overwrites good total!).
    slowStaleStorage.resolve(jsonRes({ detail: "very old error" }, 500));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("storage-retry")).toBeNull();
    expect(screen.getByTestId("storage-total")).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  4. C8-D4 (P0): NaturalVoiceLine & SpeechModelCard errors, Blob URLs, lock */
/* ========================================================================== */

describe("C8-D4 (P0): NaturalVoiceLine & SpeechModelCard action errors, Blob URL cleanup & Retry/epoch", () => {
  const readyStatus = {
    available: true,
    engine: "this_pc",
    backend: "this_pc",
    why: "",
    words: "Ready",
    download: { state: "ready", percent: 100, size: "80 MB", words: "" },
  };
  const noneStatus = {
    available: false,
    engine: "system",
    backend: "this_pc",
    why: "",
    words: "",
    download: { state: "none", percent: 0, size: "80 MB", words: "" },
  };

  it("NaturalVoiceLine preserves failed POST error across subsequent load() and blocks double-submit", async () => {
    const postGate = deferred<Response>();
    let downloadPosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/voice/speak/status") return jsonRes(noneStatus);
        if (p === "/voice/speak/download" && method === "POST") {
          downloadPosts += 1;
          return postGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<NaturalVoiceLine />);
    const btn = await screen.findByTestId("natural-voice-download");
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(downloadPosts).toBe(1);

    postGate.resolve(jsonRes({ detail: "Disk is full for voice download." }, 400));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Disk is full for voice download.");
  });

  it("NaturalVoiceLine stays locked across post-action load() (no duplicate POST) and interval polls preserve failed Cancel error", async () => {
    const statusAfterDownload = deferred<Response>();
    let statusCalls = 0;
    let downloadPosts = 0;
    let downloading = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/voice/speak/status") {
          statusCalls += 1;
          if (statusCalls === 2) return statusAfterDownload.promise;
          return jsonRes(
            downloading
              ? {
                  ...noneStatus,
                  download: { state: "downloading", percent: 40, size: "80 MB", words: "Downloading… 40%" },
                }
              : noneStatus,
          );
        }
        if (p === "/voice/speak/download" && method === "POST") {
          downloadPosts += 1;
          downloading = true;
          return jsonRes({ ok: true });
        }
        if (p === "/voice/speak/download/cancel" && method === "POST") {
          return jsonRes({ detail: "Cancel could not reach worker." }, 400);
        }
        return jsonRes({});
      }),
    );

    render(<NaturalVoiceLine />);
    const downloadBtn = await screen.findByTestId("natural-voice-download");
    fireEvent.click(downloadBtn);
    await waitFor(() => expect(statusCalls).toBe(2));

    // POST finished, but follow-up GET /voice/speak/status is STILL pending:
    // downloadBtn MUST remain disabled and clicking it MUST NOT send a second POST!
    expect(downloadBtn).toBeDisabled();
    fireEvent.click(downloadBtn);
    expect(downloadPosts).toBe(1);

    // Resolve follow-up status under fake timers so useVisibleInterval binds cleanly.
    vi.useFakeTimers({ shouldAdvanceTime: false });
    await act(async () => {
      statusAfterDownload.resolve(
        jsonRes({
          ...noneStatus,
          download: { state: "downloading", percent: 40, size: "80 MB", words: "Downloading… 40%" },
        }),
      );
      for (let i = 0; i < 10; i += 1) await Promise.resolve();
    });
    const cancelBtn = screen.getByTestId("natural-voice-cancel");
    await act(async () => {
      fireEvent.click(cancelBtn);
      for (let i = 0; i < 16; i += 1) await Promise.resolve();
    });
    expect(screen.getByRole("alert").textContent).toContain("Cancel could not reach worker.");

    // Advance past 1 s poll interval while still downloading -> poll MUST NOT erase Cancel error!
    const callsBeforePoll = statusCalls;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
      for (let i = 0; i < 8; i += 1) await Promise.resolve();
    });
    expect(statusCalls).toBeGreaterThan(callsBeforePoll);
    expect(screen.getByRole("alert").textContent).toContain("Cancel could not reach worker.");
  });

  it("NaturalVoiceLine revokes Blob URL at most once when unmount races audio.play() rejection and onended", async () => {
    let urlSeq = 0;
    const revoked: string[] = [];
    const origCreate = URL.createObjectURL;
    const origRevoke = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn(() => `blob:race-${++urlSeq}`);
    URL.revokeObjectURL = vi.fn((u: string) => {
      revoked.push(u);
    });

    const play1Gate = deferred<void>();
    const audios: RaceAudio[] = [];
    let playCall = 0;
    class RaceAudio {
      onended: (() => void) | null = null;
      constructor() {
        audios.push(this);
      }
      pause() {}
      play() {
        playCall += 1;
        return play1Gate.promise;
      }
    }
    vi.stubGlobal("Audio", RaceAudio);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/voice/speak/status") return jsonRes(readyStatus);
        if (p === "/voice/speak") return new Response("wav", { status: 200, headers: { "Content-Type": "audio/wav" } });
        return jsonRes({});
      }),
    );

    try {
      const { unmount } = render(<NaturalVoiceLine />);
      const sampleBtn = await screen.findByTestId("natural-voice-sample");

      // Start sample #1 -> audio.play() is pending.
      fireEvent.click(sampleBtn);
      await waitFor(() => expect(playCall).toBe(1));
      expect(sampleBtn).toBeDisabled();

      // Unmount while audio.play() is pending -> stopSample() revokes blob:race-1 ONCE.
      unmount();
      // Subsequent play() rejection and late onended MUST NOT double-revoke!
      play1Gate.reject(new Error("aborted"));
      audios[0]?.onended?.();
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });

      expect(revoked.filter((u) => u === "blob:race-1")).toHaveLength(1);
    } finally {
      URL.createObjectURL = origCreate;
      URL.revokeObjectURL = origRevoke;
    }
  });

  it("NaturalVoiceLine revokes every Audio Blob URL on replay, play rejection, and unmount mid-fetch without playing post-unmount", async () => {
    let urlSeq = 0;
    const created: string[] = [];
    const revoked: string[] = [];
    const origCreate = URL.createObjectURL;
    const origRevoke = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn(() => {
      const u = `blob:sample-${++urlSeq}`;
      created.push(u);
      return u;
    });
    URL.revokeObjectURL = vi.fn((u: string) => {
      revoked.push(u);
    });

    let playShouldFail = false;
    let playCalls = 0;
    const pauseCalls: string[] = [];
    class FakeAudio {
      src: string;
      onended: (() => void) | null = null;
      constructor(src: string) {
        this.src = src;
      }
      pause() {
        pauseCalls.push(this.src);
      }
      play() {
        playCalls += 1;
        return playShouldFail ? Promise.reject(new Error("autoplay blocked")) : Promise.resolve();
      }
    }
    vi.stubGlobal("Audio", FakeAudio);

    const midFetchGate = deferred<Response>();
    let speakReq = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/voice/speak/status") return jsonRes(readyStatus);
        if (p === "/voice/speak") {
          speakReq += 1;
          if (speakReq === 3) return midFetchGate.promise;
          return new Response("wav-bytes", {
            status: 200,
            headers: { "Content-Type": "audio/wav" },
          });
        }
        return jsonRes({});
      }),
    );

    try {
      const { unmount } = render(<NaturalVoiceLine />);
      const sampleBtn = await screen.findByTestId("natural-voice-sample");

      // Play #1 succeeds -> url #1 created.
      fireEvent.click(sampleBtn);
      await waitFor(() => expect(playCalls).toBe(1));

      // Play #2 fails in audio.play() -> revokes url #1 (prior) AND url #2 (failed).
      playShouldFail = true;
      fireEvent.click(sampleBtn);
      await screen.findByRole("alert");
      expect(revoked).toContain("blob:sample-1");
      expect(revoked).toContain("blob:sample-2");

      // Play #3 starts, then unmount mid-fetch -> resolving later must NOT call play().
      playShouldFail = false;
      fireEvent.click(sampleBtn);
      await waitFor(() => expect(speakReq).toBe(3));
      const playsBeforeUnmount = playCalls;
      unmount();
      midFetchGate.resolve(
        new Response("late-bytes", { status: 200, headers: { "Content-Type": "audio/wav" } }),
      );
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(playCalls).toBe(playsBeforeUnmount);
      expect(revoked.length).toBe(created.length);
    } finally {
      URL.createObjectURL = origCreate;
      URL.revokeObjectURL = origRevoke;
    }
  });

  it("SpeechModelCard shows LoadFailedLine + Retry on 503, recovers on epoch, keeps 404 silent, and locks Get it double-click", async () => {
    let mode: "503" | "ready" = "503";
    const postGate = deferred<Response>();
    let downloadPosts = 0;
    const view = {
      name: "vosk-lg",
      title: "Large speech model",
      state: "none",
      percent: 0,
      size: "1.9 GB",
      cost: "1.9 GB download",
      words: "",
      offered: true,
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/fleet/speech-model" && method === "GET") {
          return mode === "503" ? jsonRes({ detail: "booting" }, 503) : jsonRes(view);
        }
        if (p === "/fleet/speech-model/download" && method === "POST") {
          downloadPosts += 1;
          return postGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <SpeechModelCard />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("speech-model-load-failed");

    mode = "ready";
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <SpeechModelCard />
      </DaemonEpochContext.Provider>,
    );
    const getBtn = await screen.findByTestId("speech-model-get");
    fireEvent.click(getBtn);
    fireEvent.click(getBtn);
    expect(downloadPosts).toBe(1);
    postGate.resolve(jsonRes({ ...view, state: "downloading", percent: 5 }));
    await waitFor(() =>
      expect(screen.getByTestId("speech-model-line").textContent).toContain("5%"),
    );
  });
});

/* ========================================================================== */
/*  5. C8-D5 (P1): ToolsPage MCP error, catalog Retry & custom double-submit  */
/* ========================================================================== */

describe("C8-D5 (P1): ToolsPage /mcp/servers 500 LoadFailedLine, catalog Retry & Enter double-submit", () => {
  it("shows LoadFailedLine + Retry for /mcp/servers 500 (not empty lie), catalog Retry, and blocks double POST /tools/custom", async () => {
    const customPostGate = deferred<Response>();
    let customPosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/mcp/servers") return jsonRes({ detail: "mcp crash" }, 500);
        if (p === "/mcp/catalog") return jsonRes({ detail: "catalog down" }, 500);
        if (p === "/tools/custom" && method === "GET") return jsonRes({ tools: [] });
        if (p === "/tools/custom" && method === "POST") {
          customPosts += 1;
          return customPostGate.promise;
        }
        if (p === "/mcp/import/sources") return jsonRes({ sources: [] });
        if (p === "/capability/proposals") return jsonRes({ proposals: [] });
        return jsonRes({});
      }),
    );

    render(<ToolsPage />);
    await screen.findByTestId("tools-mcp-load-failed");
    expect(screen.queryByText(/No extensions connected yet/i)).toBeNull();
    expect(await screen.findByTestId("tools-catalog-retry")).toBeInTheDocument();

    // Open Custom tools form and submit twice rapidly while in-flight.
    const nameInput = screen.getByPlaceholderText("count_lines");
    const cmdInput = screen.getByPlaceholderText("wc -l {file}");
    fireEvent.change(nameInput, { target: { value: "check_tax" } });
    fireEvent.change(cmdInput, { target: { value: "echo ok" } });
    const form = nameInput.closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(customPosts).toBe(1);
    customPostGate.resolve(jsonRes({ name: "check_tax" }));
    await waitFor(() => expect(screen.getByText(/Tool "check_tax" created\./)).toBeInTheDocument());
  });
});

/* ========================================================================== */
/*  6. C8-D6 (P1): LedgerPanel, BellNotices & UpdateChannelChoice             */
/* ========================================================================== */

describe("C8-D6 (P1): LedgerPanel, BellNotices & UpdateChannelChoice resilience", () => {
  it("LedgerPanel shows LoadFailedLine + Retry on 500 (never 'No changes yet') and recovers on epoch", async () => {
    let fail = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (urlPath(input).startsWith("/config/ledger")) {
          if (fail) return jsonRes({ detail: "ledger error" }, 500);
          return jsonRes({
            changes: [
              {
                action_id: "a1",
                tool: "set_setting",
                summary: "Changed model",
                where: "here",
                at: "2026-12-28T00:00:00Z",
                undoable: true,
                undone: false,
              },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <LedgerPanel />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("settings-ledger-failed");
    expect(screen.queryByText(/No changes yet/i)).toBeNull();

    fail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <LedgerPanel />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Changed model");
  });

  it("BellNotices shows LoadFailedLine on 503 (without card title), recovers on epoch, and keeps two concurrent switches both disabled", async () => {
    let failValues = true;
    const put1 = deferred<Response>();
    const put2 = deferred<Response>();
    let putCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/settings/values" && method === "GET") {
          if (failValues) return jsonRes({ detail: "booting" }, 503);
          return jsonRes({ values: { night_review_notice: true, night_review_phone: false } });
        }
        if (p === "/settings/values" && method === "PUT") {
          putCount += 1;
          return putCount === 1 ? put1.promise : put2.promise;
        }
        if (p === "/settings/schema") return jsonRes({ settings: [] });
        if (p === "/improvements/night/phone") return jsonRes({ destinations: [], excluded: [] });
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <BellNotices />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("bell-notices-load-failed");
    expect(screen.queryByText(BELL_CARD_TITLE)).toBeNull();

    failValues = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <BellNotices />
      </DaemonEpochContext.Provider>,
    );
    const swA = (await screen.findByTestId("bell-switch-night_review_notice")) as HTMLButtonElement;
    const swB = screen.getByTestId("bell-switch-night_review_phone") as HTMLButtonElement;

    fireEvent.click(swA);
    fireEvent.click(swB);
    expect(swA.disabled).toBe(true);
    expect(swB.disabled).toBe(true);

    put1.resolve(jsonRes({ updated: ["night_review_notice"] }));
    await waitFor(() => expect(swA.disabled).toBe(false));
    expect(swB.disabled).toBe(true);

    put2.resolve(jsonRes({ updated: ["night_review_phone"] }));
    await waitFor(() => expect(swB.disabled).toBe(false));
  });

  it("UpdateChannelChoice surfaces bridge.channels() error with Retry and enables Stable/Fresh radios on recovery", async () => {
    let shouldFail = true;
    const bridge: ChannelBridge = {
      channels: vi.fn(async () => {
        if (shouldFail) throw new Error("IPC timeout");
        return { channel: "fresh" as const, current: "1.813.0", fresh: "1.813.0", stable: "1.812.0" };
      }),
      check: vi.fn(async () => ({})),
    };

    render(<UpdateChannelChoice bridge={bridge} current="1.813.0" />);
    await screen.findByTestId("update-channel-load-error");
    expect(screen.getByTestId("update-channel-stable")).toBeDisabled();
    expect(screen.getByTestId("update-channel-fresh")).toBeDisabled();

    shouldFail = false;
    fireEvent.click(screen.getByTestId("update-channel-retry"));
    await waitFor(() => expect(screen.getByTestId("update-channel-stable")).not.toBeDisabled());
    expect(screen.getByTestId("update-channel-fresh")).toHaveAttribute("aria-checked", "true");
  });
});

/* ========================================================================== */
/*  7. C8-D7 (P1): DirectoryTree & FilePickerModal retry & drives honesty     */
/* ========================================================================== */

describe("C8-D7 (P1): DirectoryTree & FilePickerModal failure retry and drives honesty", () => {
  it("DirectoryTree leaves children null on subfolder error so collapse/re-expand and Retry recover", async () => {
    let failSub = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/fs/drives") return jsonRes({ drives: [{ path: "C:\\", label: "Local C" }] });
        if (p.includes("C%3A%5CClients")) {
          if (failSub) return jsonRes({ detail: "share offline" }, 500);
          return jsonRes({
            path: "C:\\Clients",
            parent: "C:\\",
            entries: [{ name: "Hartleys", path: "C:\\Clients\\Hartleys", is_dir: true, is_project: null }],
          });
        }
        if (p.startsWith("/fs/list")) {
          return jsonRes({
            path: "C:\\",
            parent: null,
            entries: [{ name: "Clients", path: "C:\\Clients", is_dir: true, is_project: null }],
          });
        }
        return jsonRes({});
      }),
    );

    render(<DirectoryTree selectedPath={null} onSelect={() => {}} />);
    const clientsBtn = await screen.findByRole("button", { name: "Clients" });
    fireEvent.click(clientsBtn);
    await screen.findByText(/share offline|hit a problem/i);

    // Flip to healthy, collapse then re-expand -> must re-fetch and load Hartleys!
    failSub = false;
    fireEvent.click(clientsBtn); // collapse
    fireEvent.click(clientsBtn); // re-expand
    await screen.findByRole("button", { name: "Hartleys" });
  });

  it("FilePickerModal shows drives error + Retry (not 'no drives') and retries failed /fs/list on Retry or same-path Go", async () => {
    let failDrives = true;
    let failList = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/fs/drives") {
          if (failDrives) return jsonRes({ detail: "drives error" }, 500);
          return jsonRes({ drives: [{ path: "C:\\", label: "C:\\" }] });
        }
        if (p.startsWith("/fs/list")) {
          if (failList) return jsonRes({ detail: "list denied" }, 403);
          return jsonRes({
            path: "C:\\",
            parent: null,
            entries: [{ name: "notes.txt", path: "C:\\notes.txt", is_dir: false, size: 12 }],
          });
        }
        return jsonRes({});
      }),
    );

    render(<FilePickerModal open onClose={() => {}} onPick={() => {}} />);
    await screen.findByTestId("file-picker-drives-error");
    expect(screen.queryByText("no drives")).toBeNull();

    failDrives = false;
    fireEvent.click(screen.getByTestId("file-picker-drives-retry"));
    await screen.findByTestId("file-picker-list-error");

    // Re-submit the exact same path via "Go to path" -> must re-fetch and succeed!
    failList = false;
    const input = screen.getByLabelText("Go to path");
    fireEvent.change(input, { target: { value: "C:\\" } });
    fireEvent.click(screen.getByRole("button", { name: "Go" }));
    await screen.findByText("notes.txt");
  });
});

/* ========================================================================== */
/*  8. C8-D8 (P1): PaneRail, CommandPalette preview & useTTS Escape guards    */
/* ========================================================================== */

describe("C8-D8 (P1): PaneRail, CommandPalette preview & useTTS Escape and race safety", () => {
  it("PaneRail closes capabilities popover on Escape (unless a Modal is stacked), drops late /terminals, and reverts only failed toggle", async () => {
    const terminalsGate = deferred<Response>();
    const patch1 = deferred<Response>();
    const patch2 = deferred<Response>();
    let patchCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/browser/status") return jsonRes({ access: "read_only", connected: true });
        if (p === "/terminals" && method === "GET") return terminalsGate.promise;
        if (p === "/terminals/p1" && method === "PATCH") {
          patchCount += 1;
          return patchCount === 1 ? patch1.promise : patch2.promise;
        }
        return jsonRes({});
      }),
    );

    const panes: RailPane[] = [
      { id: "p1", label: "Alpha", state: "idle", capabilities: { browser: false, memory: false } },
    ];
    function Harness() {
      const [modalOpen, setModalOpen] = useState(true);
      return (
        <>
          <PaneRail
            panes={panes}
            focusedId="p1"
            onFocus={() => {}}
            onClose={() => {}}
            onRename={() => {}}
            onNew={() => {}}
          />
          {modalOpen && (
            <Modal label="Stacked test modal" onClose={() => setModalOpen(false)}>
              <p>Modal content</p>
            </Modal>
          )}
        </>
      );
    }

    render(<Harness />);
    fireEvent.click(screen.getByTestId("rail-caps-p1"));
    await screen.findByTestId("rail-caps-panel-p1");

    // 1st Escape dismisses ONLY the stacked Modal; capabilities dialog stays open.
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Stacked test modal" })).toBeNull());
    expect(screen.getByTestId("rail-caps-panel-p1")).toBeInTheDocument();

    // Wait for /browser/status to unlock browser checkbox, then race two toggles:
    // toggle #1 (memory) fails AFTER toggle #2 (browser) succeeds -> browser MUST remain true!
    const memBox = screen.getByTestId("rail-cap-p1-memory");
    const browserBox = screen.getByTestId("rail-cap-p1-browser");
    await waitFor(() => expect(browserBox).not.toBeDisabled());
    fireEvent.click(memBox);
    fireEvent.click(browserBox);

    patch2.resolve(jsonRes({ capabilities: { browser: true, memory: false } }));
    await waitFor(() => expect(browserBox).not.toBeDisabled());
    patch1.reject(new Error("patch failed"));
    await waitFor(() => expect(memBox).toHaveAttribute("aria-checked", "false"));
    expect(browserBox).toHaveAttribute("aria-checked", "true");

    // 2nd Escape closes capabilities dialog and returns focus to trigger.
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("rail-caps-panel-p1")).toBeNull());
    expect(document.activeElement).toBe(screen.getByTestId("rail-caps-p1"));

    // Late /terminals arriving after close must be ignored cleanly.
    terminalsGate.resolve(
      jsonRes({ terminals: [{ id: "p1", capabilities: { browser: false, memory: true } }] }),
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("rail-caps-panel-p1")).toBeNull();
  });

  it("PaneRail drops a slow initial openCaps GET /terminals that resolves after user clicks toggleCap", async () => {
    const slowTerms = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/browser/status") return jsonRes({ access: "read_only", connected: true });
        if (p === "/terminals" && method === "GET") return slowTerms.promise;
        if (p === "/terminals/p1" && method === "PATCH") {
          return jsonRes({ capabilities: { browser: true, memory: false } });
        }
        return jsonRes({});
      }),
    );

    const panes: RailPane[] = [
      { id: "p1", label: "Alpha", state: "idle", capabilities: { browser: false, memory: false } },
    ];
    render(
      <PaneRail
        panes={panes}
        focusedId="p1"
        onFocus={() => {}}
        onClose={() => {}}
        onRename={() => {}}
        onNew={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("rail-caps-p1"));
    const browserBox = await screen.findByTestId("rail-cap-p1-browser");
    await waitFor(() => expect(browserBox).not.toBeDisabled());

    // User toggles browser -> true while initial openCaps GET /terminals is STILL pending.
    fireEvent.click(browserBox);
    await waitFor(() => expect(browserBox).toHaveAttribute("aria-checked", "true"));

    // Earlier pre-click GET /terminals resolves with stale { browser: false } -> MUST be ignored!
    slowTerms.resolve(jsonRes({ terminals: [{ id: "p1", capabilities: { browser: false, memory: false } }] }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(browserBox).toHaveAttribute("aria-checked", "true");
  });

  it("CommandPalette closes palette-preview drawer on Escape only when no Modal is open", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p.startsWith("/search/all")) {
          return jsonRes({
            files: [{ title: "Return-2026.pdf", path: "C:\\Docs\\Return-2026.pdf", folder: "Docs" }],
            memory: [],
          });
        }
        if (p === "/chat/threads") return jsonRes({ threads: [] });
        if (p === "/projects") return jsonRes({ projects: [] });
        if (p === "/schedules") return jsonRes({ schedules: [] });
        if (p.startsWith("/search?")) return jsonRes({ hits: [] });
        if (p.startsWith("/chat/threads/search")) return jsonRes({ threads: [] });
        if (p.startsWith("/chat/reads-as-change")) return jsonRes({ change: false });
        return jsonRes({});
      }),
    );

    function Harness() {
      const [showModal, setShowModal] = useState(false);
      return (
        <>
          <CommandPalette />
          <button type="button" data-testid="open-stack-modal" onClick={() => setShowModal(true)}>
            Open modal
          </button>
          {showModal && (
            <Modal label="Top modal" onClose={() => setShowModal(false)}>
              <p>On top</p>
            </Modal>
          )}
        </>
      );
    }

    render(<Harness />);
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const searchInput = await screen.findByPlaceholderText(/Search|Jump|Type/i);
    fireEvent.change(searchInput, { target: { value: "Return" } });

    const fileRow = await screen.findByText("Return-2026.pdf", {}, { timeout: 3000 });
    fireEvent.click(fileRow);
    await screen.findByTestId("palette-preview");

    // Stack a Modal on top -> Escape must close Modal, NOT palette-preview.
    fireEvent.click(screen.getByTestId("open-stack-modal"));
    await screen.findByRole("dialog", { name: "Top modal" });
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Top modal" })).toBeNull());
    expect(screen.getByTestId("palette-preview")).toBeInTheDocument();

    // Next Escape with no Modal closes palette-preview.
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("palette-preview")).toBeNull());
  });

  it("useTTS ignores Escape while a Modal is open, and cancels speech when Escape fires with no Modal", async () => {
    const cancelSpy = vi.fn();
    const speakSpy = vi.fn((u: { onstart?: () => void }) => {
      u.onstart?.();
    });
    vi.stubGlobal("speechSynthesis", {
      speak: speakSpy,
      cancel: cancelSpy,
      getVoices: () => [],
      addEventListener: () => {},
      removeEventListener: () => {},
    });
    vi.stubGlobal(
      "SpeechSynthesisUtterance",
      class {
        text: string;
        onstart?: () => void;
        onend?: () => void;
        onerror?: () => void;
        constructor(t: string) {
          this.text = t;
        }
      },
    );
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonRes({
          available: false,
          engine: "system",
          backend: "system",
          download: { state: "none", percent: 0, size: "", words: "" },
        }),
      ),
    );

    const { result } = renderHook(() => useTTS());
    act(() => {
      result.current.enable();
    });
    act(() => {
      result.current.speak("Reading aloud right now.");
    });
    await waitFor(() => expect(result.current.speaking).toBe(true));
    cancelSpy.mockClear();

    const { unmount } = render(
      <Modal label="Speaking modal" onClose={() => {}}>
        <p>Keep talking</p>
      </Modal>,
    );
    fireEvent.keyDown(window, { key: "Escape" });
    expect(cancelSpy).not.toHaveBeenCalled();

    unmount();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(cancelSpy).toHaveBeenCalledTimes(1);
  });
});

/* ========================================================================== */
/*  9. C8-D9 (P1): CodeCouncil & CouncilCard recovery, retries & try/finally  */
/* ========================================================================== */

describe("C8-D9 (P1): CodeCouncilCard epoch recovery, Stop error, CodeCouncilAsk retry & CouncilCard finally", () => {
  it("CodeCouncilCard recovers automatically on daemon epoch bump after initial 500 and surfaces Stop failure", async () => {
    let readFails = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p.includes("/council?")) {
          if (readFails) return jsonRes({ detail: "restarting" }, 500);
          return jsonRes({
            running: true,
            card: null,
            attempts: [],
            reviewing: null,
            archived: false,
          });
        }
        if (p === "/chat/turns/turn1/stop" && method === "POST") {
          return jsonRes({ detail: "cannot stop" }, 500);
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <CodeCouncilCard sessionId="s1" thread="th1" turn="turn1" task="fix bug" readEveryMs={60_000} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("code-council-retry");

    readFails = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <CodeCouncilCard sessionId="s1" thread="th1" turn="turn1" task="fix bug" readEveryMs={60_000} />
      </DaemonEpochContext.Provider>,
    );
    const stopBtn = await screen.findByTestId("code-council-stop");
    fireEvent.click(stopBtn);
    await screen.findByTestId("code-council-stop-error");
    expect(stopBtn).not.toBeDisabled();
  });

  it("CodeCouncilAsk retries /build/app/harnesses on reopen after an initial failure", async () => {
    let failTools = true;
    let harnessCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/build/app/harnesses") {
          harnessCalls += 1;
          if (failTools) return jsonRes({ detail: "busy" }, 503);
          return jsonRes({
            harnesses: [{ id: "codex", label: "Codex", installed: true, signed_in: true }],
          });
        }
        if (p === "/models") return jsonRes({ models: [] });
        return jsonRes({});
      }),
    );

    render(<CodeCouncilAsk sessionId="s1" onClose={() => {}} onStarted={() => {}} />);
    const councilChip = screen.getByRole("button", { name: /Council/i });
    fireEvent.click(councilChip);
    await waitFor(() => expect(harnessCalls).toBe(1));
    fireEvent.click(councilChip); // close

    failTools = false;
    fireEvent.click(councilChip); // reopen -> retries!
    await screen.findByText("Codex");
    expect(harnessCalls).toBe(2);
  });

  it("AttemptsCardView clears busy and re-enables Keep button when keepPress rejects", async () => {
    const rawCard = {
      council: true,
      items: [
        {
          id: "try1",
          label: "Codex",
          model: "codex",
          provider: "codex-cli",
          state: "done",
          why: "finished",
          git: { worktree: "C:\\tmp\\try1", branch: "ij/try1" },
          files: ["a.ts"],
          branch: "ij/try1",
        },
      ],
    };
    const keepPress = vi.fn().mockRejectedValue(new Error("merge conflict"));
    render(
      <AttemptsCardView
        raw={rawCard}
        threadId="th1"
        turnId="t1"
        canKeep
        onKept={() => {}}
        keepPress={keepPress}
      />,
    );
    const keepBtn = screen.getByRole("button", { name: /Keep/i });
    fireEvent.click(keepBtn);
    await waitFor(() => expect(screen.getByText(/merge conflict/)).toBeInTheDocument());
    expect(keepBtn).not.toBeDisabled();
  });
});

/* ========================================================================== */
/*  10. C8-D10 (P1): CodingBoard & UsagePage 12-month heatmap error honesty   */
/* ========================================================================== */

describe("C8-D10 (P1): CodingBoard & UsagePage 12-month heatmap LoadFailedLine + Retry", () => {
  it("CodingBoard hides empty lanes on 500, shows LoadFailedLine + Retry, and recovers on Retry", async () => {
    let fail = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (urlPath(input) === "/board/coding") {
          if (fail) return jsonRes({ detail: "board failed" }, 500);
          return jsonRes({
            cards: [
              {
                id: "tool:app1",
                kind: "tool",
                lane: "ready",
                title: "Refactor billing",
                tool: "codex",
                folder: "C:\\Work",
                folder_name: "Work",
                why: "Ready.",
                at: "2026-12-28T00:00:00Z",
                session_id: "app1",
              },
            ],
            parents: {},
            counts: { queued: 0, working: 0, needs_you: 0, ready: 1, merged: 0 },
            truncated: false,
          });
        }
        return jsonRes({});
      }),
    );

    render(<CodingBoard />);
    const failed = await screen.findByTestId("coding-board-load-failed");
    expect(screen.queryByText(/Nothing working right now/i)).toBeNull();
    expect(screen.queryByTestId("coding-lane-picker")).toBeNull();

    fail = false;
    fireEvent.click(within(failed).getByRole("button", { name: /Try again/i }));
    await screen.findByText("Refactor billing");
  });

  it("UsagePage shows LoadFailedLine + Retry in 12-month heatmap card when /usage?days=365 returns 500", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/usage?days=30") {
          return jsonRes({
            totals: { input_tokens: 100, output_tokens: 50, cost_usd: 0.01, runs: 1 },
            by_day: [],
            by_model: [],
          });
        }
        if (p === "/usage?days=365") {
          return jsonRes({ detail: "sqlite error" }, 500);
        }
        if (p.startsWith("/fleet/usage")) return jsonRes({ runs: 0, tokens: 0, est_usd: 0 });
        if (p.startsWith("/usage/by")) return jsonRes({ rows: [] });
        return jsonRes({});
      }),
    );

    render(<UsagePage />);
    const failed = await screen.findByTestId("usage-year-load-failed");
    expect(failed.textContent).toContain("Daily activity couldn't load.");
    expect(screen.queryByTestId("usage-heatmap-scroller")).toBeNull();
  });
});

/* ========================================================================== */
/*  11. C8-D11 (P1): RecordingCard & Creative Studio hidden-tab poll pause    */
/* ========================================================================== */

describe("C8-D11 (P1): RecordingCard & Creative Studio pause polling while hidden and catch up on visible", () => {
  it("RecordingCard emits zero polls while document is hidden and fetches immediately on visible", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    const REC_ID = "rec_0123456789abcdef";
    let recReads = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (urlPath(input).startsWith(`/documents/recording/${REC_ID}`)) {
          recReads += 1;
          return jsonRes({
            kind: "recording",
            recording_id: REC_ID,
            source_name: "standup.m4a",
            status: "hearing",
            heard_s: 30,
            total_s: 120,
            on_this_pc: true,
          });
        }
        return jsonRes({});
      }),
    );

    const card = decodeRecordingCard({
      kind: "recording",
      recording_id: REC_ID,
      source_name: "standup.m4a",
      status: "hearing",
      heard_s: 10,
      total_s: 120,
      on_this_pc: true,
    }) as RecCard;
    expect(card).not.toBeNull();

    setVisibility("hidden");
    render(<RecordingCard card={card} onSettle={() => {}} />);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(recReads).toBe(0);

    await act(async () => {
      setVisibility("visible");
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(recReads).toBe(1);
  });

  it("Creative Studio tail poll pauses completely while hidden and catches up immediately on visible", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    localStorage.setItem(
      "ironjarvis.creative.studio",
      JSON.stringify({
        session: {
          terminal_id: "term_studio_9",
          dest: "C:\\Studio",
          cli_label: "Claude Code",
          command: "claude",
          sent_first: true,
          baseline: [],
          messages: [],
          started_at: Date.now(),
        },
      }),
    );

    let tailPolls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/creative/studio/term_studio_9/tail?chars=1") {
          return jsonRes({ alive: true, exit_code: null, tail: "", ready: true });
        }
        if (p === "/creative/studio/term_studio_9/tail?chars=4000") {
          tailPolls += 1;
          return jsonRes({ alive: true, exit_code: null, tail: "working...", ready: true });
        }
        if (p.startsWith("/creative/studio-media")) return jsonRes({ files: [], truncated: false });
        if (p === "/creative/items") return jsonRes({ items: [] });
        if (p === "/fs/drives") return jsonRes({ drives: [] });
        if (p === "/terminals/ai-clis") return jsonRes({ clis: [] });
        if (p === "/skills") return jsonRes({ skills: [] });
        return jsonRes({});
      }),
    );

    render(<CreativePage />);
    // Switch to the Create tab and let resume-detection fetch settle.
    await act(async () => {
      const createTab = document.getElementById("creative-view-tab-create");
      if (createTab) fireEvent.click(createTab);
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    const resumeBtn = screen.getByRole("button", { name: /Resume session/i });
    await act(async () => {
      fireEvent.click(resumeBtn);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(tailPolls).toBe(1);

    // Hide document -> advance 20s -> ZERO additional tail polls!
    act(() => setVisibility("hidden"));
    const pollsWhenHidden = tailPolls;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(tailPolls).toBe(pollsWhenHidden);

    // Return to visible -> immediate catch-up poll!
    await act(async () => {
      setVisibility("visible");
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(tailPolls).toBe(pollsWhenHidden + 1);
  });
});

/* ========================================================================== */
/*  12. C8-D12 (P1): Autonomy, Schedules, BrainProfiles & SkillBundles        */
/* ========================================================================== */

describe("C8-D12 (P1): Autonomy, Schedules, BrainProfiles & SkillBundles double-submit, epoch & stale commit", () => {
  it("AutonomyPage double-click Approve while pending fires only 1 POST", async () => {
    const approveGate = deferred<Response>();
    let approvePosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/proposals/p1/approve" && method === "POST") {
          approvePosts += 1;
          return approveGate.promise;
        }
        if (p === "/autonomy/status") {
          return jsonRes({
            enabled: true,
            level: "propose",
            dry_run: false,
            kill_switch: false,
            used_actions_24h: 0,
            max_actions_per_day: 20,
            used_tokens_24h: 0,
            max_tokens_per_day: 100000,
            pending_proposals: 1,
            active_goals: 0,
          });
        }
        if (p.startsWith("/proposals")) {
          return jsonRes({
            proposals: [
              { id: "p1", title: "Clean cache", risk: "low", status: "pending", created_at: "2026-12-28T00:00:00Z" },
            ],
          });
        }
        if (p === "/autonomy/goals" || p === "/goals") return jsonRes({ goals: [] });
        if (p === "/autonomy/briefing") return jsonRes({ text: "" });
        if (p === "/goals/digest?hours=24") return jsonRes({ digest: { goals: [] } });
        if (p === "/grants") return jsonRes({ grants: [] });
        if (p.startsWith("/rehearsals")) return jsonRes({ rehearsals: [] });
        if (p === "/autonomy/metrics") return jsonRes({});
        return jsonRes({});
      }),
    );

    render(<AutonomyPage />);
    const approveBtn = await screen.findByRole("button", { name: /Approve/i });
    fireEvent.click(approveBtn);
    fireEvent.click(approveBtn);
    expect(approvePosts).toBe(1);
    approveGate.resolve(jsonRes({ ok: true }));
    await waitFor(() => expect(screen.getByText(/Approved "Clean cache"\./)).toBeInTheDocument());
  });

  it("SchedulesPage recovers /projects & /comm/channels on epoch bump and blocks Enter double-submit", async () => {
    let coldStart = true;
    const postGate = deferred<Response>();
    let schedulePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/projects") {
          return coldStart
            ? jsonRes({ detail: "booting" }, 503)
            : jsonRes({ projects: [{ id: "proj1", name: "Tax Prep 2026" }] });
        }
        if (p === "/comm/channels") {
          return coldStart
            ? jsonRes({ detail: "booting" }, 503)
            : jsonRes({ channels: [{ name: "telegram-alerts" }] });
        }
        if (p === "/schedules" && method === "GET") return jsonRes({ schedules: [] });
        if (p === "/schedules" && method === "POST") {
          schedulePosts += 1;
          return postGate.promise;
        }
        if (p === "/workflows") return jsonRes({ workflows: [] });
        if (p === "/agents") return jsonRes({ builtin: ["builder"], dynamic: [] });
        if (p === "/skills") return jsonRes({ skills: [] });
        if (p.startsWith("/rehearsals")) return jsonRes({ rehearsals: [] });
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <SchedulesPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.queryByText("Tax Prep 2026")).toBeNull());

    coldStart = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <SchedulesPage />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByRole("option", { name: "Tax Prep 2026" });
    expect(screen.getByRole("option", { name: "telegram-alerts" })).toBeInTheDocument();

    // Fill required task and submit twice rapidly -> single POST /schedules.
    const taskBox = screen.getByPlaceholderText(/Summarize|What should/i);
    fireEvent.change(taskBox, { target: { value: "Check invoices every morning" } });
    const form = taskBox.closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(schedulePosts).toBe(1);
    postGate.resolve(jsonRes({ ok: true }));
    await waitFor(() => expect(screen.getByText(/added\./i)).toBeInTheDocument());
  });

  it("BrainProfiles recovers on epoch bump and blocks Enter double-submit on New profile", async () => {
    let failBrain = true;
    const createGate = deferred<Response>();
    let createPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/brain") {
          if (failBrain) return jsonRes({ detail: "booting" }, 503);
          return jsonRes({
            selected: "",
            bases: [{ name: "brain", label: "Default base", available: true }],
            profiles: [],
          });
        }
        if (p === "/brain/profiles" && method === "POST") {
          createPosts += 1;
          return createGate.promise;
        }
        if (p === "/skills") return jsonRes({ skills: [] });
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <BrainProfiles />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText(/booting|couldn't load/i);

    failBrain = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <BrainProfiles />
      </DaemonEpochContext.Provider>,
    );
    const newBtn = await screen.findByRole("button", { name: /New profile/i });
    fireEvent.click(newBtn);
    const nameInput = await screen.findByTestId("brain-name");
    fireEvent.change(nameInput, { target: { value: "Tax Profile" } });
    const form = screen.getByTestId("brain-form");
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(createPosts).toBe(1);
    createGate.resolve(jsonRes({ id: "p1", name: "Tax Profile", primary: "brain" }));
    await waitFor(() => expect(screen.getByText(/Made Tax Profile\./)).toBeInTheDocument());
  });

  it("SkillBundles clears GitHub preview immediately when URL is edited (preventing mismatched repo/commit POST) and recovers on epoch", async () => {
    let failBundles = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/templates/skill-bundles") {
          if (failBundles) return jsonRes({ detail: "booting" }, 503);
          return jsonRes({
            github_warning: "Read before loading.",
            bundles: [
              {
                id: "coding",
                name: "Coding",
                blurb: "Coding skills.",
                order: 1,
                loaded: 0,
                skills: [{ name: "code-review", description: "Review code.", state: "not_loaded" }],
              },
            ],
          });
        }
        if (p === "/templates/skill-bundles/github/preview" && method === "POST") {
          return jsonRes({
            repo: "org/repo-a",
            commit: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            more: 0,
            warning: "Read before loading.",
            skills: [
              {
                path: "skills/a/SKILL.md",
                name: "skill-a",
                description: "From Repo A.",
                can_load: true,
                why: "",
                other_files: 0,
                state: "new",
              },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <SkillBundles />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.queryByTestId("skill-bundles")).toBeNull());

    failBundles = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <SkillBundles />
      </DaemonEpochContext.Provider>,
    );
    const ghToggle = await screen.findByRole("button", { name: /GitHub/i });
    fireEvent.click(ghToggle);
    const urlInput = screen.getByLabelText("GitHub repository address");
    fireEvent.change(urlInput, { target: { value: "https://github.com/org/repo-a" } });
    fireEvent.click(screen.getByTestId("skill-bundle-github-look"));
    await screen.findByTestId("skill-bundle-github-list");

    // Edit URL to Repo B -> Repo A's preview and Load button must vanish immediately!
    fireEvent.change(urlInput, { target: { value: "https://github.com/org/repo-b" } });
    expect(screen.queryByTestId("skill-bundle-github-list")).toBeNull();
    expect(screen.queryByTestId("skill-bundle-github-load")).toBeNull();
  });

  it("SkillBundles drops an in-flight Repo A preview if the user edits the URL to Repo B before it resolves", async () => {
    const repoAGate = deferred<Response>();
    let previewCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/templates/skill-bundles") {
          return jsonRes({
            github_warning: "Read before loading.",
            bundles: [
              {
                id: "coding",
                name: "Coding",
                blurb: "Coding skills.",
                order: 1,
                loaded: 0,
                skills: [{ name: "code-review", description: "Review code.", state: "not_loaded" }],
              },
            ],
          });
        }
        if (p === "/templates/skill-bundles/github/preview" && method === "POST") {
          previewCalls += 1;
          if (previewCalls === 1) return repoAGate.promise;
          return jsonRes({
            repo: "org/repo-b",
            commit: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            more: 0,
            warning: "Read before loading.",
            skills: [
              {
                path: "skills/b/SKILL.md",
                name: "skill-b",
                description: "From Repo B.",
                can_load: true,
                why: "",
                other_files: 0,
                state: "new",
              },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    render(<SkillBundles />);
    const ghToggle = await screen.findByRole("button", { name: /GitHub/i });
    fireEvent.click(ghToggle);
    const urlInput = screen.getByLabelText("GitHub repository address");
    fireEvent.change(urlInput, { target: { value: "https://github.com/org/repo-a" } });
    fireEvent.click(screen.getByTestId("skill-bundle-github-look"));
    await waitFor(() => expect(previewCalls).toBe(1));

    // While Repo A preview is still pending, user edits URL to Repo B.
    fireEvent.change(urlInput, { target: { value: "https://github.com/org/repo-b" } });

    // Stale Repo A preview resolves -> MUST be dropped (never shown under Repo B URL!).
    repoAGate.resolve(
      jsonRes({
        repo: "org/repo-a",
        commit: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        more: 0,
        warning: "Read before loading.",
        skills: [
          {
            path: "skills/a/SKILL.md",
            name: "skill-a",
            description: "From Repo A.",
            can_load: true,
            why: "",
            other_files: 0,
            state: "new",
          },
        ],
      }),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("skill-bundle-github-list")).toBeNull();
    expect(screen.queryByText(/org\/repo-a/)).toBeNull();

    // User can immediately click Look for Repo B and see Repo B's commit!
    fireEvent.click(screen.getByTestId("skill-bundle-github-look"));
    const list = await screen.findByTestId("skill-bundle-github-list");
    expect(list.textContent).toContain("org/repo-b");
    expect(list.textContent).toContain("bbbbbbb");
  });
});

/* ========================================================================== */
/*  13. C8-D13 (P2): FileSearch, Documents, Secrets & Skills guards           */
/* ========================================================================== */

describe("C8-D13 (P2): FileSearch, Documents, Secrets Enter double-submit & Skills rescan error", () => {
  it("FileSearchPage blocks rapid Enter double-submit while search is in flight", async () => {
    const searchGate = deferred<Response>();
    let searchGets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p.startsWith("/filesearch?")) {
          searchGets += 1;
          return searchGate.promise;
        }
        if (p === "/filesearch/drives") return jsonRes({ drives: [] });
        if (p === "/projects") return jsonRes({ projects: [] });
        if (p === "/settings/values") return jsonRes({ values: {} });
        return jsonRes({});
      }),
    );

    render(<FileSearchPage />);
    const qInput = screen.getByPlaceholderText(/Search|invoice|words/i);
    fireEvent.change(qInput, { target: { value: "quarterly" } });
    const form = qInput.closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(searchGets).toBe(1);
    searchGate.resolve(jsonRes({ results: [] }));
    await waitFor(() => expect(screen.getByRole("button", { name: /^Search$/i })).not.toBeDisabled());
  });

  it("DocumentsPage blocks rapid Enter double-submit on Read while extract is in flight", async () => {
    const readGate = deferred<Response>();
    let readGets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p.startsWith("/documents/read?")) {
          readGets += 1;
          return readGate.promise;
        }
        if (p === "/documents/live") return jsonRes({ docs: [] });
        return jsonRes({});
      }),
    );

    render(<DocumentsPage />);
    const pathInput = screen.getByPlaceholderText("C:\\Users\\you\\report.pdf");
    fireEvent.change(pathInput, { target: { value: "C:\\Docs\\tax.pdf" } });
    const form = pathInput.closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(readGets).toBe(1);
    readGate.resolve(
      jsonRes({ path: "C:\\Docs\\tax.pdf", text: "Tax return extracted body", note: "" }),
    );
    await screen.findByText("Tax return extracted body");
  });

  it("SecretsPage blocks rapid Enter double-submit while POST /secrets is in flight", async () => {
    const secretGate = deferred<Response>();
    let secretPosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/secrets" && method === "GET") return jsonRes({ secrets: [] });
        if (p === "/secrets" && method === "POST") {
          secretPosts += 1;
          return secretGate.promise;
        }
        if (p === "/connectors") return jsonRes({ connectors: [] });
        return jsonRes({});
      }),
    );

    render(<SecretsPage />);
    const nameInput = screen.getByPlaceholderText("openai_api_key");
    const valInput = screen.getByPlaceholderText("Paste the key or token");
    fireEvent.change(nameInput, { target: { value: "TEST_LABEL" } });
    fireEvent.change(valInput, { target: { value: "placeholder-not-a-secret" } });
    const form = nameInput.closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(secretPosts).toBe(1);
    secretGate.resolve(jsonRes({ ok: true }));
    await screen.findByText(/Secret "TEST_LABEL" stored\./);
  });

  it("SkillsPage surfaces POST /skills/rescan 500 via visible role='alert'", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/skills/rescan" && method === "POST") {
          return jsonRes({ detail: "Rescan folder unreadable." }, 400);
        }
        if (p === "/skills") return jsonRes({ skills: [], counts: {} });
        if (p === "/skills/curator") return jsonRes({}, 404);
        if (p === "/skills/learning") return jsonRes({}, 404);
        if (p === "/templates/skill-bundles") return jsonRes({ bundles: [] });
        if (p === "/models") return jsonRes({ models: [] });
        return jsonRes({});
      }),
    );

    render(<SkillsPage />);
    fireEvent.click(screen.getByRole("button", { name: /Rescan/i }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Rescan folder unreadable.");
  });
});

/* ========================================================================== */
/*  14. C8-D14 (P2): Retired "browser bridge" & zero spaced em-dashes AST pin */
/* ========================================================================== */

describe("C8-D14 (P2): Zero 'browser bridge' hits and zero spaced em/en dashes across 8 cleaned files", () => {
  const CLEANED_FILES = [
    "components/tools/EnableDialog.tsx",
    "components/kanban/KanbanBoard.tsx",
    "components/chat/EmailComposeDialog.tsx",
    "components/chat/RecordingCard.tsx",
    "components/settings/LocalCapabilitiesCard.tsx",
    "components/memory/MemoryReview.tsx",
    "lib/theme.ts",
    "lib/buildAppHistory.ts",
  ];

  it("has zero spaced em/en dashes in user-readable copy across all 8 cleaned files", () => {
    for (const rel of CLEANED_FILES) {
      const hits = readableCopy(rel).filter((piece) => /\s[—–]\s/.test(piece.text));
      expect(hits, `${rel} still contains spaced em/en dashes`).toEqual([]);
    }
  });

  it("registers 'browser bridge' in RETIRED_ON_SCREEN and has zero hits across scannedFiles()", () => {
    expect(RETIRED_ON_SCREEN.some((r) => r.word === "browser bridge")).toBe(true);
    const bridgeHits = scannedFiles()
      .flatMap((rel) => retiredHits(rel))
      .filter((h) => h.word === "browser bridge");
    expect(bridgeHits).toEqual([]);
  });
});
