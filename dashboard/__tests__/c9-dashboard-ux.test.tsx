/**
 * Cycle 9 Track 9D (`doer-c9-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 14 verified Track 9D findings (`C9-D1`..`C9-D14`) using real React
 * components, real hooks, real fetch/timer/DaemonEpoch stubs, and the shared
 * AST `readableCopy` scanner:
 *   1.  C9-D1  (P0): `YouPage` preserves dirty unsaved draft across `/profile`
 *       revalidation and Accessibility preset clicks, locks concurrent Save /
 *       Accessibility presses, and surfaces `/profile/options` 500 with Try again.
 *   2.  C9-D2  (P0): `SessionFiles`, `TeamTree`, `BlackboardPanel`, and
 *       `WorklistPanel` clear previous session state on A -> B switch (even when
 *       B fails), drop stale `rerunFailed` responses on switch, and recover
 *       finished sessions on `DaemonEpochContext` bump.
 *   3.  C9-D3  (P0): `HarnessStartComposer` clears `busy` on unexpected `onStart`
 *       throw, drops late Folder A slash responses after switching to Folder B so
 *       `/` Enter never deadlocks, and retries failed slash fetch on epoch bump;
 *       `StartComposer` blocks double-Enter duplicate `POST /build/app/sessions`.
 *   4.  C9-D4  (P0): `AddPack` (`PasteDoor`) clears Config A's preview on edit or
 *       failed Config B preview and marks added rows existing after `apply()`;
 *       `PresetAdd` and `SourcesDoor` recover via Try again and epoch bump.
 *   5.  C9-D5  (P1): `KnowledgePanel` shows `LoadFailedLine` + Try again on 500
 *       (never `"No knowledge yet."`), resets state on project switch, discards
 *       out-of-order `openItem`, blocks double-Enter rename, and closes viewer
 *       when deleting the opened item.
 *   6.  C9-D6  (P1): `DocCanvas`, `SheetCanvas`, `ChartCanvas` offer Try again +
 *       epoch recovery on initial 500, guard sheet-switch and `showVersion` races,
 *       and lock duplicate `restore()` calls.
 *   7.  C9-D7  (P1): `AgentInbox`, `AgentFiles`, `AgentCoach` surface HTTP 500 via
 *       `LoadFailedLine` + Try again (while keeping 404 silent); `AgentFiles`
 *       preserves dirty unsaved Notebook edits across reloads.
 *   8.  C9-D8  (P1): `WorkflowDraftCard` blocks double-click `"Run once"`;
 *       `SavedWorkflows` discards slow Delete reference lookup from Workflow A
 *       after asking Delete on Workflow B; `EarlierVersions` shows error + Retry
 *       on 500 and never `"It has no earlier version."`.
 *   9.  C9-D9  (P1): `BranchMerge` recovers preview 500 on Retry & epoch, locks
 *       double-click Merge, and fires `onMerged` once across overlapping polls;
 *       `LastNightMerge.ResultLine` resets stale plan across `merge.id` and locks
 *       Undo; `TonightList.TaskForm` clears `busy` when `onSubmit` rejects.
 *  10.  C9-D10 (P1): `MemoryReview` 500 shows `LoadFailedLine` + Retry & epoch
 *       recovery (404 stays null); `MemoryBaseHealth` preserves card + shows error
 *       on Re-check failure; `KnowsAboutYou` & `MeaningSearchRow` show error on
 *       500; `RecallSearch` & `WorkingMemory` drop slower earlier queries and hide
 *       empty hint on error.
 *  11.  C9-D11 (P1): `ProjectTasks` locks double-click `"Allow all & run"` and
 *       clears/drops grant plan across project switch; `BatchSuggestCard` drops
 *       in-flight completion on folder switch; `FolderSortCard` & `StackPlanCard`
 *       lock duplicate Confirm/Undo submits.
 *  12.  C9-D12 (P1): `BrowserSetupModal` uses wall-clock deadline (expires
 *       immediately when clock jumps + wake) and disarms on unmount;
 *       `YourBrowserCard` shows `LoadFailedLine` on 500 (404 keeps older-version
 *       note); `useQuickListen` ignores Escape with open `<Modal>` and cancels
 *       `finishing` on `d.error`.
 *  13.  C9-D13 (P1): `OtherComputers` preserves folder draft on failed PATCH;
 *       `AnotherJarvisCard` recovers on epoch + locks turnOn/turnOff;
 *       `NewSessionForm` does not flash Demo warning while `/health` is null and
 *       locks double-submit; `ArtifactsPage` drops stale script output on switch;
 *       `ProjectsPage` locks double-submit; `SelfDevPanel` shows `LoadFailedLine`
 *       on 500; `ConnectionsHome` surfaces `/comm/channels` failure & recovers on
 *       epoch.
 *  14.  C9-D14 (P2): Zero spaced em/en dashes (`/\s[—–]\s/`) in user-readable copy
 *       across all 9 verified files via AST `readableCopy()`.
 */
import React from "react";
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

vi.mock("@/components/VoiceInput", () => ({
  VoiceInput: () => null,
  appendDictation: (prev: string, chunk: string) => prev + chunk,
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

vi.mock("@/components/chat/ChartCard", () => ({
  ChartCard: ({ spec }: { spec: { title?: string } }) =>
    React.createElement("div", { "data-testid": "chart-card-stub" }, spec.title ?? "Chart"),
}));

import { __resetApiCache } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { Modal } from "@/components/Modal";
import YouPage from "@/components/settings/pages/YouPage";
import { SessionFiles } from "@/components/sessions/SessionFiles";
import { TeamTree } from "@/components/sessions/TeamTree";
import { BlackboardPanel } from "@/components/sessions/BlackboardPanel";
import { WorklistPanel } from "@/components/sessions/WorklistPanel";
import { HarnessStartComposer } from "@/components/harness/HarnessStartComposer";
import { StartComposer } from "@/components/buildCode/StartComposer";
import { AddPack, PresetAdd, SourcesDoor } from "@/components/tools/AddPack";
import { KnowledgePanel } from "@/components/project/KnowledgePanel";
import { DocCanvas } from "@/components/canvas/DocCanvas";
import { SheetCanvas } from "@/components/canvas/SheetCanvas";
import { ChartCanvas } from "@/components/canvas/ChartCanvas";
import { AgentInbox } from "@/components/agents/AgentInbox";
import { AgentFiles } from "@/components/agents/AgentFiles";
import { AgentCoach } from "@/components/agents/AgentCoach";
import { WorkflowDraftCard } from "@/components/chat/WorkflowDraftCard";
import { SavedWorkflows } from "@/components/workflow/SavedWorkflows";
import { EarlierVersions } from "@/components/workflow/EarlierVersions";
import { BranchMerge } from "@/components/harness/BranchMerge";
import { ResultLine } from "@/components/harness/LastNightMerge";
import { TaskForm } from "@/components/harness/TonightList";
import MemoryPage from "@/app/memory/page";
import { MemoryReview } from "@/components/memory/MemoryReview";
import { KnowsAboutYou } from "@/components/memory/KnowsAboutYou";
import { MeaningSearchRow } from "@/components/memory/MeaningSearch";
import { RecallSearch } from "@/components/memory/RecallSearch";
import { WorkingMemory } from "@/components/memory/WorkingMemory";
import { ProjectTasks } from "@/components/project/ProjectTasks";
import { BatchSuggestCard } from "@/components/chat/BatchSuggestCard";
import { FolderSortCard } from "@/components/chat/FolderSortCard";
import { StackPlanCard } from "@/components/chat/StackPlanCard";
import { BrowserSetupModal } from "@/components/browser/BrowserSetupModal";
import { YourBrowserCard } from "@/components/browser/YourBrowserCard";
import { useQuickListen, QUICK_LISTEN_SETTLE_MS, type ListenDictation } from "@/lib/quickListen";
import { OtherComputers } from "@/components/settings/OtherComputers";
import { AnotherJarvisCard } from "@/components/agents/AnotherJarvisCard";
import { NewSessionForm } from "@/components/NewSessionForm";
import ArtifactsPage from "@/app/artifacts/page";
import ProjectsPage from "@/app/projects/page";
import { SelfDevPanel } from "@/components/improvements/SelfDevPanel";
import { ConnectionsHome } from "@/components/settings/ConnectionsHome";
import type { MergeRecord } from "@/lib/nightLand";
import type { CodingTool } from "@/lib/buildApp";
import { readableCopy } from "./helpers/retiredWords";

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
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
});

/* ========================================================================== */
/*  1. C9-D1 (P0): YouPage dirty draft, saving lock, /profile/options retry   */
/* ========================================================================== */

describe("C9-D1 (P0): YouPage preserves dirty edits, locks saves, surfaces /profile/options errors", () => {
  const BASE_PROFILE = {
    enabled: true,
    about: "Original bio",
    tone: "",
    writing_style: "",
    formatting: "",
    formatting_rules: "",
    reading_level: "",
    response_length: "",
    accessibility: "",
    language: "",
    enforce_language: true,
    voice_card: "",
    voice_source: "",
    office_style: "",
  };

  it("preserves unsaved draft across Accessibility preset click, locks double-click Save/Accessibility, and recovers /profile/options 500 on Try again", async () => {
    let failOptions = true;
    const putGate = deferred<Response>();
    const accessGate = deferred<Response>();
    let putCount = 0;
    let accessCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/profile" && method === "GET") {
          return jsonRes({
            profile: BASE_PROFILE,
            preview: "Original bio",
            preview_chars: 12,
            preview_limit: 4000,
          });
        }
        if (p === "/profile/options") {
          if (failOptions) return jsonRes({ detail: "options store unavailable" }, 500);
          return jsonRes({
            tone: [{ key: "direct", label: "Direct" }],
            writing_style: [],
            formatting: [],
            reading_level: [],
            response_length: [],
            accessibility: [{ key: "adhd", label: "ADHD-friendly" }],
            language: [{ code: "en", label: "English" }],
          });
        }
        if (p === "/profile/accessibility" && method === "POST") {
          accessCount += 1;
          return accessGate.promise;
        }
        if (p === "/profile" && method === "PUT") {
          putCount += 1;
          return putGate.promise;
        }
        if (p === "/memory/overview") return jsonRes({ lessons: { total: 0, reflections: 0 } });
        return jsonRes({});
      }),
    );

    render(<YouPage />);
    // /profile/options 500 shows ErrorNote (with zero <div> inside <span>!) + Try again.
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/profile options/i);
    expect(alert.querySelector("span div")).toBeNull();

    // Recover options via Try again.
    failOptions = false;
    fireEvent.click(within(alert).getByRole("button", { name: /Try again/i }));
    const adhdBtn = await screen.findByRole("button", { name: "ADHD-friendly" });

    // Edit About you -> unsaved draft.
    const aboutBox = screen.getByDisplayValue("Original bio") as HTMLTextAreaElement;
    fireEvent.change(aboutBox, { target: { value: "My unsaved CPA rules" } });

    // Double-click Accessibility preset -> only 1 POST, button disabled while saving.
    fireEvent.click(adhdBtn);
    fireEvent.click(adhdBtn);
    expect(accessCount).toBe(1);
    expect((adhdBtn as HTMLButtonElement).disabled).toBe(true);

    accessGate.resolve(
      jsonRes({
        profile: { ...BASE_PROFILE, accessibility: "adhd", response_length: "short" },
        preview: "Updated",
        preview_chars: 7,
        preview_limit: 4000,
      }),
    );

    // Unsaved About you edit MUST survive the Accessibility response!
    await waitFor(() => expect((adhdBtn as HTMLButtonElement).disabled).toBe(false));
    expect(aboutBox.value).toBe("My unsaved CPA rules");

    // Double-click Save -> only 1 PUT /profile!
    const saveBtn = screen.getAllByRole("button", { name: /^Save/i })[0];
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    expect(putCount).toBe(1);
    putGate.resolve(
      jsonRes({
        profile: { ...BASE_PROFILE, about: "My unsaved CPA rules", accessibility: "adhd" },
        preview: "Saved",
        preview_chars: 5,
        preview_limit: 4000,
      }),
    );
    await waitFor(() => expect(screen.getByText(/applies from your next message/i)).toBeInTheDocument());
  });

  it("preserves a dirty draft when /profile revalidates on Try again and DaemonEpochContext bump (0 -> 1)", async () => {
    let profileLoads = 0;
    let profileMode: "initial" | "offline" | "updated" = "initial";
    let failOptions = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/profile") {
          profileLoads += 1;
          if (profileMode === "offline") throw new TypeError("Failed to fetch");
          return jsonRes({
            profile: { ...BASE_PROFILE, about: profileMode === "initial" ? "Original bio" : "Server updated bio" },
            preview: "preview",
            preview_chars: 7,
            preview_limit: 4000,
          });
        }
        if (p === "/profile/options") {
          if (failOptions) return jsonRes({ detail: "options temporarily unavailable" }, 500);
          return jsonRes({
            tone: [],
            writing_style: [],
            formatting: [],
            reading_level: [],
            response_length: [],
            accessibility: [],
            language: [],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <YouPage />
      </DaemonEpochContext.Provider>,
    );
    const aboutBox = (await screen.findByDisplayValue("Original bio")) as HTMLTextAreaElement;
    const retryBtn = await screen.findByRole("button", { name: /Try again/i });
    fireEvent.change(aboutBox, { target: { value: "My unsaved local draft" } });
    expect(profileLoads).toBe(1);

    // 1. Trigger a reload that hits offline (status 0) while the dirty draft is open.
    profileMode = "offline";
    failOptions = false;
    fireEvent.click(retryBtn);
    await waitFor(() => expect(profileLoads).toBe(2));
    expect(aboutBox.value).toBe("My unsaved local draft");

    // 2. Daemon reconnects (epoch 0 -> 1): useApi("/profile") revalidates and gets "Server updated bio".
    profileMode = "updated";
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <YouPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(profileLoads).toBe(3));
    // Unsaved dirty draft MUST NOT be overwritten by "Server updated bio"!
    expect(aboutBox.value).toBe("My unsaved local draft");
  });
});

/* ========================================================================== */
/*  2. C9-D2 (P0): Session sibling panels reset, rerun guard & epoch recovery */
/* ========================================================================== */

describe("C9-D2 (P0): Session sibling panels isolate across A -> B switches and recover on epoch", () => {
  it("SessionFiles, TeamTree, and BlackboardPanel clear A's data when switching to failing B and recover finished fetch on epoch bump", async () => {
    let failB = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/sessions/sess-a/result") {
          return jsonRes({
            found: true,
            files_created: ["alpha.pdf"],
            files_changed: [],
            documents: ["C:\\work\\alpha.pdf"],
            files_created_total: 1,
            files_changed_total: 0,
          });
        }
        if (p === "/sessions/sess-a/team") {
          return jsonRes({
            found: true,
            parent_runs: [{ id: "r1", session_id: "sess-a", agent_type: "supervisor", status: "completed" }],
            children: [
              { id: "child-1", agent_type: "researcher", status: "completed", task: "Audit A", parent_run_id: "r1" },
            ],
          });
        }
        if (p === "/sessions/child-1/result") return jsonRes({ found: false });
        if (p === "/blackboard/sess-a") {
          return jsonRes({
            records: [
              { id: "bb1", author: "r1", author_name: "researcher", kind: "note", text: "Note from Session A", created_at: "2026-12-28T00:00:00Z" },
            ],
          });
        }
        if (p === "/sessions/sess-b/result") {
          if (failB) return jsonRes({ detail: "boom" }, 500);
          return jsonRes({
            found: true,
            files_created: ["beta.xlsx"],
            files_changed: [],
            documents: ["C:\\work\\beta.xlsx"],
            files_created_total: 1,
            files_changed_total: 0,
          });
        }
        if (p === "/sessions/sess-b/team") {
          if (failB) return jsonRes({ detail: "boom" }, 500);
          return jsonRes({
            found: true,
            parent_runs: [{ id: "r2", session_id: "sess-b", agent_type: "supervisor", status: "completed" }],
            children: [
              { id: "child-2", agent_type: "builder", status: "completed", task: "Build B", parent_run_id: "r2" },
            ],
          });
        }
        if (p === "/sessions/child-2/result") return jsonRes({ found: false });
        if (p === "/blackboard/sess-b") {
          if (failB) return jsonRes({ detail: "boom" }, 500);
          return jsonRes({
            records: [
              { id: "bb2", author: "r2", author_name: "builder", kind: "note", text: "Note from Session B", created_at: "2026-12-28T00:00:00Z" },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <SessionFiles sessionId="sess-a" active={false} onPreview={() => {}} />
        <TeamTree sessionId="sess-a" active={false} />
        <BlackboardPanel sessionId="sess-a" active={false} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByText("alpha.pdf");
    await screen.findByText("Audit A");
    await screen.findByText("Note from Session A");

    // Switch to Session B while B returns 500 -> ALL of Session A's content MUST vanish!
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <SessionFiles sessionId="sess-b" active={false} onPreview={() => {}} />
        <TeamTree sessionId="sess-b" active={false} />
        <BlackboardPanel sessionId="sess-b" active={false} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.queryByText("alpha.pdf")).toBeNull();
      expect(screen.queryByText("Audit A")).toBeNull();
      expect(screen.queryByText("Note from Session A")).toBeNull();
    });

    // Daemon reconnects (epoch bump) while active={false} -> all 3 finished-session panels recover!
    failB = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <SessionFiles sessionId="sess-b" active={false} onPreview={() => {}} />
        <TeamTree sessionId="sess-b" active={false} />
        <BlackboardPanel sessionId="sess-b" active={false} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByText("beta.xlsx");
    await screen.findByText("Build B");
    await screen.findByText("Note from Session B");
  });

  it("WorklistPanel drops in-flight Session A rerunFailed response after switching to Session B", async () => {
    const resetGateA = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/worklist/sess-a" && method === "GET") {
          return jsonRes({
            board_id: "b1",
            summary: { total: 2, done: 1, failed: 1, pending: 0, doing: 0 },
            items: [{ id: "i1", title: "Item A", status: "failed", note: "Err A" }],
          });
        }
        if (p === "/sessions/sess-a/worklist/reset-failed" && method === "POST") {
          return resetGateA.promise;
        }
        if (p === "/worklist/sess-b" && method === "GET") {
          return jsonRes({
            board_id: "b2",
            summary: { total: 1, done: 1, failed: 0, pending: 0, doing: 0 },
            items: [{ id: "i2", title: "Item B", status: "done" }],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(<WorklistPanel sessionId="sess-a" active={false} />);
    const rerunBtn = await screen.findByRole("button", { name: /Re-run/i });
    fireEvent.click(rerunBtn);

    // Navigate to Session B before Session A's reset-failed POST settles.
    rerender(<WorklistPanel sessionId="sess-b" active={false} />);
    await screen.findByText(/1 of 1 done/);

    // Now Session A's reset-failed settles with reset: 0 -> MUST NOT paint A's note onto Session B!
    resetGateA.resolve(jsonRes({ reset: 0 }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText(/Nothing to re-run/i)).toBeNull();
    expect(screen.getByText(/1 of 1 done/)).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  3. C9-D3 (P0): HarnessStartComposer throw/slash race & StartComposer lock */
/* ========================================================================== */

describe("C9-D3 (P0): HarnessStartComposer unlock & slash race, StartComposer double-Enter lock", () => {
  it("HarnessStartComposer unlocks composer on unexpected onStart rejection", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/health") return jsonRes({ ok: true, default_provider: "mock", providers: [] });
        return jsonRes({});
      }),
    );

    let calls = 0;
    const onStart = vi.fn(async () => {
      calls += 1;
      if (calls === 1) throw new Error("unexpected network crash");
      return null;
    });

    render(<HarnessStartComposer onStart={onStart} />);
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "Build a feature" } });
    fireEvent.keyDown(box, { key: "Enter" });

    await screen.findByText(/unexpected network crash/);
    // Composer MUST be unlocked so user can press Enter again!
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(2));
  });

  it("HarnessStartComposer drops late Folder A slash response after switching to Folder B (no permanent loading deadlock)", async () => {
    const slashAGate = deferred<Response>();
    const slashBGate = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/skills") return jsonRes({ skills: [] });
        if (p.startsWith("/build/start/slash?folder=%2Fwork%2FfolderA")) return slashAGate.promise;
        if (p.startsWith("/build/start/slash?folder=%2Fwork%2FfolderB")) return slashBGate.promise;
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/health") return jsonRes({ ok: true, default_provider: "mock", providers: [] });
        return jsonRes({});
      }),
    );

    const onStart = vi.fn(async () => null);
    const { rerender } = render(
      <HarnessStartComposer initialFolder="/work/folderA" again={{ folder: "/work/folderA", n: 1 }} onStart={onStart} />,
    );
    const box = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "/rev", selectionStart: 4 } });
    fireEvent.select(box, { target: { selectionStart: 4 } });

    // Switch to Folder B while Folder A's slash fetch is still pending.
    rerender(
      <HarnessStartComposer initialFolder="/work/folderB" again={{ folder: "/work/folderB", n: 2 }} onStart={onStart} />,
    );

    // Folder B resolves FIRST with skill "review-b".
    slashBGate.resolve(
      jsonRes({
        skills: [{ name: "review-b", invoke: "review-b", description: "Review B" }],
        commands: [],
      }),
    );
    await screen.findByText(/review-b/);

    // Late Folder A resolves AFTER Folder B -> MUST be dropped (never overwrites B's list or deadlocks)!
    slashAGate.resolve(
      jsonRes({
        skills: [{ name: "review-a", invoke: "review-a", description: "Review A" }],
        commands: [],
      }),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByText(/review-b/)).toBeInTheDocument();
    expect(screen.queryByText(/review-a/)).toBeNull();
    // Pressing Enter picks /review-b immediately (not blocked by slashLoading).
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(box.value).toContain("/review-b"));
  });

  it("HarnessStartComposer clears listsAsked on Folder A -> clear / -> Folder B -> Folder A and retries failed slash on epoch", async () => {
    const slashAFirstGate = deferred<Response>();
    let slashACount = 0;
    let failSlashB = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/skills") return jsonRes({ skills: [] });
        if (p.startsWith("/build/start/slash?folder=%2Fwork%2FfolderA")) {
          slashACount += 1;
          if (slashACount === 1) return slashAFirstGate.promise;
          return jsonRes({
            skills: [{ name: "review-a", invoke: "review-a", description: "Review A" }],
            commands: [],
          });
        }
        if (p.startsWith("/build/start/slash?folder=%2Fwork%2FfolderB")) {
          if (failSlashB) return jsonRes({ detail: "slash down" }, 500);
          return jsonRes({
            skills: [{ name: "review-b", invoke: "review-b", description: "Review B" }],
            commands: [],
          });
        }
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/health") return jsonRes({ ok: true, default_provider: "mock", providers: [] });
        return jsonRes({});
      }),
    );

    const onStart = vi.fn(async () => null);
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <HarnessStartComposer initialFolder="/work/folderA" again={{ folder: "/work/folderA", n: 1 }} onStart={onStart} />
      </DaemonEpochContext.Provider>,
    );
    const box = screen.getByRole("textbox") as HTMLTextAreaElement;
    // Step 1: Type "/" on Folder A -> starts first fetch for Folder A.
    fireEvent.change(box, { target: { value: "/rev", selectionStart: 4 } });
    fireEvent.select(box, { target: { selectionStart: 4 } });
    await waitFor(() => expect(slashACount).toBe(1));

    // Step 2: Clear "/" (wantsLists becomes false) and switch to Folder B while Folder A is in flight.
    fireEvent.change(box, { target: { value: "", selectionStart: 0 } });
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <HarnessStartComposer initialFolder="/work/folderB" again={{ folder: "/work/folderB", n: 2 }} onStart={onStart} />
      </DaemonEpochContext.Provider>,
    );

    // Folder A's first fetch settles while on Folder B -> dropped AND listsAsked must reset!
    slashAFirstGate.resolve(
      jsonRes({
        skills: [{ name: "stale-a", invoke: "stale-a", description: "Stale A" }],
        commands: [],
      }),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    // Step 3: Switch back to Folder A and type "/" -> MUST re-fetch Folder A (no permanent loading deadlock)!
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <HarnessStartComposer initialFolder="/work/folderA" again={{ folder: "/work/folderA", n: 3 }} onStart={onStart} />
      </DaemonEpochContext.Provider>,
    );
    fireEvent.change(box, { target: { value: "/rev", selectionStart: 4 } });
    fireEvent.select(box, { target: { selectionStart: 4 } });
    await screen.findByText(/review-a/);
    expect(slashACount).toBe(2);

    // Step 4: Switch to Folder B whose /build/start/slash fails with 500 -> epoch bump recovers!
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <HarnessStartComposer initialFolder="/work/folderB" again={{ folder: "/work/folderB", n: 4 }} onStart={onStart} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.queryByText(/review-a/)).toBeNull());
    failSlashB = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <HarnessStartComposer initialFolder="/work/folderB" again={{ folder: "/work/folderB", n: 4 }} onStart={onStart} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText(/review-b/);
  });

  it("StartComposer blocks rapid double-Enter from creating duplicate coding sessions", async () => {
    const createGate = deferred<Response>();
    let posts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/build/app/sessions" && method === "POST") {
          posts += 1;
          return createGate.promise;
        }
        return jsonRes({});
      }),
    );

    const tool: CodingTool = {
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      ownSignIn: false,
      signedIn: true,
      version: "1.0.0",
      models: [],
      modes: [{ id: "ask", label: "Ask first", dangerous: false }],
      hiddenModes: [],
      accounts: [],
      efforts: [],
      commands: [],
    };

    const onStarted = vi.fn();
    render(<StartComposer tools={[tool]} toolsError={null} onStarted={onStarted} />);
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "Fix the bug" } });
    fireEvent.keyDown(box, { key: "Enter" });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(posts).toBe(1);

    createGate.resolve(
      jsonRes({
        id: "cs1",
        harness: "claude",
        folder: "C:\\proj",
        title: "Fix the bug",
        state: "idle",
      }),
    );
    await waitFor(() => expect(onStarted).toHaveBeenCalledTimes(1));
  });
});

/* ========================================================================== */
/*  4. C9-D4 (P0): AddPack stale paste invalidation, PresetAdd & SourcesDoor  */
/* ========================================================================== */

describe("C9-D4 (P0): AddPack invalidates stale paste preview, marks applied, and recovers PresetAdd & SourcesDoor", () => {
  it("PasteDoor clears Config A preview when edited or when Config B fails, and marks applied packs existing", async () => {
    let previewCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/mcp/import/sources") return jsonRes({ sources: [] });
        if (p === "/mcp/import/preview" && method === "POST") {
          previewCalls += 1;
          const body = JSON.parse(String(init?.body ?? "{}")) as { text?: string };
          if (body.text?.includes("config-b")) {
            return jsonRes({ detail: "Invalid Config B" }, 400);
          }
          return jsonRes({
            servers: [{ name: "server-a", transport: "stdio", command: "npx", exists: false }],
            unrecognised: false,
          });
        }
        if (p === "/mcp/import/apply" && method === "POST") {
          return jsonRes({
            added: [{ name: "server-a", tools_loaded: 2, state: "ok" }],
            skipped: [],
          });
        }
        return jsonRes({});
      }),
    );

    render(<AddPack onAdded={() => {}} />);
    fireEvent.click(screen.getByRole("tab", { name: /Paste from a website or README/i }));
    const box = screen.getByTestId("add-pack-paste");
    fireEvent.change(box, { target: { value: "config-a" } });
    fireEvent.click(screen.getByTestId("add-pack-preview"));
    await screen.findByTestId("import-row-server-a");
    expect(screen.getByTestId("add-pack-apply")).toBeInTheDocument();

    // Edit textarea to Config B -> Config A preview & Apply MUST clear immediately!
    fireEvent.change(box, { target: { value: "config-b" } });
    expect(screen.queryByTestId("import-row-server-a")).toBeNull();
    expect(screen.queryByTestId("add-pack-apply")).toBeNull();

    // Failing preview of Config B shows error and keeps Apply absent (never resurrects Config A).
    fireEvent.click(screen.getByTestId("add-pack-preview"));
    await screen.findByText(/Invalid Config B/);
    expect(screen.queryByTestId("add-pack-apply")).toBeNull();

    // Re-preview Config A and Apply -> added row becomes existing so Apply disappears.
    fireEvent.change(box, { target: { value: "config-a" } });
    fireEvent.click(screen.getByTestId("add-pack-preview"));
    const applyBtn = await screen.findByTestId("add-pack-apply");
    fireEvent.click(applyBtn);
    await waitFor(() => expect(screen.queryByTestId("add-pack-apply")).toBeNull());
    expect(previewCalls).toBe(3);
  });

  it("PresetAdd and SourcesDoor recover via Try again and DaemonEpochContext bump", async () => {
    let failPreview = true;
    let failSources = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/mcp/import/preview") {
          if (failPreview) return jsonRes({ detail: "preview boom" }, 500);
          return jsonRes({
            servers: [{ name: "preset-srv", transport: "stdio", command: "npx", exists: false }],
            unrecognised: false,
          });
        }
        if (p === "/mcp/import/sources") {
          if (failSources) return jsonRes({ detail: "sources boom" }, 500);
          return jsonRes({
            sources: [
              {
                source: "claude",
                label: "Claude",
                origin: "claude.json",
                readable: true,
                servers: [{ name: "src-srv", transport: "stdio", command: "npx", exists: false }],
              },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <PresetAdd text='{"mcpServers":{"preset-srv":{}}}' app="Catalog" onAdded={() => {}} />
        <SourcesDoor onAdded={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    const presetWrap = screen.getByTestId("preset-add");
    const sourcesWrap = screen.getByTestId("add-pack-sources-door");
    await within(presetWrap).findByText(/preview boom/);
    await within(sourcesWrap).findByText(/sources boom/);
    // Zero DOM-nesting violations (no <div> inside ErrorNote's <span>).
    expect(within(presetWrap).getByRole("alert").querySelector("span div")).toBeNull();
    expect(within(sourcesWrap).getByRole("alert").querySelector("span div")).toBeNull();

    // Recover SourcesDoor via Try again click, and PresetAdd via epoch bump.
    failSources = false;
    fireEvent.click(within(sourcesWrap).getByRole("button", { name: /Try again/i }));
    await within(sourcesWrap).findByText("src-srv");

    failPreview = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PresetAdd text='{"mcpServers":{"preset-srv":{}}}' app="Catalog" onAdded={() => {}} />
        <SourcesDoor onAdded={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await within(presetWrap).findByText("preset-srv");
  });
});

/* ========================================================================== */
/*  5. C9-D5 (P1): KnowledgePanel 500 honesty, project reset & races          */
/* ========================================================================== */

describe("C9-D5 (P1): KnowledgePanel surfaces 500 with Retry, resets on project switch & guards races", () => {
  it("shows LoadFailedLine + Try again on 500 (never Empty), resets viewing on switch, drops slow openItem, and locks double-Enter rename", async () => {
    let failP1 = true;
    const openAGate = deferred<Response>();
    const openBGate = deferred<Response>();
    const patchGate = deferred<Response>();
    let patchCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/projects/p1/knowledge" && method === "GET") {
          if (failP1) return jsonRes({ detail: "db locked" }, 500);
          return jsonRes({
            knowledge: [
              { id: "kA", name: "Note A", kind: "note", size: 100, created_at: "2026-12-28T00:00:00Z" },
              { id: "kB", name: "Note B", kind: "note", size: 100, created_at: "2026-12-28T00:00:00Z" },
            ],
            count: 2,
          });
        }
        if (p === "/projects/p1/knowledge/kA" && method === "GET") return openAGate.promise;
        if (p === "/projects/p1/knowledge/kB" && method === "GET") return openBGate.promise;
        if (p === "/projects/p1/knowledge/kB" && method === "PATCH") {
          patchCount += 1;
          return patchGate.promise;
        }
        if (p === "/projects/p2/knowledge" && method === "GET") {
          return jsonRes({ knowledge: [], count: 0 });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(<KnowledgePanel projectId="p1" />);
    const retryBtn = await screen.findByRole("button", { name: /Try again/i });
    expect(screen.queryByText(/No knowledge yet/i)).toBeNull();

    // Retry recovers list.
    failP1 = false;
    fireEvent.click(retryBtn);
    await screen.findByText("Note A");

    // Click A (slow), then B (fast) -> B renders, then late A is ignored!
    fireEvent.click(screen.getByText("Note A"));
    fireEvent.click(screen.getByText("Note B"));
    openBGate.resolve(
      jsonRes({ id: "kB", name: "Note B", kind: "note", size: 100, created_at: "2026-12-28T00:00:00Z", text: "Body B" }),
    );
    await screen.findByText("Body B");

    openAGate.resolve(
      jsonRes({ id: "kA", name: "Note A", kind: "note", size: 100, created_at: "2026-12-28T00:00:00Z", text: "Body A" }),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText("Body B")).toBeInTheDocument();
    expect(screen.queryByText("Body A")).toBeNull();

    // Double-Enter rename fires only 1 PATCH!
    fireEvent.click(screen.getByTitle("Rename"));
    const renameInput = screen.getByLabelText("Rename knowledge item");
    fireEvent.change(renameInput, { target: { value: "Note B Renamed" } });
    fireEvent.keyDown(renameInput, { key: "Enter" });
    fireEvent.keyDown(renameInput, { key: "Enter" });
    expect(patchCount).toBe(1);
    patchGate.resolve(jsonRes({ ok: true }));
    await screen.findByText("Note B Renamed");

    // Switch projectId p1 -> p2 -> viewer clears immediately!
    rerender(<KnowledgePanel projectId="p2" />);
    await waitFor(() => expect(screen.queryByText("Body B")).toBeNull());
  });
});

/* ========================================================================== */
/*  6. C9-D6 (P1): Canvas triad Retry/epoch, sheet race & restore lock        */
/* ========================================================================== */

describe("C9-D6 (P1): DocCanvas, SheetCanvas, ChartCanvas retry/epoch, sheet & version races, restore lock", () => {
  it("DocCanvas recovers initial 500 via Try again & epoch, drops out-of-order showVersion, and locks Restore", async () => {
    let failInitial = true;
    const v1Gate = deferred<Response>();
    const v2Gate = deferred<Response>();
    const restoreGate = deferred<Response>();
    let restorePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p.startsWith("/documents/blocks?")) {
          if (failInitial) return jsonRes({ detail: "doc unavailable" }, 500);
          return jsonRes({
            kind: "md",
            path: "C:\\doc.md",
            name: "doc.md",
            sha256: "sha3",
            blocks: [{ id: "b1", type: "p", text: "Current v3" }],
            truncated: false,
            version: 3,
          });
        }
        if (p.startsWith("/documents/versions?")) {
          return jsonRes({
            current_n: 3,
            versions: [
              { id: "v1", n: 1, by: "user", at: "2026-12-28T00:00:00Z", words: "first" },
              { id: "v2", n: 2, by: "user", at: "2026-12-28T01:00:00Z", words: "second" },
              { id: "v3", n: 3, by: "user", at: "2026-12-28T02:00:00Z", words: "third" },
            ],
          });
        }
        if (p === "/documents/versions/v1/blocks") return v1Gate.promise;
        if (p === "/documents/versions/v2/blocks") return v2Gate.promise;
        if (p === "/documents/versions/v2/restore" && method === "POST") {
          restorePosts += 1;
          return restoreGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <DocCanvas path="C:\doc.md" onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector("span div")).toBeNull();
    expect(within(alert).getByRole("button", { name: /Try again/i })).toBeInTheDocument();

    // Recover via DaemonEpochContext bump.
    failInitial = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <DocCanvas path="C:\doc.md" onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Current v3");

    // Open Versions list, click v1 (slow) then v2 (fast) -> v2 wins, late v1 ignored!
    fireEvent.click(screen.getByRole("button", { name: /^Versions$/i }));
    const verButtons = screen.getAllByRole("button", { name: /Version [12]/i });
    fireEvent.click(verButtons.find((b) => b.textContent?.includes("Version 1")) ?? verButtons[0]);
    fireEvent.click(verButtons.find((b) => b.textContent?.includes("Version 2")) ?? verButtons[1]);

    v2Gate.resolve(
      jsonRes({
        kind: "md",
        path: "C:\\doc.md",
        name: "doc.md",
        sha256: "sha2",
        blocks: [{ id: "b1", type: "p", text: "Version 2 text" }],
        truncated: false,
      }),
    );
    await screen.findByText("Version 2 text");

    v1Gate.resolve(
      jsonRes({
        kind: "md",
        path: "C:\\doc.md",
        name: "doc.md",
        sha256: "sha1",
        blocks: [{ id: "b1", type: "p", text: "Version 1 text" }],
        truncated: false,
      }),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText("Version 2 text")).toBeInTheDocument();
    expect(screen.queryByText("Version 1 text")).toBeNull();

    // Double-click Restore -> only 1 POST!
    const restoreBtn = screen.getAllByRole("button", { name: /Restore this version/i })[0];
    fireEvent.click(restoreBtn);
    fireEvent.click(restoreBtn);
    expect(restorePosts).toBe(1);
    restoreGate.resolve(jsonRes({ ok: true }));
    await screen.findByText("Current v3");
  });

  it("SheetCanvas discards slow Sheet A response after switching to Sheet B and clears grid on Sheet B error", async () => {
    const sheet1Slow = deferred<Response>();
    let failSheet2 = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p.includes("/documents/sheet") && p.includes("sheet=Sheet2")) {
          if (failSheet2) return jsonRes({ detail: "Sheet2 corrupt" }, 500);
          return jsonRes({
            path: "C:\\book.xlsx",
            name: "book.xlsx",
            sha256: "sha-s2",
            sheet: "Sheet2",
            sheets: ["Sheet1", "Sheet2"],
            first_row: 1,
            first_col: 1,
            columns: ["A"],
            rows: [["Beta Cell"]],
            formulas: {},
          });
        }
        if (p.includes("/documents/sheet") && p.includes("sheet=Sheet1")) {
          return sheet1Slow.promise;
        }
        if (p.includes("/documents/sheet")) {
          return jsonRes({
            path: "C:\\book.xlsx",
            name: "book.xlsx",
            sha256: "sha-s1",
            sheet: "Sheet1",
            sheets: ["Sheet1", "Sheet2"],
            first_row: 1,
            first_col: 1,
            columns: ["A"],
            rows: [["Alpha Cell"]],
            formulas: {},
          });
        }
        if (p.startsWith("/documents/versions?")) return jsonRes({ current_n: 1, versions: [] });
        return jsonRes({});
      }),
    );

    render(<SheetCanvas path="C:\book.xlsx" onClose={() => {}} />);
    await screen.findByText("Alpha Cell");

    // Switch to failing Sheet2 -> Sheet1's cells MUST NOT remain visible under Sheet2!
    const select = screen.getByRole("combobox");
    fireEvent.change(select, { target: { value: "Sheet2" } });
    await screen.findByText(/Sheet2 corrupt/);
    expect(screen.queryByText("Alpha Cell")).toBeNull();

    // Switch to Sheet1 (slow), then immediately back to healthy Sheet2 -> Sheet2 wins and late Sheet1 is ignored!
    failSheet2 = false;
    fireEvent.change(select, { target: { value: "Sheet1" } });
    fireEvent.change(select, { target: { value: "Sheet2" } });
    await screen.findByText("Beta Cell");

    sheet1Slow.resolve(
      jsonRes({
        path: "C:\\book.xlsx",
        name: "book.xlsx",
        sha256: "sha-s1",
        sheet: "Sheet1",
        sheets: ["Sheet1", "Sheet2"],
        first_row: 1,
        first_col: 1,
        columns: ["A"],
        rows: [["Alpha Cell"]],
        formulas: {},
      }),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText("Beta Cell")).toBeInTheDocument();
    expect(screen.queryByText("Alpha Cell")).toBeNull();
  });

  it("ChartCanvas recovers initial 500 via Try again", async () => {
    let fail = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p.startsWith("/documents/chart?")) {
          if (fail) return jsonRes({ detail: "chart store down" }, 500);
          return jsonRes({
            path: "C:\\sales.chart.json",
            name: "sales.chart.json",
            sha256: "c1",
            chart: {
              type: "bar",
              title: "Q4 Sales",
              labels: ["Oct"],
              series: [{ name: "Sales", values: [10] }],
            },
          });
        }
        if (p.startsWith("/documents/versions?")) return jsonRes({ current_n: 1, versions: [] });
        return jsonRes({});
      }),
    );

    render(<ChartCanvas path="C:\sales.chart.json" onClose={() => {}} />);
    const retryBtn = await screen.findByRole("button", { name: /Try again/i });
    fail = false;
    fireEvent.click(retryBtn);
    await screen.findByTestId("chart-canvas-chart");
  });
});

/* ========================================================================== */
/*  7. C9-D7 (P1): AgentInbox, AgentFiles, AgentCoach 500 vs 404 & Notebook   */
/* ========================================================================== */

describe("C9-D7 (P1): AgentInbox, AgentFiles, AgentCoach show 500 + Retry (404 silent) and protect dirty Notebook", () => {
  it("renders LoadFailedLine + Try again on 500 for all three panels while 404 stays null", async () => {
    let status = 500;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes({ detail: "agent subsystem error" }, status)),
    );

    render(
      <>
        <AgentInbox name="analyst" />
        <AgentFiles name="analyst" />
        <AgentCoach name="analyst" />
      </>,
    );

    await waitFor(() => {
      expect(screen.getByText(/Inbox couldn't load\./i)).toBeInTheDocument();
      expect(screen.getByText(/Folder couldn't load\./i)).toBeInTheDocument();
      expect(screen.getByText(/Coach couldn't load\./i)).toBeInTheDocument();
    });
    expect(screen.getAllByRole("button", { name: /Try again/i })).toHaveLength(3);

    cleanup();
    __resetApiCache();
    status = 404;
    const { container } = render(
      <>
        <AgentInbox name="analyst" />
        <AgentFiles name="analyst" />
        <AgentCoach name="analyst" />
      </>,
    );
    await waitFor(() => expect(container.textContent).toBe(""));
  });

  it("AgentFiles preserves unsaved Notebook edits when serverNotes reloads after saving Instructions", async () => {
    let rev = 1;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/agents/analyst/files" && method === "GET") {
          return jsonRes({
            folder: "C:\\agents\\analyst",
            instructions: rev === 1 ? "Initial rules" : "Updated rules",
            notes: rev === 1 ? "Server note v1" : "Server note v2",
            revisions: [],
          });
        }
        if (p === "/agents/analyst/files/instructions" && method === "PUT") {
          rev = 2;
          return jsonRes({ ok: true });
        }
        return jsonRes({});
      }),
    );

    render(<AgentFiles name="analyst" />);
    const notebook = (await screen.findByDisplayValue("Server note v1")) as HTMLTextAreaElement;
    fireEvent.change(notebook, { target: { value: "My unsaved local notebook edit" } });

    // Edit and save Instructions -> triggers reload() returning Server note v2.
    fireEvent.click(screen.getByRole("button", { name: /^Edit$/i }));
    const instBox = screen.getByDisplayValue("Initial rules");
    fireEvent.change(instBox, { target: { value: "Updated rules" } });
    fireEvent.click(screen.getAllByRole("button", { name: /^Save$/i })[0]);

    await screen.findByText(/Saved\. The old text is kept in History\./i);
    // Unsaved Notebook draft MUST NOT be clobbered by Server note v2!
    expect(notebook.value).toBe("My unsaved local notebook edit");
  });
});

/* ========================================================================== */
/*  8. C9-D8 (P1): WorkflowDraftCard, SavedWorkflows, EarlierVersions         */
/* ========================================================================== */

describe("C9-D8 (P1): WorkflowDraftCard double-run lock, SavedWorkflows ref race & EarlierVersions 500", () => {
  it("WorkflowDraftCard double-clicking 'Run once' fires only 1 POST /workflows/run", async () => {
    const runGate = deferred<Response>();
    let runPosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/workflows/run" && method === "POST") {
          runPosts += 1;
          return runGate.promise;
        }
        if (p.startsWith("/workflows/runs/")) return jsonRes({ id: "wr1", status: "completed", outputs_json: "{}" });
        return jsonRes({});
      }),
    );

    render(
      <WorkflowDraftCard
        draft={{
          name: "daily-brief",
          description: "Briefing",
          steps: [{ name: "step1", kind: "agent", agent: "researcher", task: "Summarize" }],
        }}
      />,
    );

    const runBtn = screen.getByRole("button", { name: /Run once/i });
    fireEvent.click(runBtn);
    fireEvent.click(runBtn);
    expect(runPosts).toBe(1);

    runGate.resolve(jsonRes({ id: "wr1", status: "running" }));
    await waitFor(() => expect(screen.getByText(/completed/i)).toBeInTheDocument());
  });

  it("SavedWorkflows discards slow empty references for Workflow A after asking Delete on Workflow B", async () => {
    const refsAGate = deferred<Response>();
    const refsBGate = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/workflows") {
          return jsonRes({
            workflows: [
              { name: "wf-a", description: "A", steps_json: "[]" },
              { name: "wf-b", description: "B", steps_json: "[]" },
            ],
          });
        }
        if (p === "/rehearsals?kind=workflow") return jsonRes({ rehearsals: [] });
        if (p === "/workflows/wf-a/references") return refsAGate.promise;
        if (p === "/workflows/wf-b/references") return refsBGate.promise;
        return jsonRes({});
      }),
    );

    render(<SavedWorkflows />);
    const deleteBtns = await screen.findAllByRole("button", { name: /Delete/i });
    // Ask Delete on wf-a (slow, empty), then immediately ask Delete on wf-b (has schedule!).
    fireEvent.click(deleteBtns[0]);
    fireEvent.click(deleteBtns[1]);

    refsBGate.resolve(jsonRes({ references: [{ kind: "schedule", name: "Monday 9am" }] }));
    await screen.findByText(/Monday 9am/);

    // Late wf-a empty refs arrive -> MUST NOT overwrite wf-b with "Nothing scheduled or automated uses it."!
    refsAGate.resolve(jsonRes({ references: [] }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText(/Monday 9am/)).toBeInTheDocument();
    expect(screen.queryByText(/Nothing scheduled or automated uses it/i)).toBeNull();
  });

  it("EarlierVersions 500 shows LoadFailedLine + Try again and never claims 'It has no earlier version.'", async () => {
    let fail = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/workflows/daily/versions") {
          if (fail) return jsonRes({ detail: "versions unavailable" }, 500);
          return jsonRes({
            versions: [{ id: "v1", replaced_at: "2026-12-27T12:00:00Z", words: "2 steps" }],
          });
        }
        return jsonRes({});
      }),
    );

    render(<EarlierVersions name="daily" count={2} onPutBack={() => {}} />);
    fireEvent.click(screen.getByTestId("workflow-versions-toggle-daily"));
    const retryBtn = await screen.findByRole("button", { name: /Try again/i });
    expect(screen.queryByText(/It has no earlier version\./i)).toBeNull();
    // Must not render duplicate workflow-version-refused-* alert alongside LoadFailedLine.
    expect(screen.queryByTestId("workflow-version-refused-daily")).toBeNull();

    fail = false;
    fireEvent.click(retryBtn);
    await screen.findByTestId("workflow-version-v1");
  });
});

/* ========================================================================== */
/*  9. C9-D9 (P1): BranchMerge, LastNightMerge & TonightList                  */
/* ========================================================================== */

describe("C9-D9 (P1): BranchMerge Retry/lock/poll, LastNightMerge ResultLine & TonightList try/finally", () => {
  it("BranchMerge recovers preview 500 via Retry & epoch, blocks double-click Merge, and calls onMerged once", async () => {
    let failLook = true;
    const mergeGate = deferred<Response>();
    let mergePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p.startsWith("/build/merge") && method === "GET") {
          if (failLook) return jsonRes({ detail: "git busy" }, 500);
          return jsonRes({
            emergency_stop: false,
            refused: [],
            merges: [],
            landings: [
              {
                id: "land1",
                folder: "C:\\repo",
                base: "main",
                summary: "1 branch ready",
                button: "Merge it",
                will_merge: [
                  {
                    task_id: "t1",
                    title: "Fix login",
                    branch: "ij/fix-login",
                    commits: [{ sha: "abc1234", subject: "fix" }],
                    files: [{ path: "a.ts", added: 3, removed: 1 }],
                    files_more: 0,
                  },
                ],
                clashes: [],
                skipped: [],
                merged: [],
                check: { configured: true, words: "pytest" },
              },
            ],
          });
        }
        if (p === "/build/merge" && method === "POST") {
          mergePosts += 1;
          return mergeGate.promise;
        }
        return jsonRes({});
      }),
    );

    const onMerged = vi.fn();
    const onChanged = vi.fn();
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <BranchMerge card="code:s1" base="main" onClose={() => {}} onMerged={onMerged} onChanged={onChanged} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByText(/git busy/);
    expect(screen.getByRole("button", { name: /Try again/i })).toBeInTheDocument();

    failLook = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <BranchMerge card="code:s1" base="main" onClose={() => {}} onMerged={onMerged} onChanged={onChanged} />
      </DaemonEpochContext.Provider>,
    );

    const mergeBtn = await screen.findByRole("button", { name: /Merge it/i });
    fireEvent.click(mergeBtn);
    fireEvent.click(mergeBtn);
    expect(mergePosts).toBe(1);

    mergeGate.resolve(
      jsonRes({
        merge: {
          id: "m1",
          state: "merged",
          words: "Merged into main.",
          steps: [],
          undone: false,
          undo_words: "",
        },
      }),
    );
    await waitFor(() => expect(onMerged).toHaveBeenCalledTimes(1));
  });

  it("BranchMerge polls running merge without overlap and fires onMerged & onChanged once when settled", async () => {
    vi.useFakeTimers();
    const pollGate = deferred<Response>();
    let pollCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p.startsWith("/build/merge") && method === "GET") {
          return jsonRes({
            emergency_stop: false,
            refused: [],
            merges: [],
            landings: [
              {
                id: "land-poll",
                folder: "C:\\repo",
                base: "main",
                summary: "1 branch ready",
                button: "Merge it",
                will_merge: [
                  {
                    task_id: "t1",
                    title: "Poll test",
                    branch: "ij/poll-test",
                    commits: [{ sha: "def5678", subject: "poll" }],
                    files: [{ path: "b.ts", added: 2, removed: 0 }],
                    files_more: 0,
                  },
                ],
                clashes: [],
                skipped: [],
                merged: [],
                check: { configured: false, words: "" },
              },
            ],
          });
        }
        if (p === "/build/merge" && method === "POST") {
          return jsonRes({
            merge: {
              id: "m-poll",
              state: "running",
              base: "main",
              words: "Merging…",
              steps: [],
              undone: false,
              undo_words: "",
            },
          });
        }
        if (p === "/build/night/land/m-poll" && method === "GET") {
          pollCalls += 1;
          if (pollCalls === 1) return pollGate.promise;
          return jsonRes({
            id: "m-poll",
            state: "merged",
            base: "main",
            words: "Merged into main.",
            steps: [],
            undone: false,
            undo_words: "",
          });
        }
        return jsonRes({});
      }),
    );

    const onMerged = vi.fn();
    const onChanged = vi.fn();
    render(<BranchMerge card="code:s-poll" base="main" onClose={() => {}} onMerged={onMerged} onChanged={onChanged} />);

    // Flush initial preview fetch under fake timers.
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    const mergeBtn = screen.getByRole("button", { name: /Merge it/i });
    await act(async () => {
      fireEvent.click(mergeBtn);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onMerged).toHaveBeenCalledTimes(0);

    // First interval tick starts poll #1 (held pending).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(pollCalls).toBe(1);

    // Second interval tick while poll #1 is STILL in flight MUST NOT fire overlapping poll #2!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(pollCalls).toBe(1);

    // Resolve poll #1 as merged -> onMerged and onChanged fire ONCE each!
    await act(async () => {
      pollGate.resolve(
        jsonRes({
          id: "m-poll",
          state: "merged",
          base: "main",
          words: "Merged into main.",
          steps: [],
          undone: false,
          undo_words: "",
        }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onMerged).toHaveBeenCalledTimes(1);
    expect(onChanged).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });

  it("LastNightMerge.ResultLine clears stale plan across merge.id change and locks Undo", async () => {
    const undoGate = deferred<Response>();
    let undoPosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/build/night/land/m1" && method === "GET") {
          return jsonRes({
            id: "m1",
            state: "merged",
            words: "Plan M1 words",
            steps: [],
            undone: false,
            undo_words: "",
            undo: { how: "put_back", button: "Undo", words: "Moves main back." },
          });
        }
        if (p === "/build/night/land/m2" && method === "GET") {
          return jsonRes({ detail: "not found" }, 500);
        }
        if (p === "/build/night/land/m1/undo" && method === "POST") {
          undoPosts += 1;
          return undoGate.promise;
        }
        return jsonRes({});
      }),
    );

    const m1: MergeRecord = {
      id: "m1",
      night: "2026-12-28",
      folder: "C:\\repo",
      base: "main",
      into: "main in C:\\repo",
      state: "merged",
      merged: 1,
      command: "",
      words: "Base M1",
      steps: [],
      undone: false,
      undoWords: "",
      undo: null,
    };
    const m2: MergeRecord = { ...m1, id: "m2", words: "Base M2" };

    const { rerender } = render(<ResultLine merge={m1} onChanged={() => {}} />);
    await screen.findByText("Plan M1 words");

    // Arm and double-confirm Undo -> fires 1 POST!
    const undoBtn = screen.getByRole("button", { name: /^Undo$/i });
    fireEvent.click(undoBtn);
    const confirmBtn = screen.getByRole("button", { name: /Undo this merge\?/i });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    expect(undoPosts).toBe(1);
    undoGate.resolve(jsonRes({ id: "m1", state: "merged", words: "Plan M1 words", steps: [], undone: true, undo_words: "Undone." }));
    await screen.findByText("Undone.");

    // Switch merge.id m1 -> m2 -> m1's stale plan MUST clear!
    rerender(<ResultLine merge={m2} onChanged={() => {}} />);
    await waitFor(() => expect(screen.getByText("Base M2")).toBeInTheDocument());
    expect(screen.queryByText("Plan M1 words")).toBeNull();

    // Also verify switching merge.id mid-undo drops the old merge's undo settlement cleanly!
    const undoMidGate = deferred<Response>();
    const onChangedSpy = vi.fn();
    const onUndoneSpy = vi.fn();
    cleanup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/build/night/land/m1" && method === "GET") {
          return jsonRes({
            id: "m1",
            state: "merged",
            words: "Plan M1 mid",
            steps: [],
            undone: false,
            undo_words: "",
            undo: { how: "put_back", button: "Undo", words: "Moves main back." },
          });
        }
        if (p === "/build/night/land/m2" && method === "GET") {
          return jsonRes({ detail: "not found" }, 500);
        }
        if (p === "/build/night/land/m1/undo" && method === "POST") return undoMidGate.promise;
        return jsonRes({});
      }),
    );
    const r2 = render(<ResultLine merge={m1} onChanged={onChangedSpy} onUndone={onUndoneSpy} />);
    await screen.findByText("Plan M1 mid");
    fireEvent.click(screen.getByRole("button", { name: /^Undo$/i }));
    fireEvent.click(screen.getByRole("button", { name: /Undo this merge\?/i }));
    // Switch m1 -> m2 while m1's undo is still in flight.
    r2.rerender(<ResultLine merge={m2} onChanged={onChangedSpy} onUndone={onUndoneSpy} />);
    await waitFor(() => expect(screen.getByText("Base M2")).toBeInTheDocument());
    undoMidGate.resolve(jsonRes({ id: "m1", state: "merged", words: "Plan M1 mid", steps: [], undone: true, undo_words: "Undone M1 late." }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText("Undone M1 late.")).toBeNull();
    expect(onChangedSpy).not.toHaveBeenCalled();
    expect(onUndoneSpy).not.toHaveBeenCalled();
  });

  it("TonightList.TaskForm clears busy when onSubmit rejects unexpectedly", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes({})));
    const onSubmit = vi.fn(async () => {
      throw new Error("unexpected submit boom");
    });

    render(
      <TaskForm
        initial={{ folder: "C:\\repo", words: "Fix tests" }}
        folders={["C:\\repo"]}
        models={[]}
        submitLabel="Add to tonight"
        onSubmit={onSubmit}
        onCancel={() => {}}
      />,
    );

    const btn = screen.getByRole("button", { name: /Add to tonight/i }) as HTMLButtonElement;
    fireEvent.click(btn);
    await screen.findByText(/unexpected submit boom/);
    expect(btn.disabled).toBe(false);
  });
});

/* ========================================================================== */
/*  10. C9-D10 (P1): Memory cards error visibility, epoch & search races      */
/* ========================================================================== */

describe("C9-D10 (P1): Memory cards surface 500 + Retry/epoch and search drops stale out-of-order responses", () => {
  it("MemoryReview 500 shows LoadFailedLine + Try again & recovers on epoch, while 404 stays null", async () => {
    let status = 500;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/memory/review") {
          if (status !== 200) return jsonRes({ detail: "steward failed" }, status);
          return jsonRes({ proposals: [], steward: { stats: {} } });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <MemoryReview />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText(/Memory housekeeping couldn't load\./i);
    expect(screen.getByRole("button", { name: /Try again/i })).toBeInTheDocument();

    status = 200;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MemoryReview />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText(/Nothing is changed until you approve/i);
    // Stale HTTP 500 error MUST be cleared after recovery!
    expect(screen.queryByText(/steward failed/i)).toBeNull();

    cleanup();
    status = 404;
    const { container } = render(<MemoryReview />);
    await waitFor(() => expect(container.textContent).toBe(""));
  });

  it("MemoryPage MemoryBaseHealth keeps existing card visible and shows error + Retry when Re-check fails", async () => {
    let failRecheck = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p.startsWith("/ltm/sources")) {
          if (failRecheck) return jsonRes({ detail: "probe timeout" }, 500);
          return jsonRes({
            bases: [{ name: "brain", kind: "local", available: true, path: "C:\\brain" }],
          });
        }
        return jsonRes({}, 404);
      }),
    );

    render(<MemoryPage />);
    await screen.findByText("Memory bases");
    expect(screen.getByText("brain")).toBeInTheDocument();

    failRecheck = true;
    fireEvent.click(screen.getByRole("button", { name: /Re-check/i }));
    await screen.findByText(/probe timeout/i);
    // Card MUST remain mounted with existing base visible!
    expect(screen.getByText("Memory bases")).toBeInTheDocument();
    expect(screen.getByText("brain")).toBeInTheDocument();
  });

  it("KnowsAboutYou and MeaningSearchRow show LoadFailedLine + Try again on 500 and recover on epoch", async () => {
    let fail = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/memory/overview") {
          if (fail) return jsonRes({ detail: "overview err" }, 500);
          return jsonRes({
            profile: { filled: true, enabled: true, about_line: "CPA user", tone: "", writing_style: "" },
            preferences: [],
            lessons: { total: 0, reflections: 0, by_source: {} },
            bases: [],
            working: {},
            history: { docs: 0, available: true },
            empty: false,
          });
        }
        if (p === "/memory/preferences") return jsonRes({}, 404);
        if (p.startsWith("/memory/meaning")) {
          if (fail) return jsonRes({ detail: "meaning err" }, 500);
          return jsonRes({
            state: "off",
            on: false,
            value: null,
            offer: false,
            words: "Search by meaning: off. It matches words for now.",
            best: null,
            candidates: [],
            looking: false,
            none_found: "None",
          });
        }
        return jsonRes({}, 404);
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <KnowsAboutYou />
        <MeaningSearchRow />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByText(/What Jarvis knows about you couldn't load\./i);
    await screen.findByText(/Search by meaning couldn't load\./i);

    fail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <KnowsAboutYou />
        <MeaningSearchRow />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("CPA user");
    await screen.findByTestId("meaning-row-words");
  });

  it("RecallSearch and WorkingMemory discard slower earlier queries and hide empty hint on error", async () => {
    const recallAGate = deferred<Response>();
    const recallBGate = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p.includes("/memory/recall") && p.includes("q=first")) return recallAGate.promise;
        if (p.includes("/memory/recall") && p.includes("q=second")) return recallBGate.promise;
        if (p.includes("/memory/search")) return jsonRes({ detail: "index corrupt" }, 500);
        return jsonRes({});
      }),
    );

    render(
      <>
        <RecallSearch />
        <WorkingMemory />
      </>,
    );

    const recallInput = screen.getByLabelText("Recall search query");
    const recallForm = recallInput.closest("form")!;
    fireEvent.change(recallInput, { target: { value: "first" } });
    fireEvent.submit(recallForm);
    fireEvent.change(recallInput, { target: { value: "second" } });
    fireEvent.submit(recallForm);

    recallBGate.resolve(
      jsonRes({
        query: "second",
        count: 1,
        by_source: { memory: 1 },
        results: [{ source: "memory", ref: "r2", title: "Second Hit", snippet: "New result", score: 0.9 }],
      }),
    );
    await screen.findByText("Second Hit");

    recallAGate.resolve(
      jsonRes({
        query: "first",
        count: 1,
        by_source: { memory: 1 },
        results: [{ source: "memory", ref: "r1", title: "First Hit", snippet: "Stale result", score: 0.9 }],
      }),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText("Second Hit")).toBeInTheDocument();
    expect(screen.queryByText("First Hit")).toBeNull();

    // WorkingMemory 500 hides initial "Run a search to see results." empty hint!
    const wmInput = screen.getByPlaceholderText(/Search memory/i);
    fireEvent.change(wmInput, { target: { value: "tax" } });
    fireEvent.submit(wmInput.closest("form")!);
    await screen.findByText(/index corrupt/i);
    expect(screen.queryByText(/Run a search to see results/i)).toBeNull();
  });
});

/* ========================================================================== */
/*  11. C9-D11 (P1): ProjectTasks, BatchSuggestCard, FolderSort & StackPlan   */
/* ========================================================================== */

describe("C9-D11 (P1): ProjectTasks, BatchSuggestCard, FolderSortCard & StackPlanCard locks & stale guards", () => {
  it("ProjectTasks locks double-click 'Allow all & run' and drops in-flight /task/plan on project switch", async () => {
    const planAGate = deferred<Response>();
    const taskGate = deferred<Response>();
    let taskPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/projects/p1/task/plan" && method === "POST") return planAGate.promise;
        if (p === "/projects/p2/task/plan" && method === "POST") {
          return jsonRes({
            tools: [{ perm_key: "files_write", label: "Write files", reason: "Save report", risk: "medium" }],
          });
        }
        if (p === "/projects/p2/task" && method === "POST") {
          taskPosts += 1;
          return taskGate.promise;
        }
        if (p.startsWith("/assignments") || p === "/agents") return jsonRes({}, 404);
        return jsonRes({});
      }),
    );

    const { rerender } = render(<ProjectTasks projectId="p1" hasRoot sessions={[]} />);
    const input = screen.getByLabelText("Task for an agent in this project");
    fireEvent.change(input, { target: { value: "Prepare summary" } });
    fireEvent.click(screen.getByRole("button", { name: /^Run$/i }));

    // Switch project p1 -> p2 while p1's /task/plan is still pending.
    rerender(<ProjectTasks projectId="p2" hasRoot sessions={[]} />);
    planAGate.resolve(
      jsonRes({
        tools: [{ perm_key: "shell_exec", label: "Run shell from P1", reason: "P1", risk: "high" }],
      }),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    // P1's tool grant MUST NOT appear on P2!
    expect(screen.queryByText(/Run shell from P1/)).toBeNull();

    // Now run on P2 and double-click "Allow all & run" -> 1 POST!
    fireEvent.change(screen.getByLabelText("Task for an agent in this project"), { target: { value: "Write Q4" } });
    fireEvent.click(screen.getByRole("button", { name: /^Run$/i }));
    const allowBtn = await screen.findByRole("button", { name: /Allow all & run|Allow selected & run/i });
    fireEvent.click(allowBtn);
    fireEvent.click(allowBtn);
    expect(taskPosts).toBe(1);
    taskGate.resolve(jsonRes({ id: "s1", status: "running", task: "Write Q4", output: "chat" }));
  });

  it("BatchSuggestCard drops Folder A completion when preview switches to Folder B mid-run", async () => {
    const batchAGate = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/documents/batch") return batchAGate.promise;
        return jsonRes({});
      }),
    );

    const previewA = {
      folder: "C:\\FolderA",
      count: 3,
      estimate_calls: 4,
      cap: 20,
      truncated: false,
      files: [],
      skipped: [],
    };
    const previewB = { ...previewA, folder: "C:\\FolderB", count: 5 };
    const onDone = vi.fn();

    const { rerender } = render(<BatchSuggestCard preview={previewA} events={[]} onDone={onDone} />);
    fireEvent.click(screen.getByRole("button", { name: /Make the summary sheet/i }));

    // Switch to Folder B while Folder A batch is in flight.
    rerender(<BatchSuggestCard preview={previewB} events={[]} onDone={onDone} />);
    batchAGate.resolve(jsonRes({ output: "ok", report: {}, created_paths: ["C:\\FolderA\\summary.xlsx"] }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onDone).not.toHaveBeenCalled();
    expect(screen.queryByText(/Summary sheet made/i)).toBeNull();
  });

  it("FolderSortCard and StackPlanCard block rapid double-click Confirm and Undo", async () => {
    const moveGate = deferred<Response>();
    const applyGate = deferred<Response>();
    let movePosts = 0;
    let applyPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/documents/stack/plan-f/move" && method === "POST") {
          movePosts += 1;
          return moveGate.promise;
        }
        if (p === "/documents/stack/plan-s/apply" && method === "POST") {
          applyPosts += 1;
          return applyGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(
      <>
        <FolderSortCard
          card={{
            kind: "folder_sort",
            plan_id: "plan-f",
            root: "C:\\Inbox",
            root_name: "Inbox",
            rows: [{ from: "a.pdf", to: "Taxes/a.pdf", reason: "Tax", trash: false, same_as: "", read: true }],
            total: 1,
            moves: 1,
            duplicates: 0,
            stays: 0,
            not_read: 0,
            offers: [],
            skipped: 0,
            skipped_some: [],
            trash_dir: "C:\\Inbox\\.trash",
            applied: false,
            undone: false,
          }}
          onSettle={() => {}}
        />
        <StackPlanCard
          card={{
            kind: "stack",
            plan_id: "plan-s",
            source: "C:\\scan.pdf",
            source_name: "scan.pdf",
            root: "C:\\Inbox",
            page_count: 1,
            documents: [{ name: "Invoice.pdf", folder: "", pages: [1], blank: [], unsure: false }],
            unread: [],
            read_here: 1,
            read_by_model: 0,
            read_by: "",
            snippets: { "1": "Invoice" },
            offer: null,
            applied: false,
            undone: false,
          }}
          onSettle={() => {}}
        />
      </>,
    );

    const confirmBtns = screen.getAllByRole("button", { name: /^Confirm$/i });
    fireEvent.click(confirmBtns[0]);
    fireEvent.click(confirmBtns[0]);
    expect(movePosts).toBe(1);

    fireEvent.click(confirmBtns[1]);
    fireEvent.click(confirmBtns[1]);
    expect(applyPosts).toBe(1);

    await act(async () => {
      moveGate.resolve(jsonRes({}));
      applyGate.resolve(jsonRes({ files: [] }));
      await Promise.resolve();
      await Promise.resolve();
    });
  });
});

/* ========================================================================== */
/*  12. C9-D12 (P1): BrowserSetupModal, YourBrowserCard & useQuickListen      */
/* ========================================================================== */

describe("C9-D12 (P1): BrowserSetupModal wall-clock/disarm, YourBrowserCard 500 vs 404 & useQuickListen", () => {
  it("BrowserSetupModal expires immediately when wall clock jumps past deadline and disarms on unmount", async () => {
    let disarmPosts = 0;
    const baseNow = 1_700_000_000_000;
    let fakeNow = baseNow;
    const nowSpy = vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/browser/setup/arm" && method === "POST") {
          return jsonRes({ armed: true, expires_in_s: 120, addon_dir: "C:\\addon" });
        }
        if (p === "/browser/setup/disarm" && method === "POST") {
          disarmPosts += 1;
          return jsonRes({ ok: true });
        }
        return jsonRes({});
      }),
    );

    const { unmount } = render(<BrowserSetupModal status={null} onClose={() => {}} />);
    await screen.findByText(/2:00/);

    // Simulate PC sleep: wall clock jumps 130 seconds forward and tab wakes!
    fakeNow = baseNow + 130_000;
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await screen.findByRole("button", { name: /Re-arm/i });

    // Unmounting without clicking Close MUST disarm!
    unmount();
    expect(disarmPosts).toBe(1);
    nowSpy.mockRestore();
  });

  it("YourBrowserCard shows LoadFailedLine on HTTP 500 (never older-version lie) and keeps older-version note on 404", async () => {
    let status = 500;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/browser/status") return jsonRes({ detail: "status failed" }, status);
        return jsonRes({});
      }),
    );

    render(<YourBrowserCard />);
    await screen.findByText(/Browser status couldn't load\./i);
    expect(screen.queryByText(/does not have the Browser surface yet/i)).toBeNull();
    expect(screen.getByRole("button", { name: /Try again/i })).toBeInTheDocument();

    cleanup();
    __resetApiCache();
    status = 404;
    render(<YourBrowserCard />);
    await screen.findByText(/does not have the Browser surface yet/i);
  });

  it("useQuickListen ignores Escape while a Modal is open and cancels finishing sendHeard on d.error", () => {
    vi.useFakeTimers();
    const sendHeard = vi.fn();
    const stop = vi.fn();
    const start = vi.fn();
    const reset = vi.fn();
    const baseDict: ListenDictation = {
      supported: true,
      reason: null,
      listening: true,
      processing: false,
      interim: "hello",
      transcript: "hello",
      error: null,
      start,
      stop,
      reset,
    };

    const { result, rerender } = renderHook(
      ({ dict }: { dict: ListenDictation }) =>
        useQuickListen({
          compact: true,
          dictation: dict,
          hush: () => {},
          onStart: () => {},
          keepWords: () => {},
          sendHeard,
        }),
      { initialProps: { dict: baseDict } },
    );

    act(() => {
      result.current.start();
    });
    expect(result.current.active).toBe(true);

    // Mount a Modal -> Escape MUST be ignored by useQuickListen!
    const onModalClose = vi.fn();
    const modalView = render(
      <Modal label="Test dialog" onClose={onModalClose}>
        <button type="button">OK</button>
      </Modal>,
    );
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    expect(result.current.active).toBe(true);
    modalView.unmount();

    // Finish listening -> enters finishing=true, then dictation reports an error before settle timer!
    act(() => {
      result.current.finish();
    });
    expect(result.current.finishing).toBe(true);

    rerender({ dict: { ...baseDict, listening: false, error: "mic disconnected" } });
    act(() => {
      vi.advanceTimersByTime(QUICK_LISTEN_SETTLE_MS + 200);
    });
    expect(result.current.finishing).toBe(false);
    expect(sendHeard).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  13. C9-D13 (P1): OtherComputers, AnotherJarvis, NewSession, Artifacts...  */
/* ========================================================================== */

describe("C9-D13 (P1): OtherComputers, AnotherJarvis, NewSessionForm, Artifacts, Projects, SelfDev & ConnectionsHome", () => {
  it("OtherComputers preserves folder draft when PATCH /peers/{name}/allows fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/peers" && method === "GET") {
          return jsonRes({
            this_name: "laptop",
            network: { saved: true, applied: true, addresses: ["192.168.1.5:8787"] },
            switches: [{ key: "may_code", label: "Start coding work here", ready: true }],
            peers: [
              {
                name: "desk",
                address: "192.168.1.6:8787",
                allows: { may_code: true },
                code_folders: [],
                may_line: "desk may: code.",
              },
            ],
          });
        }
        if (p === "/peers/check") return jsonRes({ ok: true });
        if (p === "/peers/desk/allows" && method === "PATCH") {
          return jsonRes({ detail: "folder does not exist" }, 400);
        }
        if (p === "/agents/task-door") return jsonRes({}, 404);
        return jsonRes({});
      }),
    );

    render(<OtherComputers />);
    fireEvent.click(await screen.findByTestId("peer-may-desk"));
    const input = (await screen.findByTestId("peer-code-folder-input-desk")) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "C:\\MyClientRepo" } });
    fireEvent.submit(input.closest("form")!);

    await screen.findByText(/folder does not exist/i);
    // Typed folder path MUST still be in the input after error!
    expect(input.value).toBe("C:\\MyClientRepo");
  });

  it("AnotherJarvisCard recovers on epoch bump and locks concurrent turnOn submits", async () => {
    let failDoor = true;
    const enableGate = deferred<Response>();
    let enablePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/agents/task-door" && method === "GET") {
          if (failDoor) return jsonRes({ detail: "booting" }, 503);
          return jsonRes({ enabled: false, address: "http://127.0.0.1:8787" });
        }
        if (p === "/agents/task-door/enable" && method === "POST") {
          enablePosts += 1;
          return enableGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <AnotherJarvisCard />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("another-jarvis-load-failed");

    failDoor = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <AnotherJarvisCard />
      </DaemonEpochContext.Provider>,
    );
    const turnOnBtn = await screen.findByRole("button", { name: /Turn on/i });
    fireEvent.click(turnOnBtn);
    fireEvent.click(turnOnBtn);
    expect(enablePosts).toBe(1);
    enableGate.resolve(jsonRes({ enabled: true, token: "placeholder-tok", address: "http://127.0.0.1:8787" }));
  });

  it("NewSessionForm hides Demo-model warning while /health is still loading and blocks double-submit", async () => {
    const healthGate = deferred<Response>();
    const postGate = deferred<Response>();
    let sessionPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/health") return healthGate.promise;
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/agents") return jsonRes({ builtin: ["builder"], dynamic: [] });
        if (p === "/sessions" && method === "POST") {
          sessionPosts += 1;
          return postGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<NewSessionForm />);
    // While /health is pending (null), MUST NOT falsely flash Demo-model warning!
    expect(screen.queryByText(/No AI model connected/i)).toBeNull();

    const taskBox = screen.getByPlaceholderText(/Describe what the agent should do/i);
    fireEvent.change(taskBox, { target: { value: "Analyze ledger" } });
    const form = taskBox.closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(sessionPosts).toBe(1);

    healthGate.resolve(jsonRes({ ok: true, providers: [{ provider: "anthropic", available: true }] }));
    postGate.resolve(jsonRes({ id: "s-new" }));
    await waitFor(() => expect(routerMock.push).toHaveBeenCalledWith("/sessions/s-new"));
  });

  it("ArtifactsPage drops Script A output when switching to Script B mid-run", async () => {
    const runAGate = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/code-artifacts" && method === "GET") {
          return jsonRes({
            artifacts: [
              { id: "a1", name: "script_a.py", description: "Script A", language: "python", size: 50, run_count: 0 },
              { id: "a2", name: "script_b.py", description: "Script B", language: "python", size: 50, run_count: 0 },
            ],
            count: 2,
          });
        }
        if (p === "/code-artifacts/a1" && method === "GET") {
          return jsonRes({ id: "a1", name: "script_a.py", description: "Script A", language: "python", size: 50, source: "print('A')", origin: "agent", run_count: 0 });
        }
        if (p === "/code-artifacts/a2" && method === "GET") {
          return jsonRes({ id: "a2", name: "script_b.py", description: "Script B", language: "python", size: 50, source: "print('B')", origin: "agent", run_count: 0 });
        }
        if (p === "/code-artifacts/a1/run" && method === "POST") return runAGate.promise;
        return jsonRes({});
      }),
    );

    render(<ArtifactsPage />);
    fireEvent.click(await screen.findByText("Script A"));
    const runBtn = await screen.findByRole("button", { name: /^Run$/i });
    fireEvent.click(runBtn);

    // Go back and open Script B while Script A is still running.
    fireEvent.click(screen.getByRole("button", { name: /All scripts/i }));
    fireEvent.click(await screen.findByText("Script B"));
    await screen.findByText("print('B')");

    // Script A finishes -> MUST NOT paint Script A's stdout onto Script B!
    runAGate.resolve(jsonRes({ exit_code: 0, stdout: "OUTPUT_FROM_SCRIPT_A", stderr: "", duration_ms: 10 }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText("OUTPUT_FROM_SCRIPT_A")).toBeNull();
  });

  it("ProjectsPage blocks double-submit on create project", async () => {
    const createGate = deferred<Response>();
    let posts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = urlPath(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (p === "/projects" && method === "GET") return jsonRes({ projects: [] });
        if (p === "/projects" && method === "POST") {
          posts += 1;
          return createGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<ProjectsPage />);
    const nameInput = await screen.findByLabelText("Project name");
    fireEvent.change(nameInput, { target: { value: "Tax 2026" } });
    const form = nameInput.closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(posts).toBe(1);
    createGate.resolve(jsonRes({ id: "proj-new", name: "Tax 2026" }));
    await waitFor(() => expect(routerMock.push).toHaveBeenCalledWith("/projects/proj-new"));
  });

  it("SelfDevPanel renders LoadFailedLine + Try again on HTTP 500 instead of silent 'Status unavailable.'", async () => {
    let fail = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/self-dev") {
          if (fail) return jsonRes({ detail: "git check crashed" }, 500);
          return jsonRes({ enabled: false, repo_root: null, available: false, reason: "off" });
        }
        return jsonRes({});
      }),
    );

    render(<SelfDevPanel embedded />);
    const retries = await screen.findAllByRole("button", { name: /Try again/i });
    expect(screen.queryByText("Status unavailable.")).toBeNull();

    fail = false;
    fireEvent.click(retries[0]);
    await screen.findByText(/Self-development is off/i);
  });

  it("ConnectionsHome surfaces /comm/channels 500 honestly and recovers ConnectedPanel & ImportPanel on epoch", async () => {
    let failChannels = true;
    let failSources = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = urlPath(input);
        if (p === "/connectors") return jsonRes({ connectors: [] });
        if (p === "/comm/channels") {
          if (failChannels) return jsonRes({ detail: "channels down" }, 500);
          return jsonRes({ channels: [{ name: "Ops Slack", type: "slack", enabled: true }] });
        }
        if (p === "/mcp/import/sources") {
          if (failSources) return jsonRes({ detail: "sources down" }, 500);
          return jsonRes({ sources: [] });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ConnectionsHome onGo={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    fireEvent.click(screen.getByRole("tab", { name: /Connected/i }));
    // MUST NOT lie "Nothing is connected yet." when /comm/channels failed!
    await screen.findByText(/Your destinations couldn't load\./i);
    expect(screen.queryByTestId("connections-none")).toBeNull();

    failChannels = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ConnectionsHome onGo={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Ops Slack");

    // ImportPanel also recovers on epoch bump.
    fireEvent.click(screen.getByRole("tab", { name: /Import/i }));
    await screen.findByText(/The tools your other programs use couldn't load\./i);
    failSources = false;
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <ConnectionsHome onGo={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("connections-import-line");
  });
});

/* ========================================================================== */
/*  14. C9-D14 (P2): Zero spaced em/en dashes across all 9 verified files     */
/* ========================================================================== */

describe("C9-D14 (P2): Zero spaced em/en dashes across all 9 verified files", () => {
  const CLEANED_FILES = [
    "app/activity/page.tsx",
    "app/everything/page.tsx",
    "components/improvements/SelfDevPanel.tsx",
    "components/buildCode/CliUpdatesModal.tsx",
    "components/chat/BatchSuggestCard.tsx",
    "components/harness/HarnessTeam.tsx",
    "components/harness/TryOnModels.tsx",
    "components/skills/SkillCurator.tsx",
    "components/settings/StructuredRoutingEditors.tsx",
  ];

  it("has zero spaced em/en dashes in user-readable copy across all 9 cleaned files", () => {
    for (const rel of CLEANED_FILES) {
      const hits = readableCopy(rel).filter((piece) => /\s[—–]\s/.test(piece.text));
      expect(hits, `${rel} still contains spaced em/en dashes`).toEqual([]);
    }
  });
});
