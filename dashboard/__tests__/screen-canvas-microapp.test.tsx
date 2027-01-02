/**
 * Option B: On-Demand Sealed Micro-Apps in the Chat Side Panel
 * (components/canvas/ScreenCanvas.tsx + DocCanvas dispatch).
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  events: [] as { id: string; type: string; session_id: null; ts: string; payload: Record<string, unknown> }[],
}));

vi.mock("@/lib/api", async (orig) => ({
  ...(await orig<object>()),
  get: H.get,
  post: H.post,
  put: H.put,
}));
vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: H.events, connected: true }),
}));
vi.mock("@/components/chat/DocPreview", () => ({
  DocPreview: () => <div data-testid="page-view-stub" />,
}));

import { DocCanvas } from "@/components/canvas/DocCanvas";
import { ScreenCanvas, isMicroappPath, microappIdFromPath } from "@/components/canvas/ScreenCanvas";
import { extractMicroappPath, useThreadMicroApps } from "@/components/canvas/useThreadMicroApps";
import { ProjectDrawer } from "@/components/chat/ProjectDrawer";

const MA_ID = "ma_a1b2c3d4e5f6";
const MA_PATH = `microapp://${MA_ID}`;
const SCOPE_TOKEN = "hmac_scope_secret_token_never_exposed_to_iframe";

const ENVELOPE_V2 = {
  microapp: {
    id: MA_ID,
    thread_id: "t-1",
    title: "Q4 Tax Summary",
    version: 2,
    project_id: "proj-1",
    workspace: "C:\\clients\\acme",
    local_only: false,
    pinned_kit_id: null,
  },
  srcdoc:
    `<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none';"></head><body><h1>Q4</h1></body></html>`,
  scope_token: SCOPE_TOKEN,
  versions: [
    { version: 1, title: "Q4 Tax Draft", updated_at: "2026-12-30T10:00:00Z" },
    { version: 2, title: "Q4 Tax Summary", updated_at: "2026-12-31T10:00:00Z" },
  ],
  state: { filter: "all" },
};

const ENVELOPE_V1 = {
  ...ENVELOPE_V2,
  microapp: { ...ENVELOPE_V2.microapp, title: "Q4 Tax Draft", version: 1 },
  srcdoc:
    `<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; connect-src 'none';"></head><body><h1>V1</h1></body></html>`,
};

function attachFramePostMessage(iframe: HTMLIFrameElement) {
  const postMessage = vi.fn();
  const fakeWin = { postMessage } as unknown as Window;
  Object.defineProperty(iframe, "contentWindow", {
    configurable: true,
    get: () => fakeWin,
  });
  return { fakeWin, postMessage };
}

function dispatchFromFrame(
  data: unknown,
  opts: { source: Window | null; origin?: string },
) {
  const ev = new MessageEvent("message", {
    data,
    origin: opts.origin ?? "null",
    source: opts.source as MessageEventSource | null,
  });
  window.dispatchEvent(ev);
}

beforeEach(() => {
  H.get.mockReset();
  H.post.mockReset();
  H.put.mockReset();
  H.events = [];
  H.get.mockImplementation((url: string) => {
    if (url === `/microapps/${MA_ID}?theme=dark`) return Promise.resolve(ENVELOPE_V2);
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
});

afterEach(() => {
  cleanup();
});

describe("microapp path helpers and DocCanvas dispatch", () => {
  it("recognizes valid microapp:// paths and rejects traversal", () => {
    expect(isMicroappPath(MA_PATH)).toBe(true);
    expect(microappIdFromPath(MA_PATH)).toBe(MA_ID);
    expect(isMicroappPath("microapp://")).toBe(false);
    expect(isMicroappPath("microapp://../secret")).toBe(false);
    expect(isMicroappPath("microapp://a/b")).toBe(false);
    expect(isMicroappPath("C:\\work\\report.docx")).toBe(false);
  });

  it("DocCanvas dispatches microapp://<id> to ScreenCanvas", async () => {
    render(<DocCanvas path={MA_PATH} onClose={() => {}} />);
    expect(await screen.findByTestId("screen-canvas")).toBeTruthy();
    expect(await screen.findByText("Q4 Tax Summary")).toBeTruthy();
    expect(H.get).toHaveBeenCalledWith(`/microapps/${MA_ID}?theme=dark`);
  });

  it("never imports from @/app/chat/page inside components/canvas/", () => {
    const screenSrc = readFileSync(join(__dirname, "..", "components/canvas/ScreenCanvas.tsx"), "utf-8");
    const docSrc = readFileSync(join(__dirname, "..", "components/canvas/DocCanvas.tsx"), "utf-8");
    expect(screenSrc).not.toContain("@/app/chat/page");
    expect(docSrc).not.toContain("@/app/chat/page");
    // Zero spaced em/en dashes in UI copy.
    expect(screenSrc).not.toMatch(/ [—–] /);
  });
});

describe("ScreenCanvas sandbox, CSP, and postMessage origin security", () => {
  it("renders an opaque sandbox='allow-scripts' iframe with no allow-same-origin and never leaks scope_token", async () => {
    const { container } = render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const iframe = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    expect(iframe.getAttribute("sandbox")).toBe("allow-scripts");
    expect(iframe.getAttribute("sandbox")).not.toContain("allow-same-origin");
    expect(iframe.getAttribute("referrerpolicy")).toBe("no-referrer");
    expect(iframe.getAttribute("srcdoc")).toContain("connect-src 'none'");
    expect(screen.getByTestId("screen-canvas-sealed-pill").textContent).toBe("Sealed · No internet");
    // Scope token must never appear in the iframe srcdoc or anywhere in host DOM.
    expect(iframe.getAttribute("srcdoc")).not.toContain(SCOPE_TOKEN);
    expect(container.innerHTML).not.toContain(SCOPE_TOKEN);
  });

  it("prepends fallback strict CSP when backend srcdoc omits one", async () => {
    H.get.mockResolvedValueOnce({ ...ENVELOPE_V2, srcdoc: "<div>Bare body</div>" });
    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const iframe = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    expect(iframe.getAttribute("srcdoc")).toContain("Content-Security-Policy");
    expect(iframe.getAttribute("srcdoc")).toContain("connect-src 'none'");
  });

  it("rejects postMessage from wrong source or real (non-opaque) origin", async () => {
    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const iframe = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    const { fakeWin, postMessage } = attachFramePostMessage(iframe);
    const foreignWin = { postMessage: vi.fn() } as unknown as Window;

    // 1. Wrong source
    act(() => {
      dispatchFromFrame({ type: "jarvis:read", id: 1, tool: "file_read", args: {} }, { source: foreignWin, origin: "null" });
    });
    // 2. Real origin instead of opaque "null"
    act(() => {
      dispatchFromFrame(
        { type: "jarvis:read", id: 2, tool: "file_read", args: {} },
        { source: fakeWin, origin: "http://127.0.0.1:8788" },
      );
    });
    act(() => {
      dispatchFromFrame(
        { type: "jarvis:propose", id: 3, tool: "file_write", args: {}, summary: "Overwrite" },
        { source: fakeWin, origin: "https://evil.example" },
      );
    });

    expect(H.post).not.toHaveBeenCalled();
    expect(postMessage).not.toHaveBeenCalled();
    expect(screen.queryByTestId("screen-canvas-approvals")).toBeNull();
  });
});

describe("ScreenCanvas read, state, sendToChat, and host-side approval lifecycle", () => {
  it("proxies jarvis:read with host scope_token and returns jarvis:answer", async () => {
    H.post.mockResolvedValueOnce({ ok: true, output: "row1,row2", error: "", data: { rows: 2 } });
    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const iframe = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    const { fakeWin, postMessage } = attachFramePostMessage(iframe);

    act(() => {
      dispatchFromFrame(
        { type: "jarvis:read", id: "r1", tool: "excel_read", args: { path: "q4.xlsx" } },
        { source: fakeWin, origin: "null" },
      );
    });

    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith(`/microapps/${MA_ID}/read`, {
        scope_token: SCOPE_TOKEN,
        tool: "excel_read",
        args: { path: "q4.xlsx" },
      }),
    );
    await waitFor(() =>
      expect(postMessage).toHaveBeenCalledWith(
        {
          type: "jarvis:answer",
          id: "r1",
          ok: true,
          output: "row1,row2",
          error: "",
          data: { rows: 2 },
        },
        "*",
      ),
    );
  });

  it("handles jarvis:state:get and jarvis:state:set via PUT /microapps/{id}/state", async () => {
    H.put.mockResolvedValueOnce({ ok: true, state: { filter: "overdue", sort: "asc" } });
    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const iframe = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    const { fakeWin, postMessage } = attachFramePostMessage(iframe);

    act(() => {
      dispatchFromFrame({ type: "jarvis:state:get", id: "sg1" }, { source: fakeWin, origin: "null" });
    });
    expect(postMessage).toHaveBeenCalledWith(
      { type: "jarvis:answer", id: "sg1", ok: true, state: { filter: "all" }, data: { filter: "all" } },
      "*",
    );

    act(() => {
      dispatchFromFrame(
        { type: "jarvis:state:set", id: "ss1", patch: { filter: "overdue", sort: "asc" } },
        { source: fakeWin, origin: "null" },
      );
    });
    await waitFor(() =>
      expect(H.put).toHaveBeenCalledWith(`/microapps/${MA_ID}/state`, {
        scope_token: SCOPE_TOKEN,
        patch: { filter: "overdue", sort: "asc" },
      }),
    );
    await waitFor(() =>
      expect(postMessage).toHaveBeenCalledWith(
        {
          type: "jarvis:answer",
          id: "ss1",
          ok: true,
          state: { filter: "overdue", sort: "asc" },
          data: { filter: "overdue", sort: "asc" },
          error: "",
        },
        "*",
      ),
    );
  });

  it("renders host-side Approval Card OUTSIDE iframe on jarvis:propose and requires Allow once / Decline", async () => {
    H.post
      .mockResolvedValueOnce({
        ok: true,
        proposal_id: "prop_1",
        tool: "excel_edit",
        args: { cell: "B2", value: 42 },
        summary: "Update cell B2 to 42",
      })
      .mockResolvedValueOnce({
        ok: true,
        proposal_id: "prop_1",
        decision: "approve",
        output: "Updated B2",
        error: "",
        data: { cell: "B2" },
      });

    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const iframe = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    const { fakeWin, postMessage } = attachFramePostMessage(iframe);

    act(() => {
      dispatchFromFrame(
        {
          type: "jarvis:propose",
          id: "p1",
          tool: "excel_edit",
          args: { cell: "B2", value: 42 },
          summary: "Update cell B2 to 42",
        },
        { source: fakeWin, origin: "null" },
      );
    });

    const card = await screen.findByTestId("screen-canvas-approval-prop_1");
    expect(iframe.contains(card)).toBe(false);
    expect(card.textContent).toContain("excel_edit");
    expect(card.textContent).toContain("Update cell B2 to 42");
    expect(card.textContent).toContain('"cell": "B2"');
    // Zero silent execution before user clicks Allow once.
    expect(H.post).toHaveBeenCalledTimes(1);
    expect(postMessage).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("screen-canvas-allow-once"));
    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith(`/microapps/${MA_ID}/proposals/prop_1/decide`, {
        decision: "approve",
      }),
    );
    await waitFor(() =>
      expect(postMessage).toHaveBeenCalledWith(
        {
          type: "jarvis:answer",
          id: "p1",
          ok: true,
          decision: "approve",
          output: "Updated B2",
          error: "",
          data: { cell: "B2" },
        },
        "*",
      ),
    );
    expect(screen.queryByTestId("screen-canvas-approval-prop_1")).toBeNull();
    expect(screen.getByTestId("screen-canvas-status").textContent).toContain("Allowed once: excel_edit finished.");
  });

  it("declining an approval card sends ok: false to iframe even when decide API returns ok: true, executed: false", async () => {
    H.post
      .mockResolvedValueOnce({
        ok: true,
        proposal_id: "prop_2",
        tool: "file_write",
        args: { path: "notes.txt" },
        summary: "Write notes.txt",
        reversible: "irreversible",
      })
      .mockResolvedValueOnce({
        ok: true,
        proposal_id: "prop_2",
        decision: "decline",
        executed: false,
        output: "",
        error: "Declined by user.",
        data: null,
      });

    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const iframe = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    const { fakeWin, postMessage } = attachFramePostMessage(iframe);

    act(() => {
      dispatchFromFrame(
        { type: "jarvis:propose", id: "p2", tool: "file_write", args: { path: "notes.txt" }, summary: "Write notes.txt" },
        { source: fakeWin, origin: "null" },
      );
    });

    const card = await screen.findByTestId("screen-canvas-approval-prop_2");
    expect(card.textContent).toContain("This change can't be undone.");
    fireEvent.click(screen.getByTestId("screen-canvas-decline"));

    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith(`/microapps/${MA_ID}/proposals/prop_2/decide`, {
        decision: "decline",
      }),
    );
    await waitFor(() =>
      expect(postMessage).toHaveBeenCalledWith(
        {
          type: "jarvis:answer",
          id: "p2",
          ok: false,
          decision: "decline",
          output: "",
          error: "Declined by user.",
          data: null,
        },
        "*",
      ),
    );
    expect(screen.getByTestId("screen-canvas-status").textContent).toContain("Declined: file_write did not run.");
  });

  it("routes jarvis:sendToChat to onSendToChat callback or fallback copy handoff", async () => {
    const onSend = vi.fn();
    const { unmount } = render(<ScreenCanvas path={MA_PATH} onClose={() => {}} onSendToChat={onSend} />);
    const iframe = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    const { fakeWin } = attachFramePostMessage(iframe);

    act(() => {
      dispatchFromFrame(
        { type: "jarvis:sendToChat", id: "c1", summary: "Focus on Q4 variance", data: { total: 500 } },
        { source: fakeWin, origin: "null" },
      );
    });
    expect(onSend).toHaveBeenCalledWith('Focus on Q4 variance\n{"total":500}');
    unmount();

    // Without callback, offers calm copy handoff bar.
    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const iframe2 = (await screen.findByTestId("screen-canvas-iframe")) as HTMLIFrameElement;
    const { fakeWin: fw2 } = attachFramePostMessage(iframe2);
    act(() => {
      dispatchFromFrame({ type: "jarvis:sendToChat", summary: "Check invoice #9" }, { source: fw2, origin: "null" });
    });
    expect(await screen.findByTestId("screen-canvas-handoff")).toBeTruthy();
    expect(screen.getByText("Copy for chat")).toBeTruthy();
  });
});

describe("ScreenCanvas version rollback, pinning with Undo, and lifecycle guards", () => {
  it("rolls back to a selected version in one click", async () => {
    H.post.mockResolvedValueOnce(ENVELOPE_V1);
    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    const select = (await screen.findByTestId("screen-canvas-version-select")) as HTMLSelectElement;
    expect(select.value).toBe("2");

    fireEvent.change(select, { target: { value: "1" } });
    fireEvent.click(screen.getByTestId("screen-canvas-rollback"));

    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith(`/microapps/${MA_ID}/rollback`, { version: 1 }),
    );
    expect(await screen.findByText("Q4 Tax Draft")).toBeTruthy();
    expect(screen.getByTestId("screen-canvas-status").textContent).toContain("Restored v1.");
  });

  it("pins to this project with a clear Undo note and supports Undo", async () => {
    H.post
      .mockResolvedValueOnce({ ok: true, kit_id: "kit_123", pinned_kit_id: "kit_123", scope: "project", undo_id: "u_99" })
      .mockResolvedValueOnce({ ok: true });

    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    await screen.findByText("Q4 Tax Summary");

    fireEvent.click(screen.getByTestId("screen-canvas-pin-trigger"));
    fireEvent.click(await screen.findByTestId("screen-canvas-pin-project"));

    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith(`/microapps/${MA_ID}/pin`, { scope: "project" }),
    );
    expect(await screen.findByTestId("screen-canvas-pinned-badge")).toBeTruthy();
    expect(screen.getByTestId("screen-canvas-pin-note").textContent).toContain("Pinned to this project");

    fireEvent.click(screen.getByTestId("screen-canvas-pin-undo"));
    await waitFor(() => expect(H.post).toHaveBeenCalledWith("/undo/u_99", {}));
    await waitFor(() => expect(screen.queryByTestId("screen-canvas-pinned-badge")).toBeNull());
    expect(screen.getByTestId("screen-canvas-status").textContent).toContain("Pin undone.");
  });

  it("does not promise Undo when pin response has no undo_id", async () => {
    H.post.mockResolvedValueOnce({
      ok: true,
      kit_id: "kit_456",
      pinned_kit_id: "kit_456",
      scope: "global",
      reversible: true,
    });

    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} />);
    await screen.findByText("Q4 Tax Summary");

    fireEvent.click(screen.getByTestId("screen-canvas-pin-trigger"));
    fireEvent.click(await screen.findByTestId("screen-canvas-pin-global"));

    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith(`/microapps/${MA_ID}/pin`, { scope: "global" }),
    );
    const note = await screen.findByTestId("screen-canvas-pin-note");
    expect(note.textContent).toContain("Pinned everywhere. You can remove it anytime in Apps.");
    expect(note.textContent?.toLowerCase()).not.toContain("undo");
    expect(screen.queryByTestId("screen-canvas-pin-undo")).toBeNull();
    expect(screen.getByTestId("screen-canvas-status").textContent).toContain(
      "Pinned everywhere. You can remove it anytime in Apps.",
    );
  });

  it("discards stale load responses when switching micro-apps (seqRef guard)", async () => {
    let resolveSlow!: (v: unknown) => void;
    const slowPromise = new Promise((r) => {
      resolveSlow = r;
    });
    const fastEnv = {
      ...ENVELOPE_V2,
      microapp: { ...ENVELOPE_V2.microapp, id: "ma_fast", title: "Fast View" },
    };
    H.get.mockImplementation((url: string) => {
      if (url === "/microapps/ma_slow?theme=dark") return slowPromise;
      if (url === "/microapps/ma_fast?theme=dark") return Promise.resolve(fastEnv);
      return Promise.reject(new Error(`unexpected ${url}`));
    });

    const { rerender } = render(<ScreenCanvas path="microapp://ma_slow" onClose={() => {}} />);
    rerender(<ScreenCanvas path="microapp://ma_fast" onClose={() => {}} />);
    expect(await screen.findByText("Fast View")).toBeTruthy();

    await act(async () => {
      resolveSlow({
        ...ENVELOPE_V2,
        microapp: { ...ENVELOPE_V2.microapp, id: "ma_slow", title: "Stale Slow View" },
      });
      await Promise.resolve();
    });
    expect(screen.getByText("Fast View")).toBeTruthy();
    expect(screen.queryByText("Stale Slow View")).toBeNull();
  });

  it("calls onClose when clicking Close", async () => {
    const onClose = vi.fn();
    render(<ScreenCanvas path={MA_PATH} onClose={onClose} />);
    await screen.findByText("Q4 Tax Summary");
    fireEvent.click(screen.getByLabelText("Close"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("renders Expand/Compact width toggle and invokes onToggleWide through DocCanvas", async () => {
    const onToggleWide = vi.fn();
    const { rerender } = render(
      <DocCanvas path={MA_PATH} onClose={() => {}} wide={false} onToggleWide={onToggleWide} />,
    );
    const toggle = await screen.findByTestId("screen-canvas-wide-toggle");
    expect(toggle.getAttribute("aria-label")).toBe("Expand interactive view");
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(toggle);
    expect(onToggleWide).toHaveBeenCalledTimes(1);

    rerender(<DocCanvas path={MA_PATH} onClose={() => {}} wide onToggleWide={onToggleWide} />);
    const expanded = await screen.findByTestId("screen-canvas-wide-toggle");
    expect(expanded.getAttribute("aria-label")).toBe("Compact interactive view");
    expect(expanded.getAttribute("aria-pressed")).toBe("true");
  });

  it("prefills the chat composer via 'Ask Chat to edit' using btn-ghost btn-sm", async () => {
    const onSend = vi.fn();
    render(<ScreenCanvas path={MA_PATH} onClose={() => {}} onSendToChat={onSend} />);
    await screen.findByText("Q4 Tax Summary");
    const btn = screen.getByTestId("screen-canvas-ask-edit");
    expect(btn.textContent).toContain("Ask Chat to edit");
    expect(btn.className).toBe("btn-ghost btn-sm");
    fireEvent.click(btn);
    expect(onSend).toHaveBeenCalledWith("Update this interactive view: ");
  });

  it("ProjectDrawer applies studio wide classes on desktop only when wide is true", async () => {
    const { rerender } = render(
      <ProjectDrawer width={420} wide={false} takeFocus={false} onClose={() => {}}>
        <div>Narrow</div>
      </ProjectDrawer>,
    );
    const narrow = await screen.findByTestId("chat-project-drawer");
    expect(narrow.className).not.toContain("lg:w-[58%]");

    rerender(
      <ProjectDrawer width={420} wide takeFocus={false} onClose={() => {}}>
        <div>Wide</div>
      </ProjectDrawer>,
    );
    const wideEl = await screen.findByTestId("chat-project-drawer");
    expect(wideEl.className).toContain("lg:min-w-[560px]");
    expect(wideEl.className).toContain("lg:w-[58%]");
  });
});

function ThreadMicroAppHarness({
  threadId,
  events = [],
  activeTurn = false,
  compact = false,
  onOpen,
  replySource,
}: {
  threadId: string | null;
  events?: { id: string; type: string; payload?: Record<string, unknown> }[];
  activeTurn?: boolean;
  compact?: boolean;
  onOpen: (path: string) => void;
  replySource?: { content?: string; documents?: string[]; toolsUsed?: unknown; steps?: unknown; raw?: unknown };
}) {
  const { latest, inspectReply } = useThreadMicroApps({
    threadId,
    events,
    activeTurn,
    compact,
    onOpen,
  });
  return (
    <div>
      {latest && (
        <button type="button" data-testid="harness-open-microapp" onClick={() => onOpen(latest.path)}>
          {latest.path}
        </button>
      )}
      {replySource && (
        <button type="button" data-testid="harness-inspect" onClick={() => inspectReply(replySource)}>
          Inspect
        </button>
      )}
    </div>
  );
}

describe("useThreadMicroApps persistence and reply fallback", () => {
  it("never imports from @/app/chat/page inside useThreadMicroApps.ts", () => {
    const src = readFileSync(join(__dirname, "..", "components/canvas/useThreadMicroApps.ts"), "utf-8");
    expect(src).not.toContain("@/app/chat/page");
    expect(src).not.toMatch(/ [—–] /);
  });

  it("extracts microapp://<id> from reply metadata, tool outputs, and document lists", () => {
    expect(extractMicroappPath({ canvas_path: MA_PATH })).toBe(MA_PATH);
    expect(extractMicroappPath({ documents: ["C:\\a.docx", MA_PATH] })).toBe(MA_PATH);
    expect(extractMicroappPath({ content: `Opened interactive view 'Tax' (${MA_ID}, v1).` })).toBe(MA_PATH);
    expect(extractMicroappPath({ content: "Plain answer with no interactive view." })).toBeNull();
  });

  it("restores the latest thread micro-app on mount via GET /microapps/thread/{id} without auto-opening", async () => {
    const onOpen = vi.fn();
    H.get.mockImplementation((url: string) => {
      if (url === "/microapps/thread/t-9") {
        return Promise.resolve({
          microapps: [
            { id: MA_ID, thread_id: "t-9", title: "Q4 Tax Summary", version: 2 },
          ],
        });
      }
      return Promise.reject(new Error(`unexpected GET ${url}`));
    });

    render(<ThreadMicroAppHarness threadId="t-9" onOpen={onOpen} />);
    const btn = await screen.findByTestId("harness-open-microapp");
    expect(btn.textContent).toBe(MA_PATH);
    // Calm reload: restores button without forcibly popping open the panel.
    expect(onOpen).not.toHaveBeenCalled();

    fireEvent.click(btn);
    expect(onOpen).toHaveBeenCalledWith(MA_PATH);
  });

  it("opens ScreenCanvas via reply/tool-result fallback when WS event was missed", async () => {
    const onOpen = vi.fn();
    H.get.mockResolvedValue({ microapps: [] });

    render(
      <ThreadMicroAppHarness
        threadId="t-1"
        onOpen={onOpen}
        replySource={{
          content: `Opened interactive view 'Slider' (${MA_ID}, v1).`,
          toolsUsed: ["microapp_render"],
        }}
      />,
    );
    await waitFor(() => expect(H.get).toHaveBeenCalledWith("/microapps/thread/t-1", expect.anything()));
    fireEvent.click(screen.getByTestId("harness-inspect"));

    expect(onOpen).toHaveBeenCalledWith(MA_PATH);
    expect((await screen.findByTestId("harness-open-microapp")).textContent).toBe(MA_PATH);
  });

  it("refreshes thread micro-apps and opens newest when microapp_render ran with no inline id", async () => {
    const onOpen = vi.fn();
    H.get
      .mockResolvedValueOnce({ microapps: [] })
      .mockResolvedValueOnce({
        microapps: [{ id: MA_ID, thread_id: "t-2", title: "Live Table", version: 1 }],
      });

    render(
      <ThreadMicroAppHarness
        threadId="t-2"
        onOpen={onOpen}
        replySource={{
          content: "Your interactive table is ready on the right.",
          toolsUsed: ["microapp_render"],
        }}
      />,
    );
    await waitFor(() => expect(H.get).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByTestId("harness-inspect"));

    await waitFor(() => expect(onOpen).toHaveBeenCalledWith(MA_PATH));
    expect((await screen.findByTestId("harness-open-microapp")).textContent).toBe(MA_PATH);
  });
});
