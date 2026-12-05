/**
 * Leap 06-c (R4.19): what Jarvis makes in chat is rehearsed first — the page half.
 *
 *  - the change card of a rule, schedule or goal Jarvis made that waits says
 *    "Ready to rehearse" with ONE main button (Rehearse) and two text buttons
 *    (Keep it without rehearsing, Undo); the decoder keeps only its shape;
 *  - Rehearse posts the rehearsal and shows its report on the card; Keep it
 *    without rehearsing posts /rehearsals/live and the card says so;
 *  - a card with no `rehearse` keeps its bordered Undo and shows no section;
 *  - a row's line says what it waits for, with Keep it without rehearsing, or
 *    "Changed since rehearsal"; a live, unchanged row shows nothing;
 *  - the bell's rehearsal.ready row is quiet and opens the chat its report
 *    went to.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    posts: [] as { path: string; body: unknown }[],
    postResponses: {} as Record<string, unknown>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  get: (path: string) => Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0)),
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    return Promise.resolve(api.postResponses[path] ?? { ok: true });
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: React.ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});

vi.mock("@/components/RehearsalReport", () => ({
  RehearsalReport: ({ id }: { id: string }) => <div data-testid="rehearsal-report">{id}</div>,
}));

import { ConfigCards } from "@/components/chat/ConfigCards";
import { RehearseFirstLine } from "@/components/RehearseFirstLine";
import { decodeConfigCards, type ConfigChangeCard } from "@/lib/configCards";
import { toActivity } from "@/components/NotificationBell";

afterEach(() => {
  cleanup();
  api.posts.length = 0;
  for (const k of Object.keys(api.postResponses)) delete api.postResponses[k];
});

const WAITS = "I will rehearse on the next real one and show you before it goes live.";

function card(extra: Record<string, unknown> = {}) {
  return decodeConfigCards([
    {
      kind: "change",
      title: "Rule made",
      key: "reflex.reflex_1",
      label: "Rule “Release notes”",
      old: null,
      new: "When release-done arrives",
      change_id: "rec_1",
      rehearse: {
        kind: "rule",
        id: "reflex_1",
        name: "Release notes",
        mode: "rehearse_next",
        title: "Ready to rehearse",
        words: WAITS,
        junk: "dropped",
      },
      ...extra,
    },
  ]);
}

describe("the card of a record that waits to be kept", () => {
  it("decodes only the section's shape", () => {
    const [c] = card() as ConfigChangeCard[];
    expect(c.rehearse).toEqual({
      kind: "rule",
      id: "reflex_1",
      name: "Release notes",
      mode: "rehearse_next",
      title: "Ready to rehearse",
      words: WAITS,
    });
    const [bad] = decodeConfigCards([
      { kind: "change", key: "k", change_id: "c", rehearse: { kind: "agent", id: "x" } },
    ]) as ConfigChangeCard[];
    expect(bad.rehearse).toBeUndefined();
  });

  it("says Ready to rehearse with Rehearse as the main button and two text buttons", () => {
    render(<ConfigCards cards={card()} onSettle={() => undefined} />);
    const section = screen.getByTestId("ready-to-rehearse");
    expect(section.textContent).toContain("Ready to rehearse");
    expect(section.textContent).toContain(WAITS);
    const rehearse = screen.getByRole("button", { name: "Rehearse" });
    const keep = screen.getByRole("button", { name: "Keep it without rehearsing" });
    const undo = screen.getByRole("button", { name: "Undo" });
    // The main button is the bordered/filled one; the other two are text.
    expect(keep.className).not.toContain("border");
    expect(undo.className).not.toContain("border");
    expect(rehearse.className).not.toBe(keep.className);
    // Rehearse is the PRIMARY button (ui.tsx: primary = btn-accent); the
    // other two are not.
    expect(rehearse.className).toContain("btn-accent");
    expect(keep.className).not.toContain("btn-accent");
    expect(undo.className).not.toContain("btn-accent");
  });

  it("Rehearse starts the rehearsal and shows its report on the card", async () => {
    api.postResponses["/rehearsals"] = { id: "reh_1" };
    render(<ConfigCards cards={card()} onSettle={() => undefined} />);
    fireEvent.click(screen.getByRole("button", { name: "Rehearse" }));
    await waitFor(() => expect(screen.getByTestId("rehearsal-report").textContent).toBe("reh_1"));
    expect(api.posts).toEqual([{ path: "/rehearsals", body: { kind: "rule", id: "reflex_1" } }]);
  });

  it("Keep it without rehearsing makes it live and the card says so", async () => {
    api.postResponses["/rehearsals/live"] = { ok: true, words: "Runs for real." };
    const settled: unknown[] = [];
    render(<ConfigCards cards={card()} onSettle={(_i, next) => settled.push(next)} />);
    fireEvent.click(screen.getByRole("button", { name: "Keep it without rehearsing" }));
    await waitFor(() => expect(screen.getByTestId("ready-to-rehearse-live").textContent).toBe("Runs for real."));
    expect(api.posts).toEqual([{ path: "/rehearsals/live", body: { kind: "rule", id: "reflex_1" } }]);
    expect(settled).toEqual([expect.objectContaining({ kept_live: true })]);
  });

  it("a card with nothing that waits keeps its bordered Undo and no section", () => {
    const plain = decodeConfigCards([
      { kind: "change", title: "Rule made", key: "reflex.r", label: "Rule", old: null, new: "x", change_id: "c" },
    ]);
    render(<ConfigCards cards={plain} onSettle={() => undefined} />);
    expect(screen.queryByTestId("ready-to-rehearse")).toBeNull();
    expect(screen.getByRole("button", { name: "Undo" }).className).toContain("border");
  });

  it("works at 390 px: the section's buttons wrap", () => {
    window.innerWidth = 390;
    render(<ConfigCards cards={card()} onSettle={() => undefined} />);
    const row = screen.getByRole("button", { name: "Rehearse" }).parentElement!;
    expect(row.className).toContain("flex-wrap");
  });
});

describe("a row's line", () => {
  it("says what it waits for, and Keep it without rehearsing posts the live route", async () => {
    const changed = vi.fn();
    render(
      <RehearseFirstLine
        kind="schedule"
        id="sched_1"
        raw={{ mode: "rehearse_next", words: WAITS, changed: false }}
        onChanged={changed}
      />,
    );
    const line = screen.getByTestId("rehearse-first-schedule-sched_1");
    expect(line.textContent).toContain("Ready to rehearse");
    expect(line.textContent).toContain(WAITS);
    fireEvent.click(screen.getByRole("button", { name: "Keep it without rehearsing" }));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(api.posts).toEqual([{ path: "/rehearsals/live", body: { kind: "schedule", id: "sched_1" } }]);
  });

  it("says Changed since rehearsal, and nothing for a live unchanged row", () => {
    const { rerender } = render(
      <RehearseFirstLine kind="workflow" id="wf_1" raw={{ mode: "live", words: "", changed: true }} />,
    );
    expect(screen.getByTestId("rehearse-first-workflow-wf_1").textContent).toBe("Changed since rehearsal");
    rerender(<RehearseFirstLine kind="rule" id="r_1" raw={{ mode: "live", words: "", changed: false }} />);
    expect(screen.queryByTestId("rehearse-first-rule-r_1")).toBeNull();
  });
});

describe("the bell", () => {
  it("rehearsal.ready is one quiet row that opens the chat its report went to", () => {
    const item = toActivity({
      id: "e1",
      type: "rehearsal.ready",
      session_id: null,
      ts: "2026-12-04T09:00:00Z",
      payload: { rehearsal_id: "reh_1", kind: "rule", subject_id: "r", name: "Release notes", status: "ready", thread_id: "chat_1" },
    });
    expect(item).toMatchObject({
      href: "/chat?thread=chat_1",
      title: "Your rule “Release notes” was rehearsed on a real one",
      quiet: true,
    });
    expect(item?.body).toBe("Nothing was changed. Keep it on its report to let it run for real.");
  });

  it("a rehearsal that failed never offers Keep it (a failed report cannot be kept)", () => {
    const item = toActivity({
      id: "e2",
      type: "rehearsal.ready",
      session_id: null,
      ts: "2026-12-04T09:00:00Z",
      payload: { rehearsal_id: "reh_2", kind: "schedule", subject_id: "s", name: "Morning", status: "failed", thread_id: "chat_1" },
    });
    expect(item).toMatchObject({ title: "Your schedule “Morning” could not be rehearsed", quiet: true });
    expect(item?.body).not.toContain("Keep it on its report");
    expect(item?.body).toBe(
      "Nothing was changed. Its report says why: rehearse it again, or keep it without rehearsing.",
    );
  });
});
