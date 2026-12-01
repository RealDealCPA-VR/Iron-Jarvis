import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Next leaps 15-b: That's wrong for every kind of memory, LOOKED AT in a real
 * browser (the review of 15-b: "the new surfaces were never opened at 390 px
 * or at desktop width").
 *
 * Against the scratch daemon (fresh home, offline mock model), a saved chat
 * whose newest reply carries a "From memory" list with a recap of three long
 * lines, an earlier chat and a note kept in a memory base. At 390 × 844 and
 * 1280 × 900:
 *
 *   - the box opens from "From memory: N" inside the window, with no sideways
 *     pan, and every press of a fix sits inside it;
 *   - a recap's That's wrong lists its lines ("Which line is wrong?"), each
 *     wholly inside the box; Withdraw it waits for a pick; the done row says
 *     "Withdrawn." with the line, "That line won't come back in a later
 *     recap." and Undo (the recap fix is STUBBED in the browser: the fresh
 *     home has no recap row to withdraw);
 *   - an earlier chat's Don't bring this up again and a note's correction
 *     go to the REAL daemon (it checks the item was this reply's, through
 *     the saved chat), and say "Won't be brought up again.", "Your words are
 *     kept as a preference.", "It is not changed where it is kept." and
 *     "Open where it is kept";
 *   - the Memory page's "Not brought up again" card lists both (real
 *     daemon), Use again has Undo, and a Use again that could not be
 *     recorded (stubbed) says "This one can't be undone here.".
 *
 * Screenshots go to IJ_MEMFIX_OUT when it is set.
 */

const DAEMON = `http://127.0.0.1:${process.env.IJ_E2E_DAEMON_PORT || 8807}`;
const OUT = process.env.IJ_MEMFIX_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 900 },
] as const;

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
};
async function answer(route: Route, body: unknown): Promise<void> {
  await route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
}

const RECAP_LINES = [
  "Done: Reconciled the March bank statement against the ledger and saved the result as recon_march_final_v2.xlsx in the folder",
  "Decided: The 310.40 deposit from the second week of March is treated as a customer refund, not as income",
  "Open: The 1,250.00 deposit is waiting on the owner, who will ask the bank where it came from",
];

function usedList(stamp: string) {
  return [
    {
      kind: "recap",
      id: `chat:recap-${stamp}`,
      label: "March reconciliation for the Hartleys household accounts",
      when: "",
      href: "",
      fix: ["correct", "forget"],
      shaped: true,
      lines: RECAP_LINES,
    },
    {
      kind: "chat",
      id: `chat-old-${stamp}`,
      label: "Oak shelves delivery address and the supplier's Friday schedule",
      when: "",
      href: "",
      fix: ["correct", "exclude"],
      shaped: true,
    },
    {
      kind: "note",
      id: `notes:https://notes.example.invalid/p/${stamp}`,
      label: "Supplier list with addresses and phone numbers",
      when: "",
      href: "",
      fix: ["correct", "exclude"],
      shaped: false,
      where: `https://notes.example.invalid/p/${stamp}`,
    },
  ];
}

async function shot(page: Page, name: string) {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: join(OUT, `${name}.png`) });
}

async function noPan(page: Page, label: string) {
  const pan = await page.evaluate(() => {
    const el = document.scrollingElement || document.documentElement;
    return { sw: el.scrollWidth, vw: window.innerWidth };
  });
  expect.soft(pan.sw, `${label}: no sideways pan`).toBeLessThanOrEqual(pan.vw);
}

/** Every element matched inside the window and inside the box, sideways. */
async function inside(page: Page, sel: string, label: string) {
  const got = await page.evaluate((s) => {
    const box = document.querySelector('[data-testid="memory-used-popup"]')?.getBoundingClientRect();
    const els = Array.from(document.querySelectorAll(s)).map((e) => e.getBoundingClientRect());
    return {
      vw: window.innerWidth,
      vh: window.innerHeight,
      box: box ? { left: box.left, right: box.right, top: box.top, bottom: box.bottom } : null,
      els: els.map((r) => ({ left: r.left, right: r.right, w: r.width, h: r.height })),
    };
  }, sel);
  expect(got.box, `${label}: the box is open`).not.toBeNull();
  const b = got.box!;
  expect.soft(b.left, `${label}: box left`).toBeGreaterThanOrEqual(0);
  expect.soft(b.right, `${label}: box right`).toBeLessThanOrEqual(got.vw);
  expect.soft(b.top, `${label}: box top`).toBeGreaterThanOrEqual(0);
  expect.soft(b.bottom, `${label}: box bottom`).toBeLessThanOrEqual(got.vh);
  expect.soft(got.els.length, `${label}: ${sel} is drawn`).toBeGreaterThan(0);
  for (const r of got.els) {
    expect.soft(r.left, `${label}: ${sel} left`).toBeGreaterThanOrEqual(b.left - 0.5);
    expect.soft(r.right, `${label}: ${sel} right`).toBeLessThanOrEqual(b.right + 0.5);
  }
}

for (const size of SIZES) {
  const tag = `${size.width}x${size.height}`;
  test.describe(`at ${tag}`, () => {
    test.use({ viewport: { width: size.width, height: size.height } });

    test(`the From memory box and the Memory page's card fit, and every fix says what it did`, async ({
      page,
      request,
    }) => {
      const errors: string[] = [];
      page.on("console", (m) => {
        if (m.type() === "error") errors.push(m.text());
      });
      page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
      const stamp = `${size.width}${Date.now()}`;
      const used = usedList(stamp);
      const turnId = `turn-fit-${stamp}`;
      const t = await request.put(`${DAEMON}/chat/threads/new`, {
        data: {
          title: `From memory fit ${tag}`,
          messages: [
            { role: "user", content: "Where do the oak shelves get delivered, and what is still open for March?" },
            {
              role: "assistant",
              content: "Larsen delivers the oak shelves to 1 Old Road on Fridays. The 1,250.00 deposit is still open.",
              turnId,
              used,
            },
          ],
        },
      });
      expect(t.ok()).toBe(true);
      const threadId = ((await t.json()) as { id: string }).id;

      // The recap fix is stubbed (no recap row in a fresh home); every other
      // kind goes to the real daemon.
      const recapBodies: Record<string, unknown>[] = [];
      await page.route(`${DAEMON}/memory/used/fix`, async (route) => {
        const req = route.request();
        if (req.method() !== "POST") return route.continue();
        const body = (req.postDataJSON() || {}) as Record<string, unknown>;
        if (body.kind !== "recap") return route.continue();
        recapBodies.push(body);
        return answer(route, { ok: true, state: "withdrawn", action_id: "act-fit-recap", summary: "", kept: "" });
      });

      await page.goto(`/chat?thread=${threadId}`);
      const line = page.getByTestId("memory-used-line");
      await expect(line).toBeVisible({ timeout: 120_000 });
      await line.click();
      const box = page.getByTestId("memory-used-popup");
      await expect(box).toBeVisible();
      await box.hover(); // held while the pointer is on it
      await inside(page, '[data-testid="memory-used-item"]', `${tag} opened`);
      await noPan(page, `${tag} opened`);
      await shot(page, `memfix-${tag}-1-opened`);

      // A recap: pick the ONE wrong line.
      const recap = box.locator('[data-testid="memory-used-item"][data-kind="recap"]');
      await recap.getByTestId("memory-used-wrong").click();
      await expect(recap.getByText("Which line is wrong?")).toBeVisible();
      const withdraw = recap.getByTestId("memory-used-forget");
      await expect(withdraw).toHaveText("Withdraw it");
      await expect(withdraw).toBeDisabled();
      await inside(page, '[data-testid="memory-used-line-pick"]', `${tag} recap lines`);
      await inside(page, '[data-testid="memory-used-right"]', `${tag} recap field`);
      await noPan(page, `${tag} recap lines`);
      await shot(page, `memfix-${tag}-2-recap-lines`);
      await recap.getByTestId("memory-used-line-pick").nth(1).click();
      await expect(withdraw).toBeEnabled();
      await withdraw.click();
      const recapDone = recap.getByTestId("memory-used-done");
      await expect(recapDone).toContainText("Withdrawn.");
      await expect(recapDone).toContainText("That line won't come back in a later recap.");
      await expect(recapDone).toContainText(RECAP_LINES[1]);
      await expect(recap.getByTestId("memory-used-undo")).toBeVisible();
      expect(recapBodies.map((b) => b.line)).toEqual([RECAP_LINES[1]]);
      await box.hover();
      await inside(page, '[data-testid="memory-used-done"]', `${tag} recap done`);
      await shot(page, `memfix-${tag}-3-recap-done`);

      // An earlier chat: not brought up again (the real daemon).
      const chat = box.locator('[data-testid="memory-used-item"][data-kind="chat"]');
      await chat.getByTestId("memory-used-wrong").click();
      await expect(chat.getByTestId("memory-used-forget")).toHaveText("Don't bring this up again");
      await inside(page, '[data-testid="memory-used-forget"]', `${tag} chat presses`);
      await chat.getByTestId("memory-used-forget").click();
      await expect(chat.getByTestId("memory-used-done")).toContainText("Won't be brought up again.", { timeout: 20_000 });
      await expect(chat.getByTestId("memory-used-undo")).toBeVisible();

      // A note: the owner's words (the real daemon); never edited where it lives.
      const note = box.locator('[data-testid="memory-used-item"][data-kind="note"]');
      await expect(note.getByText("Open where it is kept")).toBeVisible();
      await note.getByTestId("memory-used-wrong").click();
      await note.getByTestId("memory-used-right").fill("Larsen's supplier address is 12 High Street");
      await note.getByTestId("memory-used-save").click();
      const noteDone = note.getByTestId("memory-used-done");
      await expect(noteDone).toContainText("Fixed.", { timeout: 20_000 });
      await expect(noteDone).toContainText("Your words are kept as a preference.");
      await expect(noteDone).toContainText("It is not changed where it is kept.");
      await box.hover();
      await inside(page, '[data-testid="memory-used-done"]', `${tag} all done`);
      await noPan(page, `${tag} all done`);
      await shot(page, `memfix-${tag}-4-all-done`);

      // The Memory page: both are listed, with Use again.
      let useAgainCalls = 0;
      await page.route(`${DAEMON}/memory/excluded/*/use-again`, async (route) => {
        if (route.request().method() !== "POST") return route.continue();
        useAgainCalls += 1;
        if (useAgainCalls === 1) return route.continue(); // the real daemon: with Undo
        return answer(route, { ok: true, item: {}, action_id: "" }); // could not be recorded
      });
      await page.goto("/memory");
      const list = page.getByTestId("not-brought-up-list");
      await expect(list).toBeVisible({ timeout: 120_000 });
      await expect(list.getByTestId("not-brought-up-item").filter({ hasText: "Oak shelves delivery" }).first()).toBeVisible();
      await expect(list.getByTestId("not-brought-up-item").filter({ hasText: "Supplier list" }).first()).toBeVisible();
      await list.getByTestId("not-brought-up-item").first().scrollIntoViewIfNeeded();
      await noPan(page, `${tag} memory page`);
      await shot(page, `memfix-${tag}-5-memory-card`);
      const rows = list.getByTestId("not-brought-up-item");
      await rows.nth(0).getByTestId("not-brought-up-use-again").click();
      await expect(rows.nth(0).getByTestId("not-brought-up-undo")).toBeVisible({ timeout: 20_000 });
      await rows.nth(1).getByTestId("not-brought-up-use-again").click();
      await expect(rows.nth(1).getByTestId("not-brought-up-no-undo")).toHaveText("This one can't be undone here.");
      const fit = await page.evaluate(() =>
        Array.from(document.querySelectorAll('[data-testid="not-brought-up-item"]')).map((e) => {
          const r = e.getBoundingClientRect();
          return { left: r.left, right: r.right, vw: window.innerWidth };
        }),
      );
      for (const r of fit) {
        expect.soft(r.left, `${tag} memory row left`).toBeGreaterThanOrEqual(0);
        expect.soft(r.right, `${tag} memory row right`).toBeLessThanOrEqual(r.vw);
      }
      await noPan(page, `${tag} memory page after`);
      await shot(page, `memfix-${tag}-6-memory-use-again`);
      if (OUT) writeFileSync(join(OUT, `memfix-${tag}-console.txt`), errors.join("\n"));
    });
  });
}
