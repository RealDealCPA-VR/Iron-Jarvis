/**
 * Leap 08-c: a goal wakes when something relevant happens, and stays quiet
 * otherwise.
 *
 *  - The Autonomy card says what wakes a goal ("Wakes when …"), how often it
 *    woke and ran, a quiet try's line and a widened gap, each in the daemon's
 *    words; a goal that reports to a chat says when it tells you, with one
 *    press, "Tell me less" (POST /goals/{id}/tell), then Undo
 *    (POST /undo/{action_id}); and back, "Tell me when something changes".
 *  - Nothing at all for a goal that wakes on nothing and reports nowhere.
 *  - A goal's report in a chat offers "Tell me less" with its Undo; another
 *    kind's report does not.
 *  - The words are the canon's (VOCABULARY.md).
 *
 * Only the network (lib/api) is a double.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({ posts: [] as { path: string; body: unknown }[] }));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  get: vi.fn(async () => ({})),
  post: vi.fn(async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    if (path.endsWith("/tell")) return { previous: "on_change", action_id: "act_1", goal: {} };
    return { ok: true };
  }),
}));

import { GoalWakeLine } from "@/components/GoalWakeLine";
import { ReportLine } from "@/components/chat/ReportLine";
import { TELL_ME_CHANGES, TELL_ME_LESS, TOLD_LESS, tellPressLabel } from "@/lib/goalWake";

const DASH = join(__dirname, "..");
const read = (p: string) => readFileSync(join(DASH, p), "utf-8").replace(/\r\n/g, "\n");

/** H-12: the daemon's line for a try Tell me less kept to itself (`goals/wake.ASKED_LESS_WORDS`). */
const ASKED_LESS = "You asked it to tell you less, so it did not tell you about its last try.";

const wake = {
  words: "Wakes when a watcher on a web page sees example.org/prices change.",
  counts_words: "Woke 40 times, ran 6.",
  quiet_words: "Its last try found nothing new, so it did not tell you.",
  widened_words: "",
  tell: "on_change",
  tell_words: "Tells you when a try changes something (at most 3 times a day) and when it finishes.",
};

beforeEach(() => {
  H.posts.length = 0;
});
afterEach(() => cleanup());

describe("GoalWakeLine", () => {
  it("says what wakes the goal, how often it woke and ran, and its quiet try", () => {
    render(<GoalWakeLine goalId="g1" wake={wake} reports />);
    expect(screen.getByTestId("goal-wake-g1").textContent).toBe(wake.words);
    const lines = screen.getAllByTestId("goal-wake-line-g1").map((n) => n.textContent);
    expect(lines).toEqual([wake.counts_words, wake.quiet_words]);
    expect(screen.getByTestId("goal-tell-g1").textContent).toContain(wake.tell_words);
  });

  it("Tell me less changes when it tells you, and Undo puts it back", async () => {
    const changed = vi.fn();
    render(<GoalWakeLine goalId="g1" wake={wake} reports onChanged={changed} />);
    fireEvent.click(screen.getByTestId("goal-tell-press-g1"));
    await waitFor(() => expect(screen.getByTestId("goal-tell-g1").textContent).toContain(TOLD_LESS));
    expect(H.posts[0]).toEqual({ path: "/goals/g1/tell", body: { tell: "less" } });
    fireEvent.click(screen.getByTestId("goal-tell-undo-g1"));
    await waitFor(() => expect(H.posts[1]).toEqual({ path: "/undo/act_1", body: {} }));
    await waitFor(() => expect(screen.getByTestId("goal-tell-press-g1").textContent).toContain(TELL_ME_LESS));
    expect(changed).toHaveBeenCalledTimes(2);
  });

  it("a try Tell me less kept to itself says so in its own words, never as a try that found nothing new (H-12)", () => {
    const told = {
      ...wake,
      tell: "less",
      tell_words: "Tells you only when it finishes or needs you.",
      quiet_words: ASKED_LESS,
    };
    render(<GoalWakeLine goalId="g6" wake={told} reports />);
    const lines = screen.getAllByTestId("goal-wake-line-g6").map((n) => n.textContent);
    expect(lines).toEqual([wake.counts_words, ASKED_LESS]);
    expect(lines).not.toContain(wake.quiet_words);
    cleanup();
    // No chat: nothing was held back from one.
    render(<GoalWakeLine goalId="g7" wake={told} reports={false} />);
    expect(screen.getAllByTestId("goal-wake-line-g7").map((n) => n.textContent)).toEqual([wake.counts_words]);
  });

  it("a card whose quiet reason is unknown or empty shows no quiet line, never the nothing-new words (H-14)", () => {
    // The daemon sends "" for a reason it does not know (`wake.QUIET_LINES`);
    // the card draws what it is sent and adds no words of its own.
    for (const [id, quiet] of [["g8", ""], ["g9", "   "], ["g10", undefined]] as const) {
      render(<GoalWakeLine goalId={id} wake={{ ...wake, quiet_words: quiet }} reports />);
      const lines = screen.getAllByTestId(`goal-wake-line-${id}`).map((n) => n.textContent);
      expect(lines).toEqual([wake.counts_words]);
      expect(screen.getByTestId(`goal-wake-${id}`).parentElement?.textContent ?? "").not.toContain("nothing new");
      cleanup();
    }
  });

  it("a goal set to tell less offers the way back", () => {
    expect(tellPressLabel("less")).toBe(TELL_ME_CHANGES);
    render(<GoalWakeLine goalId="g2" wake={{ ...wake, tell: "less" }} reports />);
    expect(screen.getByTestId("goal-tell-press-g2").textContent).toContain(TELL_ME_CHANGES);
  });

  it("shows nothing for a goal that wakes on nothing and reports nowhere, and no quiet line without a chat", () => {
    const { container } = render(<GoalWakeLine goalId="g3" wake={{ tell: "on_change" }} reports={false} />);
    expect(container.textContent).toBe("");
    cleanup();
    render(<GoalWakeLine goalId="g4" wake={wake} reports={false} />);
    expect(screen.getAllByTestId("goal-wake-line-g4").map((n) => n.textContent)).toEqual([wake.counts_words]);
    expect(screen.queryByTestId("goal-tell-g4")).toBeNull();
    cleanup();
    // Once nothing wakes it, how often it woke is not shown.
    const { container: after } = render(
      <GoalWakeLine goalId="g5" wake={{ ...wake, words: "" }} reports={false} />,
    );
    expect(after.textContent).toBe("");
  });

  it("sits on the Autonomy goal card, in its lines", () => {
    const page = read("app/autonomy/page.tsx");
    const lines = page.slice(page.indexOf("goal-lines-"), page.indexOf("</dl>", page.indexOf("goal-lines-")));
    expect(lines).toContain("<GoalWakeLine goalId={g.id} wake={g.wake} reports={!!g.reports_to}");
  });
});

describe("ReportLine for a goal", () => {
  it("offers Tell me less, then its Undo", async () => {
    render(<ReportLine from={{ kind: "goal", id: "g1", name: "quotes", href: "/autonomy", outcome: "Not yet" }} />);
    fireEvent.click(screen.getByTestId("report-tell-less"));
    await waitFor(() => expect(screen.getByTestId("report-told-less").textContent).toContain(TOLD_LESS));
    expect(H.posts[0]).toEqual({ path: "/goals/g1/tell", body: { tell: "less" } });
    fireEvent.click(screen.getByTestId("report-tell-less-undo"));
    await waitFor(() => expect(screen.getByTestId("report-tell-less")).toBeTruthy());
    expect(H.posts[1]).toEqual({ path: "/undo/act_1", body: {} });
  });

  it("another kind's report does not", () => {
    render(<ReportLine from={{ kind: "schedule", id: "s1", name: "Friday prices", href: "/schedules" }} />);
    expect(screen.queryByTestId("report-tell-less")).toBeNull();
  });
});

describe("the words", () => {
  it("are in the canon", () => {
    const vocab = read("../VOCABULARY.md");
    for (const w of ["a watcher on a web page", "Wakes when", TELL_ME_LESS, TELL_ME_CHANGES, ASKED_LESS]) {
      expect(vocab).toContain(w);
    }
  });
});
