import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 33-c ("later work knows, and recordings can arrive by
 * themselves"), LOOKED AT in a real browser at 390 × 844 and 1280 × 800:
 * the three places this phase draws something new.
 *
 *  1. Model servers › Models: the card "Speech model for recordings" in each
 *     state the user meets: not here (the scratch daemon's OWN answer, with
 *     its cost before the press), downloading (Cancel) and here (Remove).
 *     The two later states are stubbed in the browser (`page.route`): this
 *     fresh stack downloads nothing.
 *  2. A chat with a recording's card that carries the once-only offer of the
 *     large speech model (its cost, and the link to Model servers › Models).
 *  3. A later chat whose reply says a meeting's time ("[23:05]") with the
 *     recap it was given: the time is drawn as a press. Pressing it reads the
 *     recording's record (stubbed: no recording is heard here).
 *
 * The chats are saved straight into the scratch daemon's fresh database
 * (`PUT /chat/threads/new`, which keeps a message's fields as sent). Nothing
 * is downloaded, heard or sent to a model.
 *
 * At each size: the page never pans sideways (scrollWidth = clientWidth), and
 * every line and press measured sits inside the window.
 * `IJ_33C_FIT_OUT=<folder>` writes the measurements and a screenshot per case.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_33C_FIT_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 800 },
] as const;

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};
async function stubGet(route: Route, body: unknown): Promise<void> {
  if (route.request().method() === "OPTIONS") {
    await route.fulfill({ status: 204, headers: CORS });
    return;
  }
  if (route.request().method() !== "GET") {
    await route.continue();
    return;
  }
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

const REC = "rec_0123456789abcdef";
const SOURCE_NAME = "Weekly sync with the website team about the spring launch and the new pages.m4a";
const OFFER =
  "This recording was heard with the small speech model that comes with the app. A larger one hears long " +
  "recordings better: about 1.9 GB to download from its publisher, 2.9 GB of disk once unpacked, and up to " +
  "16 GB of memory while it hears a recording (its publisher's words); this PC has 32 GB.";

function recordingCard(over: Record<string, unknown> = {}) {
  return {
    kind: "recording",
    recording_id: REC,
    source_name: SOURCE_NAME,
    source: `stand-in/meetings/${SOURCE_NAME}`,
    status: "done",
    heard_s: 2700,
    total_s: 2700,
    progress_words: "45 of 45 minutes",
    who: "the offline speech model on this PC",
    on_this_pc: true,
    made_words: "Made on this PC by the small offline speech model.",
    transcriber_note: "",
    transcript: "stand-in/meetings/Weekly sync transcript.md",
    notes: "stand-in/meetings/Weekly sync notes.md",
    words: 6100,
    length_words: "45 min",
    cut_words: "",
    notes_by: "the chat's model",
    counts: { decisions: 1, you_owe: 1, they_owe: 0, dropped: 0 },
    counts_words: "1 decision, 1 thing you owe",
    dropped_words: "",
    who_owes_words: "",
    items: {
      decisions: [{ time: "23:05", seconds: 1385, note: "The spring launch moves to the second week of April" }],
      you_owe: [{ time: "31:40", seconds: 1900, note: "Send the new pages' wording to the team by Friday" }],
      they_owe: [],
    },
    offer: null,
    notes_why: "",
    error: "",
    stoppable: false,
    stopping: false,
    media: "audio",
    speech_model_offer: OFFER,
    ...over,
  };
}

const SPEECH = {
  name: "vosk-model-en-us-0.22",
  title: "Large speech model",
  size: "1.9 GB",
  cost: "About 1.9 GB to download, 2.9 GB of disk once unpacked, up to 16 GB of memory while it hears (this PC has 32 GB)",
  words: "",
  offered: true,
};

type Box = { sel: string; left: number; right: number; text: string };
type Fit = { scrollWidth: number; clientWidth: number; boxes: Box[] };

async function fit(page: Page, selectors: string[]): Promise<Fit> {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const boxes = sels.flatMap((sel) =>
      [...document.querySelectorAll(sel)].map((el) => {
        const r = el.getBoundingClientRect();
        return { sel, left: Math.round(r.left), right: Math.round(r.right), text: (el.textContent || "").slice(0, 60) };
      }),
    );
    return { scrollWidth: de.scrollWidth, clientWidth: de.clientWidth, boxes };
  }, selectors);
}

function inside(f: Fit, what: string, want: string[]): void {
  expect(f.scrollWidth, `${what}: no sideways pan`).toBe(f.clientWidth);
  for (const sel of want) expect(f.boxes.some((b) => b.sel === sel), `${what}: ${sel} is on the page`).toBe(true);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.sel} starts inside the window`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.sel} ends inside the window`).toBeLessThanOrEqual(f.clientWidth);
  }
}

async function keep(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: false });
}

const CARD = ["[data-testid='speech-model']", "[data-testid='speech-model-line']"];

for (const size of SIZES) {
  test(`Models: the speech model's card fits in each state at ${size.width} px`, async ({ page }) => {
    await page.setViewportSize(size);

    // Not here: the scratch daemon's own answer.
    await page.goto("/fleet?view=models");
    const card = page.getByTestId("speech-model");
    await expect(card).toBeVisible({ timeout: 120_000 });
    await expect(page.getByTestId("speech-model-get")).toBeVisible();
    await expect(page.getByTestId("speech-model-cost")).toContainText("GB");
    await card.scrollIntoViewIfNeeded();
    const none = [...CARD, "[data-testid='speech-model-cost']", "[data-testid='speech-model-get']"];
    let f = await fit(page, none);
    await keep(page, `models-none-${size.width}`, f);
    inside(f, `not here ${size.width}`, none);

    // Downloading, then here (stubbed).
    for (const [state, press] of [
      ["downloading", "speech-model-cancel"],
      ["ready", "speech-model-remove"],
    ] as const) {
      await page.unroute(`${DAEMON}/fleet/speech-model`);
      await page.route(`${DAEMON}/fleet/speech-model`, (route) =>
        stubGet(route, { ...SPEECH, state, percent: state === "downloading" ? 42 : 100 }),
      );
      await page.reload();
      await expect(page.getByTestId(press)).toBeVisible({ timeout: 120_000 });
      await page.getByTestId("speech-model").scrollIntoViewIfNeeded();
      const want = [...CARD, `[data-testid='${press}']`];
      f = await fit(page, want);
      await keep(page, `models-${state}-${size.width}`, f);
      inside(f, `${state} ${size.width}`, want);
    }
  });

  test(`Chat: the recording's card with the large model's offer, and a later reply's pressable time, fit at ${size.width} px`, async ({
    page,
    request,
  }) => {
    await page.setViewportSize(size);
    const errors: string[] = [];
    page.on("console", (m) => {
      if (m.type() === "error") errors.push(m.text());
    });
    page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
    const stamp = `${size.width}${Date.now()}`;

    const handed = await request.put(`${DAEMON}/chat/threads/new`, {
      data: {
        title: `Recording handed ${stamp}`,
        messages: [
          { role: "user", content: "Here is the recording of this week's sync." },
          {
            role: "assistant",
            content: "I made the transcript and the notes of the recording.",
            turnId: `turn-rec-${stamp}`,
            configCards: [recordingCard()],
          },
        ],
      },
    });
    expect(handed.ok()).toBe(true);
    const handedId = ((await handed.json()) as { id: string }).id;

    await page.goto(`/chat?thread=${handedId}`);
    const offer = page.getByTestId("recording-speech-offer");
    await expect(offer).toBeVisible({ timeout: 120_000 });
    await expect(offer).toContainText("16 GB of memory");
    await expect(page.getByTestId("recording-speech-offer-open")).toHaveAttribute("href", "/fleet?view=models");
    await offer.scrollIntoViewIfNeeded();
    const cardSel = ["[data-testid='recording-card']", "[data-testid='recording-speech-offer']",
      "[data-testid='recording-speech-offer-open']", "[data-testid='recording-time']"];
    let f = await fit(page, cardSel);
    await keep(page, `card-offer-${size.width}`, f);
    inside(f, `the card with the offer ${size.width}`, cardSel);

    const later = await request.put(`${DAEMON}/chat/threads/new`, {
      data: {
        title: `Later chat ${stamp}`,
        messages: [
          { role: "user", content: "What did we agree about the spring launch?" },
          {
            role: "assistant",
            content:
              "In the weekly sync the spring launch was moved to the second week of April [23:05], and you were " +
              "to send the new pages' wording to the team by Friday [31:40].",
            turnId: `turn-later-${stamp}`,
            used: [
              {
                kind: "recap",
                id: `chat:recap-${stamp}`,
                label: "Weekly sync with the website team",
                when: "",
                href: "",
                fix: ["correct", "forget"],
                shaped: false,
                lines: ["Decided: The spring launch moves to the second week of April [23:05]"],
                minutes: [
                  { recording: REC, seconds: 1385 },
                  { recording: REC, seconds: 1900 },
                ],
              },
            ],
          },
        ],
      },
    });
    expect(later.ok()).toBe(true);
    const laterId = ((await later.json()) as { id: string }).id;

    const reads: string[] = [];
    await page.route(`${DAEMON}/documents/recording/${REC}`, (route) => {
      reads.push(route.request().method());
      return stubGet(route, recordingCard());
    });
    await page.goto(`/chat?thread=${laterId}`);
    const links = page.getByTestId("minute-link");
    await expect(links).toHaveCount(2, { timeout: 120_000 });
    await expect(links.first()).toHaveText("[23:05]");
    await links.first().scrollIntoViewIfNeeded();
    const linkSel = ["[data-testid='minute-link']"];
    f = await fit(page, linkSel);
    await keep(page, `minute-links-${size.width}`, f);
    inside(f, `the reply's times ${size.width}`, linkSel);

    await links.first().click();
    await expect.poll(() => reads.filter((m) => m === "GET").length, { timeout: 30_000 }).toBeGreaterThan(0);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    f = await fit(page, linkSel);
    await keep(page, `minute-pressed-${size.width}`, f);
    expect(f.scrollWidth, `after the press ${size.width}: no sideways pan`).toBe(f.clientWidth);
    // Said, not judged: what the browser logged as an error on these pages.
    console.log(`console errors at ${size.width}: ${JSON.stringify(errors)}`);
  });
}
