import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/**
 * Next leaps 40-c ("the day as it happened"), LOOKED AT in a real browser at
 * 390 × 844 and 1280 × 900: Activity › Your day › As it happened.
 *
 * A day is written straight into the scratch daemon's fresh database (the
 * tables the daemon itself writes: two chats, one Local only, three replies,
 * a schedule's run, a run that needs you, one still going, their events, a
 * report, a workflow's end, a run's file change, a file change a reply in
 * "Supplier prices" made (40-b's stamp), a message that reply sent, and two
 * the run sent in a row), then the page
 * reads it through the daemon's OWN `GET /changes/day?story=1`, as the door
 * chat's "what did you do today?" opens it.
 *
 * At each size: every entry is there in time order, each change names its
 * chat or run beside its time, linked (40-c review), each message sent sits
 * at its own time naming its chat or run (the run's two in a row as one
 * span, "10:06 am to 10:15 am"), the page never pans
 * sideways (scrollWidth = clientWidth), and every entry, change row and the
 * By place / As it happened switch sits inside the window; By place then
 * shows 40-a's view and writes its address. `IJ_DAY_STORY_OUT=<folder>`
 * writes the measurements and a screenshot per case. `IJ_E2E_DB` names the
 * scratch daemon's database when it is not this config's fresh home.
 */

const HERE = __dirname;
const DB = process.env.IJ_E2E_DB || join(HERE, ".home", ".ironjarvis", "ironjarvis.db");
const OUT = process.env.IJ_DAY_STORY_OUT || "";

const SIZES = [
  { width: 390, height: 844 },
  { width: 1280, height: 900 },
] as const;

const SEED_PY = `
import json, sys
from datetime import datetime, time as dtime, timedelta, timezone
from iron_jarvis.core.db import make_engine, session_scope
from iron_jarvis.core.models import (AgentRun, ChatThreadRecord, EventRecord, Session, SessionStatus,
                                     ToolInvocation, UndoJournal)
from iron_jarvis.settings import records_day as RD
eng = make_engine(sys.argv[1])
day = RD.today_local()
def at(h, m=0):
    return datetime.combine(day, dtime(h, m)).astimezone().astimezone(timezone.utc).replace(tzinfo=None)
n = [0]
def ev(db, etype, when, sid=None, **payload):
    n[0] += 1
    db.add(EventRecord(id=f"evt_fit_story_{n[0]}", type=etype, session_id=sid, payload_json=json.dumps(payload),
                       created_at=when))
with session_scope(eng) as db:
    db.add(ChatThreadRecord(id="chat_fit_sp", title="Supplier prices for the spring catalogue and every shop we buy from"))
    db.add(ChatThreadRecord(id="chat_fit_lo", title="Garden plans", setup_json=json.dumps({"local_only": True})))
    for h, m, tid in [(9, 0, "chat_fit_sp"), (9, 2, "chat_fit_sp"), (11, 0, "chat_fit_lo")]:
        db.add(AgentRun(session_id="chat", thread_id=tid, created_at=at(h, m),
                        finished_at=at(h, m) + timedelta(seconds=40)))
    nightly = Session(task="back up the books", origin="schedule:Nightly backup", status=SessionStatus.COMPLETED,
                      outcome="completed", created_at=at(2, 0), finished_at=at(2, 3))
    tidy = Session(task="Tidy the quarterly reports and write a summary of every change made to each of the twelve files",
                   origin="user_task", workspace_path=sys.argv[2], status=SessionStatus.COMPLETED,
                   outcome="needs_you", created_at=at(10, 0), finished_at=at(10, 20))
    going = Session(task="Long tidy", status=SessionStatus.ACTIVE, created_at=at(16, 0))
    db.add_all([nightly, tidy, going])
    db.flush()
    for s in (nightly, tidy, going):
        ev(db, "session.created", s.created_at, s.id, task=s.task, agent="builder", workspace="")
    for s in (nightly, tidy):
        ev(db, "session.completed", s.finished_at, s.id, status="completed", summary="", origin=s.origin,
           project_id=None, outcome=s.outcome, chat_thread_id=None)
    ev(db, "chat.thread_updated", at(2, 4), thread_id="chat_fit_sp", who="report", entries=1)
    ev(db, "workflow.completed", at(11, 10), workflow="Weekly tidy", status="completed", run_id="wfr_fit")
    change = ToolInvocation(session_id=tidy.id, agent_run_id="r_fit", tool="write_file", ok=True, output="wrote",
                            reversibility="reversible", created_at=at(10, 5))
    db.add(change)
    db.flush()
    db.add(UndoJournal(action_id=change.id, session_id=tidy.id, agent_run_id="r_fit", tool="write_file",
                       kind="file_delete", reversible=True,
                       pre_inline=json.dumps({"path": "quarterly-summary-of-every-shop-we-buy-from.txt",
                                              "mode": "raw", "data": None})))
    db.add(ToolInvocation(session_id=tidy.id, agent_run_id="r_fit", tool="notify", ok=True, output="sent",
                          reversibility="irreversible", created_at=at(10, 6)))
    # 40-c review: the run sends again with nothing between (one entry, a span),
    # and a reply in "Supplier prices" sends at 9:06 (its own time, its own chat)
    db.add(ToolInvocation(session_id=tidy.id, agent_run_id="r_fit", tool="notify", ok=True, output="sent",
                          reversibility="irreversible", created_at=at(10, 15)))
    db.add(ToolInvocation(session_id="chat", agent_run_id="chat", thread_id="chat_fit_sp", tool="notify", ok=True,
                          output="sent", reversibility="irreversible", created_at=at(9, 6)))
    # 40-c review: a reply in "Supplier prices" made a file; 40-b stamps its chat on the call
    said = ToolInvocation(session_id="chat", agent_run_id="chat", thread_id="chat_fit_sp", tool="write_file",
                          ok=True, output="wrote", reversibility="reversible", created_at=at(9, 5))
    db.add(said)
    db.flush()
    db.add(UndoJournal(action_id=said.id, session_id="chat", agent_run_id="chat", tool="write_file",
                       kind="file_delete", reversible=True,
                       pre_inline=json.dumps({"path": "spring-price-notes.txt", "mode": "raw", "data": None})))
    db.commit()
print(json.dumps({"ok": True}))
`;

type Fit = {
  scrollWidth: number;
  clientWidth: number;
  boxes: { sel: string; left: number; right: number; width: number }[];
};

async function fit(page: Page, selectors: string[]): Promise<Fit> {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const boxes = sels.flatMap((sel) =>
      [...document.querySelectorAll(sel)].map((el) => {
        const r = el.getBoundingClientRect();
        return { sel, left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width) };
      }),
    );
    return { scrollWidth: de.scrollWidth, clientWidth: de.clientWidth, boxes };
  }, selectors);
}

function inside(f: Fit, what: string): void {
  expect(f.scrollWidth, `${what}: no sideways pan`).toBe(f.clientWidth);
  expect(f.boxes.length, `${what}: measured something`).toBeGreaterThan(0);
  for (const b of f.boxes) {
    expect(b.left, `${what}: ${b.sel} left`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${what}: ${b.sel} right`).toBeLessThanOrEqual(f.clientWidth);
  }
}

async function save(page: Page, name: string, f: Fit): Promise<void> {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(f, null, 2));
  await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: true });
}

test.describe.configure({ mode: "serial" });

test.beforeAll(() => {
  const ws = join(HERE, ".home", "day-story-reports");
  mkdirSync(ws, { recursive: true });
  execFileSync("uv", ["run", "--no-sync", "python", "-c", SEED_PY, DB, ws], {
    cwd: resolve(HERE, "..", ".."),
    stdio: ["ignore", "pipe", "pipe"],
  });
});

const IN_ORDER = [
  "The schedule “Nightly backup” ran",
  "A report came into “Supplier prices",
  "You asked in “Supplier prices",
  "spring-price-notes.txt",
  "Can't be undone: it left this PC (a message sent)",
  "The run “Tidy the quarterly reports",
  "quarterly-summary-of-every-shop-we-buy-from.txt",
  "Can't be undone: it left this PC (a message sent)",
  "You asked in “Garden plans”",
  "The workflow “Weekly tidy” ran",
  "The run “Long tidy” started",
];

for (const size of SIZES) {
  test.describe(`${size.width} × ${size.height}`, () => {
    test.use({ viewport: size });

    test("as it happened: every entry in time order, inside the window; By place beside it", async ({ page }) => {
      const errors: string[] = [];
      const said: string[] = [];
      page.on("pageerror", (e) => errors.push(e.message));
      page.on("console", (m) => {
        if (m.type() === "error" || m.type() === "warning") said.push(`${m.type()}: ${m.text()}`);
      });
      await page.goto("/activity?view=day&order=time");
      const story = page.getByTestId("day-story");
      await expect(story).toBeVisible({ timeout: 120_000 });
      await expect(page.getByTestId("day-order-time")).toHaveAttribute("aria-pressed", "true");
      const rows = story.locator('[data-testid="day-story-entry"], [data-testid="day-change"]');
      await expect(rows).toHaveCount(IN_ORDER.length);
      const texts = await rows.allInnerTexts();
      IN_ORDER.forEach((words, i) => expect(texts[i], `entry ${i}`).toContain(words));
      await expect(story).toContainText("Needs you");
      await expect(story).toContainText("Can't be undone: it left this PC (a message sent)");
      await expect(story.getByText("You asked in “Supplier prices", { exact: false })).toHaveAttribute(
        "href", "/chat?thread=chat_fit_sp",
      );
      // 40-c review: each change names its chat or its run beside its time, linked.
      const chatChange = story.getByTestId("day-change").filter({ hasText: "spring-price-notes.txt" });
      await expect(chatChange.getByTestId("day-change-place")).toHaveAttribute("href", "/chat?thread=chat_fit_sp");
      await expect(chatChange.getByTestId("day-change-place")).toContainText("Supplier prices");
      const runChange = story.getByTestId("day-change").filter({ hasText: "quarterly-summary-of-every-shop" });
      await expect(runChange.getByTestId("day-change-place")).toHaveAttribute("href", /^\/sessions\//);
      await expect(runChange.getByTestId("day-change-place")).toContainText("Tidy the quarterly reports");
      // 40-c review: what cannot be undone sits at its own time, linked to and
      // naming its own chat or run; the run's two sends in a row are one span.
      const sends = story.locator('[data-testid="day-story-entry"][data-kind="cannot"]');
      await expect(sends).toHaveCount(2);
      await expect(sends.nth(0)).toContainText("9:06 am");
      await expect(sends.nth(0).getByTestId("day-story-place")).toContainText("Supplier prices");
      await expect(sends.nth(0).locator("a")).toHaveAttribute("href", "/chat?thread=chat_fit_sp");
      await expect(sends.nth(1)).toContainText("10:06 am to 10:15 am");
      await expect(sends.nth(1).getByTestId("day-story-place")).toContainText("Tidy the quarterly reports");
      await expect(sends.nth(1).locator("a")).toHaveAttribute("href", /^\/sessions\//);
      const parts = [
        '[data-testid="day-story"]',
        '[data-testid="day-story-entry"]',
        // each entry's words and its time, not only the row that holds them
        '[data-testid="day-story-entry"] > span',
        '[data-testid="day-story-entry"] a',
        '[data-testid="day-change"]',
        '[data-testid="day-change"] > *',
        '[data-testid="day-change"] button',
        '[data-testid="day-change-place"]',
        '[data-testid="day-story-place"]',
        '[data-testid="day-order"]',
        '[data-testid="day-order"] button',
      ];
      const f = await fit(page, parts);
      await save(page, `as-it-happened-${size.width}`, f);
      inside(f, "as it happened");

      await page.getByTestId("day-order-place").click();
      await expect(page.getByTestId("day-group").first()).toBeVisible();
      expect(new URL(page.url()).search).toBe("?view=day");
      const g = await fit(page, ['[data-testid="day-group"]', '[data-testid="day-cannot"]', '[data-testid="day-order"]']);
      await save(page, `by-place-${size.width}`, g);
      inside(g, "by place");
      if (OUT) writeFileSync(join(OUT, `console-${size.width}.txt`), said.join("\n"));
      expect(errors, "no page error").toEqual([]);
      // React's warnings (a repeated key, a bad prop) are this page's own mistakes.
      expect(said.filter((t) => /Warning:|Encountered two children|unique "key"/.test(t)), "no React warning").toEqual([]);
    });
  });
}
