import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * Quick Ask's answer window, LOOKED AT (next leaps 36-a, review): the chat
 * page drawn compact in a window the size of the desktop's answer window.
 *
 * The desktop opens `/chat?new=1&quick=1&compact=1&popout=1` in a 480 by 560
 * window (desktop/main.js `quickAnswerUrl`, `QUICK_ANSWER_WIDTH/HEIGHT`).
 * Here the same address opens in the real browser (Edge) against the scratch
 * daemon of playwright.config.ts (a fresh home, so replies are the demo
 * model's and the demo strip SHOWS: the least room the messages get), with
 * the desktop bridge stubbed as the preload gives it to that window: the
 * answer window's word (`quickAsk.isAnswerWindow`), the words waiting from the
 * box (`quickAsk.take`), and a pop-out's bridge (no sidebar, the "own window"
 * title bar). Measured at 480 by 560 and at a phone's 390 by 844, once the
 * conversation is longer than the window:
 *  - the page itself never scrolls or pans: only the transcript scrolls;
 *  - the composer is inside the window, at its bottom;
 *  - the transcript scrolls and keeps room to read: at least 120 px in this
 *    demo state (the strip above and the demo offer below the box both
 *    show; 133 px measured at 480 by 560, six lines), and at least 240 px
 *    once a real model answers, when both are gone and the empty row under
 *    the box takes no room (`room.everyday`: the transcript plus the strip
 *    plus that row, each measured here);
 *  - the demo reply's note points at "the button just below the message
 *    box": that offer IS below the box here too;
 *  - the Quick Ask header is on screen, under the app's title bar.
 * Not measured here: the native close button the desktop draws over the
 * title bar's right end (titleBarOverlay), which a browser has no env() for.
 * IJ_QUICK_OUT=<folder> also writes each case's measurements and a
 * screenshot.
 */

const QUICK_URL = "/chat?new=1&quick=1&compact=1&popout=1";
const FIRST_QUESTION = "In one line: what does Quick Ask do?";
/** A long message, so the conversation outgrows the small window fast. */
const LONG = Array.from({ length: 14 }, (_, i) => `Line ${i + 1} of a long note I want answered beside my document.`).join("\n");

async function stubAnswerWindow(page: Page, opts: { talk?: boolean } = {}) {
  await page.addInitScript(({ first, talk }) => {
    const w = window as unknown as {
      ironjarvis?: Record<string, unknown>;
      __quick?: { hides: number; toMain: unknown[]; taken: number };
    };
    const rec = { hides: 0, toMain: [] as unknown[], taken: 0 };
    w.__quick = rec;
    w.ironjarvis = {
      quickAsk: {
        // The box's words, taken ONCE (the real IPC hands them out once).
        take: async () => (rec.taken++ === 0 ? first : ""),
        isAnswerWindow: true,
        toMain: async (t: unknown) => {
          rec.toMain.push(t);
          return { ok: true };
        },
        hide: async () => {
          rec.hides += 1;
          return true;
        },
        onFocus: () => () => {},
        // 36-c: the page names its turn, and "New question" (shown once the
        // chat is saved, in the desktop app only).
        turn: async () => true,
        newQuestion: async () => true,
      },
      popout: {
        isPopout: true,
        path: "/chat",
        open: async () => null,
        list: async () => [],
        focus: async () => null,
        close: async () => null,
      },
    };
    // 37-b review: the talk key's half of the bridge (one script, so it is
    // there before the page runs; see the talk key's test below).
    if (talk) addTalkKey(w.ironjarvis);
    function addTalkKey(ij: Record<string, unknown>) {
      type Cb = () => void;
      const t = { listen: [] as Cb[], reports: [] as unknown[] };
      (window as unknown as { __talk: typeof t }).__talk = t;
      const qa = ij.quickAsk as Record<string, unknown>;
      qa.listening = async (s: unknown) => {
        t.reports.push(s);
        return true;
      };
      qa.onListen = (cb: Cb) => {
        t.listen.push(cb);
        return () => {
          t.listen = t.listen.filter((f) => f !== cb);
        };
      };
      qa.onStopListening = () => () => {};
      qa.onMicOff = () => () => {};
      ij.shell = {
        getState: async () => ({
          hotkeys: { window: "Ctrl+Shift+J", spotlight: "Ctrl+Shift+Space", talk: null },
          preferred: { window: "Ctrl+Shift+J", spotlight: "Ctrl+Shift+Space", talk: null },
          talkKey: { choice: null, taken: false },
        }),
      };
      ij.talkKey = { refresh: async () => null };
      // A SILENT microphone made in the page: no device is ever opened.
      const silent = async () => {
        const Ctx =
          window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
        return new Ctx().createMediaStreamDestination().stream;
      };
      if (navigator.mediaDevices) navigator.mediaDevices.getUserMedia = silent;
      else Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia: silent }, configurable: true });
    }
  }, { first: FIRST_QUESTION, talk: !!opts.talk });
}

type Look = {
  vw: number;
  vh: number;
  docW: number;
  docH: number;
  strip: number;
  titleBar: { top: number; bottom: number } | null;
  header: { top: number; bottom: number } | null;
  /** 36-c: the header's presses, and whether the header's line overflows. */
  headerFit: {
    lines: number;
    overflow: boolean;
    buttons: { name: string; right: number; iconOnly: boolean; cut: boolean }[];
  } | null;
  composer: { top: number; bottom: number; left: number; right: number };
  meta: { top: number; bottom: number } | null;
  offer: { top: number; bottom: number } | null;
  transcript: { top: number; bottom: number; scrollH: number; clientH: number };
};

async function look(page: Page): Promise<Look> {
  return page.evaluate(() => {
    const rect = (sel: string) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right) };
    };
    const doc = document.scrollingElement as HTMLElement;
    const sc = document.querySelector('[data-testid="chat-scroll"]') as HTMLElement;
    const scr = sc.getBoundingClientRect();
    const strip = document.querySelector('[data-testid="simulated-banner"]');
    return {
      vw: window.innerWidth,
      vh: window.innerHeight,
      docW: doc.scrollWidth,
      docH: doc.scrollHeight,
      strip: strip ? Math.round(strip.getBoundingClientRect().height) : 0,
      titleBar: rect("[data-ij-titlebar]"),
      header: rect('[data-testid="quick-ask-header"]'),
      headerFit: (() => {
        const h = document.querySelector('[data-testid="quick-ask-header"]') as HTMLElement | null;
        if (!h) return null;
        const buttons = [...h.querySelectorAll("button")].map((b) => {
          const words = b.querySelector("span") as HTMLElement | null;
          // Words drawn as the screen reader's only (sr-only) are 1 px wide.
          const iconOnly = !!words && words.getBoundingClientRect().width <= 1;
          return {
            name: b.getAttribute("aria-label") || (words?.textContent ?? ""),
            right: Math.round(b.getBoundingClientRect().right),
            iconOnly,
            cut: !!words && !iconOnly && words.scrollWidth > words.clientWidth + 1,
          };
        });
        return { lines: Math.round(h.getBoundingClientRect().height / 36), overflow: h.scrollWidth > h.clientWidth + 1, buttons };
      })(),
      composer: rect('[data-testid="chat-composer"]')!,
      meta: rect('[data-testid="composer-meta"]'),
      offer: rect('[data-testid="demo-connect"]'),
      transcript: {
        top: Math.round(scr.top),
        bottom: Math.round(scr.bottom),
        scrollH: sc.scrollHeight,
        clientH: sc.clientHeight,
      },
    };
  });
}

const composer = (page: Page) => page.getByRole("textbox", { name: "Message" });

/** The reply has ended: Send is back where Stop was. */
async function replyEnded(page: Page) {
  await expect(page.getByRole("button", { name: "Stop", exact: true })).toHaveCount(0, { timeout: 90_000 });
}

async function sendAndWait(page: Page, text: string, lastLine: string) {
  await composer(page).fill(text);
  await composer(page).press("Enter");
  await expect(page.getByTestId("chat-scroll")).toContainText(lastLine, { timeout: 30_000 });
  await replyEnded(page);
}

for (const size of [
  { name: "the answer window, 480 by 560", width: 480, height: 560 },
  { name: "a phone, 390 by 844", width: 390, height: 844 },
]) {
  test(`Quick Ask's window keeps room to read: ${size.name}`, async ({ page }) => {
    await page.setViewportSize({ width: size.width, height: size.height });
    await stubAnswerWindow(page);
    await page.goto(QUICK_URL);
    await expect(page.getByTestId("quick-ask-header")).toBeVisible({ timeout: 120_000 });
    await expect(composer(page)).toBeVisible({ timeout: 120_000 });
    // The box's words were sent once and answered (the demo model).
    await expect(page.getByTestId("chat-scroll")).toContainText(FIRST_QUESTION, { timeout: 90_000 });
    await replyEnded(page);
    // Longer than the window.
    await sendAndWait(page, LONG, "Line 14 of a long note");
    await sendAndWait(page, LONG, "Line 14 of a long note");

    const m = await look(page);
    const demoRoom = m.transcript.bottom - m.transcript.top;
    // Once a real model answers, the strip and the demo offer are gone and
    // the row under the box is empty, so it takes no room (`empty:hidden`).
    const metaH = m.meta ? m.meta.bottom - m.meta.top : 0;
    const room = { demo: demoRoom, everyday: demoRoom + m.strip + metaH };
    const out = process.env.IJ_QUICK_OUT;
    if (out) {
      mkdirSync(out, { recursive: true });
      const slug = `${size.width}x${size.height}`;
      writeFileSync(join(out, `${slug}.json`), JSON.stringify({ ...m, room }, null, 2));
      await page.screenshot({ path: join(out, `${slug}.png`) });
    }

    // The demo strip shows (a fresh home): the least room the chat gets.
    expect.soft(m.strip, "the demo strip is on screen").toBeGreaterThan(0);
    // The page itself neither scrolls nor pans.
    expect.soft(m.docH, "the page does not scroll").toBeLessThanOrEqual(m.vh + 1);
    expect.soft(m.docW, "the page does not pan").toBeLessThanOrEqual(m.vw + 1);
    // The header is on screen, under the title bar.
    expect.soft(m.header, "the Quick Ask header").not.toBeNull();
    if (m.header && m.titleBar) expect.soft(m.header.top).toBeGreaterThanOrEqual(m.titleBar.bottom - 1);
    // 36-c: the header holds "New question" and "Continue in the main
    // window" on its one line, inside the window, no words cut short; under
    // 420 px "New question" is its icon (its name stays for screen readers).
    expect.soft(m.headerFit, "the header's presses").not.toBeNull();
    if (m.headerFit) {
      expect.soft(m.headerFit.buttons.map((b) => b.name), "New question and Continue").toEqual([
        "New question",
        "Continue in the main window",
      ]);
      expect.soft(m.headerFit.lines, "the header is one line").toBe(1);
      expect.soft(m.headerFit.overflow, "the header does not overflow").toBe(false);
      for (const b of m.headerFit.buttons) {
        expect.soft(b.right, "a header press inside the window").toBeLessThanOrEqual(m.vw);
        expect.soft(b.cut, "a header press's words are whole").toBe(false);
      }
      expect.soft(m.headerFit.buttons.map((b) => b.iconOnly), "which press shows its words").toEqual(
        size.width < 420 ? [true, false] : [false, false],
      );
    }
    // The composer is inside the window, at its bottom.
    expect.soft(m.composer.bottom, "the composer ends inside the window").toBeLessThanOrEqual(m.vh);
    expect.soft(m.composer.bottom, "the composer is at the bottom").toBeGreaterThan(m.vh - 120);
    expect.soft(m.composer.left).toBeGreaterThanOrEqual(0);
    expect.soft(m.composer.right).toBeLessThanOrEqual(m.vw);
    // The demo note's "button just below the message box" is there.
    expect.soft(m.offer, "the demo offer").not.toBeNull();
    if (m.offer) expect.soft(m.offer.top, "the demo offer is below the box").toBeGreaterThanOrEqual(m.composer.bottom - 1);
    // The transcript keeps room to read, above the composer, and scrolls.
    expect.soft(room.demo, "room to read, demo strip and offer up").toBeGreaterThanOrEqual(120);
    expect.soft(room.everyday, "room to read once a real model answers").toBeGreaterThanOrEqual(240);
    expect.soft(m.transcript.bottom, "the transcript ends above the composer").toBeLessThanOrEqual(m.composer.top + 1);
    expect.soft(m.transcript.scrollH, "the conversation is longer than the room").toBeGreaterThan(m.transcript.clientH);
    const moved = await page.evaluate(() => {
      const sc = document.querySelector('[data-testid="chat-scroll"]') as HTMLElement;
      sc.scrollTop = 0;
      const top = sc.scrollTop;
      sc.scrollTop = sc.scrollHeight;
      return sc.scrollTop - top;
    });
    expect.soft(moved, "the transcript scrolls inside itself").toBeGreaterThan(0);
    // Esc puts the window away (the bridge's hide), and the reply is kept.
    await composer(page).press("Escape");
    expect.soft(await page.evaluate(() => (window as unknown as { __quick: { hides: number } }).__quick.hides)).toBe(1);
  });
}

/**
 * 37-b review: the talk key's rows in the same small window, measured. The
 * first time Quick Ask opens, one paragraph offers the talk key (D-37.2);
 * while a press listens, the strip shows a red dot, a microphone,
 * "listening… pause or press again to send" and "stop listening". Both sit
 * above the box, so they come out of the transcript's room. ONE AT A TIME:
 * the offer waits while the strip is up, and while the demo model is the
 * default (the demo's own "Connect a model" is the offer there).
 *  - The demo state (this scratch home): the strip alone; it is one line in
 *    the answer window and costs that line only (the chat microphone's strip
 *    always did), the offer waits unshown, and once the microphone closes the
 *    36-a minimum (120 px) is back.
 *  - The everyday state (`/health` answered in the browser with a chosen
 *    model, so no demo strip and no demo offer; NOTHING is sent in it): the
 *    offer shows, takes at most three lines in the answer window, and the
 *    36-a everyday minimum (240 px) holds; a press hides it while it listens.
 * The bridge adds what the desktop gives the answer window: the talk key
 * never answered (`shell.getState`), the page's reports
 * (`quickAsk.listening`) and a press (`quickAsk.onListen`). The microphone is
 * a SILENT stream made in the page (`getUserMedia` replaced: no device is
 * opened) and `/voice/status` is answered in the browser, so the page's own
 * dictation really listens and nothing is ever heard or sent to be heard.
 */
const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};

async function stubTalkKey(page: Page) {
  await stubAnswerWindow(page, { talk: true });
  // The daemon is on another port: the answer carries the CORS words (as
  // e2e/model-menu-fit.spec.ts does), and the preflight is answered too.
  await page.route("**/voice/status", (route) =>
    route.request().method() === "OPTIONS"
      ? route.fulfill({ status: 204, headers: CORS })
      : route.fulfill({
          status: 200,
          headers: { ...CORS, "content-type": "application/json" },
          body: JSON.stringify({ available: true, mode: "clip", hint: "" }),
        }),
  );
}

/** The everyday state, in the browser only: `/health` says a model was
 *  chosen (a name no provider has), so the demo strip and the demo offer are
 *  gone. Nothing is sent in this state: a turn would be refused (aborted). */
async function chosenModel(page: Page) {
  await page.route("**/health", async (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const res = await route.fetch();
    const body = (await res.json()) as Record<string, unknown>;
    await route.fulfill({
      response: res,
      headers: { ...res.headers(), ...CORS },
      json: { ...body, default_provider: "e2e-chosen", default_model: "e2e-model", is_mock: false },
    });
  });
  await page.route("**/chat/**", (route) =>
    route.request().method() === "POST" ? route.abort() : route.fallback(),
  );
}

type Row = { top: number; bottom: number; left: number; right: number; height: number; lines: number } | null;

async function talkRows(page: Page): Promise<{ offer: Row; strip: Row; header: Row; composer: Row; meta: Row }> {
  return page.evaluate(() => {
    const row = (sel: string) => {
      const el = document.querySelector(sel) as HTMLElement | null;
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const lh = parseFloat(cs.lineHeight) || 16;
      const pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
      return {
        top: Math.round(r.top),
        bottom: Math.round(r.bottom),
        left: Math.round(r.left),
        right: Math.round(r.right),
        height: Math.round(r.height),
        lines: Math.round((r.height - pad) / lh),
      };
    };
    return {
      offer: row('[data-testid="talk-key-offer"]'),
      strip: row('[data-testid="quick-listen-strip"]'),
      header: row('[data-testid="quick-ask-header"]'),
      composer: row('[data-testid="chat-composer"]'),
      meta: row('[data-testid="composer-meta"]'),
    };
  });
}

const pressTalkKey = (page: Page) =>
  page.evaluate(() => (window as unknown as { __talk: { listen: Array<() => void> } }).__talk.listen.forEach((cb) => cb()));
const lastReport = (page: Page) =>
  page.evaluate(() => JSON.stringify((window as unknown as { __talk: { reports: unknown[] } }).__talk.reports.at(-1) ?? null));
const offeredHere = (page: Page) => page.evaluate(() => window.localStorage.getItem("ij.talkKey.offered"));

function save(name: string, data: unknown) {
  const out = process.env.IJ_QUICK_OUT;
  if (!out) return;
  mkdirSync(out, { recursive: true });
  writeFileSync(join(out, `${name}.json`), JSON.stringify(data, null, 2));
}

for (const size of [
  { name: "the answer window, 480 by 560", width: 480, height: 560 },
  { name: "a phone, 390 by 844", width: 390, height: 844 },
]) {
  const answerWindow = size.width === 480;

  test(`The talk key's strip, demo state: one line, the offer waits: ${size.name}`, async ({ page }) => {
    await page.setViewportSize({ width: size.width, height: size.height });
    await stubTalkKey(page);
    await page.goto(QUICK_URL);
    await expect(page.getByTestId("quick-ask-header")).toBeVisible({ timeout: 120_000 });
    await expect(composer(page)).toBeVisible({ timeout: 120_000 });
    await expect(page.getByTestId("chat-scroll")).toContainText(FIRST_QUESTION, { timeout: 90_000 });
    await replyEnded(page);
    await sendAndWait(page, LONG, "Line 14 of a long note");
    await sendAndWait(page, LONG, "Line 14 of a long note");
    // One offer at a time: the demo's own is on screen, the talk key's waits
    // unshown and is not yet remembered as offered.
    await expect(page.getByTestId("demo-connect")).toBeVisible();
    await expect(page.getByTestId("talk-key-offer")).toHaveCount(0);
    expect.soft(await offeredHere(page), "not remembered while it waits").toBeNull();
    const before = await look(page);
    // A press of the talk key with the window open: it listens here.
    await expect.poll(() => page.evaluate(() => (window as unknown as { __talk: { listen: unknown[] } }).__talk.listen.length)).toBeGreaterThan(0);
    await pressTalkKey(page);
    const strip = page.getByTestId("quick-listen-strip");
    await expect(strip).toContainText("listening… pause or press again to send", { timeout: 30_000 });
    await expect(strip).toContainText("stop listening");
    // The desktop was told the microphone is open (its sign follows that).
    await expect.poll(() => lastReport(page)).toBe(JSON.stringify({ active: true, mic: true }));
    const m = await look(page);
    const rows = await talkRows(page);
    const room = m.transcript.bottom - m.transcript.top;
    const roomBefore = before.transcript.bottom - before.transcript.top;
    save(`talk-demo-${size.width}x${size.height}`, { before, m, rows, room, roomBefore });
    if (process.env.IJ_QUICK_OUT) await page.screenshot({ path: join(process.env.IJ_QUICK_OUT, `talk-demo-${size.width}x${size.height}.png`) });
    await expect(page.getByTestId("talk-key-offer")).toHaveCount(0);
    // The page neither scrolls nor pans; the box and the row under it are inside.
    expect.soft(m.docH, "the page does not scroll").toBeLessThanOrEqual(m.vh + 1);
    expect.soft(m.docW, "the page does not pan").toBeLessThanOrEqual(m.vw + 1);
    expect.soft(m.composer.bottom, "the composer ends inside the window").toBeLessThanOrEqual(m.vh);
    if (m.meta) expect.soft(m.meta.bottom, "the row under the box ends inside the window").toBeLessThanOrEqual(m.vh);
    if (rows.strip) {
      expect.soft(rows.strip.left).toBeGreaterThanOrEqual(0);
      expect.soft(rows.strip.right, "the strip ends inside the window").toBeLessThanOrEqual(m.vw);
    }
    // In the answer window the strip is ONE line and costs that line only.
    if (answerWindow && rows.strip) {
      expect.soft(rows.strip.lines, "the listening strip is one line").toBeLessThanOrEqual(1);
      expect.soft(roomBefore - room, "the strip costs one row and nothing else").toBeLessThanOrEqual(rows.strip.height + 1);
    }
    expect.soft(m.transcript.scrollH, "the conversation is longer than the room").toBeGreaterThan(m.transcript.clientH);
    // Esc stops the microphone and nothing else: the window stays, and the
    // 36-a minimum is back.
    await composer(page).press("Escape");
    await expect(strip).toHaveCount(0);
    await expect.poll(() => lastReport(page)).toBe(JSON.stringify({ active: false, mic: false }));
    expect.soft(await page.evaluate(() => (window as unknown as { __quick: { hides: number } }).__quick.hides)).toBe(0);
    const after = await look(page);
    expect.soft(after.transcript.bottom - after.transcript.top, "room to read once it stopped listening").toBeGreaterThanOrEqual(120);
    await expect(page.getByTestId("talk-key-offer")).toHaveCount(0);
  });

  test(`The talk key's offer, everyday state: compact, room to read: ${size.name}`, async ({ page }) => {
    await page.setViewportSize({ width: size.width, height: size.height });
    await stubTalkKey(page);
    await chosenModel(page);
    // A new Quick Ask with nothing asked yet: nothing is sent in this test.
    await page.goto("/chat?new=1&compact=1&popout=1");
    await expect(page.getByTestId("quick-ask-header")).toBeVisible({ timeout: 120_000 });
    await expect(composer(page)).toBeVisible({ timeout: 120_000 });
    const offer = page.getByTestId("talk-key-offer");
    await expect(offer).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("simulated-banner")).toHaveCount(0);
    await expect(page.getByTestId("demo-connect")).toHaveCount(0);
    expect.soft(await offeredHere(page), "remembered once it shows").toBe("1");
    const rows = await talkRows(page);
    const vw = size.width;
    const vh = size.height;
    const doc = await page.evaluate(() => {
      const d = document.scrollingElement as HTMLElement;
      return { w: d.scrollWidth, h: d.scrollHeight };
    });
    // The transcript's room: from under the header to the box.
    const room = rows.header && rows.composer ? rows.composer.top - rows.header.bottom : 0;
    save(`talk-offer-${size.width}x${size.height}`, { rows, room, doc });
    if (process.env.IJ_QUICK_OUT) await page.screenshot({ path: join(process.env.IJ_QUICK_OUT, `talk-offer-${size.width}x${size.height}.png`) });
    expect.soft(doc.h, "the page does not scroll").toBeLessThanOrEqual(vh + 1);
    expect.soft(doc.w, "the page does not pan").toBeLessThanOrEqual(vw + 1);
    expect.soft(rows.offer, "the offer").not.toBeNull();
    if (rows.offer) {
      expect.soft(rows.offer.left).toBeGreaterThanOrEqual(0);
      expect.soft(rows.offer.right, "the offer ends inside the window").toBeLessThanOrEqual(vw);
      if (answerWindow) expect.soft(rows.offer.lines, "the offer takes at most three lines").toBeLessThanOrEqual(3);
    }
    if (rows.composer) expect.soft(rows.composer.bottom, "the composer ends inside the window").toBeLessThanOrEqual(vh);
    if (rows.meta) expect.soft(rows.meta.bottom, "the row under the box ends inside the window").toBeLessThanOrEqual(vh);
    expect.soft(room, "room to read with the offer up (36-a's everyday minimum)").toBeGreaterThanOrEqual(240);
    // A press: the offer waits while the strip is up, and comes back after.
    await pressTalkKey(page);
    await expect(page.getByTestId("quick-listen-strip")).toBeVisible({ timeout: 30_000 });
    await expect(offer).toHaveCount(0);
    await composer(page).press("Escape");
    await expect(page.getByTestId("quick-listen-strip")).toHaveCount(0);
    await expect(offer).toBeVisible();
  });
}
