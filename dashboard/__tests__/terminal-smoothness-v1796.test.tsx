/**
 * Terminal smoothness, WebGL2 LRU pool, binary stdin, sync unpark focus, and
 * native terminal ergonomics tests (paneHost.ts + TerminalPane.tsx).
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";

import {
  GPU_POOL_MAX,
  acquirePaneHost,
  decodeOsc52Write,
  findUrlsInLine,
  gpuPoolSize,
  parseOsc7Cwd,
  resetPaneHostsForTests,
  type GpuAddon,
  type GpuLoader,
  type PaneHostView,
} from "@/components/terminal/paneHost";
import {
  droppedFilePaths,
  isShiftEnterMultiline,
  newClaudeSessionId,
  nextPaneCli,
  quoteTerminalPath,
} from "@/components/terminal/TerminalPane";

/* ---- fakes for PaneHost ----------------------------------------------------- */

class FakeTerm {
  rows = 24;
  cols = 80;
  writes: Array<string | Uint8Array> = [];
  focusCalls = 0;
  disposed = false;
  buffer = {
    active: {
      viewportY: 0,
      baseY: 0,
      type: "normal",
      getLine: (idx: number) => ({
        translateToString: () => this.lines[idx] ?? "",
      }),
    },
  };
  lines: string[] = [];
  oscHandlers = new Map<number, (data: string) => boolean>();
  linkProviders: Array<{
    provideLinks: (
      lineNumber: number,
      cb: (links: Array<{ range: unknown; text: string; activate: (e: MouseEvent, u: string) => void }> | undefined) => void,
    ) => void;
  }> = [];
  parser = {
    registerOscHandler: (id: number, fn: (data: string) => boolean) => {
      this.oscHandlers.set(id, fn);
      return { dispose: () => this.oscHandlers.delete(id) };
    },
  };
  private dataListener: ((d: string) => void) | null = null;
  private pending: Array<() => void> = [];

  open(parent: HTMLElement) {
    const el = document.createElement("div");
    el.className = "xterm";
    parent.appendChild(el);
  }
  loadAddon(addon: { activate?: (t: unknown) => void }) {
    addon.activate?.(this);
  }
  write(data: string | Uint8Array, cb?: () => void) {
    this.writes.push(data);
    if (cb) this.pending.push(cb);
  }
  parse() {
    this.pending.splice(0).forEach((cb) => cb());
  }
  reset() {}
  refresh() {}
  onData(listener: (d: string) => void) {
    this.dataListener = listener;
    return { dispose: () => {} };
  }
  emit(d: string) {
    this.dataListener?.(d);
  }
  attachCustomKeyEventHandler() {}
  registerLinkProvider(provider: (typeof this.linkProviders)[number]) {
    this.linkProviders.push(provider);
    return { dispose: () => {} };
  }
  scrollToLine(n: number) {
    this.scrolledTo = n;
  }
  scrollToBottom() {
    this.scrolledTo = "bottom";
  }
  scrolledTo: number | "bottom" | null = null;
  focus() {
    this.focusCalls += 1;
  }
  dispose() {
    this.disposed = true;
  }
}

class FakeSocket {
  static all: FakeSocket[] = [];
  readyState = 0;
  binaryType = "";
  sent: Array<string | Uint8Array> = [];
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: ((ev: { code: number }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public id: string) {
    FakeSocket.all.push(this);
  }
  send(d: string | Uint8Array) {
    this.sent.push(d);
  }
  close() {
    this.readyState = 3;
  }
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  frame(data: unknown) {
    this.onmessage?.({ data });
  }
}

class FakeGpu implements GpuAddon {
  static all: FakeGpu[] = [];
  activated = false;
  disposed = false;
  constructor() {
    FakeGpu.all.push(this);
  }
  activate() {
    this.activated = true;
  }
  dispose() {
    this.disposed = true;
  }
  onContextLoss() {
    return { dispose: () => {} };
  }
}

const liveGpus = () => FakeGpu.all.filter((g) => g.activated && !g.disposed);
const settleGpu = () => new Promise<void>((r) => setTimeout(r, 0));

let terms: FakeTerm[] = [];
const deps = {
  createTerminal: async () => {
    const t = new FakeTerm();
    terms.push(t);
    return { term: t as never, fit: { fit: () => {} } as never };
  },
  openSocket: (id: string) => new FakeSocket(id) as never,
  loadGpu: (async () => () => new FakeGpu()) as GpuLoader,
};

function holder(): HTMLDivElement {
  const el = document.createElement("div");
  document.body.appendChild(el);
  return el;
}

function view(onCwd?: (cwd: string) => void): PaneHostView {
  return { onConn: () => {}, onOutput: () => {}, onOpen: () => {}, onCwd };
}

beforeEach(() => {
  resetPaneHostsForTests();
  FakeSocket.all = [];
  FakeGpu.all = [];
  terms = [];
});

afterEach(() => {
  resetPaneHostsForTests();
  cleanup();
});

/* ---- 1. WebGL2 mount storm + LRU context pool ------------------------------- */

describe("WebGL2 mount storm elimination and LRU pool", () => {
  it("adopt({ parked: true }) never allocates a WebGL2 context on mount", async () => {
    const active = await acquirePaneHost("active", deps);
    const parkedHosts = await Promise.all(
      ["p1", "p2", "p3", "p4", "p5"].map((id) => acquirePaneHost(id, deps)),
    );
    active.adopt(holder(), {}, view(), { parked: false });
    for (const h of parkedHosts) {
      h.adopt(holder(), {}, view(), { parked: true });
    }
    await settleGpu();
    // Only the 1 visible pane created a WebGL context; all 5 parked panes created 0.
    expect(FakeGpu.all).toHaveLength(1);
    expect(liveGpus()).toHaveLength(1);
    expect(active.gpuActive).toBe(true);
    for (const h of parkedHosts) {
      expect(h.gpuActive).toBe(false);
    }
  });

  it("LRU pool reuses warm contexts across tab switches and evicts oldest parked past GPU_POOL_MAX", async () => {
    const count = GPU_POOL_MAX + 2;
    const entries: Array<{ host: Awaited<ReturnType<typeof acquirePaneHost>>; owner: object; el: HTMLDivElement }> = [];
    for (let i = 0; i < count; i += 1) {
      const host = await acquirePaneHost(`tab-${i}`, deps);
      const owner = {};
      const el = holder();
      entries.push({ host, owner, el });
    }

    // Activate tab 0..GPU_POOL_MAX-1 in turn, parking the previous tab each time.
    for (let i = 0; i < GPU_POOL_MAX; i += 1) {
      if (i > 0) entries[i - 1].host.park(entries[i - 1].owner);
      entries[i].host.adopt(entries[i].el, entries[i].owner, view());
      await settleGpu();
    }
    expect(liveGpus()).toHaveLength(GPU_POOL_MAX);
    expect(gpuPoolSize()).toBe(GPU_POOL_MAX);

    // Switching back to tab 0 promotes it to MRU WITHOUT creating a new WebGL context.
    const createdBeforeSwitch = FakeGpu.all.length;
    entries[GPU_POOL_MAX - 1].host.park(entries[GPU_POOL_MAX - 1].owner);
    entries[0].host.unpark(entries[0].el, entries[0].owner);
    await settleGpu();
    expect(FakeGpu.all.length).toBe(createdBeforeSwitch);
    expect(entries[0].host.gpuActive).toBe(true);

    // Opening a new tab beyond GPU_POOL_MAX evicts tab 1 (oldest parked, since tab 0 was promoted!).
    entries[0].host.park(entries[0].owner);
    entries[GPU_POOL_MAX].host.adopt(entries[GPU_POOL_MAX].el, entries[GPU_POOL_MAX].owner, view());
    await settleGpu();
    expect(liveGpus()).toHaveLength(GPU_POOL_MAX);
    expect(entries[1].host.gpuActive).toBe(false);
    expect(entries[0].host.gpuActive).toBe(true);
    expect(entries[GPU_POOL_MAX].host.gpuActive).toBe(true);
  });

  it("adopt({ parked: true }) followed by park() preserves an earlier scroll position without clobbering it", async () => {
    const host = await acquirePaneHost("scroll-keep", deps);
    const term = terms[0];
    const owner1 = {};
    host.adopt(holder(), owner1, view());
    term.buffer.active.viewportY = 17;
    term.buffer.active.baseY = 80;
    host.release(owner1); // records parkedAt = { viewportY: 17, atBottom: false }

    // Output moves buffer to bottom while parked off-screen.
    term.buffer.active.viewportY = 80;
    term.buffer.active.baseY = 80;

    // Returning mount adopts parked, then parks without ever being shown on screen.
    const owner2 = {};
    const where2 = holder();
    host.adopt(where2, owner2, view(), { parked: true });
    host.settle(); // no-op while !onScreen
    expect(term.scrolledTo).toBeNull();
    host.park(owner2); // MUST NOT overwrite parkedAt with 80!

    // Later the user clicks this tab: unpark + settle restores original line 17.
    host.unpark(where2, owner2);
    host.settle();
    expect(term.scrolledTo).toBe(17);

    // Mid-mount reveal() also transitions from adopt({ parked: true }) and restores scroll place.
    term.scrolledTo = null;
    term.buffer.active.viewportY = 23;
    host.release(owner2);
    term.buffer.active.viewportY = 80;
    const owner3 = {};
    const where3 = holder();
    host.adopt(where3, owner3, view(), { parked: true });
    host.reveal(where3, owner3);
    expect(host.isOnScreen).toBe(true);
    expect(term.scrolledTo).toBe(23);
  });
});

/* ---- 2. Binary WS stdin vs Text WS control ---------------------------------- */

describe("Binary WebSocket stdin vs JSON text control separation", () => {
  it("sends user input/pastes as binary Uint8Array and control frames as text", async () => {
    const host = await acquirePaneHost("bin", deps);
    host.flowEnabled = true;
    host.adopt(holder(), {}, view());
    host.start();
    const sock = FakeSocket.all[FakeSocket.all.length - 1];
    sock.open();
    sock.frame(new ArrayBuffer(0));
    terms[0].parse();

    const jsonPaste = '{"type":"flow","paused":true}';
    expect(host.send(jsonPaste)).toBe(true);
    expect(host.sendControl(JSON.stringify({ type: "resize", cols: 120, rows: 40 }))).toBe(true);

    expect(ArrayBuffer.isView(sock.sent[0])).toBe(true);
    expect(new TextDecoder().decode(sock.sent[0] as Uint8Array)).toBe(jsonPaste);
    expect(typeof sock.sent[1]).toBe("string");
    expect(JSON.parse(sock.sent[1] as string)).toEqual({ type: "resize", cols: 120, rows: 40 });
  });
});

/* ---- 3. OSC 52, OSC 7, and zero-dependency URL link provider ---------------- */

describe("OSC 52 clipboard write, OSC 7 CWD tracking, and URL link provider", () => {
  it("decodes valid UTF-8 OSC 52 writes and rejects read queries (?) and replay writes", async () => {
    const utf8 = "hello — café 🚀";
    const b64 = btoa(String.fromCharCode(...new TextEncoder().encode(utf8)));
    expect(decodeOsc52Write(`c;${b64}`)).toBe(utf8);
    expect(decodeOsc52Write("c;?")).toBeNull();
    expect(decodeOsc52Write("c;")).toBeNull();
    expect(decodeOsc52Write("no-semicolon")).toBeNull();

    const written: string[] = [];
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {
      clipboardWriteText: async (t: string) => {
        written.push(t);
      },
    };
    try {
      const host = await acquirePaneHost("osc52", deps);
      const term = terms[0];
      host.adopt(holder(), {}, view());
      host.start();
      const sock = FakeSocket.all[FakeSocket.all.length - 1];
      sock.open();

      // During replay: MUST NOT overwrite the user's clipboard.
      expect(host.isReplaying).toBe(true);
      term.oscHandlers.get(52)?.(`c;${b64}`);
      expect(written).toEqual([]);

      // After replay ends: live OSC 52 writes to clipboard; `?` still ignored.
      sock.frame(new ArrayBuffer(0));
      term.parse();
      expect(host.isReplaying).toBe(false);
      term.oscHandlers.get(52)?.("c;?");
      expect(written).toEqual([]);
      term.oscHandlers.get(52)?.(`c;${b64}`);
      expect(written).toEqual([utf8]);
    } finally {
      delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
    }
  });

  it("parses Windows (slash & backslash) and POSIX OSC 7 URIs and notifies mounted view", async () => {
    expect(parseOsc7Cwd("file://DESKTOP-1/C:/Users/VR/My%20Projects/app")).toBe(
      "C:\\Users\\VR\\My Projects\\app",
    );
    expect(parseOsc7Cwd("file://DESKTOP-1/C:\\Users\\VR\\Projects")).toBe(
      "C:\\Users\\VR\\Projects",
    );
    expect(parseOsc7Cwd("file://DESKTOP-1/C:%5CUsers%5CVR%5CProjects")).toBe(
      "C:\\Users\\VR\\Projects",
    );
    expect(parseOsc7Cwd("file://localhost/home/vr/code")).toBe("/home/vr/code");
    expect(parseOsc7Cwd("https://example.com/nope")).toBeNull();
    expect(parseOsc7Cwd("file://host/bad\npath")).toBeNull();

    const seen: string[] = [];
    const host = await acquirePaneHost("osc7", deps);
    const term = terms[0];
    host.adopt(holder(), {}, view((cwd) => seen.push(cwd)));
    term.oscHandlers.get(7)?.("file://box/C:/Projects/ij-speed");
    expect(host.cwd).toBe("C:\\Projects\\ij-speed");
    expect(seen).toEqual(["C:\\Projects\\ij-speed"]);
  });

  it("finds clickable http(s) URLs with smart punctuation trimming and wires registerLinkProvider", async () => {
    const line =
      "See (https://example.com/docs/a_(b).) and http://127.0.0.1:8787/health, not javascript:alert(1)";
    const urls = findUrlsInLine(line);
    expect(urls.map((u) => u.url)).toEqual([
      "https://example.com/docs/a_(b)",
      "http://127.0.0.1:8787/health",
    ]);

    const host = await acquirePaneHost("links", deps);
    const term = terms[0];
    term.lines = ["Open https://example.org/test."];
    const provider = term.linkProviders[0];
    expect(provider).toBeDefined();
    let got: Array<{ text: string; range: unknown }> | undefined;
    provider.provideLinks(1, (links) => {
      got = links;
    });
    expect(got).toHaveLength(1);
    expect(got![0].text).toBe("https://example.org/test");
    expect(got![0].range).toEqual({
      start: { x: 6, y: 1 },
      end: { x: 29, y: 1 },
    });
    host.dispose();
  });
});

/* ---- 4. Native terminal ergonomics helpers ---------------------------------- */

describe("Terminal ergonomics: drag-drop paths, Shift+Enter, Claude session UUID", () => {
  it("quotes dropped local file/folder paths safely without control chars", () => {
    expect(quoteTerminalPath("C:\\Projects\\app\\main.py")).toBe("C:\\Projects\\app\\main.py");
    expect(quoteTerminalPath("C:\\My Docs\\report 1.pdf")).toBe('"C:\\My Docs\\report 1.pdf"');
    expect(quoteTerminalPath("/tmp/bad\nname.txt")).toBe("/tmp/badname.txt");

    const f1 = new File(["a"], "main.py", { type: "text/plain" });
    const f2 = new File(["b"], "notes 2.md", { type: "text/markdown" });
    const paths = droppedFilePaths([f1, f2], (f) =>
      f.name === "main.py" ? "C:\\work\\main.py" : "C:\\work\\notes 2.md",
    );
    expect(paths).toEqual(["C:\\work\\main.py", '"C:\\work\\notes 2.md"']);
  });

  it("enables Shift+Enter multiline only inside a coding CLI, not in a plain shell", () => {
    const shiftEnter = { key: "Enter", shiftKey: true, ctrlKey: false, metaKey: false, altKey: false };
    const plainEnter = { key: "Enter", shiftKey: false, ctrlKey: false, metaKey: false, altKey: false };
    expect(isShiftEnterMultiline(shiftEnter, "claude")).toBe(true);
    expect(isShiftEnterMultiline(shiftEnter, "codex")).toBe(true);
    expect(isShiftEnterMultiline(shiftEnter, "opencode")).toBe(true);
    expect(isShiftEnterMultiline(shiftEnter, "")).toBe(false);
    expect(isShiftEnterMultiline(shiftEnter, null)).toBe(false);
    expect(isShiftEnterMultiline(plainEnter, "claude")).toBe(false);

    // Exiting a CLI clears local paneCli so Shift+Enter returns to normal shell behavior,
    // while standalone renders where agentCli is never passed (undefined -> undefined) keep cur.
    expect(nextPaneCli("", undefined, "claude")).toBe("claude");
    expect(nextPaneCli("claude", "claude", null)).toBe("");
    expect(nextPaneCli("claude", "claude", "")).toBe("");
    expect(nextPaneCli("claude", undefined, undefined)).toBe("claude");
  });

  it("mints RFC-4122 v4 UUIDs for existing-pane Claude Code launches", () => {
    const a = newClaudeSessionId();
    const b = newClaudeSessionId();
    expect(a).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(b).not.toBe(a);
  });
});

/* ---- 5. Sync focus on unpark (before waitForStableSize resolves) ------------ */

describe("Synchronous term.focus() on unpark in TerminalPane", () => {
  it("source-pins sync focus immediately after h.unpark before waitForStableSize", async () => {
    const { readFileSync } = await import("node:fs");
    const { join } = await import("node:path");
    const src = readFileSync(
      join(process.cwd(), "components", "terminal", "TerminalPane.tsx"),
      "utf8",
    ).replace(/\r\n/g, "\n");
    const unparkIdx = src.indexOf("h.unpark(holder, owner);");
    const syncFocusIdx = src.indexOf("if (paneFocusedRef.current) h.term.focus();", unparkIdx);
    const waitIdx = src.indexOf("await waitForStableSize(holder);", unparkIdx);
    expect(unparkIdx).toBeGreaterThan(-1);
    expect(syncFocusIdx).toBeGreaterThan(unparkIdx);
    expect(syncFocusIdx).toBeLessThan(waitIdx);
    // Also verify decodeFrame skips when onOutputRef.current is absent
    expect(src).toContain("if (!onOutputRef.current) return;");
    // Also verify non-image drop uses pathForFile
    expect(src).toContain("droppedFilePaths(dropped, pathForFile)");
    // Also verify unpark-during-mount settles and sends resize
    expect(src).toContain("h.reveal?.(holder, owner);\n        sendResize();");
    // Also verify Shift+Enter sends ESC CR inside coding CLIs
    expect(src).toContain('host?.send("\\x1b\\r")');
  });
});
