/**
 * v1.700.0: a running reply's work sits behind ONE line.
 *
 * The chat used to list a running turn as it happened (the thinking, a
 * "Working for …" line, a row per step, the step it waited on). Now:
 *
 * - closed (the default) there is one line and nothing else: no step row, no
 *   thinking row, no second clock;
 * - the line says what the turn is doing NOW, from the turn's own cards, and
 *   changes with them; a phrase stays up LIVE_HOLD_MS so a step that took a
 *   tenth of a second does not flash;
 * - pressing it shows the rows that were always there; pressing again folds;
 * - a turn with nothing to open is plain text, not a button;
 * - once the answer flows it reads the folded line's own count, and a turn
 *   that did no work shows nothing.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { LIVE_HOLD_MS, LiveActivity, liveNowWords } from "@/components/chat/LiveActivity";
import type { ToolCard } from "@/lib/useChatStream";

const T0 = 1_700_000_000_000;

const readDone: ToolCard = {
  id: "c1",
  name: "read_file",
  status: "done",
  ok: true,
  args: { path: "C:\\work\\harbor.xlsx" },
  startedAt: T0,
  endedAt: T0 + 100,
};
const readRunning: ToolCard = { id: "c1", name: "read_file", status: "running", args: { path: "C:\\work\\harbor.xlsx" } };
const searchRunning: ToolCard = { id: "c2", name: "web_search", status: "running", args: { query: "pier 9 hours" } };

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(T0);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const words = () => screen.getByTestId("live-activity-words").textContent;

describe("liveNowWords", () => {
  it("names the running step in the live rows' own words", () => {
    expect(liveNowWords([readRunning])).toBe("Reading harbor.xlsx…");
    expect(liveNowWords([searchRunning])).toBe("Searching the web for pier 9 hours…");
    // A built-in with words of its own says them; a custom tool says its id.
    expect(liveNowWords([{ id: "x", name: "excel_query", status: "running" }])).toBe("Querying a workbook…");
    expect(liveNowWords([{ id: "y", name: "acme_lookup", status: "running" }])).toBe("Running acme_lookup…");
  });

  it("the newest running step wins; a finished one is never named", () => {
    expect(liveNowWords([readRunning, searchRunning])).toBe("Searching the web for pier 9 hours…");
    expect(liveNowWords([readRunning, { ...searchRunning, status: "done", ok: true }])).toBe("Reading harbor.xlsx…");
    expect(liveNowWords([readDone])).toBeNull();
    expect(liveNowWords([])).toBeNull();
  });

  it("never a full path", () => {
    expect(liveNowWords([readRunning])).not.toContain("C:\\work");
  });
});

describe("LiveActivity", () => {
  it("closed by default: ONE line, and none of the rows behind it", () => {
    render(
      <LiveActivity cards={[readDone, searchRunning]} since={T0} thinking="Checking both sheets." waiting="Thinking…" />,
    );
    expect(words()).toBe("Searching the web for pier 9 hours…");
    expect(screen.getByTestId("live-activity-toggle").getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByTestId("live-activity-rows")).toBeNull();
    expect(screen.queryAllByTestId("work-row")).toHaveLength(0);
    expect(screen.queryByTestId("thinking-disclosure")).toBeNull();
    expect(screen.queryByTestId("live-work-summary")).toBeNull();
    expect(screen.queryByText("harbor.xlsx")).toBeNull();
  });

  it("a press shows the steps and the thinking; another press folds them", () => {
    render(
      <LiveActivity cards={[readDone, searchRunning]} since={T0} thinking="Checking both sheets." waiting="Thinking…" />,
    );
    const toggle = screen.getByTestId("live-activity-toggle");
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const panel = screen.getByTestId("live-activity-rows");
    expect(toggle.getAttribute("aria-controls")).toBe(panel.id);
    const rows = screen.getAllByTestId("work-row");
    expect(rows.map((r) => r.getAttribute("data-state"))).toEqual(["done", "running"]);
    expect(screen.getByText("harbor.xlsx")).toBeTruthy();
    expect(screen.getByTestId("thinking-summary").textContent).toBe("Thinking…");
    // The line above carries the clock and the count: never a second one.
    expect(screen.queryByTestId("live-work-summary")).toBeNull();
    fireEvent.click(toggle);
    expect(screen.queryByTestId("live-activity-rows")).toBeNull();
    expect(screen.queryAllByTestId("work-row")).toHaveLength(0);
  });

  it("nothing to open yet: plain text, not a button, with the turn's clock once it is slow", () => {
    render(<LiveActivity cards={[]} since={T0} waiting="Recalling what’s relevant…" />);
    expect(words()).toBe("Recalling what’s relevant…");
    expect(screen.queryByTestId("live-activity-toggle")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByTestId("turn-clock")).toBeNull();
    act(() => {
      vi.advanceTimersByTime(5_000);
    });
    expect(screen.getByTestId("turn-clock").textContent).toBe("5 s");
  });

  it("the words follow the work, and a quick step stays up long enough to read", () => {
    const view = render(<LiveActivity cards={[]} since={T0} waiting="Thinking…" />);
    expect(words()).toBe("Thinking…");
    act(() => {
      vi.advanceTimersByTime(LIVE_HOLD_MS + 100);
    });
    // "Thinking…" has been up long enough: the step shows at once.
    view.rerender(<LiveActivity cards={[readRunning]} since={T0} waiting="Thinking…" />);
    expect(words()).toBe("Reading harbor.xlsx…");
    // The step ends a tenth of a second later: its words stay for the hold.
    act(() => {
      vi.advanceTimersByTime(100);
    });
    view.rerender(<LiveActivity cards={[readDone]} since={T0} waiting="Thinking…" />);
    expect(words()).toBe("Reading harbor.xlsx…");
    act(() => {
      vi.advanceTimersByTime(LIVE_HOLD_MS - 101);
    });
    expect(words()).toBe("Reading harbor.xlsx…");
    act(() => {
      vi.advanceTimersByTime(2);
    });
    expect(words()).toBe("Thinking…");
  });

  it("steps that came and went inside one hold are skipped: the newest shows", () => {
    const view = render(<LiveActivity cards={[]} since={T0} waiting="Thinking…" />);
    view.rerender(<LiveActivity cards={[readRunning]} since={T0} waiting="Thinking…" />);
    view.rerender(<LiveActivity cards={[readDone, searchRunning]} since={T0} waiting="Thinking…" />);
    expect(words()).toBe("Thinking…");
    act(() => {
      vi.advanceTimersByTime(LIVE_HOLD_MS);
    });
    expect(words()).toBe("Searching the web for pier 9 hours…");
  });

  it("while the answer is written it reads the folded line's own count", () => {
    vi.setSystemTime(T0 + 12_000);
    render(<LiveActivity cards={[readDone]} since={T0} waiting={null} />);
    expect(words()).toBe("Working for 12 s · read 1 file");
    expect(screen.getByTestId("live-activity").getAttribute("data-state")).toBe("count");
    // One clock: the count carries it.
    expect(screen.queryByTestId("turn-clock")).toBeNull();
    act(() => {
      vi.advanceTimersByTime(3_000);
    });
    expect(words()).toBe("Working for 15 s · read 1 file");
  });

  it("a step that starts after the answer began is named again", () => {
    render(<LiveActivity cards={[readDone, searchRunning]} since={T0} waiting={null} />);
    expect(words()).toBe("Searching the web for pier 9 hours…");
    expect(screen.getByTestId("live-activity").getAttribute("data-state")).toBe("now");
  });

  it("a running step's progress report is on the line, beside that step's own words only", () => {
    const scan: ToolCard = {
      id: "c3",
      name: "mcp__files__scan",
      status: "running",
      progress: { progress: 2, total: 5, message: "reading" },
    };
    const view = render(<LiveActivity cards={[scan]} since={T0} waiting="Thinking…" />);
    expect(screen.getByTestId("live-activity-progress").textContent).toBe("· 40% · reading");
    // A newer step with a report of its own starts inside the hold: the line
    // still names the scan, so the newer step's report is not shown beside
    // the scan's words. It shows once the line names the newer step.
    const sync: ToolCard = {
      id: "c4",
      name: "mcp__files__sync",
      status: "running",
      progress: { progress: 7, total: null, message: "" },
    };
    view.rerender(<LiveActivity cards={[{ ...scan, status: "done", ok: true }, sync]} since={T0} waiting="Thinking…" />);
    expect(words()).toBe("files: scan…");
    expect(screen.queryByTestId("live-activity-progress")).toBeNull();
    act(() => {
      vi.advanceTimersByTime(LIVE_HOLD_MS);
    });
    expect(words()).toBe("files: sync…");
    expect(screen.getByTestId("live-activity-progress").textContent).toBe("· step 7");
    // A step with no report has none.
    cleanup();
    render(<LiveActivity cards={[readRunning]} since={T0} waiting="Thinking…" />);
    expect(screen.queryByTestId("live-activity-progress")).toBeNull();
  });

  it("an answer that did no work shows nothing at all", () => {
    const { container } = render(<LiveActivity cards={[]} since={T0} waiting={null} />);
    expect(container.innerHTML).toBe("");
  });

  it("thinking alone can be opened, and reads as finished once the answer flows", () => {
    render(<LiveActivity cards={[]} since={T0} thinking="Working it out." waiting={null} />);
    fireEvent.click(screen.getByTestId("live-activity-toggle"));
    expect(screen.getByTestId("thinking-summary").textContent).toBe("Thoughts");
    expect(screen.queryAllByTestId("work-row")).toHaveLength(0);
  });
});
