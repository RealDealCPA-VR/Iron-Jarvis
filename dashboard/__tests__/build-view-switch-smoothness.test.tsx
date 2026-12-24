/**
 * Build view-switching smoothness regressions:
 *  - Code <-> Terminal keeps BOTH BuildCodeView and TerminalPane/PaneChat
 *    mounted via CSS visibility + inert (zero unmount/remount state loss).
 *  - noteCodeSession syncs the active session so Code -> Terminal -> Code
 *    returns to the same open session and URL (?view=code&code=<id>).
 *  - TerminalPane receives parked={true} when in Code view OR in Chat view,
 *    and unparks + focuses synchronously when flipping Chat -> Terminal.
 *  - Open in terminal with a returned `pane` row adds, focuses, and switches
 *    to Terminal synchronously without an extra GET /terminals round-trip.
 */

import React, { useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    responses: {} as Record<string, unknown>,
    getCalls: [] as string[],
    codeMounts: 0,
    codeUnmounts: 0,
    chatMounts: {} as Record<string, number>,
    chatUnmounts: {} as Record<string, number>,
    termProps: {} as Record<string, { focused: boolean; parked: boolean; hasOnOutput: boolean }>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  get: (path: string) => {
    H.getCalls.push(path);
    const r = H.responses[path];
    if (r === undefined) return Promise.reject(new H.FakeApiError(`unmocked GET ${path}`, 404));
    return Promise.resolve(r);
  },
  post: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("next/dynamic", () => ({
  default: () =>
    function DynamicStub(props: Record<string, unknown>) {
      if (typeof props.onOpenedTerminal === "function") {
        const onSessionChange = props.onSessionChange as ((id: string | null) => void) | undefined;
        const onOpenedTerminal = props.onOpenedTerminal as (id: string, pane?: unknown) => void;
        const [draft, setDraft] = useState("");
        const [openSid, setOpenSid] = useState<string | null>((props.initialSession as string | null) ?? null);
        useEffect(() => {
          H.codeMounts += 1;
          return () => {
            H.codeUnmounts += 1;
          };
        }, []);
        return (
          <div
            data-testid="stub-code-view"
            data-active={String(props.active)}
            data-initial={String(props.initialSession ?? "")}
            data-open={String(openSid ?? "")}
          >
            <input
              data-testid="stub-code-draft"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
            />
            <button
              type="button"
              data-testid="stub-open-session-s42"
              onClick={() => {
                setOpenSid("s42");
                onSessionChange?.("s42");
              }}
            >
              open s42
            </button>
            <button
              type="button"
              data-testid="stub-open-terminal-with-pane"
              onClick={() =>
                onOpenedTerminal("t9", {
                  id: "t9",
                  cwd: "C:\\work\\shop",
                  shell: "pwsh",
                  argv: [],
                  cols: 120,
                  rows: 30,
                  alive: true,
                  exit_code: null,
                  created_at: "2026-10-20T00:00:00Z",
                })
              }
            >
              open with pane
            </button>
          </div>
        );
      }
      if (typeof props.paneId === "string") {
        const pid = props.paneId;
        useEffect(() => {
          H.chatMounts[pid] = (H.chatMounts[pid] ?? 0) + 1;
          return () => {
            H.chatUnmounts[pid] = (H.chatUnmounts[pid] ?? 0) + 1;
          };
        }, [pid]);
        return <div data-testid={`pane-chat-${pid}`} />;
      }
      const info = props.info as { id: string; shell: string };
      H.termProps[info.id] = {
        focused: Boolean(props.focused),
        parked: Boolean(props.parked),
        hasOnOutput: typeof props.onOutput === "function",
      };
      return (
        <div
          data-testid={`terminal-pane-${info.id}`}
          data-parked={String(Boolean(props.parked))}
          data-focused={String(Boolean(props.focused))}
        >
          {info.shell}
        </div>
      );
    },
}));

vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({ center, actions }: { center?: React.ReactNode; actions?: React.ReactNode }) => (
    <div>
      <div data-testid="page-header-center">{center}</div>
      <div data-testid="page-header-actions">{actions}</div>
    </div>
  ),
}));
vi.mock("@/components/ui", () => ({
  Card: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  OfflineHint: () => <div />,
  Spinner: ({ label }: { label?: string }) => <div>{label}</div>,
  ConfirmButton: ({ label }: { label: string }) => <button type="button">{label}</button>,
  Empty: ({ title }: { title?: React.ReactNode }) => <div>{title}</div>,
}));
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => <div /> }));
vi.mock("@/components/terminal/FilesPanel", () => ({ FilesPanel: () => <div /> }));

import TerminalsPage from "@/app/terminals/page";
import { resetBuildViewMemory } from "@/lib/buildApp";

const term = (id: string, cwd: string) => ({
  id,
  cwd,
  shell: "pwsh",
  argv: [],
  cols: 120,
  rows: 30,
  alive: true,
  exit_code: null,
  created_at: "2026-10-20T00:00:00Z",
});

beforeEach(() => {
  localStorage.clear();
  resetBuildViewMemory();
  H.getCalls = [];
  H.codeMounts = 0;
  H.codeUnmounts = 0;
  H.chatMounts = {};
  H.chatUnmounts = {};
  H.termProps = {};
  H.responses = {
    "/terminals": { terminals: [term("t1", "C:\\proj\\alpha"), term("t2", "C:\\proj\\beta")] },
    "/terminals/shells": { shells: [{ name: "pwsh", argv: ["pwsh"] }], default: "pwsh" },
    "/models": { models: [] },
    "/terminals/ai-clis": { clis: [] },
    "/skills": { skills: [] },
    "/terminals/activity": {
      panes: [
        { id: "t1", name: null, agent_cli: null, state: "unknown", state_line: "", alive: true },
        { id: "t2", name: null, agent_cli: null, state: "unknown", state_line: "", alive: true },
      ],
    },
  };
  window.history.replaceState({}, "", "/terminals");
});

afterEach(() => {
  cleanup();
  window.history.replaceState({}, "", "/");
});

describe("Build view switching smoothness & zero state loss", () => {
  it("preserves BuildCodeView mount, open session, draft, and PaneChat mount across Code <-> Terminal toggles", async () => {
    render(<TerminalsPage />);
    await screen.findByTestId("terminal-pane-t1");

    // Active terminal is unparked and skips onOutput so TerminalPane bypasses decodeFrame().
    expect(H.termProps.t1.parked).toBe(false);
    expect(H.termProps.t1.hasOnOutput).toBe(false);
    expect(H.termProps.t2.parked).toBe(true);

    // Flip pane t1 to Chat -> PaneChat mounts once, TerminalPane parks and wires onOutput for unseen badge/peek!
    fireEvent.click(screen.getByRole("button", { name: "Chat view for t1" }));
    await screen.findByTestId("pane-chat-t1");
    expect(H.chatMounts.t1).toBe(1);
    expect(H.termProps.t1.parked).toBe(true);
    expect(H.termProps.t1.focused).toBe(false);
    expect(H.termProps.t1.hasOnOutput).toBe(true);

    // Flip t1 back to Terminal -> unparks, focuses synchronously, drops onOutput; PaneChat stays mounted.
    fireEvent.click(screen.getByRole("button", { name: "Terminal view for t1" }));
    expect(H.termProps.t1.parked).toBe(false);
    expect(H.termProps.t1.focused).toBe(true);
    expect(H.termProps.t1.hasOnOutput).toBe(false);
    expect(H.chatMounts.t1).toBe(1);
    expect(H.chatUnmounts.t1 ?? 0).toBe(0);

    // Switch to Code view -> terminals park, BuildCodeView mounts once, and
    // the hidden Terminal panel + rail-pane cannot paint over BuildCodeView
    // even though inner term-layer sets visibility:visible.
    fireEvent.click(screen.getByTestId("build-view-code"));
    await screen.findByTestId("stub-code-view");
    expect(H.codeMounts).toBe(1);
    expect(H.termProps.t1.parked).toBe(true);
    expect(H.termProps.t2.parked).toBe(true);
    expect(H.chatUnmounts.t1 ?? 0).toBe(0);
    const termPanelInCode = screen.getByTestId("build-view-panel-terminal");
    expect(termPanelInCode.style.visibility).toBe("hidden");
    expect(termPanelInCode.style.opacity).toBe("0");
    expect(termPanelInCode.style.clipPath).toBe("inset(100%)");
    expect(screen.getByTestId("rail-pane-t1").style.visibility).toBe("hidden");
    const codePanelInCode = document.getElementById("build-view-panel-code")!;
    expect(codePanelInCode.style.visibility).not.toBe("hidden");
    expect(codePanelInCode.style.opacity).not.toBe("0");

    // Open session s42 and type a draft inside Code view.
    fireEvent.click(screen.getByTestId("stub-open-session-s42"));
    fireEvent.change(screen.getByTestId("stub-code-draft"), { target: { value: "keep this unsent prompt" } });
    expect(window.location.search).toBe("?view=code&code=s42");

    // Switch Code -> Terminal -> Code: zero unmount, draft & session & URL survive,
    // and hidden Code panel is completely occluded (opacity:0 + clip-path + hidden).
    fireEvent.click(screen.getByTestId("build-view-terminal"));
    await screen.findByTestId("pane-rail");
    expect(H.codeUnmounts).toBe(0);
    expect(H.termProps.t1.parked).toBe(false);
    expect(window.location.search).toBe("");
    expect(codePanelInCode.style.visibility).toBe("hidden");
    expect(codePanelInCode.style.opacity).toBe("0");
    expect(codePanelInCode.style.clipPath).toBe("inset(100%)");
    expect(termPanelInCode.style.visibility).not.toBe("hidden");
    expect(termPanelInCode.style.opacity).not.toBe("0");
    expect(screen.getByTestId("rail-pane-t1").style.visibility).toBe("visible");

    fireEvent.click(screen.getByTestId("build-view-code"));
    expect(H.codeMounts).toBe(1);
    expect(H.codeUnmounts).toBe(0);
    expect(H.chatMounts.t1).toBe(1);
    expect(H.chatUnmounts.t1 ?? 0).toBe(0);
    expect(termPanelInCode.style.opacity).toBe("0");
    expect(screen.getByTestId("rail-pane-t1").style.visibility).toBe("hidden");
    expect((screen.getByTestId("stub-code-draft") as HTMLInputElement).value).toBe("keep this unsent prompt");
    expect(screen.getByTestId("stub-code-view")).toHaveAttribute("data-initial", "s42");
    expect(window.location.search).toBe("?view=code&code=s42");
  });

  it("open-terminal with a returned pane row focuses immediately without an extra GET /terminals", async () => {
    render(<TerminalsPage />);
    await screen.findByTestId("terminal-pane-t1");
    fireEvent.click(screen.getByTestId("build-view-code"));
    await screen.findByTestId("stub-code-view");

    const getsBefore = H.getCalls.filter((p) => p === "/terminals").length;
    fireEvent.click(screen.getByTestId("stub-open-terminal-with-pane"));

    await waitFor(() => expect(screen.getByTestId("rail-pane-t9").style.visibility).toBe("visible"));
    expect(screen.getByTestId("build-view-terminal")).toHaveAttribute("aria-selected", "true");
    expect(H.termProps.t9.parked).toBe(false);
    expect(H.termProps.t9.focused).toBe(true);
    // Zero extra GET /terminals round-trip!
    expect(H.getCalls.filter((p) => p === "/terminals").length).toBe(getsBefore);
  });
});
