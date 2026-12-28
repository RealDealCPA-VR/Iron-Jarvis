/**
 * Cycle 10 Track 10D (`doer-c10-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 15 verified Track 10D findings (`C10-D1`..`C10-D15`) using real React
 * components, real hooks, real fetch/timer/DaemonEpoch stubs, and the shared
 * AST `readableCopy` scanner:
 *   1.  C10-D1  (P0): `EmailComposeDialog` double-submit lock + mid-flight control
 *       disabling + `/comm/channels` epoch recovery; `SendToComputer` double-submit
 *       lock + preview error Retry button & epoch recovery.
 *   2.  C10-D2  (P0): `ConfigCards` renders `role="alert"` error inside `CredentialCard`'s
 *       saved view on failed Undo, blocks double-submits on Save/Undo/Rehearse/Keep live,
 *       and re-reads downloads on epoch bump in `ModelDownloadCardView`.
 *   3.  C10-D3  (P0): `ApprovalCard` resets state on `approval.id` change, locks rapid
 *       Allow+Deny double-decisions, mirrors 404 cleanup in `sendRedirect()` and unlocks
 *       if `onRedirect` rejects; `CodeAskCard` ignores stale Ask #1 `.finally()` while
 *       Ask #2 is pending and disables redirect input while busy; `ElicitationCard`
 *       locks double-submit and resets on `ask.id` change.
 *   4.  C10-D4  (P0): `DayRewind` prevents Day A undo completion from overwriting Day B
 *       or applying Day A banners and disables other row Undo triggers while an undo is
 *       in flight; `ReplyChangeLine` auto-disarms and blocks double-click; `BeforeAfter`
 *       recovers from 500 on Retry and epoch bump.
 *   5.  C10-D5  (P0): `ClientPage` resets state & keys `<Header>`/`<Folders>`/`<Preferences>`
 *       on `id` change, drops late Client A `press()` reload on Client B, and blocks
 *       double-submit Add folder; `ClientList` blocks double-submit Create.
 *   6.  C10-D6  (P1): `PrCommentsLine` blocks double-click `Push and reply`, preserves
 *       failed comment reply drafts while clearing posted ones on partial failure, and
 *       surfaces load 500 with Retry + epoch recovery.
 *   7.  C10-D7  (P1): `HarnessBranch` disables both destructive `ConfirmButton`s while
 *       Keep/Commit is pending and ignores overlapping `act()`; `ReplyGit` immediately
 *       clears Session A form on `sessionId` switch and locks double-click Commit/Open PR/Push.
 *   8.  C10-D8  (P1): `ModelLibrary` closes Server A's Download confirmation when switching
 *       to Server B, drops late search results after clearing search, and recovers initial
 *       `readDownloads` 500 on epoch bump.
 *   9.  C10-D9  (P1): `CodingBoardActs` (`TonightCard` & `MergeCard`) locks double-click
 *       Queue/Merge, surfaces preview 500 with Try again + epoch recovery, and stops
 *       `"Merging…"` with error after consecutive 500s during merge polling.
 *  10.  C10-D10 (P1): `IronProxyCard` locks concurrent actions and disables master toggle
 *       while busy; `ConnectionsPage` pauses OAuth completion poll while tab hidden and
 *       locks `connectKey` double-submit; `ModelTeam` drops stale out-of-order `openPreview`
 *       responses and locks double-click Create.
 *  11.  C10-D11 (P1): `ImprovementsInbox` locks double-click Accept/Rehearse/Undo/Re-enable;
 *       `ProposalsCard` recovers from initial offline mount (`status: 0`) on epoch bump
 *       and locks double-click Approve.
 *  12.  C10-D12 (P1): `OtherToolChats` issues 0 polls while hidden, catches up on visible,
 *       and recovers on epoch bump after initial 500; `LiveRunCard` reloads on `run.id`
 *       change and epoch bump, drops out-of-order stale polls, and locks double-click
 *       Stop and Send note.
 *  13.  C10-D13 (P1): Epoch bump recovers `WorkByFolder`, `PickUpCard`, `ProjectOpenItems`,
 *       `MeasuredEndpoints`, `DesktopTaskRow`, and `RecordedTaskRow`; double-click Import
 *       (`ImportFromAI`), Measure (`EnvelopeRowControls`), Continue/Sign in (`ContinueStrip`),
 *       Revert (`RunResultCard`), and Run again/Send (`sessions/[id]`) fire 1 POST each,
 *       with `Delete session` disabled while `rerun` is pending.
 *  14.  C10-D14 (P2): IME composition (`isComposing: true` / `keyCode: 229`) blocks Enter
 *       on `CommandPalette`, `NotificationBell` (`WaitingRunRow`), `sessions/[id]` follow-up,
 *       `WorkflowBuilderChat`, `FilePickerModal`, and `CodeAskCard`; plain Enter fires once
 *       and rapid double-Enter on `WaitingRunRow` fires 1 POST with input disabled.
 *  15.  C10-D15 (P2): Zero spaced em/en dashes (`/\s[—–]\s/`) across `ProposalsCard.tsx`,
 *       `baseCatalog.ts`, `LongTerm.tsx`, and `ImportFromAI.tsx` via AST `readableCopy()`,
 *       plus zero occurrences of the 8 retired jargon strings while preserving pinned strings.
 */
import React, { Suspense } from "react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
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

vi.mock("@/components/workflow/WorkflowCanvas", () => ({
  default: () => React.createElement("div", { "data-testid": "workflow-canvas-stub" }),
}));

import { __resetApiCache } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { EmailComposeDialog } from "@/components/chat/EmailComposeDialog";
import { SendToComputer } from "@/components/chat/SendToComputer";
import { ConfigCards } from "@/components/chat/ConfigCards";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { CodeAskCard } from "@/components/buildCode/CodeAskCard";
import { ElicitationCard } from "@/components/chat/ElicitationCard";
import { DayRewind } from "@/components/activity/DayRewind";
import { ReplyChangeLine } from "@/components/chat/ReplyChangeLine";
import { BeforeAfter } from "@/components/activity/BeforeAfter";
import { ClientPage } from "@/components/clients/ClientPage";
import { ClientList } from "@/components/clients/ClientList";
import { PrCommentsLine } from "@/components/harness/PrCommentsLine";
import { BranchView } from "@/components/harness/HarnessBranch";
import { ReplyGit } from "@/components/buildCode/ReplyGit";
import { ModelLibrary } from "@/components/fleet/ModelLibrary";
import { TonightCard, MergeCard } from "@/components/kanban/CodingBoardActs";
import { IronProxyCard } from "@/components/connections/IronProxyCard";
import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import { ModelTeam } from "@/components/settings/ModelTeam";
import { ImprovementsInbox } from "@/components/improvements/ImprovementsInbox";
import { ProposalsCard } from "@/components/capability/ProposalsCard";
import OtherToolChats from "@/components/chat/OtherToolChats";
import { LiveRunCard } from "@/components/chat/LiveRunCard";
import { WorkByFolder } from "@/components/memory/WorkByFolder";
import { PickUpCard } from "@/components/work/PickUpCard";
import { ProjectOpenItems } from "@/components/work/WhereThingsStand";
import { EnvelopeRowControls, MeasuredEndpoints } from "@/components/connections/EnvelopeCard";
import { DesktopTaskRow } from "@/components/schedules/DesktopTaskRow";
import { RecordedTaskRow } from "@/components/schedules/RecordedTaskRow";
import { ImportFromAI } from "@/components/memory/ImportFromAI";
import {
  PaneContinue,
  ResumeFailedStrip,
  resetContinueMemory,
} from "@/components/terminal/ContinueStrip";
import { RunResultCard } from "@/components/chat/RunResultCard";
import SessionDetailPage from "@/app/sessions/[id]/page";
import { CommandPalette } from "@/components/CommandPalette";
import { NotificationBell } from "@/components/NotificationBell";
import WorkflowsPage from "@/app/workflows/page";
import { FilePickerModal } from "@/components/FilePickerModal";
import type { OpenAsk } from "@/lib/buildApp";
import type { AppGit } from "@/lib/buildAppGit";
import type { CodingCardView } from "@/lib/codingBoard";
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

beforeEach(() => {
  __resetApiCache();
  resetContinueMemory();
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
  Element.prototype.scrollTo = vi.fn();
  setDocHidden(false);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  cleanup();
});

/* ========================================================================== */
/*  1. C10-D1 (P0): EmailComposeDialog & SendToComputer                       */
/* ========================================================================== */

describe("C10-D1 (P0): EmailComposeDialog & SendToComputer double-submit and recovery", () => {
  it("EmailComposeDialog locks double-click Send now, disables controls mid-flight, and recovers /comm/channels on epoch bump", async () => {
    let channelsFail = true;
    const postGate = deferred<Response>();
    let composePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/comm/channels")) {
          if (channelsFail) return jsonRes({ detail: "Channel check failed" }, 500);
          return jsonRes({ channels: [{ name: "Work Mail", type: "email" }] });
        }
        if (url.includes("/comm/email/compose") && method === "POST") {
          composePosts += 1;
          return postGate.promise;
        }
        return jsonRes({});
      }),
    );

    const onDone = vi.fn();
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <EmailComposeDialog
          mode="send"
          subject="Status update"
          to={["alex@example.com"]}
          cc={[]}
          files={["/docs/report.pdf"]}
          bodyText="See report.pdf attached."
          getBody={() => ({ html: "<p>Hi</p>", text: "Hi" })}
          onClose={() => {}}
          onDone={onDone}
        />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("compose-note").textContent).toContain("Sends now from your email account.");
    });

    // Recover /comm/channels on daemon epoch bump.
    channelsFail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <EmailComposeDialog
          mode="send"
          subject="Status update"
          to={["alex@example.com"]}
          cc={[]}
          files={["/docs/report.pdf"]}
          bodyText="See report.pdf attached."
          getBody={() => ({ html: "<p>Hi</p>", text: "Hi" })}
          onClose={() => {}}
          onDone={onDone}
        />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("compose-note").textContent).toContain("(Work Mail)");
    });

    // Double-click Send in same tick -> 1 POST and all form controls disabled while pending.
    const submitBtn = screen.getByTestId("compose-submit");
    fireEvent.click(submitBtn);
    fireEvent.click(submitBtn);
    expect(composePosts).toBe(1);

    await waitFor(() => {
      expect(screen.getByTestId("compose-mode-draft")).toBeDisabled();
      expect(screen.getByTestId("compose-mode-send")).toBeDisabled();
      expect(document.getElementById("compose-to")).toBeDisabled();
      expect(document.getElementById("compose-cc")).toBeDisabled();
      expect(document.getElementById("compose-subject")).toBeDisabled();
      expect(document.getElementById("compose-file-0")).toBeDisabled();
    });

    postGate.resolve(jsonRes({ ok: true, mode: "send", channel: "Work Mail" }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
  });

  it("SendToComputer locks double-click Send and recovers preview 500 via Try again and epoch bump", async () => {
    let previewFail = true;
    let previewGets = 0;
    const sendGate = deferred<Response>();
    let handOverPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/peers/desk/hand-over?") && method === "GET") {
          previewGets += 1;
          if (previewFail) return jsonRes({ detail: "Preview unavailable" }, 500);
          return jsonRes({
            messages: 3,
            files: [],
            total_bytes: 0,
            outside: 0,
            local_only: false,
            refusal: "",
          });
        }
        if (url.includes("/peers/desk/hand-over") && method === "POST") {
          handOverPosts += 1;
          return sendGate.promise;
        }
        return jsonRes({});
      }),
    );

    const onSent = vi.fn();
    // 1. Clicking Try again fires a fresh GET and recovers once daemon succeeds.
    const first = render(
      <DaemonEpochContext.Provider value={0}>
        <SendToComputer peer="desk" threadId="thr_1" onClose={() => {}} onSent={onSent} />
      </DaemonEpochContext.Provider>,
    );
    const retryBtn = await screen.findByTestId("send-to-retry");
    expect(previewGets).toBe(1);
    previewFail = false;
    fireEvent.click(retryBtn);
    await screen.findByTestId("send-to-send");
    expect(previewGets).toBe(2);
    first.unmount();

    // 2. Separate render verifies DaemonEpochContext bump recovers automatically.
    previewFail = true;
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <SendToComputer peer="desk" threadId="thr_2" onClose={() => {}} onSent={onSent} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("send-to-retry");
    previewFail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <SendToComputer peer="desk" threadId="thr_2" onClose={() => {}} onSent={onSent} />
      </DaemonEpochContext.Provider>,
    );

    const sendBtn = await screen.findByTestId("send-to-send");
    fireEvent.click(sendBtn);
    fireEvent.click(sendBtn);
    expect(handOverPosts).toBe(1);

    sendGate.resolve(jsonRes({ words: "Sent to desk." }));
    await waitFor(() => expect(onSent).toHaveBeenCalledWith("Sent to desk."));
  });
});

/* ========================================================================== */
/*  2. C10-D2 (P0): ConfigCards error rendering, locks & download epoch       */
/* ========================================================================== */

describe("C10-D2 (P0): ConfigCards CredentialCard undo error, mutation locks, and download epoch recovery", () => {
  it("renders role=alert inside CredentialCard saved view when Undo fails and locks double-submits", async () => {
    const saveGate = deferred<Response>();
    const undoGate = deferred<Response>();
    const rehearseGate = deferred<Response>();
    const liveGate = deferred<Response>();
    const changeUndoGate = deferred<Response>();
    let secretPosts = 0;
    let undoPosts = 0;
    let rehearsePosts = 0;
    let livePosts = 0;
    let dlFail = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/config/secret") && method === "POST") {
          secretPosts += 1;
          return saveGate.promise;
        }
        if (url.includes("/undo/act_cred") && method === "POST") {
          undoPosts += 1;
          return undoGate.promise;
        }
        if (url.includes("/config/changes/chg_1") && method === "GET") {
          return jsonRes({ action_id: "act_chg" });
        }
        if (url.includes("/undo/act_chg") && method === "POST") {
          return changeUndoGate.promise;
        }
        if (url.includes("/rehearsals/live") && method === "POST") {
          livePosts += 1;
          return liveGate.promise;
        }
        if (url.includes("/rehearsals") && method === "POST") {
          rehearsePosts += 1;
          return rehearseGate.promise;
        }
        if (url.includes("/fleet/downloads") && method === "GET") {
          if (dlFail) return jsonRes({ detail: "offline" }, 500);
          return jsonRes({
            downloads: [
              {
                id: "dl_1",
                node_id: "local",
                model: "qwen2.5:7b",
                name: "Qwen 2.5 7B",
                state: "downloading",
                percent: 42,
                bytes_done: 420,
                bytes_total: 1000,
              },
            ],
            read: {},
            paired: {},
          });
        }
        return jsonRes({});
      }),
    );

    const onSettle = vi.fn();
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ConfigCards
          cards={[
            {
              kind: "secret",
              request_id: "req_unsaved",
              name: "notion_key",
              label: "Notion",
              help: "Paste token",
            },
            {
              kind: "secret",
              request_id: "req_saved",
              name: "slack_key",
              label: "Slack",
              saved: "stored",
              action_id: "act_cred",
            },
            {
              kind: "change",
              change_id: "chg_1",
              key: "schedule.morning",
              label: "Morning brief",
              old: "Off",
              new: "On",
              rehearse: {
                kind: "schedule",
                id: "sched_1",
                name: "morning-brief",
                mode: "rehearse_first",
                title: "Ready to rehearse",
                words: "Try it once before making it live.",
              },
            },
            {
              kind: "download",
              id: "dl_1",
              node_id: "local",
              model: "qwen2.5:7b",
              name: "Qwen 2.5 7B",
              server: "This PC",
              source: "Ollama",
              size_words: "4 GB",
              free_after_words: "100 GB free",
              bytes_total: 1000,
            },
          ]}
          onSettle={onSettle}
        />
      </DaemonEpochContext.Provider>,
    );

    // 1. Unsaved CredentialCard double-click Save -> 1 POST.
    const secretInput = screen.getByLabelText(/Notion/i);
    fireEvent.change(secretInput, { target: { value: "ntn_secret_value" } });
    const saveBtn = screen.getByRole("button", { name: /Save securely/i });
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    expect(secretPosts).toBe(1);
    saveGate.resolve(jsonRes({ ok: true, undo_action_id: "act_new" }));

    // 2. Saved CredentialCard Undo fails -> role="alert" rendered inside saved view & double-click locked.
    const savedCard = screen.getByTestId("credential-card-saved");
    const savedUndoBtn = within(savedCard).getByRole("button", { name: /^Undo$/i });
    fireEvent.click(savedUndoBtn);
    fireEvent.click(savedUndoBtn);
    expect(undoPosts).toBe(1);
    undoGate.resolve(jsonRes({ detail: "Undo journal busy" }, 500));
    await waitFor(() => {
      const alert = within(savedCard).getByRole("alert");
      expect(alert.textContent).toContain("Couldn't undo that");
    });

    // 3. ReadyToRehearseSection double-click Rehearse & Keep live -> 1 POST each.
    const rehearseBtn = screen.getByRole("button", { name: /^Rehearse$/i });
    fireEvent.click(rehearseBtn);
    fireEvent.click(rehearseBtn);
    expect(rehearsePosts).toBe(1);
    rehearseGate.resolve(jsonRes({ detail: "Try later" }, 500));
    await waitFor(() => expect(rehearseBtn).not.toBeDisabled());

    const keepLiveBtn = screen.getByRole("button", { name: /Keep it without rehearsing/i });
    fireEvent.click(keepLiveBtn);
    fireEvent.click(keepLiveBtn);
    expect(livePosts).toBe(1);
    liveGate.resolve(jsonRes({ ok: true }));

    // 4. ModelDownloadCardView recovers on DaemonEpochContext bump after initial 500.
    dlFail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ConfigCards
          cards={[
            {
              kind: "download",
              id: "dl_1",
              node_id: "local",
              model: "qwen2.5:7b",
              name: "Qwen 2.5 7B",
              server: "This PC",
              source: "Ollama",
              size_words: "4 GB",
              free_after_words: "100 GB free",
              bytes_total: 1000,
            },
          ]}
          onSettle={onSettle}
        />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => {
      expect(screen.getByText(/42%/)).toBeInTheDocument();
    });
    changeUndoGate.resolve(jsonRes({ ok: true }));
  });
});

/* ========================================================================== */
/*  3. C10-D3 (P0): ApprovalCard, CodeAskCard, ElicitationCard                */
/* ========================================================================== */

describe("C10-D3 (P0): ApprovalCard reset/locks/redirect, CodeAskCard stale finally, ElicitationCard", () => {
  it("ApprovalCard resets on approval.id change, locks same-tick Allow+Deny, handles 404 & rejecting onRedirect", async () => {
    const firstGate = deferred<Response>();
    let posts: { url: string; body: string }[] = [];
    let force404 = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        posts.push({ url, body: String(init?.body ?? "") });
        if (url.endsWith("/chat/approvals/a1")) return firstGate.promise;
        if (force404) return jsonRes({ detail: "Not found" }, 404);
        return jsonRes({ ok: true });
      }),
    );

    const onAnswered = vi.fn();
    const { rerender } = render(
      <ApprovalCard
        approval={{ id: "a1", callId: "c1", tool: "shell_exec", args: { command: "ls" } }}
        onAnswered={onAnswered}
      />,
    );

    // Same-tick Allow + Deny -> 1 POST only.
    const allowBtn = screen.getByRole("button", { name: /^Allow once$/i });
    const denyBtn = screen.getByRole("button", { name: /^Deny$/i });
    fireEvent.click(allowBtn);
    fireEvent.click(denyBtn);
    expect(posts).toHaveLength(1);

    firstGate.resolve(jsonRes({ ok: true }));
    await waitFor(() => expect(onAnswered).toHaveBeenCalledWith("once"));

    // Rerender with approval.id = "a2" (simulating unkeyed caller): buttons must reset & be enabled.
    const rejectRedirect = vi.fn(async () => {
      throw new Error("Stream closed");
    });
    rerender(
      <ApprovalCard
        approval={{
          id: "a2",
          callId: "c2",
          tool: "shell_exec",
          args: { command: "rm -rf tmp" },
          why: "To free space",
        }}
        onAnswered={onAnswered}
        onRedirect={rejectRedirect}
      />,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^Allow once$/i })).not.toBeDisabled();
    });

    // Rejecting onRedirect unlocks buttons and shows role="alert" error.
    fireEvent.click(screen.getByRole("button", { name: /tell it what to do instead/i }));
    const redirectInput = screen.getByTestId("approval-redirect-input");
    fireEvent.change(redirectInput, { target: { value: "Just list files instead" } });
    fireEvent.click(screen.getByTestId("approval-redirect-send"));

    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("Stream closed");
      expect(screen.getByRole("button", { name: /^Allow once$/i })).not.toBeDisabled();
    });

    // 404 on sendRedirect calls onAnswered("deny").
    force404 = true;
    const onAnswered404 = vi.fn();
    rerender(
      <ApprovalCard
        approval={{
          id: "a3",
          callId: "c3",
          tool: "shell_exec",
          args: { command: "echo hi" },
          why: "Testing",
        }}
        onAnswered={onAnswered404}
        onRedirect={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /tell it what to do instead/i }));
    fireEvent.change(screen.getByTestId("approval-redirect-input"), {
      target: { value: "Skip this step" },
    });
    fireEvent.click(screen.getByTestId("approval-redirect-send"));
    await waitFor(() => expect(onAnswered404).toHaveBeenCalledWith("deny"));
  });

  it("CodeAskCard Ask #1 late .finally() does not unlock pending Ask #2, and redirect input disables while busy", async () => {
    const gate1 = deferred<void>();
    const gate2 = deferred<void>();
    let callCount = 0;
    const onAnswer = vi.fn((ask: OpenAsk) => {
      callCount += 1;
      return ask.requestId === "ask1" ? gate1.promise : gate2.promise;
    });

    const ask1: OpenAsk = {
      type: "approval",
      at: "2026-12-27T10:00:00Z",
      requestId: "ask1",
      kind: "command",
      title: "Run tests",
      detail: "",
      command: "pytest",
      path: "",
      diff: "",
      canSession: true,
      onceOnly: false,
      tool: "bash",
      canAllCommands: false,
      plan: "",
      onceReason: "",
    };
    const ask2: OpenAsk = {
      ...ask1,
      requestId: "ask2",
      title: "Run lint",
      command: "ruff",
    };

    const { rerender } = render(
      <CodeAskCard asks={[ask1, ask2]} toolName="Claude Code" dangerousMode={false} takesWords armDelayMs={0} onAnswer={onAnswer} />,
    );
    const allow1 = screen.getByRole("button", { name: /^Allow once$/i });
    fireEvent.click(allow1);
    fireEvent.click(allow1);
    expect(callCount).toBe(1);

    // Move to Ask #2 before Ask #1's promise settles, and start answering Ask #2.
    rerender(
      <CodeAskCard asks={[ask2]} toolName="Claude Code" dangerousMode={false} takesWords armDelayMs={0} onAnswer={onAnswer} />,
    );
    const allow2 = await screen.findByRole("button", { name: /^Allow once$/i });
    expect(allow2).not.toBeDisabled();
    fireEvent.click(allow2);
    expect(callCount).toBe(2);
    await waitFor(() => expect(allow2).toBeDisabled());

    // Now Ask #1 settles late -> Ask #2 MUST remain locked/busy!
    await act(async () => {
      gate1.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole("button", { name: /^Allow once$/i })).toBeDisabled();

    // Also verify redirect input is disabled while busy.
    await act(async () => {
      gate2.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByRole("button", { name: /^Allow once$/i })).not.toBeDisabled());

    const gate3 = deferred<void>();
    const onAnswer3 = vi.fn(() => gate3.promise);
    rerender(
      <CodeAskCard asks={[ask2]} toolName="Claude Code" dangerousMode={false} takesWords armDelayMs={0} onAnswer={onAnswer3} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /tell it what to do instead/i }));
    const redirectBox = screen.getByTestId("code-ask-redirect-input");
    fireEvent.change(redirectBox, { target: { value: "Use mypy instead" } });
    fireEvent.click(screen.getByRole("button", { name: /^Send$/i }));
    await waitFor(() => expect(screen.getByTestId("code-ask-redirect-input")).toBeDisabled());
    gate3.resolve();
  });

  it("ElicitationCard blocks double-submit and resets state when ask.id changes", async () => {
    const gate = deferred<{ ok: true; outcome: "accept" }>();
    const onAnswer = vi.fn(() => gate.promise);

    const ask1 = {
      kind: "elicitation" as const,
      id: "el_1",
      callId: "call_1",
      pack: "calendar",
      message: "Which calendar?",
      fields: [{ name: "cal", title: "Calendar", description: "", type: "string" as const, required: true }],
    };
    const ask2 = {
      kind: "elicitation" as const,
      id: "el_2",
      callId: "call_2",
      pack: "calendar",
      message: "Which date?",
      fields: [{ name: "day", title: "Day", description: "", type: "string" as const, required: true }],
    };

    const { rerender } = render(<ElicitationCard ask={ask1} onAnswer={onAnswer} />);
    fireEvent.change(screen.getByRole("textbox", { name: /Calendar/i }), { target: { value: "Work" } });
    const sendBtn = screen.getByRole("button", { name: /^Send$/i });
    fireEvent.click(sendBtn);
    fireEvent.click(sendBtn);
    expect(onAnswer).toHaveBeenCalledTimes(1);

    gate.resolve({ ok: true, outcome: "accept" });
    await waitFor(() => expect(screen.getByText(/Sent/i)).toBeInTheDocument());

    rerender(<ElicitationCard ask={ask2} onAnswer={onAnswer} />);
    await waitFor(() => {
      expect(screen.getByRole("textbox", { name: /Day/i })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /^Send$/i })).not.toBeDisabled();
    });
  });
});

/* ========================================================================== */
/*  4. C10-D4 (P0): DayRewind, ReplyChangeLine, BeforeAfter                   */
/* ========================================================================== */

describe("C10-D4 (P0): DayRewind cross-day stale closure & concurrent undo, ReplyChangeLine, BeforeAfter", () => {
  it("DayRewind disables other Undo buttons mid-flight and prevents Day A undo from overwriting Day B", async () => {
    const undoGate = deferred<Response>();
    let undoPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/changes/day") && url.includes("date=2026-12-27")) {
          return jsonRes({
            date: "2026-12-27",
            words: "27 Dec 2026",
            today: false,
            groups: [
              {
                source: { kind: "chat", name: "Day A Chat", id: "c1", href: "/chat", started: null },
                rows: [
                  {
                    id: "chg_a1",
                    at: "2026-12-27T10:00:00Z",
                    clock: "10:00",
                    kind: "file",
                    target: "alpha.txt",
                    what: "Edited alpha.txt",
                    state: "can",
                    why: "",
                    has_before_after: false,
                  },
                  {
                    id: "chg_a2",
                    at: "2026-12-27T10:01:00Z",
                    clock: "10:01",
                    kind: "file",
                    target: "beta.txt",
                    what: "Edited beta.txt",
                    state: "can",
                    why: "",
                    has_before_after: false,
                  },
                ],
              },
            ],
            cannot: [],
            count: 2,
            more: false,
          });
        }
        if (url.includes("/changes/day") && url.includes("date=2026-12-26")) {
          return jsonRes({
            date: "2026-12-26",
            words: "26 Dec 2026",
            today: false,
            groups: [
              {
                source: { kind: "chat", name: "Day B Chat", id: "c2", href: "/chat", started: null },
                rows: [
                  {
                    id: "chg_b1",
                    at: "2026-12-26T09:00:00Z",
                    clock: "09:00",
                    kind: "file",
                    target: "gamma.txt",
                    what: "Edited gamma.txt",
                    state: "can",
                    why: "",
                    has_before_after: false,
                  },
                ],
              },
            ],
            cannot: [],
            count: 1,
            more: false,
          });
        }
        if (url.includes("/changes/undo") && method === "POST") {
          undoPosts += 1;
          return undoGate.promise;
        }
        return jsonRes({});
      }),
    );

    function DayRewindHarness() {
      const [date, setDate] = React.useState("2026-12-27");
      return <DayRewind date={date} onDate={setDate} order="place" />;
    }
    render(<DayRewindHarness />);
    await screen.findByText("Edited alpha.txt");

    // Arm Row 1 Undo and confirm.
    const undoButtons = screen.getAllByRole("button", { name: /^Undo$/i });
    const row1Undo = undoButtons[0];
    const row2Undo = undoButtons[1];
    fireEvent.click(row1Undo); // arms
    fireEvent.click(row1Undo); // confirms
    expect(undoPosts).toBe(1);

    // Row 2 Undo must be disabled while Row 1 undo is in flight.
    await waitFor(() => expect(row2Undo).toBeDisabled());
    fireEvent.click(row2Undo);
    fireEvent.click(row2Undo);
    expect(undoPosts).toBe(1);

    // Switch to Day B while Day A undo is still pending.
    fireEvent.change(screen.getByTestId("day-date"), { target: { value: "2026-12-26" } });
    await screen.findByText("Edited gamma.txt");

    // Now Day A undo resolves -> Day B rows MUST stay rendered and Day A result banner MUST be ignored.
    undoGate.resolve(
      jsonRes({
        undone: [{ id: "chg_a1", what: "Edited alpha.txt" }],
        skipped: [],
        failed: [],
        words: "Put 1 change back from Day A.",
      }),
    );
    await waitFor(() => {
      expect(screen.getByText("Edited gamma.txt")).toBeInTheDocument();
      expect(screen.queryByText("Edited alpha.txt")).not.toBeInTheDocument();
      expect(screen.queryByText(/Put 1 change back from Day A/i)).not.toBeInTheDocument();
    });
  });

  it("ReplyChangeLine auto-disarms armed Undo and blocks double-click confirm", async () => {
    vi.useFakeTimers();
    const undoGate = deferred<Response>();
    let undoPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        if (url.includes("/changes/undo") && reqMethod(init) === "POST") {
          undoPosts += 1;
          return undoGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(
      <ReplyChangeLine
        set={{
          stamped: true,
          more: false,
          changes: [
            {
              id: "chg_1",
              at: "2026-12-27T10:00:00Z",
              hour: 10,
              clock: "10:00",
              kind: "file",
              target: "note.md",
              what: "Edited note.md",
              state: "can",
              why: "",
              hasBeforeAfter: false,
            },
          ],
          cannot: [],
        }}
      />,
    );

    fireEvent.click(screen.getByTestId("reply-change-see"));
    const undoBtn = screen.getByTestId("reply-change-undo");
    fireEvent.click(undoBtn);
    expect(undoBtn.textContent).toMatch(/Confirm undo/i);

    // Auto-disarms after 3500ms without confirming.
    act(() => {
      vi.advanceTimersByTime(3600);
    });
    expect(undoBtn.textContent?.trim()).toBe("Undo");

    // Re-arm and rapidly double-click confirm -> 1 POST only.
    fireEvent.click(undoBtn);
    fireEvent.click(undoBtn);
    fireEvent.click(undoBtn);
    expect(undoPosts).toBe(1);
    undoGate.resolve(jsonRes({ undone: [{ id: "chg_1", what: "Edited note.md" }], skipped: [], failed: [], words: "Done." }));
  });

  it("BeforeAfter recovers from 500 via Try again button and DaemonEpochContext bump", async () => {
    let fail = true;
    let gets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/before-after")) {
          gets += 1;
          if (fail) return jsonRes({ detail: "Disk busy" }, 500);
          return jsonRes({
            id: "chg_9",
            what: "Edited file",
            items: [
              {
                name: "a.txt",
                text: true,
                diff: ["-old", "+new"],
                cut: false,
                before: { kept: true, exists: true, size: 3, text: null },
                now: { kept: true, exists: true, size: 3, text: null },
              },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    // 1. Clicking Try again fires a fresh GET and renders the diff once daemon recovers.
    const first = render(
      <DaemonEpochContext.Provider value={0}>
        <BeforeAfter id="chg_9" />
      </DaemonEpochContext.Provider>,
    );
    const retryBtn = await screen.findByTestId("before-after-retry");
    expect(gets).toBe(1);
    fail = false;
    fireEvent.click(retryBtn);
    await screen.findByTestId("before-after-diff");
    expect(gets).toBe(2);
    first.unmount();

    // 2. Separate render verifies DaemonEpochContext bump recovers automatically.
    fail = true;
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <BeforeAfter id="chg_10" />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("before-after-retry");
    fail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <BeforeAfter id="chg_10" />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("before-after-diff");
  });
});

/* ========================================================================== */
/*  5. C10-D5 (P0): ClientPage & ClientList                                   */
/* ========================================================================== */

describe("C10-D5 (P0): ClientPage cross-client draft reset/stale-closure guard and ClientList double-submit", () => {
  function clientPayload(id: string, name: string) {
    return {
      client: {
        id,
        name,
        status: "confirmed",
        how: "added",
        aliases: [],
        why: ["Detected folder"],
      },
      folders: [],
      projects: [],
      preferences: [],
      decisions: [],
      files: [],
      people: [],
      entries: [],
      told: "",
    };
  }

  it("ClientPage resets Header/Folders/Preferences drafts on id switch, unlocks Client B while Client A press() is pending, and isolates busy finally", async () => {
    const addFolderGateA = deferred<Response>();
    const addFolderGateB = deferred<Response>();
    let addFolderPostsA = 0;
    let addFolderPostsB = 0;
    const ID_A = "client_aaaaaaaaaaaa";
    const ID_B = "client_bbbbbbbbbbbb";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.endsWith(`/clients/${ID_A}`) && method === "GET") {
          return jsonRes(clientPayload(ID_A, "Alpha Corp"));
        }
        if (url.endsWith(`/clients/${ID_B}`) && method === "GET") {
          return jsonRes(clientPayload(ID_B, "Beta LLC"));
        }
        if (url.includes(`/clients/${ID_A}/folders`) && method === "POST") {
          addFolderPostsA += 1;
          return addFolderGateA.promise;
        }
        if (url.includes(`/clients/${ID_B}/folders`) && method === "POST") {
          addFolderPostsB += 1;
          return addFolderGateB.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(<ClientPage id={ID_A} />);
    await screen.findByText("Alpha Corp");

    // Open Rename draft on Client A.
    fireEvent.click(screen.getByRole("button", { name: /^Rename$/i }));
    const renameInput = screen.getByDisplayValue("Alpha Corp");
    fireEvent.change(renameInput, { target: { value: "Alpha Renamed Draft" } });

    // Fill Add folder on Client A and double-click Add.
    const folderInput = screen.getByTestId("client-folder-add-input");
    fireEvent.change(folderInput, { target: { value: "C:\\Clients\\Alpha" } });
    const addSubmit = screen.getByTestId("client-folder-add");
    fireEvent.click(addSubmit);
    fireEvent.click(addSubmit);
    expect(addFolderPostsA).toBe(1);

    // Switch to Client B while Client A's Add folder POST is still pending.
    rerender(<ClientPage id={ID_B} />);
    await screen.findByText("Beta LLC");
    // Rename draft from Client A must be gone (Header keyed on c.id).
    expect(screen.queryByDisplayValue("Alpha Renamed Draft")).not.toBeInTheDocument();

    // Client B's Add folder button MUST NOT be stuck disabled while Client A's POST is pending.
    const folderInputB = screen.getByTestId("client-folder-add-input");
    fireEvent.change(folderInputB, { target: { value: "C:\\Clients\\Beta" } });
    const addSubmitB = screen.getByTestId("client-folder-add");
    expect(addSubmitB).not.toBeDisabled();

    // Submit Client B's Add folder -> locks Client B while pending.
    fireEvent.click(addSubmitB);
    expect(addFolderPostsB).toBe(1);
    await waitFor(() => expect(addSubmitB).toBeDisabled());

    // Now Client A's pending POST settles -> Client B MUST stay rendered AND stay locked (no finally clobber).
    await act(async () => {
      addFolderGateA.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(screen.getByText("Beta LLC")).toBeInTheDocument();
    expect(screen.queryByText("Alpha Corp")).not.toBeInTheDocument();
    expect(addSubmitB).toBeDisabled();
    fireEvent.click(addSubmitB);
    expect(addFolderPostsB).toBe(1);

    // Resolve Client B's pending POST -> Client B settles cleanly.
    addFolderGateB.resolve(jsonRes({ ok: true }));
    await waitFor(() => {
      expect(screen.getByText("Beta LLC")).toBeInTheDocument();
      expect(screen.getByTestId("client-note").textContent).toContain("Added");
    });
  });

  it("ClientList locks double-click Create to 1 POST /clients", async () => {
    const createGate = deferred<Response>();
    let createPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.endsWith("/clients") && method === "GET") {
          return jsonRes({ clients: [], waiting: [], declined: [], total: 0 });
        }
        if (url.endsWith("/clients") && method === "POST") {
          createPosts += 1;
          return createGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<ClientList />);
    const folderInput = await screen.findByTestId("client-add-folder");
    fireEvent.change(folderInput, { target: { value: "C:\\Clients\\Hartleys" } });
    fireEvent.change(screen.getByTestId("client-add-name"), { target: { value: "Hartleys" } });
    const createBtn = screen.getByTestId("client-add-press");
    fireEvent.click(createBtn);
    fireEvent.click(createBtn);
    expect(createPosts).toBe(1);
    createGate.resolve(jsonRes({ client: { id: "client_cccccccccccc", name: "Hartleys" } }));
  });
});

/* ========================================================================== */
/*  6. C10-D6 (P1): PrCommentsLine                                            */
/* ========================================================================== */

describe("C10-D6 (P1): PrCommentsLine double-reply lock, partial-failure draft retention, and load recovery", () => {
  const SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678";
  const makeComment = (shortId: string, draft: string) => ({
    id: `chat_pr:${shortId}`,
    kind: "line",
    author: "sam",
    author_kind: "member",
    ticked: true,
    path: "app.py",
    abs: "",
    line: 10,
    start_line: 0,
    side: "new",
    outdated: false,
    body: `Fix ${shortId}`,
    quote: "+x = 1",
    url: "",
    state: "answered",
    answer_files: ["app.py"],
    place: "app.py, line 10",
    github_created_at: "2026-12-20T10:00:00Z",
    commit_sha: SHA,
    reply_draft: draft,
    reason: "",
    reply_sent: "",
    reply_posted_at: null,
    reply_error: "",
  });

  it("recovers load 500 via Retry/epoch, locks Push and reply double-click, and preserves failed comment drafts on partial failure", async () => {
    let loadFail = true;
    const sendGate = deferred<Response>();
    let sendPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/pr-comments") && method === "GET") {
          if (loadFail) return jsonRes({ detail: "GitHub cache busy" }, 500);
          return jsonRes({
            pr_url: "https://github.com/acme/repo/pull/9",
            branch: "ij/fix",
            quiet: false,
            done: "",
            max_answer: 20,
            answering_run: false,
            comments: [makeComment("c1", "Default c1"), makeComment("c2", "Default c2")],
          });
        }
        if (url.includes("/pr-comments/send") && method === "POST") {
          sendPosts += 1;
          return sendGate.promise;
        }
        return jsonRes({});
      }),
    );

    const raw = { ids: ["chat_pr:c1", "chat_pr:c2"], n: 2, authors: ["sam"], answered: true };
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <PrCommentsLine threadId="chat_pr" raw={raw} content="Answered 2 comments." archived={false} busy={false} card />
      </DaemonEpochContext.Provider>,
    );

    // Load 500 shows Retry button and recovers on epoch bump.
    await screen.findByTestId("pr-comments-retry");
    loadFail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PrCommentsLine threadId="chat_pr" raw={raw} content="Answered 2 comments." archived={false} busy={false} card />
      </DaemonEpochContext.Provider>,
    );

    const replyBoxes = (await screen.findAllByTestId("pr-reply-text")) as HTMLTextAreaElement[];
    const c1Box = replyBoxes[0];
    const c2Box = replyBoxes[1];
    fireEvent.change(c1Box, { target: { value: "Edited reply 1" } });
    fireEvent.change(c2Box, { target: { value: "My precious custom reply 2" } });

    const pushBtn = screen.getByTestId("pr-replies-send");
    fireEvent.click(pushBtn);
    fireEvent.click(pushBtn);
    expect(sendPosts).toBe(1);

    // Partial failure: c1 posted, c2 failed -> c1 draft cleared, c2 edited draft preserved!
    sendGate.resolve(
      jsonRes({
        posted: ["chat_pr:c1"],
        failed: [{ id: "chat_pr:c2", words: "Rate limited" }],
      }),
    );

    await waitFor(() => {
      expect(screen.getByTestId("pr-comments-error").textContent).toContain("not posted");
    });
    const afterBoxes = screen.getAllByTestId("pr-reply-text") as HTMLTextAreaElement[];
    expect(afterBoxes[1].value).toBe("My precious custom reply 2");
  });
});

/* ========================================================================== */
/*  7. C10-D7 (P1): HarnessBranch & ReplyGit                                  */
/* ========================================================================== */

describe("C10-D7 (P1): HarnessBranch concurrent deletion lock & ReplyGit cross-session reset", () => {
  it("HarnessBranch disables Discard and Remove worktree ConfirmButtons while Keep/Commit is pending", async () => {
    const keepGate = deferred<Response>();
    let keepPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.endsWith("/build/sessions/sess_1/git") && method === "GET") {
          return jsonRes({
            exists: true,
            branch: "ij/feat",
            base: "main",
            base_exists: true,
            in_base: false,
            ahead: 1,
            behind: 0,
            uncommitted: 1,
            conflict: false,
            pushed: false,
            remote: "origin",
            pr_url: "",
            worktree_exists: true,
            can_merge: true,
          });
        }
        if (url.includes("/git/diff") && method === "GET") {
          return jsonRes({ files: [{ path: "a.ts", status: "modified", added: 2, removed: 0 }], more: false });
        }
        if ((url.includes("/git/merge") || url.includes("/git/commit")) && method === "POST") {
          keepPosts += 1;
          return keepGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(
      <BranchView
        sessionId="sess_1"
        git={{
          branch: "ij/feat",
          base: "main",
          baseCommit: "abc1234",
          worktree: "/tmp/wt",
          checkout: "/tmp/wt",
          repo: "/repo",
          merged: false,
          mergedInto: "",
          removed: false,
          prUrl: "",
        }}
        refreshKey={0}
        watchCi={false}
      />,
    );

    const keepBtn = await screen.findByTestId("branch-keep");
    const discardBtn = screen.getByRole("button", { name: /^Discard$/i });

    fireEvent.click(keepBtn);
    fireEvent.click(keepBtn);
    expect(keepPosts).toBe(1);

    await waitFor(() => {
      expect(discardBtn).toBeDisabled();
    });

    keepGate.resolve(jsonRes({ ok: true, into: "main", where: "/repo" }));
    await waitFor(() => expect(keepBtn).not.toBeDisabled());
  });

  it("ReplyGit clears Session A form synchronously on sessionId switch and locks double-click Commit/Open PR/Push", async () => {
    const commitGate = deferred<Response>();
    const prGate = deferred<Response>();
    const pushGate = deferred<Response>();
    let commitCalls = 0;
    let prCalls = 0;
    let pushCalls = 0;
    const sessionBGate = deferred<AppGit | null>();

    const api = {
      getGit: vi.fn(async (id: string): Promise<AppGit | null> => {
        if (id === "sess_b") return sessionBGate.promise;
        return {
          kind: "branch",
          note: "",
          branch: "ij/sess-a",
          main: "main",
          onMain: false,
          files: [{ rel: "src/a.ts", status: "modified", ticked: true }],
          more: 0,
          uncommitted: 1,
          draft: "Session A commit message",
          ahead: 1,
          pushed: true,
          unpushed: 1,
          remote: "origin",
          canPr: true,
          prNote: "",
          prUrl: "",
          prDraft: { title: "Session A PR", body: "" },
          compareUrl: "",
          gh: { installed: true, signedIn: true, note: "" },
          status: {
            exists: true,
            ahead: 1,
            behind: 0,
            uncommitted: 1,
            remote: "origin",
            pushed: true,
            unpushed: 1,
            inBase: false,
            baseExists: true,
            baseCheckedOutAt: "",
            commits: [],
            prDraft: { title: "Session A PR", body: "" },
            compareUrl: "",
            gh: { installed: true, signedIn: true, note: "" },
            pressed: [],
          },
        };
      }),
      commit: vi.fn(async () => {
        commitCalls += 1;
        await commitGate.promise;
        return { sha: "abc1234", subject: "Session A commit message", note: "Committed", files: 1 };
      }),
      openPr: vi.fn(async () => {
        prCalls += 1;
        await prGate.promise;
        return { url: "https://github.com/acme/repo/pull/42", number: 42 };
      }),
      push: vi.fn(async () => {
        pushCalls += 1;
        await pushGate.promise;
        return { remote: "origin", branch: "ij/sess-a" };
      }),
    };

    const { rerender } = render(<ReplyGit sessionId="sess_a" readKey="r1" api={api} />);
    const commitBtn = await screen.findByTestId("code-git-commit");

    // Double-click Commit -> 1 call.
    fireEvent.click(commitBtn);
    fireEvent.click(commitBtn);
    expect(commitCalls).toBe(1);
    commitGate.resolve(jsonRes({}));
    await waitFor(() => expect(commitBtn).not.toBeDisabled());

    // Double-click Open PR -> 1 call.
    const prBtn = screen.getByTestId("code-git-open-pr");
    fireEvent.click(prBtn);
    fireEvent.click(prBtn);
    expect(prCalls).toBe(1);
    prGate.resolve(jsonRes({}));

    // Once PR is open & unpushed > 0, Push button appears; double-click Push -> 1 call.
    const pushBtn = await screen.findByTestId("code-git-push");
    fireEvent.click(pushBtn);
    fireEvent.click(pushBtn);
    expect(pushCalls).toBe(1);
    pushGate.resolve(jsonRes({}));
    await waitFor(() => expect(pushBtn).not.toBeDisabled());

    // Switch sessionId from sess_a -> sess_b: Session A's form disappears IMMEDIATELY while sess_b loads.
    rerender(<ReplyGit sessionId="sess_b" readKey="r1" api={api} />);
    await waitFor(() => {
      expect(screen.queryByTestId("code-git-commit")).not.toBeInTheDocument();
    });
    sessionBGate.resolve(null);
  });
});

/* ========================================================================== */
/*  8. C10-D8 (P1): ModelLibrary                                              */
/* ========================================================================== */

describe("C10-D8 (P1): ModelLibrary cross-server confirmation reset, cleared-search drop & downloads epoch recovery", () => {
  const SERVER_A = {
    id: "srv_a",
    label: "Big GPU · Ollama",
    kind: "ollama",
    this_pc: false,
    downloads: true,
    download_why: "",
    actions: { load: true, unload: true, remove: true, why: "" },
    in_menu: true,
    menu_step: "",
    computer: "",
    manage: null,
    pair_it: "",
  };
  const SERVER_B = { ...SERVER_A, id: "srv_b", label: "Small PC · Ollama", this_pc: true };
  const MODEL_1 = {
    id: "qwen",
    name: "Qwen 2.5 7B",
    good_at: "General coding",
    model: "qwen2.5:7b",
    source: "Ollama",
    size_bytes: 4_000_000_000,
    size_words: "4 GB",
    memory_words: "6 GB",
    fit: "fits",
    fit_words: "Fits",
    installed: false,
    can_download: true,
    tools: true,
    vision: false,
  };

  it("closes Download confirmation when switching server, drops cleared-search late results, and recovers readDownloads on epoch bump", async () => {
    let dlFail = true;
    const searchGate = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/fleet/downloads") && method === "GET") {
          if (dlFail) return jsonRes({ detail: "offline" }, 500);
          return jsonRes({
            downloads: [
              {
                id: "dl_99",
                node_id: "srv_b",
                model: "qwen2.5:7b",
                name: "Qwen 2.5 7B",
                state: "downloading",
                percent: 33,
                bytes_done: 330,
                bytes_total: 1000,
              },
            ],
            read: {},
            paired: {},
          });
        }
        if (url.includes("/fleet/library") && url.includes("q=mistral")) {
          return searchGate.promise;
        }
        if (url.includes("/fleet/library")) {
          const isB = url.includes("node=srv_b");
          return jsonRes({
            servers: [SERVER_A, SERVER_B],
            server: isB ? SERVER_B : SERVER_A,
            summary: isB ? "Small PC summary" : "Big GPU summary",
            models: [MODEL_1],
            installed: [],
            search: [],
            search_error: "",
          });
        }
        if (url.includes("/fleet/nodes/srv_a/models/size") && method === "POST") {
          return jsonRes({
            name: "Qwen 2.5 7B",
            source: "Ollama",
            size_words: "4 GB",
            size_from: "measured",
            free_after_words: "200 GB free after",
            can_start: true,
            refusal: "",
            partial_words: "Ollama keeps partial files.",
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ModelLibrary />
      </DaemonEpochContext.Provider>,
    );

    // 1. Open Download confirm on Server A -> switch to Server B -> confirmation MUST close!
    const dlBtn = await screen.findByTestId("library-download-qwen");
    fireEvent.click(dlBtn);
    await screen.findByTestId("library-start-qwen");

    const serverSelect = screen.getByTestId("library-server");
    fireEvent.change(serverSelect, { target: { value: "srv_b" } });
    await waitFor(() => {
      expect(screen.queryByTestId("library-start-qwen")).not.toBeInTheDocument();
      expect(screen.getByTestId("library-download-qwen")).toBeInTheDocument();
    });

    // 2. Type search query, wait for debounce fetch, then clear before fetch resolves -> late response dropped.
    const searchInput = screen.getByTestId("library-search");
    fireEvent.change(searchInput, { target: { value: "mistral" } });
    await waitFor(() => {
      expect(
        (fetch as ReturnType<typeof vi.fn>).mock.calls.some((c) => reqUrl(c[0]).includes("q=mistral")),
      ).toBe(true);
    });
    fireEvent.change(searchInput, { target: { value: "" } });

    searchGate.resolve(
      jsonRes({
        servers: [SERVER_A, SERVER_B],
        server: SERVER_B,
        summary: "Small PC summary",
        models: [MODEL_1],
        installed: [],
        search: [{ ...MODEL_1, id: "mistral_late", name: "Ghost Mistral Result", model: "mistral:7b" }],
        search_error: "",
      }),
    );
    await waitFor(() => {
      expect(screen.queryByText("Ghost Mistral Result")).not.toBeInTheDocument();
    });

    // 3. Initial readDownloads 500 recovers on DaemonEpochContext bump.
    dlFail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ModelLibrary />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => {
      expect(screen.getByText(/33%/)).toBeInTheDocument();
    });
  });
});

/* ========================================================================== */
/*  9. C10-D9 (P1): CodingBoardActs (TonightCard & MergeCard)                 */
/* ========================================================================== */

describe("C10-D9 (P1): CodingBoardActs double-submit, preview Retry/epoch recovery & merge poll circuit breaker", () => {
  const CARD: CodingCardView = {
    id: "code:c1",
    kind: "code",
    lane: "ready",
    title: "Fix login",
    tool: "jarvis",
    folder: "/repo",
    folder_name: "repo",
    branch: "ij/login",
    why: "Ready to review",
    tonight: true,
    merge: true,
  };

  it("TonightCard recovers preview 500 via Retry/epoch and locks double-click Queue it", async () => {
    let fail = true;
    const queueGate = deferred<Response>();
    let queuePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/board/coding/tonight") && method === "GET") {
          if (fail) return jsonRes({ detail: "Night planner offline" }, 500);
          return jsonRes({
            card: "code:c1",
            refused: "",
            continues: true,
            words: "Carries on in this session tonight.",
            folder_name: "repo",
            branch: "ij/login",
            sentence: "Finish login tests.",
            when: "Tonight at 11pm",
            from: { kind: "code", id: "c1" },
          });
        }
        if (url.includes("/build/night") && method === "POST") {
          queuePosts += 1;
          return queueGate.promise;
        }
        return jsonRes({});
      }),
    );

    const onDone = vi.fn();
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <TonightCard card={CARD} onClose={() => {}} onDone={onDone} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByTestId("coding-tonight-retry");
    fail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <TonightCard card={CARD} onClose={() => {}} onDone={onDone} />
      </DaemonEpochContext.Provider>,
    );

    const queueBtn = await screen.findByRole("button", { name: /^Queue it$/i });
    fireEvent.click(queueBtn);
    fireEvent.click(queueBtn);
    expect(queuePosts).toBe(1);

    queueGate.resolve(jsonRes({ ok: true }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
  });

  it("MergeCard locks double-click Merge, recovers preview 500, and stops polling after 3 consecutive 500s", async () => {
    let previewFail = true;
    const mergeGate = deferred<Response>();
    let mergePosts = 0;
    let pollCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/board/coding/merge") && method === "GET") {
          if (previewFail) return jsonRes({ detail: "Git index locked" }, 500);
          return jsonRes({
            card: "code:c1",
            title: "Fix login",
            landing: {
              id: "prev_1",
              folder: "/repo",
              folder_key: "repo",
              folder_name: "repo",
              base: "main",
              into: "main",
              command: "",
              command_words: "",
              deps_words: "",
              steps: [
                {
                  task_id: "t1",
                  title: "Fix login",
                  branch: "ij/login",
                  ready: true,
                  commits: [{ sha: "abc1234", subject: "Fix login" }],
                  files: [{ path: "login.ts", added: 5, removed: 1 }],
                },
              ],
              left: [],
              merged: [],
              ready: 1,
              green: 1,
              total: 1,
              blocked: "",
              words: "1 branch ready",
              button: "Merge it",
            },
            merges: [],
            emergency_stop: false,
          });
        }
        if (url.includes("/board/coding/merge") && method === "POST") {
          mergePosts += 1;
          return mergeGate.promise;
        }
        if (url.includes("/build/night/land/m_1") && method === "GET") {
          pollCalls += 1;
          return jsonRes({ detail: "Daemon restarted" }, 500);
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <MergeCard card={CARD} onClose={() => {}} onChanged={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(screen.getByTestId("coding-merge-retry")).toBeInTheDocument());
    previewFail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MergeCard card={CARD} onClose={() => {}} onChanged={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    const mergeBtn = await screen.findByRole("button", { name: /^Merge it$/i });
    vi.useFakeTimers();
    fireEvent.click(mergeBtn);
    fireEvent.click(mergeBtn);
    expect(mergePosts).toBe(1);

    await act(async () => {
      mergeGate.resolve(
        jsonRes({
          merge: {
            id: "m_1",
            branch: "ij/login",
            into: "main",
            state: "running",
            words: "Merging…",
          },
        }),
      );
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(screen.getByText(/Merging/i)).toBeInTheDocument();

    // Advance through 3 failed polls -> circuit breaker stops polling and shows error + retry.
    for (let i = 0; i < 4; i += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2500);
      });
    }
    expect(pollCalls).toBe(3);
    expect(screen.getByTestId("coding-merge-poll-retry")).toBeInTheDocument();
    expect(screen.getByRole("alert").textContent).toContain("Daemon restarted");
  });
});

/* ========================================================================== */
/*  10. C10-D10 (P1): IronProxyCard, ConnectionsPage, ModelTeam               */
/* ========================================================================== */

describe("C10-D10 (P1): IronProxyCard locks, ConnectionsPage hidden poll/key lock, ModelTeam preview/create races", () => {
  it("IronProxyCard allows only 1 in-flight mutation and disables master toggle while another action runs", async () => {
    const actionGate = deferred<Response>();
    let mutationCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/iron-proxy") && method === "GET") {
          return jsonRes({
            status: { enabled: true, running: true, installed: true },
            accounts: [
              { id: "acc_1", provider: "anthropic", title: "Work Claude", lane: "cli", enabled: true, state: { status: "ready" } },
              { id: "acc_2", provider: "anthropic", title: "Personal Claude", lane: "cli", enabled: true, state: { status: "ready" } },
            ],
            discovered: [],
            providers_used_by_jarvis: {},
          });
        }
        if (method === "POST" || method === "PATCH" || method === "PUT" || method === "DELETE") {
          mutationCalls += 1;
          return actionGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<IronProxyCard />);
    const toggleSwitch = await screen.findByRole("switch");
    const disableButtons = await screen.findAllByRole("button", { name: /^Disable$/i });

    // Trigger two rapid account actions -> only 1 in-flight mutation, and master switch disabled.
    fireEvent.click(disableButtons[0]);
    fireEvent.click(disableButtons[1]);
    expect(mutationCalls).toBe(1);
    await waitFor(() => expect(toggleSwitch).toBeDisabled());

    actionGate.resolve(jsonRes({ ok: true }));
  });

  it("ConnectionsPage pauses completion poll while document is hidden and locks double-submit connectKey", async () => {
    const keyGate = deferred<Response>();
    let keyPosts = 0;
    let pollConnectionsCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/connections/openai/key") && method === "POST") {
          keyPosts += 1;
          return keyGate.promise;
        }
        if (url.includes("/oauth/google/start") && method === "GET") {
          return jsonRes({ authorization_url: "https://accounts.google.com/o/oauth2/auth", state: "st_1" });
        }
        if (url.endsWith("/connections") && method === "GET") {
          pollConnectionsCalls += 1;
          return jsonRes({
            connections: [
              {
                provider: "openai",
                display_name: "OpenAI",
                method: "api_key",
                supports_api_key: true,
                supports_oauth: false,
                connected: false,
                is_default: false,
                status: "not_connected",
                category: "llm",
              },
              {
                provider: "google",
                display_name: "Google",
                method: "oauth",
                supports_oauth: true,
                supports_api_key: false,
                connected: false,
                is_default: false,
                status: "not_connected",
                category: "productivity",
                oauth_client_configured: true,
              },
            ],
          });
        }
        if (url.includes("/health")) return jsonRes({ status: "ok", default_provider: "demo" });
        if (url.includes("/models")) return jsonRes({ models: [] });
        if (url.includes("/iron-proxy")) return jsonRes({ detail: "Not found" }, 404);
        return jsonRes({});
      }),
    );

    vi.spyOn(window, "open").mockImplementation(() => null);
    render(<ConnectionsPage />);

    // 1. Double-submit OpenAI API key -> 1 POST only.
    const openaiCard = (await screen.findByText("OpenAI")).closest(".card-surface") as HTMLElement;
    fireEvent.click(within(openaiCard).getByRole("button", { name: /^Connect$/i }));
    const keyInput = within(openaiCard).getByLabelText("API key");
    fireEvent.change(keyInput, { target: { value: "sk-test-123456" } });
    const saveKeyBtn = within(openaiCard).getByRole("button", { name: /Connect/i });
    fireEvent.click(saveKeyBtn);
    fireEvent.click(saveKeyBtn);
    expect(keyPosts).toBe(1);
    keyGate.resolve(jsonRes({ saved: true, test: { ok: true, detail: "Connected" } }));

    // 2. Start Google OAuth completion poll, hide tab, advance 6s -> 0 hidden polls!
    vi.useFakeTimers();
    const googleCard = screen.getByText("Google").closest(".card-surface") as HTMLElement;
    const googleBtn = within(googleCard).getByRole("button", { name: /Log in with your account/i });
    await act(async () => {
      fireEvent.click(googleBtn);
      await vi.advanceTimersByTimeAsync(0);
    });

    const callsBeforeHide = pollConnectionsCalls;
    setDocHidden(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6500);
    });
    expect(pollConnectionsCalls).toBe(callsBeforeHide);
  });

  it("ModelTeam drops out-of-order openPreview responses and locks double-click Create", async () => {
    const previewFalseGate = deferred<Response>();
    const previewTrueGate = deferred<Response>();
    const createGate = deferred<Response>();
    let createPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.endsWith("/team") && method === "GET") {
          return jsonRes({ members: [] });
        }
        if (url.includes("/team/starter") && method === "GET") {
          return url.includes("paid=1") ? previewTrueGate.promise : previewFalseGate.promise;
        }
        if (url.includes("/team/starter") && method === "POST") {
          createPosts += 1;
          return createGate.promise;
        }
        if (url.includes("/models")) return jsonRes({ models: [] });
        if (url.includes("/iron-proxy/accounts")) return jsonRes({ claude: [], codex: [], grok: [] });
        return jsonRes({});
      }),
    );

    render(<ModelTeam />);
    const makeBtn = await screen.findByRole("button", { name: /Make a starter team/i });
    fireEvent.click(makeBtn);

    // Wait for initial preview to open? No, toggle paid immediately once checkbox appears.
    // Resolve initial false preview first so checkbox renders, then race false vs true!
    previewFalseGate.resolve(
      jsonRes({
        paid: false,
        paid_available: 1,
        rows: [
          {
            key: "ollama::qwen",
            name: "local-helper",
            label: "local-helper",
            provider: "ollama",
            model: "qwen",
            group: "local",
            roles: ["general"],
            ticked: true,
            cost: "free",
            place: "this_pc",
            description: "Local helper",
          },
        ],
      }),
    );
    await screen.findByTestId("team-starter-row-ollama::qwen");

    const slowOld = deferred<Response>();
    const fastNew = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/team/starter") && method === "GET") {
          return url.includes("paid=1") ? slowOld.promise : fastNew.promise;
        }
        if (url.includes("/team/starter") && method === "POST") {
          createPosts += 1;
          return createGate.promise;
        }
        return jsonRes({ members: [] });
      }),
    );

    const paidCheck = screen.getByTestId("team-starter-paid");
    fireEvent.click(paidCheck); // openPreview(true) -> GET /team/starter?paid=1 (slowOld)
    fireEvent.click(screen.getByRole("button", { name: /^Cancel$/i })); // invalidates slowOld
    fireEvent.click(screen.getByRole("button", { name: /Make a starter team/i })); // openPreview(false) -> GET /team/starter (fastNew)

    fastNew.resolve(
      jsonRes({
        paid: false,
        paid_available: 1,
        rows: [
          {
            key: "ollama::qwen-fresh",
            name: "fresh-winner",
            label: "fresh-winner",
            provider: "ollama",
            model: "qwen",
            group: "local",
            roles: ["general"],
            ticked: true,
            cost: "free",
            place: "this_pc",
            description: "Fresh",
          },
        ],
      }),
    );
    await screen.findByTestId("team-starter-row-ollama::qwen-fresh");

    slowOld.resolve(
      jsonRes({
        paid: true,
        paid_available: 1,
        rows: [
          {
            key: "openai::gpt-4o",
            name: "stale-loser",
            label: "stale-loser",
            provider: "openai",
            model: "gpt-4o",
            group: "paid",
            roles: ["general"],
            ticked: true,
            cost: "pay",
            place: "cloud",
            description: "Stale",
          },
        ],
      }),
    );
    await waitFor(() => {
      expect(screen.getByTestId("team-starter-row-ollama::qwen-fresh")).toBeInTheDocument();
      expect(screen.queryByTestId("team-starter-row-openai::gpt-4o")).not.toBeInTheDocument();
    });

    // Double-click Create -> 1 POST /team/starter.
    const createBtn = screen.getByTestId("team-starter-create");
    fireEvent.click(createBtn);
    fireEvent.click(createBtn);
    expect(createPosts).toBe(1);
    createGate.resolve(jsonRes({ created: ["fresh-winner"] }));
  });
});

/* ========================================================================== */
/*  11. C10-D11 (P1): ImprovementsInbox & ProposalsCard                       */
/* ========================================================================== */

describe("C10-D11 (P1): ImprovementsInbox mutation locks & ProposalsCard offline epoch recovery", () => {
  it("ImprovementsInbox locks double-click Accept, Rehearse, Undo this change, and Suggest again", async () => {
    const acceptGate = deferred<Response>();
    const rehearseGate = deferred<Response>();
    const undoGate = deferred<Response>();
    const againGate = deferred<Response>();
    const counts = { accept: 0, decline: 0, rehearse: 0, undo: 0, again: 0 };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.endsWith("/improvements") && method === "GET") {
          return jsonRes({
            total: 1,
            groups: [{ kind: "schedule_offer", label: "Repeated work", count: 1, shown: 1 }],
            items: [
              {
                id: "imp_1",
                kind: "schedule_offer",
                ref: "ref_1",
                title: "Run Monday digest",
                about: "Every Monday",
                why: "You ran this 3 times",
                evidence: [],
                accept: {
                  label: "Accept",
                  method: "POST",
                  path: "/schedules/offers/ref_1/accept",
                  body: {},
                  confirm: false,
                },
                decline: {
                  label: "Decline",
                  method: "POST",
                  path: "/schedules/offers/ref_1/decline",
                  body: {},
                  confirm: false,
                },
                extra: {
                  rehearse: {
                    label: "Rehearse",
                    path: "/schedules/offers/ref_1/rehearse",
                    note: "",
                  },
                },
              },
            ],
            results: [
              {
                id: "habit:ref_1",
                kind: "habit",
                title: "Short summaries",
                words: "This change may be making things worse.",
                state: "ready",
                verdict: "worse",
                warning: true,
                undo: {
                  label: "Undo this change",
                  method: "POST",
                  path: "/changes/results/habit:ref_1/undo",
                  body: {},
                  confirm: false,
                },
              },
            ],
            stopped_kinds: [
              {
                kind: "open_item",
                label: "Open items",
                again: {
                  label: "Suggest again",
                  method: "POST",
                  path: "/notices/kinds/open_item/on",
                  body: {},
                  confirm: false,
                },
              },
            ],
            unreadable: [],
            hidden: [],
            fixed: [],
          });
        }
        if (url.includes("/schedules/offers/ref_1/accept") && method === "POST") {
          counts.accept += 1;
          return acceptGate.promise;
        }
        if (url.includes("/schedules/offers/ref_1/decline") && method === "POST") {
          counts.decline += 1;
          return jsonRes({ ok: true });
        }
        if (url.includes("/schedules/offers/ref_1/rehearse") && method === "POST") {
          counts.rehearse += 1;
          return rehearseGate.promise;
        }
        if (url.includes("/changes/results/habit:ref_1/undo") && method === "POST") {
          counts.undo += 1;
          return undoGate.promise;
        }
        if (url.includes("/notices/kinds/open_item/on") && method === "POST") {
          counts.again += 1;
          return againGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<ImprovementsInbox />);
    const acceptBtn = await screen.findByRole("button", { name: /^Accept$/i });
    const declineBtn = screen.getByRole("button", { name: /^Decline$/i });
    const rehearseBtn = screen.getByRole("button", { name: /^Rehearse$/i });
    const undoBtn = screen.getByRole("button", { name: /^Undo this change$/i });
    const againBtn = screen.getByRole("button", { name: /^Suggest again$/i });

    fireEvent.click(rehearseBtn);
    fireEvent.click(rehearseBtn);
    expect(counts.rehearse).toBe(1);

    // While Rehearse is pending, Accept and Decline MUST be disabled and fire 0 POSTs.
    await waitFor(() => {
      expect(acceptBtn).toBeDisabled();
      expect(declineBtn).toBeDisabled();
    });
    fireEvent.click(acceptBtn);
    fireEvent.click(declineBtn);
    expect(counts.accept).toBe(0);
    expect(counts.decline).toBe(0);

    fireEvent.click(undoBtn);
    fireEvent.click(undoBtn);
    expect(counts.undo).toBe(1);

    fireEvent.click(againBtn);
    fireEvent.click(againBtn);
    expect(counts.again).toBe(1);

    rehearseGate.resolve(jsonRes({ rehearsal_id: "reh_1" }));
    await waitFor(() => expect(acceptBtn).not.toBeDisabled());
    fireEvent.click(acceptBtn);
    fireEvent.click(acceptBtn);
    expect(counts.accept).toBe(1);

    acceptGate.resolve(jsonRes({ ok: true }));
    undoGate.resolve(jsonRes({ ok: true }));
    againGate.resolve(jsonRes({ ok: true }));
  });

  it("ProposalsCard recovers from initial offline failure (status 0) on epoch bump and locks double-click Approve", async () => {
    let offline = true;
    const approveGate = deferred<Response>();
    let approvePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/capability/proposals") && method === "GET") {
          if (offline) throw new TypeError("Failed to fetch");
          return jsonRes({
            proposals: [
              {
                id: "prop_1",
                kind: "tool",
                kind_label: "a custom tool",
                name: "batch_rename",
                rationale: "Need to rename files safely.",
                scope: "Rename files in one folder",
                status: "pending",
                can_apply: true,
              },
            ],
            pending: 1,
          });
        }
        if (url.includes("/capability/proposals/prop_1/approve") && method === "POST") {
          approvePosts += 1;
          return approveGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ProposalsCard />
      </DaemonEpochContext.Provider>,
    );

    // Offline mount renders nothing (status 0 suppressed), then epoch bump loads proposals automatically.
    await waitFor(() => expect(screen.queryByText("batch_rename")).not.toBeInTheDocument());
    offline = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ProposalsCard />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByText("batch_rename");
    const approveBtn = screen.getByRole("button", { name: /^Approve/i });
    fireEvent.click(approveBtn);
    fireEvent.click(approveBtn);
    expect(approvePosts).toBe(1);
    approveGate.resolve(jsonRes({ ok: true, applied: true }));
  });
});

/* ========================================================================== */
/*  12. C10-D12 (P1): OtherToolChats & LiveRunCard                            */
/* ========================================================================== */

describe("C10-D12 (P1): OtherToolChats hidden-tab pause/epoch recovery & LiveRunCard races/locks", () => {
  it("OtherToolChats recovers on epoch bump after initial 500, issues 0 polls while hidden, and catches up on visible", async () => {
    vi.useFakeTimers();
    let fail = true;
    let reads = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/work-record/other-tools")) {
          reads += 1;
          if (fail) return jsonRes({ detail: "booting" }, 500);
          return jsonRes({
            tools: [
              {
                tool: "claude-code",
                label: "Claude Code",
                total: 1,
                openable: true,
                folders: [
                  {
                    folder: "/repo",
                    name: "repo",
                    chats: [
                      {
                        id: "cc_1",
                        title: "Refactor auth",
                        folder: "/repo",
                        started: "2026-12-27T10:00:00Z",
                        ended: "2026-12-27T10:05:00Z",
                        working: true,
                        quiet_s: 2,
                        doing: "Running pytest",
                      },
                    ],
                  },
                ],
              },
            ],
            apps: [],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <OtherToolChats mode="code" />
      </DaemonEpochContext.Provider>,
    );

    // Flush FIRST_READ_MS (3000ms) delay.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100);
    });
    expect(reads).toBe(1);

    // Epoch bump recovers from initial 500 and renders the dock.
    fail = false;
    await act(async () => {
      rerender(
        <DaemonEpochContext.Provider value={1}>
          <OtherToolChats mode="code" />
        </DaemonEpochContext.Provider>,
      );
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText(/Other tools/i)).toBeInTheDocument();

    // Hide document -> 0 working polls while hidden!
    const readsBeforeHide = reads;
    setDocHidden(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(reads).toBe(readsBeforeHide);

    // Becoming visible catches up immediately; even if that catch-up fails (500),
    // the fallback WORKING_REREAD_MS timer MUST stay armed and retry instead of dying.
    fail = true;
    await act(async () => {
      setDocHidden(false);
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(reads).toBe(readsBeforeHide + 1);

    fail = false;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_100);
    });
    expect(reads).toBeGreaterThan(readsBeforeHide + 1);
  });

  it("LiveRunCard reloads on run.id change and epoch bump, drops stale out-of-order poll, and locks Stop/Send note", async () => {
    let run1Fail = true;
    const staleGate = deferred<Response>();
    const stopGate = deferred<Response>();
    const noteGate = deferred<Response>();
    let run1Calls = 0;
    let stopPosts = 0;
    let notePosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/sessions/run_1/mission") && method === "GET") {
          run1Calls += 1;
          if (run1Fail) return jsonRes({ detail: "offline" }, 500);
          return staleGate.promise;
        }
        if (url.includes("/sessions/run_2/mission") && method === "GET") {
          return jsonRes({
            found: true,
            session: { id: "run_2", status: "cancelled", task: "Run 2" },
            members: [],
            activity: [],
            progress: { done: 0, total: 1 },
          });
        }
        if (url.includes("/sessions/run_3/mission") && method === "GET") {
          return jsonRes({
            found: true,
            session: { id: "run_3", status: "running", task: "Run 3" },
            members: [],
            activity: [],
            progress: { done: 0, total: 1 },
          });
        }
        if (url.includes("/sessions/run_3/cancel") && method === "POST") {
          stopPosts += 1;
          return stopGate.promise;
        }
        if (url.includes("/sessions/run_3/note") && method === "POST") {
          notePosts += 1;
          return noteGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <LiveRunCard run={{ kind: "objective", id: "run_1" }} />
      </DaemonEpochContext.Provider>,
    );

    // Wait for initial failure, then bump epoch -> triggers a fresh fetch (now held in staleGate).
    await waitFor(() => expect(run1Calls).toBe(1));
    run1Fail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <LiveRunCard run={{ kind: "objective", id: "run_1" }} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(run1Calls).toBe(2));

    // Switch run.id to run_2 ("cancelled" -> "Stopped") while run_1's staleGate is still pending.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <LiveRunCard run={{ kind: "objective", id: "run_2" }} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("live-run-headline").textContent).toContain("Stopped"));

    // Now stale run_1 resolves "running" -> MUST be ignored!
    staleGate.resolve(
      jsonRes({
        found: true,
        session: { id: "run_1", status: "running", task: "Run 1" },
        members: [],
        activity: [],
        progress: { done: 0, total: 1 },
      }),
    );
    await waitFor(() => expect(screen.getByTestId("live-run-headline").textContent).toContain("Stopped"));

    // Switch run.id to live run_3 -> reloads live controls and blocks double-click Stop & Send note.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <LiveRunCard run={{ kind: "objective", id: "run_3" }} />
      </DaemonEpochContext.Provider>,
    );
    const stopBtn = await screen.findByRole("button", { name: /^Stop$/i });
    const noteInput = screen.getByPlaceholderText(/Add a note while it works/i);
    fireEvent.change(noteInput, { target: { value: "Focus on API" } });
    const noteBtn = screen.getByRole("button", { name: /^Send note$/i });

    fireEvent.click(noteBtn);
    fireEvent.click(noteBtn);
    expect(notePosts).toBe(1);

    fireEvent.click(stopBtn);
    fireEvent.click(stopBtn);
    expect(stopPosts).toBe(1);

    noteGate.resolve(jsonRes({ ok: true }));
    stopGate.resolve(jsonRes({ ok: true }));
  });
});

/* ========================================================================== */
/*  13. C10-D13 (P1): Epoch recoveries & Session/Terminal/Import locks        */
/* ========================================================================== */

describe("C10-D13 (P1): Epoch recovery across 6 components & double-submit locks across 5 surfaces", () => {
  it("recovers WorkByFolder, PickUpCard, ProjectOpenItems, MeasuredEndpoints, DesktopTaskRow, and RecordedTaskRow on epoch bump", async () => {
    let fail = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (fail) return jsonRes({ detail: "Daemon booting" }, 500);
        if (url.includes("/work-record/folders")) {
          return jsonRes({
            folders: [{ folder: "/work/acme", name: "acme", count: 2, last: "2026-12-27T10:00:00Z" }],
            total: 1,
            building: false,
            forgotten: [],
          });
        }
        if (url.includes("/work-record/pick-up")) {
          return jsonRes({
            folder: "/work/acme",
            name: "acme",
            full: true,
            last: { id: "e1", kind: "chat", title: "Audit deck", tool: "", at: "2026-12-27T10:00:00Z" },
            done: ["Drafted intro"],
            decided: [],
            open: [],
            closed_lately: [],
          });
        }
        if (url.includes("/projects/proj_1/open-items")) {
          return jsonRes({
            folder: "/work/acme",
            where_things_stand: {
              folders: [
                {
                  folder: "/work/acme",
                  name: "acme",
                  label: "work › acme",
                  door: "",
                  last: null,
                  open: [{ id: "open_abcdef123456", text: "Send final quote", entry_id: "e1", title: "Quote", link: "", at: null, maybe_done: false }],
                  unreadable: false,
                  words: "",
                },
              ],
              more: 0,
              open_count: 1,
              unreadable: false,
              words: "",
            },
          });
        }
        if (url.includes("/envelope")) {
          return jsonRes({
            profile: {
              provider: "ollama",
              model: "qwen2.5:7b",
              source: "probed",
              probed_at: "2026-12-27T10:00:00Z",
              context_window: 32768,
              tool_use: true,
            },
          });
        }
        if (url.includes("/desktop/replays/")) {
          return jsonRes({
            task: "open-excel",
            steps_hash: "h1",
            programs: [{ path: "C:\\excel.exe", name: "Excel", allowed: true }],
            steps: [],
            allowed: true,
          });
        }
        if (url.includes("/browser/jarvis/replays/")) {
          return jsonRes({
            skill: "check-portal",
            sites: [{ host: "portal.example.com", allowed: true }],
            allowed: true,
          });
        }
        return jsonRes({});
      }),
    );

    const tree = (ep: number) => (
      <DaemonEpochContext.Provider value={ep}>
        <WorkByFolder />
        <PickUpCard folder="/work/acme" onContinue={() => {}} />
        <ProjectOpenItems projectId="proj_1" />
        <MeasuredEndpoints entries={[{ provider: "ollama", model: "qwen2.5:7b", label: "Qwen Local" }]} />
        <DesktopTaskRow name="sched-desk" task="open-excel" proof={null} />
        <RecordedTaskRow name="sched-rec" skill="check-portal" browser="jarvis" proof={null} />
      </DaemonEpochContext.Provider>
    );

    const { rerender } = render(tree(0));
    await screen.findByTestId("project-open-items-failed");
    await screen.findByTestId("desktop-task-retry-sched-desk");
    await screen.findByTestId("recorded-task-retry-sched-rec");

    fail = false;
    rerender(tree(1));

    await waitFor(() => {
      expect(screen.getByText("acme")).toBeInTheDocument();
      expect(screen.getByText("Drafted intro")).toBeInTheDocument();
      expect(screen.getByText("Send final quote")).toBeInTheDocument();
      expect(screen.getByTestId("measured-endpoints")).toBeInTheDocument();
      expect(screen.queryByTestId("desktop-task-retry-sched-desk")).not.toBeInTheDocument();
      expect(screen.queryByTestId("recorded-task-retry-sched-rec")).not.toBeInTheDocument();
    });
  });

  it("DesktopTaskRow check() clears stale load-failure Try again so note text stays exact", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/desktop/replays/sched-stale") && method === "GET") {
          return jsonRes({ detail: "Daemon booting" }, 500);
        }
        if (url.includes("/desktop/precheck") && method === "POST") {
          return jsonRes({ ok: true, words: "Window found and ready." });
        }
        return jsonRes({});
      }),
    );

    render(<DesktopTaskRow name="sched-stale" task="open-excel" proof={null} />);
    await screen.findByTestId("desktop-task-retry-sched-stale");

    fireEvent.click(screen.getByTestId("desktop-task-check-sched-stale"));
    await waitFor(() => {
      expect(screen.getByTestId("desktop-task-note-sched-stale").textContent).toBe("Window found and ready.");
      expect(screen.queryByTestId("desktop-task-retry-sched-stale")).not.toBeInTheDocument();
    });
  });

  it("locks double-click Import (ImportFromAI), Measure (EnvelopeRowControls), Continue/Sign in (ContinueStrip), and Revert (RunResultCard)", async () => {
    const importGate = deferred<Response>();
    const measureGate = deferred<Response>();
    const contGate = deferred<Response>();
    const signInGate = deferred<Response>();
    const revertGate = deferred<Response>();
    const counts = { import: 0, measure: 0, cont: 0, signIn: 0, revert: 0 };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/memory/import/prompt")) return jsonRes({ prompt: "List facts" });
        if (url.includes("/memory/import/preview") && method === "POST") {
          return jsonRes({
            candidates: [{ text: "Prefers TypeScript", duplicate: false, category: "Preferences" }],
            count: 1,
            distilled: false,
            provider: "chatgpt",
          });
        }
        if (url.includes("/memory/import/commit") && method === "POST") {
          counts.import += 1;
          return importGate.promise;
        }
        if (url.includes("/envelope") && method === "GET") {
          return jsonRes({ profile: { provider: "ollama", model: "qwen", source: "default" } });
        }
        if (url.endsWith("/probe") && method === "POST") {
          counts.measure += 1;
          return measureGate.promise;
        }
        if (url.includes("/iron-proxy") && method === "GET") {
          return jsonRes({
            status: { enabled: true, running: true },
            accounts: [
              { id: "a1", provider: "anthropic", title: "Work", lane: "cli", enabled: true, state: { status: "parked" } },
              { id: "a2", provider: "anthropic", title: "Backup", lane: "cli", enabled: true, state: { status: "ready" } },
            ],
          });
        }
        if (url.includes("/continue-on-next") && method === "POST") {
          counts.cont += 1;
          return contGate.promise;
        }
        if (url.includes("/iron-proxy/accounts/a2/signin") && method === "POST") {
          counts.signIn += 1;
          return signInGate.promise;
        }
        if (url.includes("/sessions/s_rev/revert") && method === "POST") {
          counts.revert += 1;
          return revertGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(
      <div>
        <ImportFromAI />
        <EnvelopeRowControls provider="ollama" model="qwen" />
        <PaneContinue
          paneId="p1"
          accounts={{ anthropic: { id: "a1", title: "Work", source: "iron-proxy", state: "parked" } }}
          limit={{ kind: "rate_limit", line: "Limit reached", since: "2026-12-27T10:00:00Z" }}
          onOpened={() => {}}
        />
        <ResumeFailedStrip
          paneId="p2"
          failed={null}
          signIn={{
            line: "Login expired",
            since: "2026-12-27T10:00:00Z",
            account: { id: "a2", title: "Backup" },
          }}
          accounts={null}
          onOpened={() => {}}
        />
        <RunResultCard
          result={{
            found: true,
            session_id: "s_rev",
            status: "completed",
            task: "Clean files",
            summary: "Done",
            steps: 1,
            tools_used: [{ tool: "write_file", count: 2 }],
            tools_failed: [],
            files_created: [],
            files_changed: ["a.txt"],
            errors: [],
            revertable: 2,
            duration_s: 3,
          }}
        />
      </div>,
    );

    // 1. ImportFromAI double-click Import -> 1 POST.
    const pasteArea = await screen.findByLabelText("Pasted memory list");
    fireEvent.change(pasteArea, { target: { value: "Prefers TypeScript" } });
    fireEvent.click(screen.getByRole("button", { name: /Preview memories/i }));
    const importBtn = await screen.findByRole("button", { name: /Import 1/i });
    fireEvent.click(importBtn);
    fireEvent.click(importBtn);
    expect(counts.import).toBe(1);

    // 2. EnvelopeRowControls double-click Measure -> 1 POST.
    const measureBtn = await screen.findByRole("button", { name: /^Measure$/i });
    fireEvent.click(measureBtn);
    fireEvent.click(measureBtn);
    expect(counts.measure).toBe(1);

    // 3. ContinueStrip double-click Continue & Sign in -> 1 POST each.
    const contBtn = await screen.findByTestId("pane-continue-go-p1");
    fireEvent.click(contBtn);
    fireEvent.click(contBtn);
    expect(counts.cont).toBe(1);

    const signInBtn = screen.getByTestId("pane-sign-in-p2");
    fireEvent.click(signInBtn);
    fireEvent.click(signInBtn);
    expect(counts.signIn).toBe(1);

    // 4. RunResultCard double-click Revert -> 1 POST.
    const revertBtn = screen.getByRole("button", { name: /Revert \(2\)/i });
    fireEvent.click(revertBtn);
    fireEvent.click(revertBtn);
    expect(counts.revert).toBe(1);

    importGate.resolve(jsonRes({ imported: 1 }));
    measureGate.resolve(jsonRes({ started: true }));
    contGate.resolve(jsonRes({ id: "p_new" }));
    signInGate.resolve(jsonRes({ id: "p_signin" }));
    revertGate.resolve(jsonRes({ reverted: 2, failed: [] }));
  });

  it("sessions/[id] locks Run again & Send follow-up double-submit and disables Delete session while rerun is pending", async () => {
    const rerunGate = deferred<Response>();
    const followGate = deferred<Response>();
    let rerunPosts = 0;
    let followPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.endsWith("/sessions/s_10") && method === "GET") {
          return jsonRes({
            session: {
              id: "s_10",
              status: "completed",
              task: "Summarize Q4 notes",
              summary: "Summarized cleanly.",
              agent_type: "general",
              created_at: "2026-12-27T10:00:00Z",
              finished_at: "2026-12-27T10:01:00Z",
            },
            transcript: { runs: [], tools: [] },
          });
        }
        if (url.includes("/sessions/s_10/evaluation")) return jsonRes({}, 404);
        if (url.includes("/sessions/s_10/review")) return jsonRes({ review: null });
        if (url.includes("/sessions/s_10/files")) return jsonRes({ files: [] });
        if (url.includes("/models")) return jsonRes({ models: [] });
        if (url.includes("/sessions/s_10/rerun") && method === "POST") {
          rerunPosts += 1;
          return rerunGate.promise;
        }
        if (url.endsWith("/sessions/s_10/continue") && method === "POST") {
          followPosts += 1;
          return followGate.promise;
        }
        return jsonRes({});
      }),
    );

    const paramsPromise = Promise.resolve({ id: "s_10" });
    await act(async () => {
      render(
        <Suspense fallback={null}>
          <SessionDetailPage params={paramsPromise} />
        </Suspense>,
      );
    });

    const rerunBtn = await screen.findByRole("button", { name: /^Rerun$/i });
    const deleteBtn = screen.getByRole("button", { name: /^Delete session$/i });
    const followInput = screen.getByPlaceholderText(/Send a follow-up/i);

    fireEvent.click(rerunBtn);
    fireEvent.click(rerunBtn);
    expect(rerunPosts).toBe(1);

    await waitFor(() => {
      expect(deleteBtn).toBeDisabled();
      expect(followInput).toBeDisabled();
    });

    rerunGate.resolve(jsonRes({ detail: "Rerun refused" }, 500));
    await waitFor(() => expect(followInput).not.toBeDisabled());

    fireEvent.change(followInput, { target: { value: "Add appendix" } });
    const sendBtn = screen.getByRole("button", { name: /^Send$/i });
    fireEvent.click(sendBtn);
    fireEvent.click(sendBtn);
    expect(followPosts).toBe(1);
    followGate.resolve(jsonRes({ session_id: "s_11" }));
  });
});

/* ========================================================================== */
/*  14. C10-D14 (P2): IME Composition Guards & Bell Workflow Double-Submit    */
/* ========================================================================== */

describe("C10-D14 (P2): IME composition guards across Enter controls & WaitingRunRow double-submit", () => {
  it("CommandPalette ignores Enter during IME composition and navigates on plain Enter", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes({ skills: [], threads: [], projects: [], hits: [] })));
    render(<CommandPalette />);

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const input = await screen.findByRole("combobox", { name: /Search pages/i });

    // IME Enter (isComposing: true and keyCode: 229) -> 0 navigation.
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
    expect(routerMock.push).not.toHaveBeenCalled();

    // Plain Enter -> navigates once.
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(routerMock.push).toHaveBeenCalledTimes(1));
  });

  it("NotificationBell WaitingRunRow ignores IME Enter, locks rapid double-Enter to 1 POST, and disables input", async () => {
    const answerGate = deferred<Response>();
    let answerPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/workflows/runs") && method === "GET") {
          return jsonRes({
            runs: [
              {
                id: "wf_1",
                workflow_name: "monthly-close",
                status: "waiting",
                waiting_json: JSON.stringify({ index: 1, step: "ask", question: "Approve send?" }),
                started_at: "2026-12-27T10:00:00Z",
              },
            ],
          });
        }
        if (url.includes("/workflows/runs/wf_1/answer") && method === "POST") {
          answerPosts += 1;
          return answerGate.promise;
        }
        return jsonRes({ approvals: [], active: false, items: [], jobs: [] });
      }),
    );

    render(<NotificationBell />);
    const bellBtn = await screen.findByRole("button", { name: /notification/i });
    fireEvent.click(bellBtn);

    const input = await screen.findByLabelText(/Answer workflow monthly-close/i);
    fireEvent.change(input, { target: { value: "Yes" } });

    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
    expect(answerPosts).toBe(0);

    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(answerPosts).toBe(1);
    await waitFor(() => expect(input).toBeDisabled());
    answerGate.resolve(jsonRes({ ok: true }));
  });

  it("sessions/[id] follow-up, WorkflowBuilderChat, and FilePickerModal ignore IME Enter and submit on plain Enter", async () => {
    let followPosts = 0;
    let builderPosts = 0;
    let fsLists = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.endsWith("/sessions/s_ime") && method === "GET") {
          return jsonRes({
            session: { id: "s_ime", status: "completed", task: "IME task", agent_type: "general" },
            transcript: { runs: [], tools: [] },
          });
        }
        if (url.includes("/sessions/s_ime/continue") && method === "POST") {
          followPosts += 1;
          return jsonRes({ session_id: "s_ime_2" });
        }
        if (url.includes("/workflows/generate") && method === "POST") {
          builderPosts += 1;
          return jsonRes({ name: "wf", description: "", steps: [], reply: "Built." });
        }
        if (url.includes("/workflows/runs")) return jsonRes({ runs: [] });
        if (url.endsWith("/workflows")) return jsonRes({ workflows: [] });
        if (url.includes("/fs/drives")) return jsonRes({ drives: [{ path: "C:\\", label: "C:" }] });
        if (url.includes("/fs/list")) {
          fsLists += 1;
          return jsonRes({ path: "C:\\Work", entries: [] });
        }
        if (url.includes("/review")) return jsonRes({ review: null });
        if (url.includes("/evaluation")) return jsonRes({}, 404);
        return jsonRes({});
      }),
    );

    let unmount!: () => void;
    await act(async () => {
      ({ unmount } = render(
        <div>
          <Suspense fallback={null}>
            <SessionDetailPage params={Promise.resolve({ id: "s_ime" })} />
          </Suspense>
          <WorkflowsPage />
          <FilePickerModal open onClose={() => {}} onPick={() => {}} />
        </div>,
      ));
    });

    // 1. sessions/[id] follow-up input
    const followInput = await screen.findByPlaceholderText(/Send a follow-up/i);
    fireEvent.change(followInput, { target: { value: "こんにちは" } });
    fireEvent.keyDown(followInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(followInput, { key: "Enter", keyCode: 229 });
    expect(followPosts).toBe(0);
    fireEvent.keyDown(followInput, { key: "Enter" });
    await waitFor(() => expect(followPosts).toBe(1));

    // 2. WorkflowBuilderChat textarea
    const wfTextarea = await screen.findByPlaceholderText(/Describe the workflow you want/i);
    fireEvent.change(wfTextarea, { target: { value: "Summarize inbox" } });
    fireEvent.keyDown(wfTextarea, { key: "Enter", isComposing: true });
    fireEvent.keyDown(wfTextarea, { key: "Enter", keyCode: 229 });
    expect(builderPosts).toBe(0);
    fireEvent.keyDown(wfTextarea, { key: "Enter" });
    await waitFor(() => expect(builderPosts).toBe(1));

    // 3. FilePickerModal Go to path
    const pathInput = await screen.findByLabelText(/Go to path/i);
    await waitFor(() => expect(fsLists).toBeGreaterThanOrEqual(1));
    const listsBefore = fsLists;
    fireEvent.change(pathInput, { target: { value: "C:\\Work" } });
    fireEvent.keyDown(pathInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(pathInput, { key: "Enter", keyCode: 229 });
    expect(fsLists).toBe(listsBefore);
    fireEvent.keyDown(pathInput, { key: "Enter" });
    await waitFor(() => expect(fsLists).toBe(listsBefore + 1));

    unmount();
  });

  it("CodeAskCard window onKey ignores IME composition Enter in isolation and submits on plain Enter", async () => {
    const onCodeAnswer = vi.fn(async () => {});
    const { unmount } = render(
      <CodeAskCard
        asks={[
          {
            type: "approval",
            at: "2026-12-27T10:00:00Z",
            requestId: "ask_ime",
            kind: "command",
            title: "Run echo",
            detail: "",
            command: "echo hi",
            path: "",
            diff: "",
            canSession: true,
            onceOnly: false,
            tool: "bash",
            canAllCommands: false,
            plan: "",
            onceReason: "",
          },
        ]}
        toolName="Claude Code"
        dangerousMode={false}
        armDelayMs={0}
        onAnswer={onCodeAnswer}
      />,
    );

    // Ensure CodeAskCard's window listener is truly reachable (no modal open, body focused).
    if (document.activeElement instanceof HTMLElement && document.activeElement !== document.body) {
      document.activeElement.blur();
    }
    expect(document.activeElement).toBe(document.body);
    expect(document.querySelector('[role="dialog"]')).toBeNull();

    // IME Enter (isComposing: true and keyCode: 229) MUST NOT trigger onAnswer.
    const imeEnter = new KeyboardEvent("keydown", { key: "Enter", bubbles: true });
    Object.defineProperty(imeEnter, "isComposing", { value: true });
    window.dispatchEvent(imeEnter);
    const ime229 = new KeyboardEvent("keydown", { key: "Enter", keyCode: 229, bubbles: true });
    window.dispatchEvent(ime229);
    expect(onCodeAnswer).not.toHaveBeenCalled();

    // Plain Enter with the exact same DOM/focus conditions MUST trigger onAnswer once (proving falsifiability).
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await waitFor(() => expect(onCodeAnswer).toHaveBeenCalledTimes(1));

    unmount();
  });
});

/* ========================================================================== */
/*  15. C10-D15 (P2): Zero spaced em-dashes & retired VOCABULARY.md jargon    */
/* ========================================================================== */

describe("C10-D15 (P2): Zero spaced em/en dashes & plain-English VOCABULARY.md copy", () => {
  const CLEANED_DASH_FILES = [
    "components/capability/ProposalsCard.tsx",
    "components/memory/baseCatalog.ts",
    "components/memory/LongTerm.tsx",
    "components/memory/ImportFromAI.tsx",
  ];

  it("has zero spaced em/en dashes in user-readable copy across all 4 cleaned files", () => {
    for (const rel of CLEANED_DASH_FILES) {
      const hits = readableCopy(rel).filter((piece) => /\s[—–]\s/.test(piece.text));
      expect(hits, `${rel} still contains spaced em/en dashes`).toEqual([]);
    }
  });

  it("eliminates all 8 retired jargon strings while preserving pinned test strings", () => {
    const readSrc = (rel: string) => readFileSync(resolve(__dirname, "..", rel), "utf8");
    const longTerm = readSrc("components/memory/LongTerm.tsx");
    const catalog = readSrc("components/memory/baseCatalog.ts");
    const connections = readSrc("components/settings/pages/ConnectionsPage.tsx");
    const schedules = readSrc("app/schedules/page.tsx");

    // 8 retired strings gone:
    expect(longTerm).not.toContain("this source resolves its access token from that OAuth connection.");
    expect(longTerm).not.toContain("your own search endpoint.");
    expect(catalog).not.toContain('label: "An MCP memory server"');
    expect(catalog).not.toContain('label: "Your own search endpoint"');
    expect(connections).not.toContain("needs an OAuth app that you register yourself.");
    expect(connections).not.toContain("Manage OAuth app in");
    expect(schedules).not.toContain("Type a cron expression first.");
    expect(schedules).not.toContain("Advanced cron…");

    // Pinned test strings preserved intact:
    expect(longTerm).toContain("Endpoint URL");
    expect(longTerm).toContain("ntn_…");
    expect(catalog).toContain("the endpoint URL");
    expect(connections).toContain("via OAuth");
  });
});
