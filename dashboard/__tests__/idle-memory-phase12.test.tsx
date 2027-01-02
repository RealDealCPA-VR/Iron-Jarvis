/**
 * Phase 1 + Phase 2 idle RAM & GPU optimizations (v1.837.0):
 * - BackgroundLayer pauses on window blur and after 20s of user inactivity,
 *   resuming immediately on focus or pointer/keyboard/wheel activity.
 * - BackgroundLayer unmounts its sealed iframe after 15s hidden/minimized to
 *   release Chromium's 2nd renderer process, and remounts seamlessly on return.
 * - Sets html[data-has-bg="1"] ONLY while a background is actively drawn, and
 *   globals.css neutralizes non-modal backdrop-filter when no background is on.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const H = vi.hoisted(() => ({
  get: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  API_BASE: "http://127.0.0.1:8787",
  get: (...a: unknown[]) => H.get(...a),
  post: vi.fn(),
  del: vi.fn(),
}));

import {
  BACKGROUND_HIDDEN_UNMOUNT_MS,
  BACKGROUND_IDLE_MS,
  BACKGROUND_SANDBOX,
  BackgroundLayer,
} from "@/components/BackgroundLayer";
import { BACKGROUNDS } from "@/lib/backgroundCatalog";
import { applyTheme } from "@/lib/theme";
import { makePalette, PALETTES_KEY, type PaletteBackground } from "@/lib/themePalette";

function readyRow(id: string) {
  const b = BACKGROUNDS.find((x) => x.id === id)!;
  return { id, name: b.name, size: b.size, state: "ready", bytes: b.size };
}

function applyBgTheme(background: PaletteBackground | null) {
  const p = makePalette({ name: "IdleTest", accent: "#22d3ee", surface: "cool", mode: "dark", background });
  localStorage.setItem(PALETTES_KEY, JSON.stringify([p]));
  act(() => {
    applyTheme(p.id);
  });
  return p;
}

async function flushMicrotasks() {
  for (let i = 0; i < 4; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  H.get.mockImplementation(async (path: string) => {
    if (path === "/backgrounds") {
      return {
        backgrounds: [readyRow("aurora")],
        total_bytes: 1024,
      };
    }
    throw new Error(`unexpected ${path}`);
  });
});

afterEach(() => {
  vi.useRealTimers();
  cleanup();
  const html = document.documentElement;
  delete html.dataset.theme;
  delete html.dataset.scheme;
  delete html.dataset.background;
  delete html.dataset.hasBg;
  html.removeAttribute("style");
  localStorage.clear();
  H.get.mockReset();
  vi.restoreAllMocks();
});

describe("BackgroundLayer smart blur, user-idle freeze, and hidden unmount", () => {
  it("pauses on window blur and resumes immediately on focus while keeping iframe sealed", async () => {
    applyBgTheme({ id: "aurora", motion: "animated" });
    render(<BackgroundLayer />);
    await flushMicrotasks();

    const frame = screen.getByTestId("app-background-frame") as HTMLIFrameElement;
    expect(BACKGROUND_SANDBOX).toBe("allow-scripts");
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    expect(frame.getAttribute("sandbox")).not.toMatch(/same-origin/);
    expect(screen.getByTestId("app-background").dataset.running).toBe("yes");

    act(() => {
      window.dispatchEvent(new Event("blur"));
    });
    expect(screen.getByTestId("app-background").dataset.running).toBe("no");
    // Rendered frame remains visible (not unmounted) on blur.
    expect(screen.getByTestId("app-background-frame")).toBeTruthy();

    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(screen.getByTestId("app-background").dataset.running).toBe("yes");
  });

  it("freezes after 20s of zero user input and resumes immediately on pointer/keyboard/wheel", async () => {
    applyBgTheme({ id: "aurora", motion: "animated" });
    render(<BackgroundLayer />);
    await flushMicrotasks();

    expect(screen.getByTestId("app-background").dataset.running).toBe("yes");

    act(() => {
      vi.advanceTimersByTime(BACKGROUND_IDLE_MS - 100);
    });
    expect(screen.getByTestId("app-background").dataset.running).toBe("yes");

    act(() => {
      vi.advanceTimersByTime(150);
    });
    expect(screen.getByTestId("app-background").dataset.running).toBe("no");
    expect(screen.getByTestId("app-background-frame")).toBeTruthy();

    act(() => {
      fireEvent.pointerMove(window);
    });
    expect(screen.getByTestId("app-background").dataset.running).toBe("yes");

    // Idle again -> keyboard activity resumes immediately too.
    act(() => {
      vi.advanceTimersByTime(BACKGROUND_IDLE_MS + 50);
    });
    expect(screen.getByTestId("app-background").dataset.running).toBe("no");
    act(() => {
      fireEvent.keyDown(window, { key: "a" });
    });
    expect(screen.getByTestId("app-background").dataset.running).toBe("yes");
  });

  it("unmounts the background iframe after >15s hidden and remounts seamlessly when visible again", async () => {
    applyBgTheme({ id: "aurora", motion: "animated" });
    render(<BackgroundLayer />);
    await flushMicrotasks();

    const frame = screen.getByTestId("app-background-frame") as HTMLIFrameElement;
    act(() => {
      window.dispatchEvent(new MessageEvent("message", { data: { type: "ij-bg-ready" }, source: frame.contentWindow }));
    });
    expect(document.documentElement.dataset.hasBg).toBe("1");

    const vis = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(screen.getByTestId("app-background").dataset.running).toBe("no");
    expect(screen.getByTestId("app-background-frame")).toBeTruthy();

    // Still mounted right before 15s; unmounted once >15s elapses.
    act(() => {
      vi.advanceTimersByTime(BACKGROUND_HIDDEN_UNMOUNT_MS - 100);
    });
    expect(screen.getByTestId("app-background-frame")).toBeTruthy();

    act(() => {
      vi.advanceTimersByTime(150);
    });
    expect(screen.queryByTestId("app-background-frame")).toBeNull();
    expect(screen.queryByTestId("app-background")).toBeNull();
    expect(document.documentElement.dataset.hasBg).toBeUndefined();
    expect(document.documentElement.dataset.background).toBeUndefined();

    // Returning to visible remounts cleanly.
    vis.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(screen.getByTestId("app-background-frame")).toBeTruthy();
    expect(screen.getByTestId("app-background").dataset.running).toBe("yes");
  });

  it("clears hidden release timer if window returns visible before 15s", async () => {
    applyBgTheme({ id: "aurora", motion: "animated" });
    render(<BackgroundLayer />);
    await flushMicrotasks();

    const vis = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
      vi.advanceTimersByTime(10_000);
    });
    vis.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
      vi.advanceTimersByTime(10_000);
    });
    expect(screen.getByTestId("app-background-frame")).toBeTruthy();
  });
});

describe("Conditional backdrop-blur CSS and html[data-has-bg='1']", () => {
  it("sets data-has-bg='1' only while a background is drawn, and globals.css neutralizes non-modal blur otherwise", async () => {
    const css = readFileSync(join(__dirname, "..", "app", "globals.css"), "utf-8").replace(/\r\n/g, "\n");
    expect(css).toContain('html:not([data-has-bg="1"])');
    expect(css).toMatch(/backdrop-filter:\s*none;/);
    // Modals stay excluded from the neutralization.
    expect(css).toContain(':not([role="dialog"])');
    expect(css).toContain(':not([aria-modal="true"])');

    // No background -> data-has-bg is unset.
    applyBgTheme(null);
    const { unmount } = render(<BackgroundLayer />);
    await flushMicrotasks();
    expect(document.documentElement.dataset.hasBg).toBeUndefined();
    unmount();

    // Drawn background -> sets data-has-bg="1" and clears on unmount.
    applyBgTheme({ id: "aurora", motion: "animated" });
    const view = render(<BackgroundLayer />);
    await flushMicrotasks();
    expect(document.documentElement.dataset.hasBg).toBeUndefined();
    const frame = screen.getByTestId("app-background-frame") as HTMLIFrameElement;
    act(() => {
      window.dispatchEvent(new MessageEvent("message", { data: { type: "ij-bg-ready" }, source: frame.contentWindow }));
    });
    expect(document.documentElement.dataset.hasBg).toBe("1");
    view.unmount();
    expect(document.documentElement.dataset.hasBg).toBeUndefined();
  });
});
