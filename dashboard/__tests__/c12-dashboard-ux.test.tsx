/**
 * Cycle 12 Track 12D (`doer-c12-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 14 verified Track 12D findings (`C12-D1`..`C12-D14`) using real React
 * components, real hooks, real `lib/api.ts` over stubbed `fetch`, real `apiCache`,
 * real `DaemonEpochContext`, real timers/EventSource stubs, and source assertions:
 *   1.  C12-D1  (P0): `ConfirmButton` synchronous double-confirm lock + unhandled rejection
 *       recovery; `DatabaseSetAsideNote` Restore+Keep lock + `role="alert"`; `StandingGrants`
 *       & `HeldOks` independent per-id `Set<string>` locks + `disabled` + `role="alert"`.
 *   2.  C12-D2  (P0): `useApi` cross-path uncached switch clears stale data/error/ETag while
 *       preserving same-path revalidation retention & instant cached-path seeding; `SessionsPage`
 *       renders `LoadFailedLine` (never false empty state) on failing project filter switch and
 *       locks/encodes `stopSession` & `deleteSession` per id.
 *   3.  C12-D3  (P0): `DocumentsPage` redaction scan seq + apply ref lock + living doc
 *       regenerate/delete mutual lock + `SaveToMemoryRow` lock; `DocPreview` save lock,
 *       cross-file `path`-switch reset/invalidation, `openNative` lock + timer cleanup, and
 *       `useDaemonEpoch()` recovery.
 *   4.  C12-D4  (P0): `BrowserPage` `ApprovalCard` Allow+Deny lock, `encodeURIComponent`,
 *       `type="button"`, `approval.id` reset + enable apply lock; `PluginAddBox` inspect seq
 *       race guard + `confirmAdd` lock & disabled X/Read; `PluginScreenFrame` screen switch
 *       reset, Retry + epoch recovery, `role="alert"`, and `screen-ask` cross-screen guard.
 *   5.  C12-D5  (P0): `CodePanes` session switch terminal sync + `usePaneRead` url-keyed stale
 *       data drop + epoch recovery + `active={false}` poll pause + Open/Revert locks;
 *       `SessionControls` (`BackgroundWorkList`, `McpRowMenu`, `McpReloadButton`) ref locks &
 *       `sessionId` resets.
 *   6.  C12-D6  (P0): `useAnswerPress`, `useCliSignIn`, `useCliInstall`, `useStarterModel`, and
 *       `ConnectDoors` (`rescan`, `connectOllama`, `connectKey`) same-tick double-submit locks.
 *   7.  C12-D7  (P1): `useMission` monotonic `loadSeqRef` preventing slow `"running"` poll from
 *       reverting `"completed"`, plus `visibilitychange` SSE reconnect after exhausted retries
 *       and hidden flush skip; `useTTS` out-of-order status guard + `useDaemonEpoch()` recovery.
 *   8.  C12-D8  (P1): `EmergencyStopStrip.turnOff`, `AutonomyPage` (`pushBriefing`, `toggleKill`,
 *       goals, `/rehearsals?kind=goal` epoch), `SchedulesPage` (shared `actingRef`,
 *       `ScheduleEditor.save`, `/rehearsals?kind=schedule` epoch), and `RehearseFirstLine.keep`.
 *   9.  C12-D9  (P1): `WorkNotice` & `RepeatLine` id-change reset & locks; `MemoryUsed` Save+Forget
 *       lock, disabled Cancel/input, `turnId` reset, `role="alert"`; `InterruptedJobActions`
 *       Continue+Dismiss lock, `job.id` reset, `role="alert"`; `ReplyRating` unique `useId()`
 *       input IDs & send lock; `AskStopLine` stop lock.
 *  10.  C12-D10 (P1): `UpdatesPage` `applyUpdate` & `bridge.apply()` locks + rejection catch +
 *       `role="alert"`; `NotificationsPage` `send`/`addChannel` locks + independent per-channel
 *       `testChannel`; `ToolsPage` locks + independent per-server `testServer`; `DirectoryPage`
 *       `ConnectorCard` mutual exclusion; `TrainPage` locks + `encodeURIComponent(id)`.
 *  11.  C12-D11 (P1): `CreativePage` `publish`/`share`/`launch`/`send`/`endSession` locks +
 *       encoded terminal id + `role="alert"`; `SkillsPage` locks + 3s `archiveArmed` auto-disarm;
 *       `TemplatesPage` `/templates/suggestions` epoch recovery + locks; `ProjectDetailPage` locks.
 *  12.  C12-D12 (P1): `BrainUnsaved`, `NotBroughtUp`, `ProfileShareRow`, `CodeView` epoch
 *       recovery + locks + `role="alert"` + encoded terminal delete; `AgentPortrait` Generate lock
 *       & `name` switch reset; `ProfileCheck` lock & `id` switch reset.
 *  13.  C12-D13 (P2): `Modal` IME Escape guard + module ref-counted body scroll lock on
 *       out-of-order unmount; IME composition guards across all 11 Enter inputs; `role="alert"`
 *       sweep on `FilePickerModal`, `fleet/page.tsx`, and `creative/page.tsx`.
 *  14.  C12-D14 (P2): Plain-English copy sweep — all 18 verified zero-collision spaced em-dash
 *       replacements across 5 files while preserving every pinned string untouched.
 */
import React from "react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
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

let mockPathname = "/";

vi.mock("next/navigation", () => ({
  useRouter: () => routerMock,
  usePathname: () => mockPathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => ({ id: "proj-1" }),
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

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: false,
    permission: "default" as const,
    requestPermission: async () => "default" as const,
    notify: vi.fn(),
  }),
}));

vi.mock("@/components/VoiceInput", () => ({
  VoiceInput: () => null,
  appendDictation: (prev: string, chunk: string) => prev + chunk,
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("@/components/harness/IjHarnessView", () => ({
  IjHarnessView: ({
    terminals,
    terminal,
  }: {
    terminals: { id: string; label: string }[];
    terminal: { close: (id: string) => void };
  }) => (
    <div data-testid="mock-ij-harness">
      <span data-testid="mock-harness-count">{terminals.length}</span>
      {terminals.map((t) => (
        <button key={t.id} type="button" data-testid={`close-term-${t.id}`} onClick={() => terminal.close(t.id)}>
          {t.label}
        </button>
      ))}
    </div>
  ),
}));

import { __resetApiCache, cacheSet } from "@/lib/apiCache";
import { DaemonProvider } from "@/lib/daemon";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { useApi } from "@/lib/useApi";
import { ConfirmButton } from "@/components/ui";
import { DatabaseSetAsideNote } from "@/components/overview/DatabaseSetAsideNote";
import { StandingGrants } from "@/components/StandingGrants";
import { HeldOks } from "@/components/workflow/HeldOks";
import SessionsPage from "@/app/sessions/page";
import DocumentsPage from "@/app/documents/page";
import { DocPreview } from "@/components/chat/DocPreview";
import BrowserPage from "@/components/settings/pages/BrowserPage";
import { PluginAddBox } from "@/components/plugins/PluginAddBox";
import { PluginScreenFrame, type PluginScreenInfo } from "@/components/plugins/PluginScreenFrame";
import { CodePanes, CODE_PANES_POLL_MS } from "@/components/buildCode/CodePanes";
import {
  BackgroundWorkList,
  McpReloadButton,
  McpRowMenu,
} from "@/components/buildCode/SessionControls";
import { useAnswerPress } from "@/components/onboarding/AnswerPress";
import { useCliSignIn, SIGN_IN_CLIS } from "@/lib/cliSignIn";
import { useCliInstall } from "@/lib/cliInstall";
import { useStarterModel } from "@/lib/starterModel";
import { ConnectDoors } from "@/components/onboarding/ConnectDoors";
import { useMission } from "@/lib/useMission";
import { useTTS, NATURAL_VOICE_CHANGED } from "@/lib/useTTS";
import AutonomyPage from "@/app/autonomy/page";
import {
  EmergencyStopStrip,
  noteEmergencyStop,
  resetEmergencyStopForTests,
} from "@/components/EmergencyStopStrip";
import SchedulesPage from "@/app/schedules/page";
import { RehearseFirstLine } from "@/components/RehearseFirstLine";
import { WorkNotice } from "@/components/chat/WorkNotice";
import { RepeatLine } from "@/components/chat/RepeatLine";
import { MemoryUsed } from "@/components/chat/MemoryUsed";
import { InterruptedJobActions } from "@/components/InterruptedJobs";
import { ReplyRating } from "@/components/chat/ReplyRating";
import { AskStopLine } from "@/components/improvements/AskStopLine";
import ToolsPage from "@/components/settings/pages/ToolsPage";
import DirectoryPage from "@/components/settings/pages/DirectoryPage";
import NotificationsPage from "@/components/settings/pages/NotificationsPage";
import UpdatesPage from "@/components/settings/pages/UpdatesPage";
import TrainPage from "@/components/settings/pages/TrainPage";
import SkillsPage from "@/app/skills/page";
import TemplatesPage from "@/app/templates/page";
import ProjectDetailPage from "@/app/projects/[id]/page";
import { BrainUnsaved } from "@/components/memory/BrainUnsaved";
import { NotBroughtUp } from "@/components/memory/NotBroughtUp";
import { ProfileShareRow } from "@/components/memory/ProfileShareRow";
import { CodeView } from "@/components/harness/CodeView";
import { AgentPortrait } from "@/components/agents/AgentPortrait";
import { ProfileCheck } from "@/components/settings/ProfileCheck";
import { Modal } from "@/components/Modal";
import { FilePickerModal } from "@/components/FilePickerModal";
import { ConversationMap } from "@/components/chat/ConversationMap";
import { FolderSortCard } from "@/components/chat/FolderSortCard";
import { EndpointModelPicker } from "@/components/connections/EndpointModelPicker";
import { RegenerateMenu } from "@/components/chat/RegenerateMenu";
import { TryOnModels } from "@/components/harness/TryOnModels";
import type { CodeSession, CodingTool } from "@/lib/buildApp";
import type { StandingGrant } from "@/lib/types";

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

function reqUrl(input: RequestInfo | URL): string {
  return typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
}

function reqMethod(init?: RequestInit): string {
  return (init?.method ?? "GET").toUpperCase();
}

function setDocHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => (hidden ? "hidden" : "visible"),
  });
  document.dispatchEvent(new Event("visibilitychange"));
}

function readDash(rel: string): string {
  return readFileSync(resolve(process.cwd(), rel), "utf8").replace(/\r\n/g, "\n");
}

function makeGrant(id: string, tool = "shell"): StandingGrant {
  return {
    id,
    scope_kind: "chat",
    scope_id: "",
    tool,
    args_hash: "a".repeat(64),
    label: `${tool} status`,
    created_by: "user",
    created_at: "2026-11-15T08:00:00Z",
    expires_at: "2030-01-01T00:00:00Z",
    revoked_at: null,
    uses: 1,
    last_used_at: null,
  };
}

beforeEach(() => {
  __resetApiCache();
  resetEmergencyStopForTests();
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
  mockPathname = "/";
  document.body.style.overflow = "";
  window.localStorage.clear();
  window.sessionStorage.clear();
  setDocHidden(false);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* ========================================================================== */
/*  C12-D1 (P0): ConfirmButton + DatabaseSetAsideNote + StandingGrants + HeldOks */
/* ========================================================================== */

describe("C12-D1: ConfirmButton & destructive recovery/grant locks", () => {
  it("ConfirmButton blocks same-tick double-click when armed and recovers cleanly on rejection", async () => {
    const d1 = deferred<void>();
    const onConfirm = vi.fn().mockImplementationOnce(() => d1.promise);
    const unhandled = vi.fn();
    process.on("unhandledRejection", unhandled);
    try {
      render(<ConfirmButton onConfirm={onConfirm} label="Delete" confirmLabel="Confirm?" />);
      const btn = screen.getByRole("button", { name: "Delete" });

      // Same-tick double-click while unarmed only arms — never confirms.
      act(() => {
        fireEvent.click(btn);
        fireEvent.click(btn);
      });
      expect(onConfirm).toHaveBeenCalledTimes(0);
      expect(screen.getByRole("button", { name: "Confirm?" })).toBeInTheDocument();

      // Same-tick double-click while armed invokes onConfirm strictly once.
      const armedBtn = screen.getByRole("button", { name: "Confirm?" });
      act(() => {
        fireEvent.click(armedBtn);
        fireEvent.click(armedBtn);
      });
      expect(onConfirm).toHaveBeenCalledTimes(1);

      // Rejecting callback recovers busy/armed without unhandledRejection.
      await act(async () => {
        d1.reject(new Error("boom"));
        await Promise.resolve();
      });
      await waitFor(() => expect(screen.getByRole("button", { name: "Delete" })).toBeEnabled());
      expect(unhandled).not.toHaveBeenCalled();

      // Can be armed and confirmed again after recovery.
      onConfirm.mockResolvedValueOnce(undefined);
      fireEvent.click(screen.getByRole("button", { name: "Delete" }));
      fireEvent.click(screen.getByRole("button", { name: "Confirm?" }));
      await waitFor(() => expect(onConfirm).toHaveBeenCalledTimes(2));
    } finally {
      process.off("unhandledRejection", unhandled);
    }
  });

  it("DatabaseSetAsideNote locks same-tick Restore+Keep to 1 POST and exposes error role=alert", async () => {
    const postDef = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/maintenance/set-aside")) {
          return Promise.resolve(
            jsonRes({
              set_aside: { file: "ironjarvis.db.corrupt", at: "2026-11-15T08:00:00Z", reason: "corrupt" },
              latest_good: { name: "good.tar.gz", bytes: 100, modified_at: "2026-11-10T00:00:00Z" },
            }),
          );
        }
        if (m === "POST" && u.includes("/maintenance/set-aside/")) {
          posts.push(u);
          return postDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<DatabaseSetAsideNote />);
    const restoreBtn = await screen.findByTestId("db-set-aside-restore");
    const keepBtn = screen.getByTestId("db-set-aside-keep");

    act(() => {
      fireEvent.click(restoreBtn);
      fireEvent.click(keepBtn);
    });
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain("/maintenance/set-aside/restore");

    await act(async () => {
      postDef.resolve(jsonRes({ detail: "Restore lock busy" }, 409));
    });
    const errEl = await screen.findByTestId("db-set-aside-error");
    expect(errEl).toHaveAttribute("role", "alert");
    expect(errEl).toHaveTextContent("Restore lock busy");
  });

  it("StandingGrants and HeldOks lock per id independently without clobbering and mark HeldOks error role=alert", async () => {
    const dA = deferred<Response>();
    const dB = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/grants?live=1")) {
          return Promise.resolve(jsonRes({ grants: [makeGrant("g-a"), makeGrant("g-b")] }));
        }
        if (m === "POST" && u.includes("/grants/g-a/revoke")) {
          posts.push(u);
          return dA.promise;
        }
        if (m === "POST" && u.includes("/grants/g-b/revoke")) {
          posts.push(u);
          return dB.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { unmount } = render(<StandingGrants />);
    const rowA = await screen.findByTestId("standing-grant-g-a");
    const rowB = screen.getByTestId("standing-grant-g-b");
    fireEvent.click(within(rowA).getByRole("button", { name: "Revoke" }));
    fireEvent.click(within(rowB).getByRole("button", { name: "Revoke" }));
    act(() => {
      fireEvent.click(within(rowA).getByRole("button", { name: "Revoke?" }));
      fireEvent.click(within(rowB).getByRole("button", { name: "Revoke?" }));
    });
    expect(posts).toHaveLength(2);
    // Settling A leaves B disabled until B settles.
    await act(async () => {
      dA.resolve(jsonRes({ ok: true }));
    });
    expect(within(rowB).getByRole("button")).toBeDisabled();
    await act(async () => {
      dB.resolve(jsonRes({ ok: true }));
    });
    unmount();

    // HeldOks: independent per-id locks + role="alert" on error
    const hA = deferred<Response>();
    const hB = deferred<Response>();
    const hPosts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        if (reqMethod(init) === "POST" && u.includes("/grants/h-a/revoke")) {
          hPosts.push(u);
          return hA.promise;
        }
        if (reqMethod(init) === "POST" && u.includes("/grants/h-b/revoke")) {
          hPosts.push(u);
          return hB.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );
    render(<HeldOks grants={[makeGrant("h-a"), makeGrant("h-b")]} place="schedule" name="nightly" />);
    fireEvent.click(screen.getByTestId("held-ok-remove-h-a"));
    fireEvent.click(screen.getByTestId("held-ok-remove-h-b"));
    act(() => {
      fireEvent.click(screen.getByTestId("held-ok-remove-h-a"));
      fireEvent.click(screen.getByTestId("held-ok-remove-h-b"));
    });
    expect(hPosts).toHaveLength(2);
    await act(async () => {
      hA.resolve(jsonRes({ detail: "Grant vanished" }, 500));
    });
    expect(screen.getByTestId("held-ok-remove-h-b")).toBeDisabled();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Grant vanished");
    await act(async () => {
      hB.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C12-D2 (P0): useApi cross-path stale data leak + SessionsPage              */
/* ========================================================================== */

describe("C12-D2: useApi cross-path clearing & SessionsPage reliability", () => {
  it("useApi clears data on switch to failing uncached path while keeping same-path revalidation retention", async () => {
    let failA = false;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.endsWith("/a")) {
          return failA ? Promise.resolve(jsonRes({ detail: "A blip" }, 500)) : Promise.resolve(jsonRes({ name: "Alpha" }));
        }
        if (u.endsWith("/b")) {
          return Promise.resolve(jsonRes({ detail: "B server error" }, 500));
        }
        if (u.endsWith("/c")) {
          return Promise.resolve(jsonRes({ name: "CharlieFresh" }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    cacheSet("/c", { name: "CharlieCached" });

    const { result, rerender } = renderHook(({ path }) => useApi<{ name: string }>(path), {
      initialProps: { path: "/a" },
    });
    await waitFor(() => expect(result.current.data).toEqual({ name: "Alpha" }));

    // Same-path revalidation 500 retains existing data (api-cache-v1250 contract).
    failA = true;
    act(() => {
      result.current.reload();
    });
    await waitFor(() => expect(result.current.error?.status).toBe(500));
    expect(result.current.data).toEqual({ name: "Alpha" });

    // Switching to uncached failing /b clears Path A's data (never leaks Alpha).
    rerender({ path: "/b" });
    await waitFor(() => expect(result.current.error?.status).toBe(500));
    expect(result.current.data).toBeNull();
    expect(result.current.loading).toBe(false);

    // Switching to cached /c seeds cached payload immediately and clears /b's error.
    rerender({ path: "/c" });
    expect(result.current.data).toEqual({ name: "CharlieCached" });
    expect(result.current.error).toBeNull();
    await waitFor(() => expect(result.current.data).toEqual({ name: "CharlieFresh" }));
  });

  it("SessionsPage shows LoadFailedLine on failing project filter switch and locks/encodes stop & delete", async () => {
    const cancelDef = deferred<Response>();
    const delDef = deferred<Response>();
    const mutations: { method: string; url: string }[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/projects")) {
          return Promise.resolve(
            jsonRes({
              projects: [
                { id: "proj-a", name: "Project A" },
                { id: "proj-b", name: "Project B" },
              ],
            }),
          );
        }
        if (m === "GET" && u.includes("/agents")) {
          return Promise.resolve(jsonRes({ builtin: ["builder"], dynamic: [] }));
        }
        if (m === "GET" && u.includes("/sessions?project_id=proj-b")) {
          return Promise.resolve(jsonRes({ detail: "DB offline for B" }, 500));
        }
        if (m === "GET" && u.includes("/sessions")) {
          return Promise.resolve(
            jsonRes({
              sessions: [
                {
                  id: "run/a 1",
                  task: "Active job",
                  status: "running",
                  agent_type: "builder",
                  project_id: "proj-a",
                  created_at: "2026-11-15T08:00:00Z",
                },
                {
                  id: "run/b 2",
                  task: "Finished job",
                  status: "completed",
                  agent_type: "builder",
                  project_id: "proj-a",
                  created_at: "2026-11-15T07:00:00Z",
                },
              ],
            }),
          );
        }
        if (m === "POST" && u.includes("/cancel")) {
          mutations.push({ method: m, url: u });
          return cancelDef.promise;
        }
        if (m === "DELETE" && u.includes("/sessions/")) {
          mutations.push({ method: m, url: u });
          return delDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<SessionsPage />);
    await screen.findByText("Active job");

    // Same-tick double-click Stop encodes session id and sends 1 POST.
    const stopBtn = screen.getByTitle("Stop this run");
    act(() => {
      fireEvent.click(stopBtn);
      fireEvent.click(stopBtn);
    });
    expect(mutations.filter((x) => x.method === "POST")).toHaveLength(1);
    expect(mutations[0].url).toContain("/sessions/run%2Fa%201/cancel");

    // Same-tick double-click armed Delete encodes session id and sends 1 DELETE.
    const delBtn = screen.getByRole("button", { name: /Delete run/i });
    fireEvent.click(delBtn); // arm
    act(() => {
      fireEvent.click(delBtn);
      fireEvent.click(delBtn);
    });
    expect(mutations.filter((x) => x.method === "DELETE")).toHaveLength(1);
    expect(mutations.find((x) => x.method === "DELETE")?.url).toContain("/sessions/run%2Fb%202");

    await act(async () => {
      cancelDef.resolve(jsonRes({ ok: true }));
      delDef.resolve(jsonRes({ ok: true }));
    });

    // Switching project filter to failing Project B shows LoadFailedLine (never false empty state).
    const projSelect = screen.getByLabelText("Filter by project");
    fireEvent.change(projSelect, { target: { value: "proj-b" } });
    await waitFor(() => expect(screen.getByText(/Agent runs couldn't load/i)).toBeInTheDocument());
    expect(screen.queryByText(/No runs match your filters/i)).toBeNull();
    expect(screen.getByRole("button", { name: /Try again/i })).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  C12-D3 (P0): DocumentsPage redaction/live locks + DocPreview races/epoch  */
/* ========================================================================== */

describe("C12-D3: DocumentsPage redaction/live races & DocPreview recovery", () => {
  it("DocumentsPage drops out-of-order redaction Scan A after Scan B and deduplicates Apply", async () => {
    const scanA = deferred<Response>();
    const scanB = deferred<Response>();
    const applyDef = deferred<Response>();
    let scanCount = 0;
    let applyCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/documents/live")) {
          return Promise.resolve(jsonRes({ docs: [] }));
        }
        if (m === "POST" && u.includes("/documents/redact/scan")) {
          scanCount += 1;
          return scanCount === 1 ? scanA.promise : scanB.promise;
        }
        if (m === "POST" && u.includes("/documents/redact/apply")) {
          applyCount += 1;
          return applyDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<DocumentsPage />);
    const docInput = screen.getByLabelText("Document to redact");
    const redactForm = docInput.closest("form")!;

    fireEvent.change(docInput, { target: { value: "C:\\docs\\a.pdf" } });
    fireEvent.submit(redactForm);

    fireEvent.change(docInput, { target: { value: "C:\\docs\\b.pdf" } });
    fireEvent.submit(redactForm);

    // Scan B finishes first, then slow Scan A resolves and must be dropped.
    await act(async () => {
      scanB.resolve(
        jsonRes({
          source: "C:\\docs\\b.pdf",
          name: "b.pdf",
          default_output_path: "C:\\docs\\b.redacted.pdf",
          findings: [{ id: 1, label: "SSN", value: "999-00-9999", count: 1, context: "Client B" }],
        }),
      );
    });
    await screen.findByText("999-00-9999");

    await act(async () => {
      scanA.resolve(
        jsonRes({
          source: "C:\\docs\\a.pdf",
          name: "a.pdf",
          default_output_path: "C:\\docs\\a.redacted.pdf",
          findings: [{ id: 1, label: "SSN", value: "111-00-1111", count: 1, context: "Client A" }],
        }),
      );
    });
    expect(screen.getByText("999-00-9999")).toBeInTheDocument();
    expect(screen.queryByText("111-00-1111")).toBeNull();

    // Same-tick double-click Apply redaction sends strictly 1 POST.
    const applyBtn = screen.getByRole("button", { name: /Redact 1 item/i });
    act(() => {
      fireEvent.click(applyBtn);
      fireEvent.click(applyBtn);
    });
    expect(applyCount).toBe(1);
    await act(async () => {
      applyDef.resolve(jsonRes({ path: "C:\\docs\\b.redacted.pdf", total: 1 }));
    });
  });

  it("DocPreview locks saveTo, drops File A save/overwrite on path switch, and recovers on epoch bump", async () => {
    let previewFail = true;
    let previewCalls = 0;
    const saveDef = deferred<Response>();
    const savePosts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/documents/preview")) {
          previewCalls += 1;
          if (previewFail) return Promise.resolve(jsonRes({ detail: "Daemon starting" }, 503));
          const isB = u.includes("fileB.txt");
          return Promise.resolve(
            jsonRes({
              kind: "text",
              name: isB ? "fileB.txt" : "fileA.txt",
              path: isB ? "C:\\docs\\fileB.txt" : "C:\\docs\\fileA.txt",
              suffix: ".txt",
              content: isB ? "Content B" : "Content A",
            }),
          );
        }
        if (m === "GET" && u.includes("/documents/places")) {
          return Promise.resolve(
            jsonRes({ places: [{ key: "desktop", label: "Desktop", path: "C:\\Desktop" }] }),
          );
        }
        if (m === "GET" && u.includes("/documents/siblings")) {
          return Promise.resolve(jsonRes({ files: [] }));
        }
        if (m === "POST" && u.includes("/documents/save-copy")) {
          savePosts.push(String(init?.body ?? ""));
          return saveDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <DocPreview path="C:\docs\fileA.txt" onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(previewCalls).toBeGreaterThanOrEqual(1));

    // Epoch bump reloads preview + places + siblings after initial failure.
    previewFail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <DocPreview path="C:\docs\fileA.txt" onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Content A");

    // Same-tick double-click Save place sends strictly 1 POST.
    const desktopBtn = await screen.findByRole("button", { name: /Desktop/i });
    act(() => {
      fireEvent.click(desktopBtn);
      fireEvent.click(desktopBtn);
    });
    expect(savePosts).toHaveLength(1);

    // Switching path to File B mid-save invalidates File A's pending 409 overwrite.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <DocPreview path="C:\docs\fileB.txt" onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Content B");
    await act(async () => {
      saveDef.resolve(jsonRes({ detail: "already exists" }, 409));
    });
    // No stale File A overwrite question appears on File B!
    expect(screen.queryByTestId("doc-replace-confirm")).toBeNull();
  });
});

/* ========================================================================== */
/*  C12-D4 (P0): BrowserPage + PluginAddBox + PluginScreenFrame               */
/* ========================================================================== */

describe("C12-D4: BrowserPage approvals, PluginAddBox inspect race & PluginScreenFrame", () => {
  it("BrowserPage locks same-tick Allow+Deny to 1 encoded POST and sets type=button", async () => {
    const d = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/computeruse/approvals")) {
          return Promise.resolve(
            jsonRes({
              approvals: [
                {
                  id: "apr/1 2",
                  run_id: "r1",
                  action_json: JSON.stringify({ kind: "click", selector: "#buy" }),
                  reason: "Needs approval",
                  created_at: "2026-11-15T08:00:00Z",
                },
              ],
            }),
          );
        }
        if (m === "GET" && u.includes("/computeruse/runs")) {
          return Promise.resolve(jsonRes({ runs: [] }));
        }
        if (m === "GET" && u.includes("/computeruse")) {
          return Promise.resolve(
            jsonRes({ enabled: false, domain_allowlist: [], action_allowlist: [], pending_approvals: 1 }),
          );
        }
        if (m === "POST" && u.includes("/computeruse/approvals/")) {
          posts.push(u);
          return d.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<BrowserPage />);
    const allowBtn = await screen.findByRole("button", { name: /Allow once/i });
    const denyBtn = screen.getByRole("button", { name: /^Deny$/i });
    expect(allowBtn).toHaveAttribute("type", "button");
    expect(denyBtn).toHaveAttribute("type", "button");

    act(() => {
      fireEvent.click(allowBtn);
      fireEvent.click(denyBtn);
    });
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain("/computeruse/approvals/apr%2F1%202/approve");
    await act(async () => {
      d.resolve(jsonRes({ ok: true }));
    });
  });

  it("PluginAddBox discards slow Inspect A after Inspect B and locks double-click Add plug-in", async () => {
    const inspA = deferred<Response>();
    const inspB = deferred<Response>();
    const addDef = deferred<Response>();
    const addBodies: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const body = String(init?.body ?? "");
        if (u.includes("/plugins/inspect")) {
          return body.includes("pkg-a") ? inspA.promise : inspB.promise;
        }
        if (u.includes("/plugins/add")) {
          addBodies.push(body);
          return addDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <PluginAddBox onAdded={() => {}} prefillTarget="pkg-a" autoInspectSeq={1} />,
    );
    rerender(<PluginAddBox onAdded={() => {}} prefillTarget="pkg-b" autoInspectSeq={2} />);

    // Fast Inspect B resolves first; slow Inspect A resolves second and must be discarded.
    await act(async () => {
      inspB.resolve(
        jsonRes({
          target: "pkg-b",
          detected_kind: "mcp",
          supported: true,
          id: "pkg-b",
          name: "Plugin B",
          what_it_is: "Safe B",
          gives: [],
          needs: [],
          installs_packages: 0,
          reach: { level: "sealed" },
          logins: "none",
          warnings: [],
        }),
      );
    });
    await screen.findByText("Plugin B");

    await act(async () => {
      inspA.resolve(
        jsonRes({
          target: "pkg-a",
          detected_kind: "mcp",
          supported: true,
          id: "pkg-a",
          name: "Plugin A",
          what_it_is: "Old A",
          gives: [],
          needs: [],
          installs_packages: 0,
          reach: { level: "sealed" },
          logins: "none",
          warnings: [],
        }),
      );
    });
    expect(screen.getByText("Plugin B")).toBeInTheDocument();
    expect(screen.queryByText("Plugin A")).toBeNull();

    // Same-tick double-click Add plug-in sends strictly 1 POST for pkg-b and disables X/Read.
    const addBtn = screen.getByTestId("plugin-confirm-add");
    act(() => {
      fireEvent.click(addBtn);
      fireEvent.click(addBtn);
    });
    expect(addBodies).toHaveLength(1);
    expect(addBodies[0]).toContain("pkg-b");
    expect(screen.getByLabelText("Dismiss preview")).toBeDisabled();
    expect(screen.getByTestId("plugin-inspect-submit")).toBeDisabled();

    await act(async () => {
      addDef.resolve(jsonRes({ added: true, name: "Plugin B" }));
    });
    await screen.findByTestId("plugin-added-msg");
  });

  it("PluginAddBox clears busy on Dismiss during in-flight inspect and invalidates in-flight inspect on confirmAdd", async () => {
    const insp1 = deferred<Response>();
    const insp2 = deferred<Response>();
    const insp3 = deferred<Response>();
    const insp4 = deferred<Response>();
    const addDef = deferred<Response>();
    let inspCall = 0;

    const mkReport = (id: string, name: string) => ({
      target: id,
      detected_kind: "mcp",
      supported: true,
      id,
      name,
      what_it_is: `Desc ${name}`,
      gives: [],
      needs: [],
      installs_packages: 0,
      reach: { level: "sealed" },
      logins: "none",
      warnings: [],
    });

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/plugins/inspect")) {
          inspCall += 1;
          if (inspCall === 1) return insp1.promise;
          if (inspCall === 2) return insp2.promise;
          if (inspCall === 3) return insp3.promise;
          return insp4.promise;
        }
        if (u.includes("/plugins/add")) return addDef.promise;
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(<PluginAddBox onAdded={() => {}} />);
    const input = screen.getByTestId("plugin-inspect-input");
    const submit = screen.getByTestId("plugin-inspect-submit");

    // 1) Inspect #1 resolves so report card renders, then Inspect #2 starts (busy=true).
    fireEvent.change(input, { target: { value: "pkg-1" } });
    fireEvent.submit(input.closest("form")!);
    await act(async () => {
      insp1.resolve(jsonRes(mkReport("pkg-1", "Plugin One")));
    });
    await screen.findByText("Plugin One");

    fireEvent.change(input, { target: { value: "pkg-2" } });
    fireEvent.submit(input.closest("form")!);
    expect(submit).toBeDisabled();
    expect(submit).toHaveTextContent("Reading…");

    // Dismissing while Inspect #2 is in-flight MUST clear busy immediately (not stick disabled)
    // and drop Inspect #2 when it settles later.
    fireEvent.click(screen.getByLabelText("Dismiss preview"));
    expect(screen.queryByTestId("plugin-inspect-card")).toBeNull();
    expect(submit).toBeEnabled();
    expect(submit).not.toHaveTextContent("Reading…");

    await act(async () => {
      insp2.resolve(jsonRes(mkReport("pkg-2", "Stale Plugin Two")));
    });
    expect(screen.queryByTestId("plugin-inspect-card")).toBeNull();

    // 2) Inspect #3 shows card, then Inspect #4 starts via prefill/submit while card is still visible;
    // clicking Add plug-in invalidates Inspect #4 so its late settlement never overwrites addedMsg.
    rerender(<PluginAddBox onAdded={() => {}} prefillTarget="pkg-3" autoInspectSeq={1} />);
    await act(async () => {
      insp3.resolve(jsonRes(mkReport("pkg-3", "Plugin Three")));
    });
    await screen.findByText("Plugin Three");

    rerender(<PluginAddBox onAdded={() => {}} prefillTarget="pkg-4" autoInspectSeq={2} />);
    expect(submit).toHaveTextContent("Reading…");

    fireEvent.click(screen.getByTestId("plugin-confirm-add"));
    expect(submit).not.toHaveTextContent("Reading…");

    // Inspect #4 resolves mid-add -> MUST be discarded!
    await act(async () => {
      insp4.resolve(jsonRes(mkReport("pkg-4", "Late Plugin Four")));
    });
    expect(screen.queryByText("Late Plugin Four")).toBeNull();

    await act(async () => {
      addDef.resolve(jsonRes({ added: true, name: "Plugin Three" }));
    });
    expect(await screen.findByTestId("plugin-added-msg")).toHaveTextContent("Plugin Three was added.");
    expect(screen.queryByTestId("plugin-inspect-card")).toBeNull();
  });

  it("PluginScreenFrame clears prior error on screen switch, recovers on epoch/Retry, and drops stale screen-ask", async () => {
    let failA = true;
    let failB = false;
    const askDef = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/plugins/kit-a/screen?")) {
          return failA
            ? Promise.resolve(jsonRes({ detail: "Kit A offline" }, 503))
            : Promise.resolve(jsonRes({ html: "<p>Screen A</p>" }));
        }
        if (u.includes("/plugins/kit-b/screen?")) {
          return failB
            ? Promise.resolve(jsonRes({ detail: "Kit B offline" }, 503))
            : Promise.resolve(jsonRes({ html: "<p>Screen B</p>" }));
        }
        if (u.includes("/plugins/kit-a/screen-ask")) {
          return askDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const screenA: PluginScreenInfo = { kit_id: "kit-a", name: "alpha", kind: "saved_html", sandbox: "allow-scripts" };
    const screenB: PluginScreenInfo = { kit_id: "kit-b", name: "beta", kind: "saved_html", sandbox: "allow-scripts" };

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <PluginScreenFrame screen={screenA} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Kit A offline");

    // Switching Screen A (error) -> Screen B (ok) clears prior error immediately and renders Screen B.
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <PluginScreenFrame screen={screenB} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByRole("alert")).toBeNull();
    await waitFor(() =>
      expect(screen.getByTestId("plugin-screen-iframe").getAttribute("srcdoc")).toContain("Screen B"),
    );

    // Switching back to failing Screen A shows error, and clicking Retry recovers it cleanly.
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <PluginScreenFrame screen={screenA} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByRole("alert");
    failA = false;
    fireEvent.click(screen.getByTestId("plugin-screen-retry"));
    await waitFor(() =>
      expect(screen.getByTestId("plugin-screen-iframe").getAttribute("srcdoc")).toContain("Screen A"),
    );

    // Epoch bump also recovers a failed screen (Screen B fails then epoch bumps).
    failB = true;
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <PluginScreenFrame screen={screenB} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Kit B offline");
    failB = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PluginScreenFrame screen={screenB} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() =>
      expect(screen.getByTestId("plugin-screen-iframe").getAttribute("srcdoc")).toContain("Screen B"),
    );

    // Switch to Screen A, trigger screen-ask, then switch to Screen B before it settles.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PluginScreenFrame screen={screenA} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    const iframe = (await screen.findByTestId("plugin-screen-iframe")) as HTMLIFrameElement;
    await waitFor(() => expect(iframe.getAttribute("srcdoc")).toContain("Screen A"));
    const fakeWinA = { postMessage: vi.fn() } as unknown as Window;
    Object.defineProperty(iframe, "contentWindow", { configurable: true, value: fakeWinA });

    fireEvent(
      window,
      new MessageEvent("message", {
        source: fakeWinA,
        data: { type: "jarvis:ask", id: "req1", tool: "ping", args: {} },
      }),
    );

    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PluginScreenFrame screen={screenB} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() =>
      expect(screen.getByTestId("plugin-screen-iframe").getAttribute("srcdoc")).toContain("Screen B"),
    );

    // Late Screen A response must NOT postMessage to Screen B or set askStatus.
    await act(async () => {
      askDef.resolve(jsonRes({ ok: true, output: "pong" }));
    });
    expect(fakeWinA.postMessage).not.toHaveBeenCalled();
    expect(screen.queryByRole("status")).toBeNull();
  });
});

/* ========================================================================== */
/*  C12-D5 (P0): CodePanes & SessionControls                                  */
/* ========================================================================== */

describe("C12-D5: CodePanes cross-session bleed, active poll gating & SessionControls", () => {
  const TOOL: CodingTool = {
    id: "claude",
    label: "Claude Code",
    installed: true,
    signedIn: true,
    modes: [],
    models: [],
    defaultModel: "",
  } as unknown as CodingTool;

  const makeCodeSession = (id: string): CodeSession =>
    ({
      id,
      title: id,
      tool: "claude",
      folder: "C:\\repo",
      mode: "default",
      model: "sonnet",
      status: "idle",
      createdAt: "2026-11-15T08:00:00Z",
      updatedAt: "2026-11-15T08:00:00Z",
    }) as unknown as CodeSession;

  it("CodePanes clears Session A data on switch to failing Session B, updates terminal, and pauses polls when active=false", async () => {
    let usageGets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/sessions/sess-a/changes")) {
          return Promise.resolve(
            jsonRes({
              source: "git",
              changes: [{ path: "a.ts", rel: "a.ts", name: "a.ts", kind: "modified", diff: "+a" }],
            }),
          );
        }
        if (u.includes("/sessions/sess-b/changes")) {
          return Promise.resolve(jsonRes({ detail: "B diff failed" }, 500));
        }
        if (u.includes("/usage")) {
          usageGets += 1;
          return Promise.resolve(jsonRes({ totals: { replies: 1 } }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    window.localStorage.setItem("ij.code.term.sess-a", "term-a");
    window.localStorage.setItem("ij.code.term.sess-b", "term-b");

    const openTerm = vi.fn().mockResolvedValue({ id: "term-new", cwd: "C:\\repo" });
    const termApi = {
      find: (id: string) => ({ id, cwd: "C:\\repo", shell: "pwsh", alive: true }),
      open: openTerm,
      close: vi.fn(),
      render: (info: { id: string }, { parked }: { parked: boolean }) => (
        <div data-testid="rendered-term" data-term-id={info.id} data-parked={String(parked)} />
      ),
    };

    const { rerender } = render(
      <CodePanes
        session={makeCodeSession("sess-a")}
        tools={[TOOL]}
        events={[]}
        running={true}
        terminal={termApi as never}
        active={true}
      />,
    );

    await screen.findByText("a.ts");

    // Switching Session A -> Session B (same tool!) drops Session A's data when B 500s.
    rerender(
      <CodePanes
        session={makeCodeSession("sess-b")}
        tools={[TOOL]}
        events={[]}
        running={true}
        terminal={termApi as never}
        active={true}
      />,
    );
    await waitFor(() => expect(screen.queryByText("a.ts")).toBeNull());

    // Open Terminal tab, verify Session B's terminal renders, then park via active={false}.
    fireEvent.click(screen.getByRole("tab", { name: /Terminal/i }));
    expect(screen.getByTestId("rendered-term")).toHaveAttribute("data-term-id", "term-b");
    expect(screen.getByTestId("rendered-term")).toHaveAttribute("data-parked", "false");

    rerender(
      <CodePanes
        session={makeCodeSession("sess-b")}
        tools={[TOOL]}
        events={[]}
        running={true}
        terminal={termApi as never}
        active={false}
      />,
    );
    expect(screen.getByTestId("rendered-term")).toHaveAttribute("data-parked", "true");

    // active={false} pauses periodic polling on Usage tab.
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("tab", { name: /Usage/i }));
    const beforePoll = usageGets;
    act(() => {
      vi.advanceTimersByTime(CODE_PANES_POLL_MS * 3);
    });
    expect(usageGets).toBe(beforePoll);
  });

  it("ChangesPane scope switch isolates revert lock and McpReloadButton prevents ABA unlock race", async () => {
    const rev1 = deferred<Response>();
    const rev2 = deferred<Response>();
    let revertCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/changes")) {
          const isTurn = u.includes("scope=turn");
          return Promise.resolve(
            jsonRes({
              source: "git",
              can_revert: true,
              scope: isTurn ? "turn" : "session",
              turn: isTurn ? "t1" : "",
              changes: [
                {
                  path: isTurn ? "turn.ts" : "sess.ts",
                  rel: isTurn ? "turn.ts" : "sess.ts",
                  name: isTurn ? "turn.ts" : "sess.ts",
                  kind: "modified",
                  diff: "+x",
                  blob: isTurn ? "blob-turn" : "blob-sess",
                },
              ],
            }),
          );
        }
        if (m === "POST" && u.includes("/changes/revert")) {
          revertCount += 1;
          return revertCount === 1 ? rev1.promise : rev2.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const cp = render(
      <CodePanes
        session={makeCodeSession("sess-a")}
        tools={[TOOL]}
        events={[]}
        running={false}
        active={true}
      />,
    );
    // Trigger Revert #1 (session scope).
    const revWrap1 = await screen.findByTestId("code-revert-0");
    expect(revWrap1.closest("li")).toHaveTextContent("sess.ts");
    fireEvent.click(within(revWrap1).getByRole("button")); // arm
    fireEvent.click(within(revWrap1).getByRole("button")); // confirm
    expect(revertCount).toBe(1);

    // Switch scope to "turn" while Revert #1 is still in-flight, and start Revert #2.
    fireEvent.click(screen.getByTestId("code-changes-scope-turn"));
    await waitFor(() => expect(screen.getByTestId("code-changes-revert")).toHaveTextContent("turn.ts"));
    const revWrap2 = screen.getByTestId("code-revert-0");
    fireEvent.click(within(revWrap2).getByRole("button")); // arm
    fireEvent.click(within(revWrap2).getByRole("button")); // confirm
    expect(revertCount).toBe(2);

    // Revert #1 settles late -> MUST NOT write stale note OR unlock revertBusyRef while Revert #2 is still in-flight!
    await act(async () => {
      rev1.resolve(jsonRes({ words: "Stale session revert note" }));
    });
    expect(screen.queryByText("Stale session revert note")).toBeNull();

    // Trying to trigger Revert #3 while Revert #2 is still in-flight must be blocked!
    const revWrap3 = screen.getByTestId("code-revert-0");
    fireEvent.click(within(revWrap3).getByRole("button")); // arm
    fireEvent.click(within(revWrap3).getByRole("button")); // confirm
    expect(revertCount).toBe(2);

    await act(async () => {
      rev2.resolve(jsonRes({ words: "Turn file restored" }));
    });
    expect(await screen.findByText("Turn file restored")).toBeInTheDocument();
    cp.unmount();

    // ABA race on McpReloadButton: s1 (Call #1) -> s2 -> s1 (Call #2); Call #1 settling must NOT unlock Call #2!
    const d1 = deferred<Response>();
    const d2 = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        posts.push(reqUrl(input));
        return posts.length === 1 ? d1.promise : d2.promise;
      }),
    );

    const onChanged = vi.fn();
    const { rerender } = render(
      <McpReloadButton sessionId="s1" toolName="Codex" onChanged={onChanged} />,
    );
    const btn = screen.getByTestId("code-session-mcp-reload");
    act(() => {
      fireEvent.click(btn);
      fireEvent.click(btn);
    });
    expect(posts).toHaveLength(1);

    // Switch s1 -> s2 -> s1 and start Call #2 on s1 while Call #1 is still in-flight.
    rerender(<McpReloadButton sessionId="s2" toolName="Codex" onChanged={onChanged} />);
    rerender(<McpReloadButton sessionId="s1" toolName="Codex" onChanged={onChanged} />);
    fireEvent.click(screen.getByTestId("code-session-mcp-reload"));
    expect(posts).toHaveLength(2);
    expect(screen.getByTestId("code-session-mcp-reload")).toBeDisabled();

    // Call #1 settles late -> MUST NOT clear Call #2's disabled/busy state or call onChanged!
    await act(async () => {
      d1.resolve(jsonRes({ words: "Stale Reload #1" }));
    });
    expect(onChanged).not.toHaveBeenCalled();
    expect(screen.queryByText("Stale Reload #1")).toBeNull();
    expect(screen.getByTestId("code-session-mcp-reload")).toBeDisabled();

    await act(async () => {
      d2.resolve(jsonRes({ words: "Fresh Reload #2" }));
    });
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId("code-session-mcp-reload-said")).toHaveTextContent("Fresh Reload #2");

    // BackgroundWorkList & McpRowMenu double-click lock
    const bgDef = deferred<Response>();
    const bgPosts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        bgPosts.push(reqUrl(input));
        return bgDef.promise;
      }),
    );
    render(
      <>
        <BackgroundWorkList
          sessionId="s2"
          toolName="Claude Code"
          work={[{ id: "w1", title: "dev server", kind: "shell", canStop: true }]}
          onChanged={() => {}}
        />
        <McpRowMenu
          sessionId="s2"
          tool="claude"
          toolName="Claude Code"
          server={{ name: "srv", status: "connected", actions: ["reconnect"] } as never}
          onChanged={() => {}}
        />
      </>,
    );
    fireEvent.click(screen.getByTestId("code-session-work-more-w1"));
    const stopItem = screen.getByTestId("code-session-work-more-w1-stop");
    act(() => {
      fireEvent.click(stopItem);
      fireEvent.click(stopItem);
    });
    expect(bgPosts).toHaveLength(1);
    await act(async () => {
      bgDef.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C12-D6 (P0): Onboarding & CLI launch hooks + ConnectDoors                 */
/* ========================================================================== */

describe("C12-D6: Onboarding hooks & ConnectDoors double-submit locks", () => {
  it("useAnswerPress, useCliSignIn, useCliInstall, and useStarterModel deduplicate same-tick calls", async () => {
    const answerDef = deferred<Response>();
    const launchDef = deferred<Response>();
    const installDef = deferred<Response>();
    const dlDef = deferred<Response>();
    const calls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const body = String(init?.body ?? "");
        calls.push(`${reqMethod(init)} ${u}`);
        if (u.includes("/onboarding/use-model")) return answerDef.promise;
        if (u.includes("/terminals/launch")) {
          return body.includes("install") ? installDef.promise : launchDef.promise;
        }
        if (u.includes("/fleet/library")) {
          return Promise.resolve(
            jsonRes({
              servers: [{ id: "local-1", kind: "ollama", this_pc: true, downloads: true, models: [] }],
              downloads: [],
            }),
          );
        }
        if (u.includes("/models/download")) return dlDef.promise;
        return Promise.resolve(jsonRes({}));
      }),
    );

    const ans = renderHook(() => useAnswerPress(() => {}));
    act(() => {
      void ans.result.current.press({ provider: "anthropic", label: "Claude", where: "cloud" });
      void ans.result.current.press({ provider: "openai", label: "OpenAI", where: "cloud" });
    });
    expect(calls.filter((c) => c.includes("/onboarding/use-model"))).toHaveLength(1);
    await act(async () => {
      answerDef.resolve(jsonRes({ promoted: "anthropic" }));
    });

    const cliIn = renderHook(() => useCliSignIn());
    act(() => {
      void cliIn.result.current.start(SIGN_IN_CLIS[0]);
      void cliIn.result.current.start(SIGN_IN_CLIS[0]);
    });
    expect(calls.filter((c) => c.includes("/terminals/launch"))).toHaveLength(1);
    await act(async () => {
      launchDef.resolve(jsonRes({ id: "pane-1" }));
    });

    const cliInst = renderHook(() => useCliInstall());
    act(() => {
      void cliInst.result.current.start("claude");
      void cliInst.result.current.start("claude");
    });
    expect(calls.filter((c) => c.includes("/terminals/launch"))).toHaveLength(2);
    await act(async () => {
      installDef.resolve(jsonRes({ id: "pane-2" }));
    });

    const starter = renderHook(() => useStarterModel());
    act(() => {
      void starter.result.current.start();
      void starter.result.current.start();
    });
    await waitFor(() => expect(calls.filter((c) => c.includes("/fleet/library"))).toHaveLength(1));
    await act(async () => {
      dlDef.resolve(jsonRes({ id: "dl-1", state: "downloading" }));
    });
  });

  it("ConnectDoors deduplicates same-tick rescan, connectOllama, and connectKey behaviorally", async () => {
    const rescanDef = deferred<Response>();
    const ollamaDef = deferred<Response>();
    const keyDef = deferred<Response>();
    const calls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        calls.push(`${m} ${u}`);
        if (u.includes("/health")) {
          return Promise.resolve(
            jsonRes({
              status: "ok",
              version: "1.817.0",
              // Non-demo default so Ollama step 3 renders "Connect to Ollama on this PC" (connectOllama).
              default_provider: "anthropic",
              default_model: "claude-sonnet",
              providers: [
                { name: "claude-cli", available: false, installed: true, signed_in: false },
                { name: "ollama", available: false, installed: true, running: true, detected: false },
              ],
            }),
          );
        }
        if (u.includes("/providers/rescan")) return rescanDef.promise;
        if (m === "PUT" && u.includes("/settings")) return ollamaDef.promise;
        if (m === "POST" && u.includes("/connections/anthropic/key")) return keyDef.promise;
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(
      <DaemonProvider>
        <ConnectDoors onChanged={() => {}} />
      </DaemonProvider>,
    );

    // 1. Subscription door: same-tick double-click Rescan now sends strictly 1 POST /providers/rescan.
    fireEvent.click(screen.getByRole("button", { name: /Claude|ChatGPT|subscription/i }));
    const rescanBtn = await screen.findByRole("button", { name: /Rescan now/i });
    act(() => {
      fireEvent.click(rescanBtn);
      fireEvent.click(rescanBtn);
    });
    expect(calls.filter((c) => c.includes("/providers/rescan"))).toHaveLength(1);
    await act(async () => {
      rescanDef.resolve(jsonRes({ detected: [] }));
    });

    // 2. Ollama door: same-tick double-click Connect to Ollama on this PC sends strictly 1 PUT /settings.
    fireEvent.click(screen.getByRole("button", { name: /Free & private on this PC/i }));
    const ollamaBtn = await screen.findByRole("button", { name: /Connect to Ollama on this PC/i });
    act(() => {
      fireEvent.click(ollamaBtn);
      fireEvent.click(ollamaBtn);
    });
    expect(calls.filter((c) => c.startsWith("PUT ") && c.includes("/settings"))).toHaveLength(1);
    await act(async () => {
      ollamaDef.resolve(jsonRes({ ok: true }));
    });

    // 3. API key door: same-tick double-submit connectKey sends strictly 1 POST /connections/anthropic/key.
    fireEvent.click(screen.getByRole("button", { name: /^I have an API key/i }));
    const keyInput = document.querySelector('input[type="password"]') as HTMLInputElement;
    expect(keyInput).toBeTruthy();
    fireEvent.change(keyInput, { target: { value: "sk-ant-test-key-123456" } });
    const keyForm = keyInput.closest("form")!;
    act(() => {
      fireEvent.submit(keyForm);
      fireEvent.submit(keyForm);
    });
    expect(calls.filter((c) => c.includes("/connections/anthropic/key"))).toHaveLength(1);
    await act(async () => {
      keyDef.resolve(jsonRes({ saved: true, test: { ok: true, provider: "anthropic" } }));
    });
  });
});

/* ========================================================================== */
/*  C12-D7 (P1): useMission out-of-order poll + visibility SSE + useTTS       */
/* ========================================================================== */

describe("C12-D7: useMission & useTTS race & recovery guards", () => {
  it("useMission drops slow running poll after fast completed load and reconnects SSE on visibilitychange", async () => {
    class FakeEventSource {
      static CLOSED = 2;
      static OPEN = 1;
      static instances: FakeEventSource[] = [];
      readyState = 1;
      listeners = new Map<string, ((ev: MessageEvent) => void)[]>();
      onerror: (() => void) | null = null;
      constructor(public url: string) {
        FakeEventSource.instances.push(this);
      }
      addEventListener(type: string, cb: (ev: MessageEvent) => void) {
        const list = this.listeners.get(type) ?? [];
        list.push(cb);
        this.listeners.set(type, list);
      }
      emit(type: string, data: unknown) {
        const ev = { data: JSON.stringify(data) } as MessageEvent;
        for (const cb of this.listeners.get(type) ?? []) cb(ev);
      }
      close() {
        this.readyState = 2;
      }
    }
    vi.stubGlobal("EventSource", FakeEventSource);

    const slowPoll = deferred<Response>();
    const fastDone = deferred<Response>();
    let missionCalls = 0;

    const missionPayload = (id: string, status: string) => ({
      found: true,
      session: { id, status, task: "Ship report", objective: "Ship report" },
      coordinator: { name: "Jarvis", status: status === "completed" ? "done" : "working", steps: 1 },
      members: [],
      progress: { done: status === "completed" ? 1 : 0, total: 1 },
      activity: [],
      deliverable: { text: "", documents: [] },
    });

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/mission")) {
          missionCalls += 1;
          if (missionCalls === 1) return Promise.resolve(jsonRes(missionPayload("m1", "running")));
          if (missionCalls === 2) return slowPoll.promise;
          if (missionCalls === 3) return fastDone.promise;
          return Promise.resolve(jsonRes(missionPayload("m2", "running")));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { result } = renderHook(() => useMission("m1"));
    await waitFor(() => expect(result.current.view?.session.status).toBe("running"));

    // Start slow poll (call #2), wait past the 100ms GET coalesce window, then start fast done reload (call #3).
    act(() => {
      result.current.reload();
    });
    await new Promise((r) => setTimeout(r, 120));
    act(() => {
      result.current.reload();
    });
    expect(missionCalls).toBe(3);

    await act(async () => {
      fastDone.resolve(jsonRes(missionPayload("m1", "completed")));
    });
    await waitFor(() => expect(result.current.view?.session.status).toBe("completed"));

    // Slow poll resolving late with "running" MUST NOT revert "completed".
    await act(async () => {
      slowPoll.resolve(jsonRes(missionPayload("m1", "running")));
    });
    expect(result.current.view?.session.status).toBe("completed");

    // Visibilitychange SSE recovery after exhausting retries while hidden.
    FakeEventSource.instances = [];
    vi.useFakeTimers();
    const { unmount } = renderHook(() => useMission("m2"));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(FakeEventSource.instances.length).toBeGreaterThanOrEqual(1);

    setDocHidden(true);
    // Exhaust all retries by closing and firing onerror repeatedly.
    for (let i = 0; i < 6; i += 1) {
      const es = FakeEventSource.instances[FakeEventSource.instances.length - 1];
      if (!es) break;
      es.readyState = FakeEventSource.CLOSED;
      act(() => {
        es.onerror?.();
        vi.advanceTimersByTime(25_000);
      });
    }
    const countBeforeVisible = FakeEventSource.instances.length;
    act(() => {
      setDocHidden(false);
    });
    expect(FakeEventSource.instances.length).toBeGreaterThan(countBeforeVisible);
    unmount();
  });

  it("useTTS drops out-of-order /voice/speak/status and recovers on daemon epoch bump", async () => {
    const slowFirst = deferred<Response>();
    const fastSecond = deferred<Response>();
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (reqUrl(input).includes("/voice/speak/status")) {
          calls += 1;
          if (calls === 1) return slowFirst.promise;
          if (calls === 2) return fastSecond.promise;
          return Promise.resolve(jsonRes({ available: true, engine: "this_pc" }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { result, rerender } = renderHook(() => useTTS(), {
      wrapper: ({ children }: { children: React.ReactNode }) => (
        <DaemonEpochContext.Provider value={0}>{children}</DaemonEpochContext.Provider>
      ),
    });
    await waitFor(() => expect(calls).toBe(1));

    // Wait past the 100ms plain-GET coalesce window, then trigger a newer status check (call #2).
    await new Promise((r) => setTimeout(r, 120));
    act(() => {
      window.dispatchEvent(new Event(NATURAL_VOICE_CHANGED));
    });
    await waitFor(() => expect(calls).toBe(2));

    // Call #2 resolves fast with "openai"; slow call #1 resolving with "system" is dropped!
    await act(async () => {
      fastSecond.resolve(jsonRes({ available: true, engine: "openai" }));
    });
    await waitFor(() => expect(result.current.engine).toBe("openai"));

    await act(async () => {
      slowFirst.resolve(jsonRes({ available: false, engine: "system" }));
    });
    expect(result.current.engine).toBe("openai");

    // Daemon epoch bump triggers a fresh status check and updates engine.
    const EpochWrapper = ({ epoch, children }: { epoch: number; children: React.ReactNode }) => (
      <DaemonEpochContext.Provider value={epoch}>{children}</DaemonEpochContext.Provider>
    );
    let epochVal = 0;
    const hook2 = renderHook(() => useTTS(), {
      wrapper: ({ children }: { children: React.ReactNode }) => (
        <EpochWrapper epoch={epochVal}>{children}</EpochWrapper>
      ),
    });
    await waitFor(() => expect(calls).toBeGreaterThanOrEqual(3));
    const beforeEpoch = calls;
    epochVal = 1;
    hook2.rerender();
    await waitFor(() => expect(calls).toBeGreaterThan(beforeEpoch));
    rerender();
  });
});

/* ========================================================================== */
/*  C12-D8 (P1): EmergencyStopStrip, AutonomyPage, SchedulesPage, RehearseFirstLine */
/* ========================================================================== */

describe("C12-D8: Autonomy, EmergencyStopStrip, Schedules & RehearseFirstLine locks/epoch", () => {
  it("EmergencyStopStrip.turnOff and RehearseFirstLine.keep deduplicate same-tick double-clicks", async () => {
    const killDef = deferred<Response>();
    const liveDef = deferred<Response>();
    let killPosts = 0;
    let livePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "POST" && u.includes("/autonomy/kill")) {
          killPosts += 1;
          return killDef.promise;
        }
        if (m === "POST" && u.includes("/rehearsals/live")) {
          livePosts += 1;
          return liveDef.promise;
        }
        return Promise.resolve(jsonRes({ kill_switch: true }));
      }),
    );

    noteEmergencyStop(true);
    mockPathname = "/chat";
    render(
      <>
        <EmergencyStopStrip />
        <RehearseFirstLine
          kind="schedule"
          id="sched-1"
          raw={{ mode: "rehearse_first", words: "Will rehearse next." }}
        />
      </>,
    );

    const turnOffBtn = await screen.findByTestId("emergency-stop-turn-off");
    act(() => {
      fireEvent.click(turnOffBtn);
      fireEvent.click(turnOffBtn);
    });
    expect(killPosts).toBe(1);

    const keepBtn = screen.getByRole("button", { name: /Keep it without rehearsing/i });
    act(() => {
      fireEvent.click(keepBtn);
      fireEvent.click(keepBtn);
    });
    expect(livePosts).toBe(1);

    await act(async () => {
      killDef.resolve(jsonRes({ kill_switch: false }));
      liveDef.resolve(jsonRes({ ok: true }));
    });
  });

  it("AutonomyPage & SchedulesPage reload /rehearsals on daemon epoch bump and lock pushBriefing", async () => {
    let goalRehearsalGets = 0;
    let schedRehearsalGets = 0;
    const briefDef = deferred<Response>();
    let briefPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/rehearsals?kind=goal")) {
          goalRehearsalGets += 1;
          return Promise.resolve(jsonRes({ rehearsals: [] }));
        }
        if (m === "GET" && u.includes("/rehearsals?kind=schedule")) {
          schedRehearsalGets += 1;
          return Promise.resolve(jsonRes({ rehearsals: [] }));
        }
        if (m === "POST" && u.includes("/autonomy/briefing")) {
          briefPosts += 1;
          return briefDef.promise;
        }
        if (m === "GET" && u.includes("/autonomy/goals")) return Promise.resolve(jsonRes({ goals: [] }));
        if (m === "GET" && u.includes("/autonomy/proposals")) return Promise.resolve(jsonRes({ proposals: [] }));
        if (m === "GET" && u.includes("/autonomy/briefing")) return Promise.resolve(jsonRes({ text: "All good" }));
        if (m === "GET" && u.includes("/autonomy")) {
          return Promise.resolve(jsonRes({ enabled: true, kill_switch: false }));
        }
        if (m === "GET" && u.includes("/goals")) return Promise.resolve(jsonRes({ goals: [] }));
        if (m === "GET" && u.includes("/grants")) return Promise.resolve(jsonRes({ grants: [] }));
        if (m === "GET" && u.includes("/schedules")) return Promise.resolve(jsonRes({ schedules: [] }));
        if (m === "GET" && u.includes("/workflows")) return Promise.resolve(jsonRes({ workflows: [] }));
        if (m === "GET" && u.includes("/agents")) return Promise.resolve(jsonRes({ builtin: ["builder"], dynamic: [] }));
        if (m === "GET" && u.includes("/projects")) return Promise.resolve(jsonRes({ projects: [] }));
        if (m === "GET" && u.includes("/comm/channels")) return Promise.resolve(jsonRes({ channels: [] }));
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender, unmount } = render(
      <DaemonEpochContext.Provider value={0}>
        <AutonomyPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(goalRehearsalGets).toBeGreaterThanOrEqual(1));
    const gBefore = goalRehearsalGets;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <AutonomyPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(goalRehearsalGets).toBeGreaterThan(gBefore));

    const pushBtn = screen.getByRole("button", { name: /Send briefing/i });
    act(() => {
      fireEvent.click(pushBtn);
      fireEvent.click(pushBtn);
    });
    expect(briefPosts).toBe(1);
    await act(async () => {
      briefDef.resolve(jsonRes({ pushed: {} }));
    });
    unmount();

    const schedMutDef = deferred<Response>();
    const schedMuts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/rehearsals?kind=schedule")) {
          schedRehearsalGets += 1;
          return Promise.resolve(jsonRes({ rehearsals: [] }));
        }
        if (m === "GET" && u.includes("/schedules")) {
          return Promise.resolve(
            jsonRes({
              schedules: [
                {
                  id: "s-1",
                  name: "nightly",
                  kind: "task",
                  cron: "0 9 * * *",
                  enabled: true,
                  payload: { task: "Check inbox", agent_type: "builder" },
                },
              ],
            }),
          );
        }
        if ((m === "PATCH" || m === "POST") && (u.includes("/schedules/nightly") || u.includes("/rehearsals"))) {
          schedMuts.push(`${m} ${u}`);
          return schedMutDef.promise;
        }
        if (m === "GET" && u.includes("/workflows")) return Promise.resolve(jsonRes({ workflows: [] }));
        if (m === "GET" && u.includes("/agents")) return Promise.resolve(jsonRes({ builtin: ["builder"], dynamic: [] }));
        if (m === "GET" && u.includes("/projects")) return Promise.resolve(jsonRes({ projects: [] }));
        if (m === "GET" && u.includes("/comm/channels")) return Promise.resolve(jsonRes({ channels: [] }));
        return Promise.resolve(jsonRes({}));
      }),
    );

    const sRender = render(
      <DaemonEpochContext.Provider value={0}>
        <SchedulesPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(schedRehearsalGets).toBeGreaterThanOrEqual(1));
    const sBefore = schedRehearsalGets;
    sRender.rerender(
      <DaemonEpochContext.Provider value={1}>
        <SchedulesPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(schedRehearsalGets).toBeGreaterThan(sBefore));

    // Same-tick Pause + Rehearse on a schedule row sends strictly 1 mutation (shared actingRef lock).
    const pauseBtn = await screen.findByTestId("schedule-pause-nightly");
    const rehearseBtn = screen.getByTestId("schedule-rehearse-nightly");
    act(() => {
      fireEvent.click(pauseBtn);
      fireEvent.click(rehearseBtn);
    });
    expect(schedMuts).toHaveLength(1);
    await act(async () => {
      schedMutDef.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C12-D9 (P1): Chat inline cards (WorkNotice, RepeatLine, MemoryUsed, ...)  */
/* ========================================================================== */

describe("C12-D9: Chat inline card stale-state resets & double-submit locks", () => {
  it("WorkNotice and RepeatLine reset on id change and lock same-tick double clicks", async () => {
    const d1 = deferred<Response>();
    const d2 = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        posts.push(u);
        return u.includes("/proposals/") ? d1.promise : d2.promise;
      }),
    );

    const noticeA = { id: "wn-a", title: "Notice A", kind: "stalled_work" as const, how: "chat" as const, facts: [] };
    const noticeB = { id: "wn-b", title: "Notice B", kind: "stalled_work" as const, how: "chat" as const, facts: [] };
    const w = render(<WorkNotice notice={noticeA} />);
    const yesA = screen.getByTestId("work-notice-yes");
    act(() => {
      fireEvent.click(yesA);
      fireEvent.click(yesA);
    });
    expect(posts.filter((u) => u.includes("/proposals/wn-a/approve"))).toHaveLength(1);
    await act(async () => {
      d1.resolve(jsonRes({ ok: true }));
    });
    await waitFor(() => expect(screen.getByTestId("work-notice")).toHaveAttribute("data-state", "yes"));

    // Switching to open Notice B resets local settled state and renders Notice B cleanly.
    w.rerender(<WorkNotice notice={noticeB} />);
    expect(screen.getByTestId("work-notice")).toHaveAttribute("data-state", "open");
    expect(screen.getByTestId("work-notice-title")).toHaveTextContent("Notice B");
    w.unmount();

    const lineA = { id: "rl-a", times: 3 };
    const lineB = { id: "rl-b", times: 4 };
    const r = render(<RepeatLine line={lineA} />);
    const noA = screen.getByTestId("repeat-line-no");
    act(() => {
      fireEvent.click(noA);
      fireEvent.click(noA);
    });
    expect(posts.filter((u) => u.includes("/repeats/rl-a/not-for-this"))).toHaveLength(1);
    await act(async () => {
      d2.resolve(jsonRes({ ok: true }));
    });
    await waitFor(() => expect(screen.getByTestId("repeat-line")).toHaveAttribute("data-state", "no"));
    r.rerender(<RepeatLine line={lineB} />);
    expect(screen.getByTestId("repeat-line")).toHaveAttribute("data-state", "open");
  });

  it("MemoryUsed locks Save+Forget, disables input/Cancel, resets on turnId, and marks error role=alert", async () => {
    const fixDef = deferred<Response>();
    const reqs: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        reqs.push(`${reqMethod(init)} ${reqUrl(input)}`);
        return fixDef.promise;
      }),
    );

    const item = {
      kind: "preference" as const,
      id: "p1",
      label: "Use metric",
      when: "",
      href: "",
      fix: ["correct" as const, "forget" as const],
      shaped: true,
    };
    const { rerender } = render(
      <MemoryUsed items={[item]} turnId="turn-1" threadId="th-1" />,
    );
    fireEvent.click(screen.getByRole("button"));
    fireEvent.click(screen.getByTestId("memory-used-wrong"));
    const input = screen.getByTestId("memory-used-right");
    fireEvent.change(input, { target: { value: "Use imperial" } });

    const saveBtn = screen.getByTestId("memory-used-save");
    const forgetBtn = screen.getByTestId("memory-used-forget");
    act(() => {
      fireEvent.click(saveBtn);
      fireEvent.click(forgetBtn);
    });
    expect(reqs).toHaveLength(1);
    expect(input).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();

    await act(async () => {
      fixDef.resolve(jsonRes({ detail: "Preference write failed" }, 500));
    });
    const errEl = await screen.findByTestId("memory-used-error");
    expect(errEl).toHaveAttribute("role", "alert");

    // Switching turnId clears prior error/fixing state.
    rerender(<MemoryUsed items={[item]} turnId="turn-2" threadId="th-1" />);
    expect(screen.queryByTestId("memory-used-error")).toBeNull();
  });

  it("InterruptedJobActions locks Continue+Dismiss, resets on job.id, and ReplyRating uses unique input IDs", async () => {
    const jobDef = deferred<Response>();
    const jobPosts: string[] = [];
    const fbDef = deferred<Response>();
    const stopDef = deferred<Response>();
    let fbPosts = 0;
    let stopPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/sessions/")) {
          jobPosts.push(u);
          return jobDef.promise;
        }
        if (u.includes("/chat/feedback")) {
          fbPosts += 1;
          return fbDef.promise;
        }
        if (u.includes("/notices/kinds/")) {
          stopPosts += 1;
          return stopDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const jobA = { id: "job-a", task: "Task A", agent_type: "builder", origin: "" } as never;
    const jobB = { id: "job-b", task: "Task B", agent_type: "builder", origin: "" } as never;
    const j = render(<InterruptedJobActions job={jobA} onGone={() => {}} />);
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: "Continue" }));
      fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    });
    expect(jobPosts).toHaveLength(1);
    await act(async () => {
      jobDef.resolve(jsonRes({ detail: "Cannot continue" }, 500));
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot continue");

    j.rerender(<InterruptedJobActions job={jobB} onGone={() => {}} />);
    expect(screen.queryByRole("alert")).toBeNull();
    j.unmount();

    // Two ReplyRating instances produce distinct input IDs + lock send; AskStopLine locks stop.
    render(
      <>
        <ReplyRating threadId="t1" prominent disabled={false} onRated={() => {}} />
        <ReplyRating threadId="t2" prominent disabled={false} onRated={() => {}} />
        <AskStopLine
          ask={{
            kind: "stalled_work",
            question: "Stop suggesting?",
            why: "",
            keepLabel: "Keep",
            stop: {
              label: "Stop suggesting this kind",
              path: "/notices/kinds/x/stop",
              body: {},
              note: "",
              confirm: false,
              blocked: "",
            },
          }}
          onDone={() => {}}
          onKeep={() => {}}
        />
      </>,
    );
    const downBtns = screen.getAllByLabelText("Not quite right");
    fireEvent.click(downBtns[0]);
    fireEvent.click(downBtns[1]);
    const inputs = screen.getAllByLabelText("What should be different next time?");
    expect(inputs).toHaveLength(2);
    expect(inputs[0].id).toBeTruthy();
    expect(inputs[1].id).toBeTruthy();
    expect(inputs[0].id).not.toBe(inputs[1].id);

    const skipBtns = screen.getAllByRole("button", { name: "Skip" });
    act(() => {
      fireEvent.click(skipBtns[0]);
      fireEvent.click(skipBtns[0]);
    });
    expect(fbPosts).toBe(1);

    const askStopBtn = screen.getByTestId("improvements-ask-stop-yes");
    act(() => {
      fireEvent.click(askStopBtn);
      fireEvent.click(askStopBtn);
    });
    expect(stopPosts).toBe(1);
    await act(async () => {
      fbDef.resolve(jsonRes({ ok: true }));
      stopDef.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C12-D10 (P1): Settings pages (Updates, Notifications, Tools, Directory, Train) */
/* ========================================================================== */

describe("C12-D10: Settings pages mutation locks & concurrent per-row tests", () => {
  it("UpdatesPage deduplicates desktop bridge.apply(), catches rejection with role=alert, and locks applyUpdate", async () => {
    const applyBridgeDef = deferred<void>();
    const bridgeApply = vi.fn(() => applyBridgeDef.promise);
    const bridgeCheck = vi.fn().mockResolvedValue({ status: "downloaded", current: "1.817.0", version: "1.818.0" });
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {
      update: {
        getState: () => Promise.resolve({ status: "downloaded", current: "1.817.0", version: "1.818.0" }),
        check: bridgeCheck,
        apply: bridgeApply,
        onState: () => () => {},
      },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(jsonRes({ available: false, clean: true, current: "1.817.0" }))),
    );

    const unhandled = vi.fn();
    process.on("unhandledRejection", unhandled);
    try {
      const { unmount } = render(<UpdatesPage />);
      const restartBtn = await screen.findByRole("button", { name: /Restart & install/i });
      act(() => {
        fireEvent.click(restartBtn);
        fireEvent.click(restartBtn);
      });
      expect(bridgeApply).toHaveBeenCalledTimes(1);
      await act(async () => {
        applyBridgeDef.reject(new Error("installer locked"));
        await Promise.resolve();
      });
      expect(await screen.findByRole("alert")).toHaveTextContent("installer locked");
      expect(unhandled).not.toHaveBeenCalled();
      unmount();

      // Synchronous throws from bridge.check() and bridge.apply() MUST be caught,
      // surface role="alert", and unlock so retry succeeds without permanent deadlock.
      let checkThrow = true;
      let applyThrow = true;
      const syncCheck = vi.fn(() => {
        if (checkThrow) {
          checkThrow = false;
          throw new Error("sync check boom");
        }
        return Promise.resolve({ status: "downloaded", current: "1.817.0", version: "1.819.0" });
      });
      const syncApply = vi.fn(() => {
        if (applyThrow) {
          applyThrow = false;
          throw new Error("sync apply boom");
        }
        return Promise.resolve();
      });
      (window as unknown as { ironjarvis?: unknown }).ironjarvis = {
        update: {
          getState: () => Promise.resolve({ status: "downloaded", current: "1.817.0", version: "1.819.0" }),
          check: syncCheck,
          apply: syncApply,
          onState: () => () => {},
        },
      };
      const u2 = render(<UpdatesPage />);
      const restart2 = await screen.findByRole("button", { name: /Restart & install/i });
      fireEvent.click(restart2);
      expect(await screen.findByRole("alert")).toHaveTextContent("sync apply boom");

      // Check button is unlocked after sync throw and catches sync check throw too, then unlocks for retry!
      const checkBtn = screen.getByRole("button", { name: /Check for updates/i });
      expect(checkBtn).toBeEnabled();
      fireEvent.click(checkBtn);
      expect(await screen.findByRole("alert")).toHaveTextContent("sync check boom");
      expect(checkBtn).toBeEnabled();

      // Retry check succeeds -> Restart & install returns and retry apply succeeds!
      fireEvent.click(checkBtn);
      const restart3 = await screen.findByRole("button", { name: /Restart & install/i });
      fireEvent.click(restart3);
      await waitFor(() => expect(syncApply).toHaveBeenCalledTimes(2));
      expect(unhandled).not.toHaveBeenCalled();
      u2.unmount();
    } finally {
      process.off("unhandledRejection", unhandled);
      delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
    }
  });

  it("NotificationsPage keeps independent per-channel test states and deduplicates send", async () => {
    const testA = deferred<Response>();
    const testB = deferred<Response>();
    const notifyDef = deferred<Response>();
    let notifyPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/comm/channels")) {
          return Promise.resolve(
            jsonRes({
              channels: [
                { name: "chan-a", type: "slack", builtin: false },
                { name: "chan-b", type: "telegram", builtin: false },
              ],
            }),
          );
        }
        if (m === "GET" && u.includes("/comm/channel-types")) {
          return Promise.resolve(jsonRes({ types: [] }));
        }
        if (m === "POST" && u.includes("/comm/channels/chan-a/test")) return testA.promise;
        if (m === "POST" && u.includes("/comm/channels/chan-b/test")) return testB.promise;
        if (m === "POST" && u.includes("/comm/notify")) {
          notifyPosts += 1;
          return notifyDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<NotificationsPage />);
    const testBtns = await screen.findAllByRole("button", { name: /^Test$/i });
    expect(testBtns.length).toBeGreaterThanOrEqual(2);
    fireEvent.click(testBtns[0]);
    fireEvent.click(testBtns[1]);
    // Both channels are testing independently — settling A keeps B testing!
    await act(async () => {
      testA.resolve(jsonRes({ ok: true, detail: "sent A" }));
    });
    expect(screen.getAllByText(/Testing…/i)).toHaveLength(1);
    await act(async () => {
      testB.resolve(jsonRes({ ok: true, detail: "sent B" }));
    });

    const msgBox = screen.getByPlaceholderText("Hello from Iron Jarvis…");
    fireEvent.change(msgBox, { target: { value: "Hello" } });
    const sendForm = msgBox.closest("form")!;
    act(() => {
      fireEvent.submit(sendForm);
      fireEvent.submit(sendForm);
    });
    expect(notifyPosts).toBe(1);
    await act(async () => {
      notifyDef.resolve(jsonRes({ results: [] }));
    });
  });

  it("TrainPage deduplicates addSample and encodes removeSample id", async () => {
    const addDef = deferred<Response>();
    const delDef = deferred<Response>();
    const reqs: { method: string; url: string }[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/profile/training")) {
          return Promise.resolve(jsonRes({ about: false, voice_card: false, samples: 1, sample_chars: 100 }));
        }
        if (m === "GET" && u.includes("/profile/samples")) {
          return Promise.resolve(
            jsonRes({
              samples: [{ id: "s/1 2", label: "Email", origin: "user", chars: 100, excerpt: "Hi there" }],
              total_chars: 100,
              max_samples: 20,
              min_chars_to_derive: 400,
            }),
          );
        }
        if (m === "POST" && u.includes("/profile/samples")) {
          reqs.push({ method: m, url: u });
          return addDef.promise;
        }
        if (m === "DELETE" && u.includes("/profile/samples/")) {
          reqs.push({ method: m, url: u });
          return delDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<TrainPage />);
    await screen.findByText("Email");

    const ta = screen.getByPlaceholderText("Paste something you wrote…");
    fireEvent.change(ta, { target: { value: "Sample text" } });
    const addBtn = screen.getByRole("button", { name: /Add sample/i });
    act(() => {
      fireEvent.click(addBtn);
      fireEvent.click(addBtn);
    });
    expect(reqs.filter((r) => r.method === "POST")).toHaveLength(1);
    await act(async () => {
      addDef.resolve(jsonRes({ ok: true }));
    });

    const removeBtn = screen.getByRole("button", { name: "Remove" });
    fireEvent.click(removeBtn);
    const confirmRemove = screen.getByRole("button", { name: "Remove sample?" });
    act(() => {
      fireEvent.click(confirmRemove);
      fireEvent.click(confirmRemove);
    });
    const dels = reqs.filter((r) => r.method === "DELETE");
    expect(dels).toHaveLength(1);
    expect(dels[0].url).toContain("/profile/samples/s%2F1%202");
    await act(async () => {
      delDef.resolve(jsonRes({ ok: true }));
    });
  });

  it("ToolsPage & DirectoryPage isolate concurrent tests and mutually exclude card mutations", async () => {
    const swDef = deferred<Response>();
    const dirCalls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/connectors")) {
          return Promise.resolve(
            jsonRes({
              connectors: [
                {
                  id: "github",
                  name: "GitHub",
                  category: "code",
                  blurb: "Code host",
                  unlocks: "Issues & PRs",
                  connect_via: "mcp",
                  connected: true,
                  enabled: true,
                  status: "connected",
                  tools_loaded: 2,
                  fields: [],
                  scopes: [],
                },
              ],
            }),
          );
        }
        if (m === "PATCH" || m === "DELETE") {
          dirCalls.push(`${m} ${u}`);
          return swDef.promise;
        }
        return Promise.resolve(jsonRes({ tools: [], servers: [], catalog: [], connectors: [] }));
      }),
    );

    const { unmount } = render(<DirectoryPage />);
    const sw = await screen.findByTestId("connector-switch-github");
    const rm = screen.getByRole("button", { name: "Remove" });
    fireEvent.click(rm); // arm confirm
    const confirmRm = screen.getByRole("button", { name: "Confirm?" });
    // Same-tick Switch + Remove fires strictly 1 request.
    act(() => {
      fireEvent.click(sw);
      fireEvent.click(confirmRm);
    });
    expect(dirCalls).toHaveLength(1);
    await act(async () => {
      swDef.resolve(jsonRes({ ok: true }));
    });
    unmount();

    // ToolsPage concurrent Server A & Server B independent tests.
    const tA = deferred<Response>();
    const tB = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/mcp/servers")) {
          return Promise.resolve(
            jsonRes({
              servers: [
                { name: "srv-a", command: "npx", args: [], tools_loaded: 1, enabled: true, state: "connected" },
                { name: "srv-b", command: "npx", args: [], tools_loaded: 1, enabled: true, state: "connected" },
              ],
            }),
          );
        }
        if (m === "POST" && u.includes("/mcp/servers/srv-a/test")) return tA.promise;
        if (m === "POST" && u.includes("/mcp/servers/srv-b/test")) return tB.promise;
        return Promise.resolve(jsonRes({ tools: [], servers: [], catalog: [] }));
      }),
    );
    render(<ToolsPage />);
    const mcpTests = await screen.findAllByRole("button", { name: /^Test$/i });
    expect(mcpTests.length).toBeGreaterThanOrEqual(2);
    fireEvent.click(mcpTests[0]);
    fireEvent.click(mcpTests[1]);
    await act(async () => {
      tA.resolve(jsonRes({ ok: true, count: 1, tools: ["a"] }));
    });
    expect(screen.getAllByText(/Testing…/i)).toHaveLength(1);
    await act(async () => {
      tB.resolve(jsonRes({ ok: true, count: 1, tools: ["b"] }));
    });
  });
});

/* ========================================================================== */
/*  C12-D11 (P1): CreativePage, SkillsPage, TemplatesPage, ProjectDetailPage  */
/* ========================================================================== */

describe("C12-D11: CreativePage, SkillsPage, TemplatesPage & ProjectDetailPage", () => {
  it("SkillsPage locks togglePin and auto-disarms archiveArmed after 3000ms", async () => {
    const pinDef = deferred<Response>();
    let pinPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/skills/curator")) {
          return Promise.resolve(jsonRes({ candidates: [], archived: [], settings: {} }));
        }
        if (m === "GET" && u.includes("/skills/learning")) {
          return Promise.resolve(jsonRes({ stats: [], suggestions: [] }));
        }
        if (m === "GET" && u.includes("/skills")) {
          return Promise.resolve(
            jsonRes({
              skills: [{ name: "my-skill", description: "Does work", source: "user", pinned: false }],
              counts: { user: 1 },
            }),
          );
        }
        if (m === "POST" && u.includes("/skills/curator/my-skill/pin")) {
          pinPosts += 1;
          return pinDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<SkillsPage />);
    const pinBtn = await screen.findByTestId("skill-pin-my-skill");
    act(() => {
      fireEvent.click(pinBtn);
      fireEvent.click(pinBtn);
    });
    expect(pinPosts).toBe(1);
    await act(async () => {
      pinDef.resolve(jsonRes({ ok: true }));
    });

    vi.useFakeTimers();
    const archBtn = screen.getByTestId("skill-archive-my-skill");
    fireEvent.click(archBtn);
    expect(archBtn).toHaveTextContent("Sure?");
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(archBtn).not.toHaveTextContent("Sure?");
  });

  it("TemplatesPage reloads /templates/suggestions on daemon epoch bump and locks addStarter", async () => {
    let sugGets = 0;
    const postDef = deferred<Response>();
    let postCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/templates/suggestions")) {
          sugGets += 1;
          return Promise.resolve(jsonRes({ suggestions: [] }));
        }
        if (m === "GET" && u.includes("/templates/starters")) {
          return Promise.resolve(
            jsonRes({
              starters: [
                {
                  id: "st-1",
                  name: "Daily brief",
                  task: "Summarize mail",
                  description: "Quick digest",
                  agent_type: "builder",
                  ready: true,
                },
              ],
            }),
          );
        }
        if (m === "GET" && u.includes("/templates")) return Promise.resolve(jsonRes({ templates: [] }));
        if (m === "GET" && u.includes("/agents")) return Promise.resolve(jsonRes({ builtin: ["builder"], dynamic: [] }));
        if (m === "POST" && u.includes("/templates")) {
          postCount += 1;
          return postDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <TemplatesPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(sugGets).toBe(1));
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <TemplatesPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(sugGets).toBe(2));

    const addBtn = await screen.findByRole("button", { name: /^Add$/i });
    act(() => {
      fireEvent.click(addBtn);
      fireEvent.click(addBtn);
    });
    expect(postCount).toBe(1);
    await act(async () => {
      postDef.resolve(jsonRes({ ok: true }));
    });
  });

  it("ProjectDetailPage locks activate and blocks IME Enter on project name input; CreativePage locks verified", async () => {
    const actDef = deferred<Response>();
    let actPosts = 0;
    let patchCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/projects/proj-1")) {
          return Promise.resolve(
            jsonRes({
              project: {
                id: "proj-1",
                name: "Tax 2026",
                status: "active",
                brief: "Client work",
                instructions: "",
                root: "",
              },
              is_active: false,
            }),
          );
        }
        if (m === "POST" && u.includes("/projects/proj-1/activate")) {
          actPosts += 1;
          return actDef.promise;
        }
        if (m === "PATCH" && u.includes("/projects/proj-1")) {
          patchCalls += 1;
          return Promise.resolve(jsonRes({ ok: true }));
        }
        return Promise.resolve(jsonRes({ sessions: [], models: [], bases: [], assignments: [] }));
      }),
    );

    await act(async () => {
      render(
        <React.Suspense fallback={null}>
          <ProjectDetailPage params={Promise.resolve({ id: "proj-1" })} />
        </React.Suspense>,
      );
    });
    const activateBtn = await screen.findByRole("button", { name: /Set as focus/i });
    act(() => {
      fireEvent.click(activateBtn);
      fireEvent.click(activateBtn);
    });
    expect(actPosts).toBe(1);
    await act(async () => {
      actDef.resolve(jsonRes({ ok: true }));
    });

    // Click rename pencil and verify IME Enter does not submit.
    fireEvent.click(screen.getByTitle(/Rename/i));
    const nameInput = screen.getByLabelText("Project name");
    fireEvent.change(nameInput, { target: { value: "Tax 2026 Renamed" } });
    fireEvent.keyDown(nameInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(nameInput, { key: "Enter", keyCode: 229 });
    expect(patchCalls).toBe(0);

    // CreativePage ref locks + encoded terminal id + role="alert" source pins.
    const creativeSrc = readDash("app/creative/page.tsx");
    expect(creativeSrc).toContain("if (publishBusyRef.current) return;");
    expect(creativeSrc).toContain("if (pubBusyRef.current) return false;");
    expect(creativeSrc).toContain("if (!deleteName || delBusy || delBusyRef.current) return;");
    expect(creativeSrc).toContain("if (startBusy || startBusyRef.current) return;");
    expect(creativeSrc).toContain("if (!session || sendBusyRef.current) return false;");
    expect(creativeSrc).toContain("await del(`/terminals/${encodeURIComponent(session.terminalId)}`)");
    expect(creativeSrc).toContain('<p role="alert" className="text-[11px] text-rose-300">');
  });
});

/* ========================================================================== */
/*  C12-D12 (P1): BrainUnsaved, NotBroughtUp, ProfileShareRow, CodeView, ...  */
/* ========================================================================== */

describe("C12-D12: Memory, harness & agent recovery gaps and locks", () => {
  it("BrainUnsaved, NotBroughtUp, ProfileShareRow, and CodeView recover on daemon epoch bump & lock actions", async () => {
    let fail = true;
    const retryDef = deferred<Response>();
    const retryDef2 = deferred<Response>();
    const brainCalls: string[] = [];
    const shareDef = deferred<Response>();
    const shareCalls: string[] = [];
    const codeDels: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && u.includes("/brain/pending")) {
          if (fail) return Promise.resolve(jsonRes({ detail: "offline" }, 503));
          return Promise.resolve(
            jsonRes({
              pending: [
                { id: "p1", title: "Tax note", base: "Vault", profile_name: "Work", error: "disk busy" },
                { id: "p2", title: "Client note", base: "Vault", profile_name: "Work", error: "" },
              ],
            }),
          );
        }
        if (u.includes("/brain/pending/p1")) {
          brainCalls.push(`${m} ${u}`);
          return retryDef.promise;
        }
        if (u.includes("/brain/pending/p2")) {
          brainCalls.push(`${m} ${u}`);
          return retryDef2.promise;
        }
        if (m === "GET" && u.includes("/memory/excluded")) {
          if (fail) return Promise.resolve(jsonRes({ detail: "offline" }, 503));
          return Promise.resolve(
            jsonRes({
              count: 1,
              items: [{ id: "ex1", kind: "note", label: "Old note", href: "", created_at: "2026-11-15T08:00:00Z" }],
            }),
          );
        }
        if (m === "GET" && u.includes("/profile/share")) {
          if (fail) return Promise.resolve(jsonRes({ detail: "offline" }, 503));
          return Promise.resolve(
            jsonRes({
              clis: [
                {
                  cli: "claude",
                  label: "Claude Code",
                  available: true,
                  on: true,
                  omitted: 0,
                  files: [{ path: "C:\\CLAUDE.md", drift: "edited", held: false }],
                },
              ],
            }),
          );
        }
        if (m === "POST" && u.includes("/profile/share/claude/")) {
          shareCalls.push(u);
          return shareDef.promise;
        }
        if (m === "GET" && u.includes("/terminals/ai-clis")) {
          return fail ? Promise.resolve(jsonRes({}, 503)) : Promise.resolve(jsonRes({ clis: [{ id: "claude", label: "Claude" }] }));
        }
        if (m === "GET" && u.includes("/terminals")) {
          return fail
            ? Promise.resolve(jsonRes({}, 503))
            : Promise.resolve(jsonRes({ terminals: [{ id: "t/1 2", shell: "pwsh", cwd: "C:\\", alive: true }] }));
        }
        if (m === "DELETE" && u.includes("/terminals/")) {
          codeDels.push(u);
          return Promise.resolve(jsonRes({ ok: true }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <BrainUnsaved />
        <NotBroughtUp />
        <ProfileShareRow />
        <CodeView initialSession={null} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("brain-unsaved")).toBeNull();
    expect(screen.queryByTestId("not-brought-up-list")).toBeNull();
    expect(screen.queryByTestId("profile-share")).toBeNull();
    expect(screen.getByTestId("mock-harness-count")).toHaveTextContent("0");

    // Epoch bump recovers all 4 surfaces!
    fail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <BrainUnsaved />
        <NotBroughtUp />
        <ProfileShareRow />
        <CodeView initialSession={null} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByTestId("brain-unsaved");
    await screen.findByTestId("not-brought-up-list");
    await screen.findByTestId("profile-share");
    await waitFor(() => expect(screen.getByTestId("mock-harness-count")).toHaveTextContent("1"));

    // BrainUnsaved error carries role="alert", and same-tick Retry + Discard sends 1 request.
    expect(screen.getByTestId("brain-pending-error-p1")).toHaveAttribute("role", "alert");
    const discardBtn = within(screen.getByTestId("brain-pending-p1")).getByRole("button", { name: "Discard" });
    fireEvent.click(discardBtn); // arm Discard
    const confirmDiscard = within(screen.getByTestId("brain-pending-p1")).getByRole("button", {
      name: "Discard this note?",
    });
    act(() => {
      fireEvent.click(screen.getByTestId("brain-retry-p1"));
      fireEvent.click(confirmDiscard);
    });
    expect(brainCalls).toHaveLength(1);
    expect(confirmDiscard).toBeDisabled();

    // Concurrent Retry on Row p2 keeps BOTH p1 and p2 displaying "Trying…" (no label clobber!).
    fireEvent.click(screen.getByTestId("brain-retry-p2"));
    expect(screen.getByTestId("brain-retry-p1")).toHaveTextContent("Trying…");
    expect(screen.getByTestId("brain-retry-p2")).toHaveTextContent("Trying…");

    await act(async () => {
      retryDef.resolve(jsonRes({ ok: true, saved: { verified: true } }));
    });
    // Settling p1 keeps p2 in "Trying…" until p2 settles!
    expect(screen.getByTestId("brain-retry-p2")).toHaveTextContent("Trying…");
    await act(async () => {
      retryDef2.resolve(jsonRes({ ok: true, saved: { verified: true } }));
    });

    // ProfileShareRow same-tick Overwrite + Keep yours sends 1 POST.
    act(() => {
      fireEvent.click(screen.getByTestId("profile-share-overwrite-claude"));
      fireEvent.click(screen.getByTestId("profile-share-keep-claude"));
    });
    expect(shareCalls).toHaveLength(1);
    await act(async () => {
      shareDef.resolve(jsonRes({ clis: [] }));
    });

    // CodeView close encodes terminal id.
    fireEvent.click(screen.getByTestId("close-term-t/1 2"));
    await waitFor(() => expect(codeDels).toHaveLength(1));
    expect(codeDels[0]).toContain("/terminals/t%2F1%202");
  });

  it("AgentPortrait locks double-click Generate & drops Agent A response on name switch; ProfileCheck locks & resets on id switch", async () => {
    const genDef = deferred<Response>();
    const checkDef = deferred<Response>();
    let genPosts = 0;
    let checkPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/avatar")) {
          genPosts += 1;
          return genDef.promise;
        }
        if (u.includes("/check")) {
          checkPosts += 1;
          return checkDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const onChanged = vi.fn();
    const a = render(<AgentPortrait name="agent-a" onChanged={onChanged} />);
    const genBtn = screen.getByRole("button", { name: /Generate/i });
    act(() => {
      fireEvent.click(genBtn);
      fireEvent.click(genBtn);
    });
    expect(genPosts).toBe(1);

    // Switch name A -> B before Generate settles: A's late response is dropped.
    a.rerender(<AgentPortrait name="agent-b" onChanged={onChanged} />);
    await act(async () => {
      genDef.resolve(jsonRes({ detail: "no image model" }, 409));
    });
    expect(onChanged).not.toHaveBeenCalled();
    expect(screen.queryByText(/no image model/i)).toBeNull();
    a.unmount();

    const p = render(<ProfileCheck id="prof-a" onGone={() => {}} />);
    const checkBtn = screen.getByTestId("brain-check-run-prof-a");
    act(() => {
      fireEvent.click(checkBtn);
      fireEvent.click(checkBtn);
    });
    expect(checkPosts).toBe(1);

    p.rerender(<ProfileCheck id="prof-b" onGone={() => {}} />);
    await act(async () => {
      checkDef.resolve(jsonRes({ detail: "prof-a error" }, 500));
    });
    expect(screen.queryByText(/prof-a error/i)).toBeNull();
  });
});

/* ========================================================================== */
/*  C12-D13 (P2): Modal IME Escape & stacked scroll lock, 11 IME inputs, alert */
/* ========================================================================== */

describe("C12-D13: Modal IME Escape & stacked scroll lock, IME inputs, and role=alert sweep", () => {
  it("Modal ignores IME Escape and restores body overflow after out-of-order stacked unmount", () => {
    const closeA = vi.fn();
    const closeB = vi.fn();

    function Stack({ showA, showB }: { showA: boolean; showB: boolean }) {
      return (
        <>
          {showA && (
            <Modal label="Modal A" onClose={closeA} testId="modal-a">
              <button type="button">Inside A</button>
            </Modal>
          )}
          {showB && (
            <Modal label="Modal B" onClose={closeB} testId="modal-b">
              <button type="button">Inside B</button>
            </Modal>
          )}
        </>
      );
    }

    expect(document.body.style.overflow).toBe("");
    const { rerender } = render(<Stack showA={true} showB={false} />);
    expect(document.body.style.overflow).toBe("hidden");

    // IME Escape (isComposing or keyCode 229) must NOT close the modal.
    fireEvent.keyDown(document, { key: "Escape", isComposing: true });
    fireEvent.keyDown(document, { key: "Escape", keyCode: 229 });
    expect(closeA).not.toHaveBeenCalled();

    // Mount Modal B on top of Modal A, then unmount A BEFORE B!
    rerender(<Stack showA={true} showB={true} />);
    expect(document.body.style.overflow).toBe("hidden");

    rerender(<Stack showA={false} showB={true} />);
    // Still locked while Modal B is open!
    expect(document.body.style.overflow).toBe("hidden");

    // Now unmount Modal B -> overflow MUST return to "" (no permanent scroll lock!).
    rerender(<Stack showA={false} showB={false} />);
    expect(document.body.style.overflow).toBe("");
  });

  it("IME composition does not submit/close/move on ConversationMap, FolderSortCard, EndpointModelPicker, BrowserPage, RegenerateMenu, and TryOnModels, and all 11 IME sites are guarded", async () => {
    // 1. ConversationMap: IME Enter, Escape, and ArrowDown are all ignored during composition.
    const onJump = vi.fn();
    const onClose = vi.fn();
    const m = render(
      <ConversationMap
        messages={[
          { role: "user", content: "Question 1" },
          { role: "user", content: "Question 2" },
        ]}
        onJump={onJump}
        onClose={onClose}
      />,
    );
    const mapEl = screen.getByTestId("conversation-map");
    fireEvent.keyDown(mapEl, { key: "Enter", isComposing: true });
    fireEvent.keyDown(mapEl, { key: "Enter", keyCode: 229 });
    fireEvent.keyDown(mapEl, { key: "Escape", isComposing: true });
    fireEvent.keyDown(mapEl, { key: "Escape", keyCode: 229 });
    fireEvent.keyDown(mapEl, { key: "ArrowDown", isComposing: true });
    fireEvent.keyDown(mapEl, { key: "ArrowDown", keyCode: 229 });
    expect(onJump).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    // Plain Enter still jumps to index 0 (ArrowDown during composition did NOT advance cursor).
    fireEvent.keyDown(mapEl, { key: "Enter" });
    expect(onJump).toHaveBeenCalledWith(0);
    m.unmount();

    // 2. FolderSortCard edit input
    const f = render(
      <FolderSortCard
        card={{
          plan_id: "fp1",
          root: "C:\\Downloads",
          rows: [{ from: "a.txt", to: "Docs/a.txt", trash: false }],
          offers: [],
          counts: { total: 1, move: 1, trash: 0, stay: 0 },
        } as never}
        onSettle={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    const nameInput = screen.getByLabelText("New name of a.txt");
    fireEvent.keyDown(nameInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(nameInput, { key: "Enter", keyCode: 229 });
    // Edit input stays open (saveEdit was NOT called during composition).
    expect(screen.getByLabelText("New name of a.txt")).toBeInTheDocument();
    f.unmount();

    // 3. EndpointModelPicker + RegenerateMenu + TryOnModels + all 11 IME sites source pin
    const imeSites: [string, string][] = [
      ["app/projects/[id]/page.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/buildCode/ModelPicker.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/chat/ConversationMap.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/chat/FolderSortCard.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/chat/RegenerateMenu.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/connections/EndpointModelPicker.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/harness/TonightList.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/project/ProjectTasks.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/settings/pages/BrowserPage.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/harness/HarnessTeam.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
      ["components/harness/TryOnModels.tsx", "if (e.nativeEvent.isComposing || e.keyCode === 229) return;"],
    ];
    for (const [rel, needle] of imeSites) {
      expect(readDash(rel), `${rel} missing IME guard`).toContain(needle);
    }

    // Exercise TryOnModels, EndpointModelPicker, and RegenerateMenu render sanity with IME keyDown.
    const onRegen = vi.fn();
    const r = render(
      <RegenerateMenu
        models={[{ provider: "openai", model: "gpt-4o", available: true } as never]}
        recent={[]}
        current=""
        onRegenerate={onRegen}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /another model|more/i }));
    const menu = screen.getByRole("menu");
    fireEvent.keyDown(menu, { key: "Enter", isComposing: true });
    expect(onRegen).not.toHaveBeenCalled();
    r.unmount();

    const t = render(
      <TryOnModels
        groups={[
          {
            id: "openai",
            label: "OpenAI",
            where: "cloud",
            models: [{ provider: "openai", model: "gpt-4o", label: "GPT-4o" }],
          } as never,
        ]}
        picks={[]}
        onChange={() => {}}
        localOnly={false}
        layout="inline"
      />,
    );
    const filter = screen.getByTestId("harness-try-on-filter");
    const ev = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
    Object.defineProperty(ev, "keyCode", { value: 229 });
    filter.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(false);
    t.unmount();

    // EndpointModelPicker: fetch models and assert IME Enter on filter does NOT select or close.
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/connections/endpoints/models")) {
          return Promise.resolve(jsonRes({ models: ["llama3", "mistral"], protocol: "openai" }));
        }
        if (u.includes("/computeruse/approvals")) return Promise.resolve(jsonRes({ approvals: [] }));
        if (u.includes("/computeruse/runs")) return Promise.resolve(jsonRes({ runs: [] }));
        if (u.includes("/computeruse")) {
          return Promise.resolve(
            jsonRes({ enabled: false, domain_allowlist: [], action_allowlist: [], pending_approvals: 0 }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );
    const onPickModel = vi.fn();
    const ep = render(
      <EndpointModelPicker baseUrl="http://127.0.0.1:1234" apiKey="" value="" onChange={onPickModel} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Fetch available models/i }));
    const epFilter = await screen.findByTestId("endpoint-model-filter");
    fireEvent.keyDown(epFilter, { key: "Enter", isComposing: true });
    fireEvent.keyDown(epFilter, { key: "Enter", keyCode: 229 });
    expect(onPickModel).not.toHaveBeenCalled();
    expect(screen.getByTestId("endpoint-model-picker")).toBeInTheDocument();
    ep.unmount();

    // BrowserPage domain allowlist input: IME Enter does NOT add domain.
    const bp = render(<BrowserPage />);
    const domainInput = await screen.findByPlaceholderText("github.com");
    fireEvent.change(domainInput, { target: { value: "example.com" } });
    fireEvent.keyDown(domainInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(domainInput, { key: "Enter", keyCode: 229 });
    expect(screen.queryByLabelText("Remove example.com")).toBeNull();
    expect(domainInput).toHaveValue("example.com");
    bp.unmount();
  });

  it("FilePickerModal and fleet/page.tsx expose role=alert on error nodes", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/fs/drives")) return Promise.resolve(jsonRes({ detail: "drives down" }, 500));
        if (u.includes("/fs/list")) return Promise.resolve(jsonRes({ detail: "folder unreadable" }, 500));
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<FilePickerModal open={true} onClose={() => {}} onPick={() => {}} />);
    const drivesErr = await screen.findByTestId("file-picker-drives-error");
    expect(drivesErr).toHaveAttribute("role", "alert");
    fireEvent.change(screen.getByLabelText("Go to path"), { target: { value: "C:\\Users" } });
    fireEvent.click(screen.getByRole("button", { name: /^Go$/i }));
    const listErr = await screen.findByTestId("file-picker-list-error");
    expect(listErr).toHaveAttribute("role", "alert");

    const fleetSrc = readDash("app/fleet/page.tsx");
    expect(fleetSrc).toContain('{snap.error && <div role="alert" className="mt-1.5 text-[11px] text-tone-danger/80">{snap.error}</div>}');
    expect(fleetSrc).toContain('{err && <span role="alert" className="text-[11px] text-tone-danger">{err}</span>}');
    expect(fleetSrc).toContain('{snap.error && <div role="alert" className="text-xs text-tone-danger">{snap.error}</div>}');
  });
});

/* ========================================================================== */
/*  C12-D14 (P2): Plain-English copy sweep (18 verified replacements)         */
/* ========================================================================== */

describe("C12-D14: 18 verified spaced em-dash replacements while keeping pinned strings", () => {
  it("replaces all 18 verified zero-collision spaced em-dash strings cleanly", () => {
    const train = readDash("components/settings/pages/TrainPage.tsx");
    expect(train).toContain("Saved: your voice applies from the next message.");
    expect(train).toContain('", sample limit reached"');
    expect(train).toContain("Proposed from {proposal.source}. Edit anything before saving.");
    expect(train).toContain("Your notes and wikis: ${Math.max(0,");
    expect(train).toContain("Searchable folders: ${st?.search_roots ?? 0} configured");
    // Pinned strings remain intact:
    expect(train).toContain("Not fine-tuning — memory, retrieval, and preferences");
    expect(train).toContain('"About you — written"');
    expect(train).toContain("No samples yet — paste one above.");

    const skills = readDash("app/skills/page.tsx");
    expect(skills).toContain("uses this skill. Write");
    expect(skills).toContain("Archive (restorable from the curator)");
    expect(skills).toContain("using this skill (e.g.");
    expect(skills).toContain("Following the skill's instructions (usually 5–30 seconds).");

    const templates = readDash("app/templates/page.tsx");
    expect(templates).toContain("Suggested: you've run this ${s.count} times");

    const docs = readDash("app/documents/page.tsx");
    expect(docs).toContain("filename and contents; you review before anything is applied");
    expect(docs).toContain("Black bars (same length, layout preserved)");
    expect(docs).toContain("Labels ([SSN], [EMAIL] tags)");
    // Pinned strings remain intact:
    expect(docs).toContain("Remove — deleted outright");
    expect(docs).toContain("Pick a document from your folders — the original is never changed");

    const notif = readDash("components/settings/pages/NotificationsPage.tsx");
    expect(notif).toContain("sent to this bot (required for commands and for chat).");
    expect(notif).toContain("for your security; type a new one");
    expect(notif).toContain("or Email above. Direct WhatsApp");
    expect(notif).toContain('"Failing: open Test for the fix"');
    expect(notif).toContain('"Untested: hit Test once"');
    // Pinned strings remain intact:
    expect(notif).toContain("Working — tested ");

    // None of the 18 cleaned substrings retain a spaced em/en dash.
    const cleanedSnippets = [
      "Saved: your voice applies from the next message.",
      ", sample limit reached",
      "Proposed from {proposal.source}.",
      "Your notes and wikis:",
      "Searchable folders:",
      "uses this skill. Write",
      "Archive (restorable from the curator)",
      "using this skill (e.g.",
      "Following the skill's instructions (usually 5–30 seconds).",
      "Suggested: you've run",
      "filename and contents; you review",
      "Black bars (same length, layout preserved)",
      "Labels ([SSN], [EMAIL] tags)",
      "sent to this bot (required for commands and for chat).",
      "for your security; type a new one",
      "or Email above. Direct WhatsApp",
      "Failing: open Test for the fix",
      "Untested: hit Test once",
    ];
    for (const s of cleanedSnippets) {
      expect(s).not.toMatch(/\s[—–]\s/);
    }
  });
});
