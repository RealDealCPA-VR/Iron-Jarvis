import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 37-c (Hold to talk and "Hey Jarvis"), LOOKED AT in a real
 * browser at 390 × 844 and 1280 × 800: the two lines under their Settings
 * sections, as the desktop app's state words them.
 *
 *  - Settings › System › Desktop app: under the talk key's line, Hold to
 *    talk's line, on and started, and the longest one (a Linux Wayland
 *    desktop: "does not work on this desktop yet … pressing it twice").
 *  - Settings › Models › Voice: the "Hey Jarvis" line listening with its
 *    processor share (the speech model's and the listening window's: its
 *    longest words), not available on this system (Linux), and stopped
 *    after three failures.
 *
 * The desktop bridge is stubbed as the preload gives it (`isDesktop`,
 * `shell.getState`, `voiceSwitches.refresh`, `talkKey.refresh`) and
 * `/voice/wake/status` is stubbed with a measured share; the rest is the
 * scratch daemon of playwright.config.ts (a fresh home: nothing is turned on
 * there, nothing listens and no keyboard is watched).
 *
 * At each size: the page never pans sideways (scrollWidth = clientWidth),
 * each line sits inside the window, and its words are the state's own.
 * `IJ_VOICE_FIT_OUT=<folder>` writes the measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_VOICE_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};

const TALK_KEY = {
  talkKey: { choice: "ctrl+alt+space", taken: false },
  hotkeys: { talk: "Ctrl+Alt+Space" },
  preferred: { talk: "Ctrl+Alt+Space" },
};

const HOLD_CASES = [
  { name: "hold-live", talkHold: { on: true, live: true, why: null }, words: "Hold to talk is on: hold the talk key, talk, and let go to send." },
  {
    name: "hold-unsupported",
    talkHold: { on: true, live: false, why: "unsupported" },
    words:
      "Hold to talk does not work on this desktop yet: it cannot hear a held key here. The talk key works by pressing it twice: once to talk, again to send.",
  },
] as const;

const WAKE_CASES = [
  {
    name: "wake-listening",
    wakeWord: { on: true, listening: true, why: null, cpu: 0.2 },
    status: { on: true, paused: "", listening: true, cpu_percent: 0.42, measured_seconds: 60 },
    words:
      'Listening for "Hey Jarvis". The speech model and the hidden window that holds the microphone take about 0.6% of this PC\'s processor.',
  },
  {
    name: "wake-unsupported",
    wakeWord: { on: true, listening: false, why: "unsupported" },
    status: { on: true, paused: "", listening: false, cpu_percent: null, measured_seconds: 0 },
    words: "Not available on this system yet: the desktop app cannot tell here when the PC is locked, so it never listens.",
  },
  {
    name: "wake-failed",
    wakeWord: { on: true, listening: false, why: "failed" },
    status: { on: true, paused: "", listening: true, cpu_percent: 0.3, measured_seconds: 60 },
    words: "Stopped: listening stopped working three times in a row. Turn this off and on again to try once more.",
  },
] as const;

async function stubShell(page: Page, state: Record<string, unknown>): Promise<void> {
  await page.addInitScript((s) => {
    const w = window as unknown as { ironjarvis?: Record<string, unknown> };
    w.ironjarvis = {
      isDesktop: true,
      shell: { getState: async () => s },
      voiceSwitches: { refresh: async () => s },
      talkKey: { refresh: async () => s },
    };
  }, state);
}

async function stubStatus(page: Page, status: unknown): Promise<void> {
  await page.route(`${DAEMON}/voice/wake/status`, async (r: Route) => {
    if (r.request().method() === "OPTIONS") return r.fulfill({ status: 204, headers: CORS });
    return r.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(status) });
  });
}

type Fit = { scrollWidth: number; clientWidth: number; left: number; right: number; text: string };

async function fit(page: Page, testId: string): Promise<Fit> {
  return page.evaluate((id) => {
    const de = document.documentElement;
    const el = document.querySelector(`[data-testid="${id}"]`);
    const r = el ? el.getBoundingClientRect() : { left: -1, right: -1 };
    return {
      scrollWidth: de.scrollWidth,
      clientWidth: de.clientWidth,
      left: Math.round(r.left),
      right: Math.round(r.right),
      text: el ? (el.textContent || "").trim() : "",
    };
  }, testId);
}

async function record(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

function inside(f: Fit, what: string): void {
  expect(f.scrollWidth, `${what}: no sideways pan`).toBe(f.clientWidth);
  expect(f.left, `${what}: left edge inside the window`).toBeGreaterThanOrEqual(0);
  expect(f.right, `${what}: right edge inside the window`).toBeLessThanOrEqual(f.clientWidth);
}

for (const size of SIZES) {
  for (const c of HOLD_CASES) {
    test(`Settings › Desktop app: ${c.name} fits at ${size.width} px`, async ({ page }) => {
      await page.setViewportSize(size);
      await stubShell(page, { ...TALK_KEY, talkHold: c.talkHold, wakeWord: { on: false, listening: false, why: null } });
      await page.goto("/settings?focus=talk_hold");
      const line = page.getByTestId("talk-hold-line");
      await expect(line).toHaveText(c.words, { timeout: 90_000 });
      await line.scrollIntoViewIfNeeded();
      const f = await fit(page, "talk-hold-line");
      await record(page, `${c.name}-${size.width}`, f);
      inside(f, `${c.name} at ${size.width}`);
      const key = await fit(page, "talk-key-line");
      inside(key, `the talk key's line at ${size.width}`);
    });
  }
  for (const c of WAKE_CASES) {
    test(`Settings › Voice: ${c.name} fits at ${size.width} px`, async ({ page }) => {
      await page.setViewportSize(size);
      await stubShell(page, { ...TALK_KEY, talkHold: { on: false, live: false, why: null }, wakeWord: c.wakeWord });
      await stubStatus(page, c.status);
      await page.goto("/settings?focus=wake_word");
      const line = page.getByTestId("wake-word-line");
      await expect(line).toHaveText(c.words, { timeout: 90_000 });
      await line.scrollIntoViewIfNeeded();
      const f = await fit(page, "wake-word-line");
      await record(page, `${c.name}-${size.width}`, f);
      inside(f, `${c.name} at ${size.width}`);
    });
  }
}
