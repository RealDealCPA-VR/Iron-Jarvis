/**
 * Idea 39, phase 39-c: when a schedule reports, on its Schedules row.
 *
 *  - A schedule that runs a task and reports to a chat says when it reports
 *    (Every time / Only when something changed / A short line when nothing
 *    changed); a change calls POST /reports/when and then offers Undo, which
 *    puts back what it was (the daemon's `previous`).
 *  - A record that is not a task schedule (no `when`) shows no choice.
 *  - The words are the daemon's own table (`agents/report_shape.
 *    REPORT_WHEN_WORDS`).
 *
 * Only the network (lib/api) is a double.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({ posts: [] as { path: string; body: unknown }[], was: "always" }));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  get: vi.fn(async () => ({})),
  post: vi.fn(async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    const b = body as { when: string };
    const out = { ok: true, previous: H.was, when: b.when };
    H.was = b.when;
    return out;
  }),
}));

import { ReportsTo } from "@/components/ReportsTo";
import { REPORT_WHEN_WORDS } from "@/lib/reports";

const DASH = join(__dirname, "..");
const read = (p: string) => readFileSync(join(DASH, p), "utf-8").replace(/\r\n/g, "\n");
const TO = { thread_id: "chat_1", title: "Supplier prices" };

beforeEach(() => {
  H.posts.length = 0;
  H.was = "always";
});
afterEach(() => cleanup());

describe("When it reports", () => {
  it("changes when a task schedule reports, then undoes it", async () => {
    const changed = vi.fn();
    render(<ReportsTo kind="schedule" id="sched_1" to={TO} when="always" onChanged={changed} />);
    const pick = screen.getByTestId("reports-when") as HTMLSelectElement;
    expect(pick.value).toBe("always");
    expect(pick.getAttribute("aria-label")).toBe("When it reports");
    expect(screen.getByText("Only when something changed")).toBeTruthy();
    fireEvent.change(pick, { target: { value: "changed" } });
    await waitFor(() => expect(screen.getByTestId("reports-when-undo")).toBeTruthy());
    expect(H.posts[0]).toEqual({ path: "/reports/when", body: { kind: "schedule", id: "sched_1", when: "changed" } });
    expect((screen.getByTestId("reports-when") as HTMLSelectElement).value).toBe("changed");
    expect(changed).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("reports-when-undo"));
    await waitFor(() => expect(H.posts.length).toBe(2));
    expect(H.posts[1].body).toEqual({ kind: "schedule", id: "sched_1", when: "always" });
    await waitFor(() => expect(screen.queryByTestId("reports-when-undo")).toBeNull());
  });

  it("shows no choice for a record that is not a task schedule", () => {
    render(<ReportsTo kind="watcher" id="sentinel_1" to={TO} />);
    expect(screen.queryByTestId("reports-when")).toBeNull();
  });

  it("uses the daemon's words, and the Schedules row passes a task schedule's value", () => {
    const py = read("../src/iron_jarvis/agents/report_shape.py");
    for (const words of Object.values(REPORT_WHEN_WORDS)) expect(py).toContain(`"${words}"`);
    expect(read("app/schedules/page.tsx")).toContain(
      'when={s.kind === "task" ? String(s.report_when ?? "always") : undefined}',
    );
  });
});
