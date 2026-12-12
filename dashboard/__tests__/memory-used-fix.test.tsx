/**
 * Next leaps 15-b (master plan R3.20, decision D-15.2): That's wrong works
 * for every kind of memory, from the "From memory" box.
 *
 * - Every item that offers a fix has That's wrong: the right words (Save) or
 *   its second press, which fits the kind: Forget it (a memory entry),
 *   Withdraw it (a recap), Don't bring this up again (a note, an earlier
 *   chat, an agent run, a file, earlier work, project knowledge).
 * - Every kind but a preference goes through the daemon's ONE door,
 *   `POST /memory/used/fix`, naming the reply's turn (and chat) so the daemon
 *   can check the item was this reply's; a preference keeps its own route.
 * - Done says what happened ("Withdrawn.", "Won't be brought up again.",
 *   "Fixed." and "Your words are kept as a preference."), with Undo through
 *   the journal, or plainly that it can't be undone here.
 * - A note is never edited (D-15.2): it says so and opens where it lives.
 * - Without the reply's turn, only a preference can be fixed.
 * - The Memory page lists what is not brought up again, with Use again.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  posts: [] as { path: string; body: Record<string, unknown> }[],
  patches: [] as { path: string; body: Record<string, unknown> }[],
  dels: [] as string[],
  gets: [] as string[],
  postResponses: {} as Record<string, unknown>,
  getResponses: {} as Record<string, unknown>,
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    API_BASE: "",
    ijToken: () => "",
    get: async (path: string) => {
      H.gets.push(path);
      const r = H.getResponses[path];
      if (r === undefined) throw new ApiError(`unmocked GET ${path}`, 404);
      return r;
    },
    post: async (path: string, body: Record<string, unknown>) => {
      H.posts.push({ path, body });
      const r = H.postResponses[path];
      if (r instanceof Error) throw r;
      return r ?? {};
    },
    patch: async (path: string, body: Record<string, unknown>) => {
      H.patches.push({ path, body });
      return { action_id: "act-pref" };
    },
    del: async (path: string) => {
      H.dels.push(path);
      return { action_id: "act-pref" };
    },
  };
});

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import { MemoryUsed } from "@/components/chat/MemoryUsed";
import { NotBroughtUp, decodeExcluded } from "@/components/memory/NotBroughtUp";
import {
  EXCLUDE,
  EXCLUDED,
  FIX_ROUTE,
  KEPT_AS_PREFERENCE,
  LINE_STAYS_OUT,
  NOT_EDITED,
  NO_UNDO,
  OPEN_WHERE,
  WITHDRAW,
  WITHDRAWN,
  WHICH_LINE,
  WRONG,
  canFix,
  decodeMemoryUsed,
  fixBody,
  otherFix,
  type MemoryUsedItem,
} from "@/lib/memoryUsed";

function item(kind: MemoryUsedItem["kind"], id: string, label: string, fix: string[], extra: object = {}) {
  return decodeMemoryUsed([{ kind, id, label, when: "", href: "", fix, shaped: true, ...extra }])[0];
}

function openBox(props: Partial<Parameters<typeof MemoryUsed>[0]> & { items: MemoryUsedItem[] }) {
  render(<MemoryUsed turnId="turn-1" threadId="chat-1" {...props} />);
  fireEvent.click(screen.getByTestId("memory-used-line"));
  return screen.getByTestId("memory-used-popup");
}

function row(box: HTMLElement, kind: string): HTMLElement {
  const li = within(box)
    .getAllByTestId("memory-used-item")
    .find((el) => el.getAttribute("data-kind") === kind);
  if (!li) throw new Error(`no ${kind} item`);
  return li;
}

beforeEach(() => {
  H.posts.length = 0;
  H.patches.length = 0;
  H.dels.length = 0;
  H.gets.length = 0;
  H.postResponses = {};
  H.getResponses = {};
});

afterEach(() => cleanup());

describe("That's wrong for every kind", () => {
  it("withdraws ONE recap line the owner picks, through the one door, then offers Undo", async () => {
    H.postResponses[FIX_ROUTE] = { ok: true, state: "withdrawn", action_id: "act-1" };
    const recap = item("recap", "chat:abc", "March reconciliation", ["correct", "forget"], {
      lines: ["Done: Reconciled the March statement", "Decided: The 310.40 deposit is a refund"],
    });
    const box = openBox({ items: [recap] });
    const li = row(box, "recap");
    fireEvent.click(within(li).getByTestId("memory-used-wrong"));
    expect(within(li).getByTestId("memory-used-lines").getAttribute("aria-label")).toBe(WHICH_LINE);
    const second = within(li).getByTestId("memory-used-forget") as HTMLButtonElement;
    expect(second.textContent).toBe(WITHDRAW);
    // No line picked yet: nothing can be withdrawn.
    expect(second.disabled).toBe(true);
    fireEvent.click(second);
    expect(H.posts).toEqual([]);
    const picks = within(li).getAllByTestId("memory-used-line-pick");
    expect(picks.map((b) => b.textContent)).toEqual(recap.lines);
    fireEvent.click(picks[1]);
    expect(picks[1].getAttribute("aria-pressed")).toBe("true");
    expect(second.disabled).toBe(false);
    fireEvent.click(second);
    const done = await within(li).findByTestId("memory-used-done");
    expect(done.textContent).toContain(WITHDRAWN);
    expect(done.textContent).toContain("Decided: The 310.40 deposit is a refund");
    expect(done.textContent).toContain(LINE_STAYS_OUT);
    expect(H.posts).toEqual([
      {
        path: FIX_ROUTE,
        body: {
          turn_id: "turn-1",
          thread_id: "chat-1",
          kind: "recap",
          item_id: "chat:abc",
          action: "forget",
          line: "Decided: The 310.40 deposit is a refund",
        },
      },
    ]);
    expect(H.dels).toEqual([]);
    expect(within(li).getByTestId("memory-used-undo")).toBeTruthy();
    fireEvent.click(within(li).getByTestId("memory-used-undo"));
    await waitFor(() => expect(H.posts.map((p) => p.path)).toContain("/undo/act-1"));
  });

  it("starts a one-line recap on its only line", async () => {
    H.postResponses[FIX_ROUTE] = { ok: true, state: "withdrawn", action_id: "act-1" };
    const recap = item("recap", "chat:abc", "March reconciliation", ["correct", "forget"], {
      lines: ["Done: Reconciled the March statement"],
    });
    const li = row(openBox({ items: [recap] }), "recap");
    fireEvent.click(within(li).getByTestId("memory-used-wrong"));
    expect(within(li).getByTestId("memory-used-line-pick").getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(within(li).getByTestId("memory-used-forget"));
    await within(li).findByTestId("memory-used-done");
    expect(H.posts[0].body.line).toBe("Done: Reconciled the March statement");
    expect(fixBody(item("chat", "c1", "x", ["exclude"]), "exclude", "t", "", "", "a line")).not.toHaveProperty("line");
  });

  it("does not bring an earlier chat up again, and keeps the right words as a preference", async () => {
    H.postResponses[FIX_ROUTE] = { ok: true, state: "fixed", action_id: "act-2", kept: "12 High Street" };
    const chat = item("chat", "chat-old", "Office move", ["correct", "exclude"]);
    const box = openBox({ items: [chat] });
    const li = row(box, "chat");
    fireEvent.click(within(li).getByTestId("memory-used-wrong"));
    expect(within(li).getByTestId("memory-used-forget").textContent).toBe(EXCLUDE);
    fireEvent.change(within(li).getByTestId("memory-used-right"), { target: { value: "Our office is at 12 High Street" } });
    fireEvent.click(within(li).getByTestId("memory-used-save"));
    await waitFor(() => expect(within(li).getByTestId("memory-used-done").textContent).toContain(KEPT_AS_PREFERENCE));
    expect(H.posts[0].body).toEqual({
      turn_id: "turn-1",
      thread_id: "chat-1",
      kind: "chat",
      item_id: "chat-old",
      action: "correct",
      text: "Our office is at 12 High Street",
    });
  });

  it("says a note is not changed where it is kept, and opens it there", async () => {
    H.postResponses[FIX_ROUTE] = { ok: true, state: "excluded", action_id: "" };
    const note = item("note", "notion:p1", "Supplier list", ["correct", "exclude"], {
      where: "https://notes.example.invalid/p/1",
    });
    const box = openBox({ items: [note] });
    const li = row(box, "note");
    const open = within(li).getByText(OPEN_WHERE) as HTMLAnchorElement;
    expect(open.getAttribute("href")).toBe("https://notes.example.invalid/p/1");
    expect(open.getAttribute("target")).toBe("_blank");
    fireEvent.click(within(li).getByTestId("memory-used-wrong"));
    fireEvent.click(within(li).getByTestId("memory-used-forget"));
    const done = await within(li).findByTestId("memory-used-done");
    expect(done.textContent).toContain(EXCLUDED);
    expect(done.textContent).toContain(NOT_EDITED);
    // Nothing could be recorded: it says so plainly instead of offering Undo.
    expect(done.textContent).toContain(NO_UNDO);
    expect(within(li).queryByTestId("memory-used-undo")).toBeNull();
  });

  it("keeps a preference on its own route", async () => {
    const pref = item("preference", "les_1", "Prices in dollars", ["correct", "forget"]);
    const box = openBox({ items: [pref] });
    const li = row(box, "preference");
    fireEvent.click(within(li).getByTestId("memory-used-wrong"));
    fireEvent.click(within(li).getByTestId("memory-used-forget"));
    await within(li).findByTestId("memory-used-done");
    expect(H.dels).toEqual(["/memory/preferences/les_1"]);
    expect(H.posts).toEqual([]);
  });

  it("in an agent run's box, a preference is fixed through the one door with the run's session (H-19)", async () => {
    // The daemon checks the item was given to THAT run (POST /memory/used/fix
    // with session_id); a preference's own route would change any preference.
    const pref = item("preference", "les_1", "Prices in dollars", ["correct", "forget"]);
    const box = openBox({ items: [pref], turnId: "", sessionId: "run-1" });
    const li = row(box, "preference");
    fireEvent.click(within(li).getByTestId("memory-used-wrong"));
    fireEvent.click(within(li).getByTestId("memory-used-forget"));
    await within(li).findByTestId("memory-used-done");
    expect(H.dels).toEqual([]);
    expect(H.patches).toEqual([]);
    expect(H.posts).toEqual([
      { path: FIX_ROUTE, body: { turn_id: "", kind: "preference", item_id: "les_1", action: "forget", thread_id: "chat-1", session_id: "run-1" } },
    ]);
  });

  it("offers no fix on a kind the reply cannot name without its turn", () => {
    const chat = item("chat", "chat-old", "Office move", ["correct", "exclude"]);
    const pref = item("preference", "les_1", "Prices in dollars", ["correct", "forget"]);
    render(<MemoryUsed items={[chat, pref]} />);
    fireEvent.click(screen.getByTestId("memory-used-line"));
    const box = screen.getByTestId("memory-used-popup");
    expect(within(row(box, "chat")).queryByText(WRONG)).toBeNull();
    expect(within(row(box, "preference")).getByText(WRONG)).toBeTruthy();
    expect(canFix(chat, "")).toBe(false);
    expect(canFix(chat, "turn-1")).toBe(true);
  });

  it("shows a refusal from the daemon and changes nothing on screen", async () => {
    const err = Object.assign(new Error("That was not in what this reply was given, so nothing was changed."), {
      status: 404,
    });
    H.postResponses[FIX_ROUTE] = err;
    const work = item("work", "chat:w1", "Payroll for June", ["correct", "exclude"]);
    const box = openBox({ items: [work] });
    const li = row(box, "work");
    fireEvent.click(within(li).getByTestId("memory-used-wrong"));
    fireEvent.click(within(li).getByTestId("memory-used-forget"));
    const said = await within(li).findByTestId("memory-used-error");
    expect(said.textContent).toContain("not in what this reply was given");
    expect(within(li).queryByTestId("memory-used-done")).toBeNull();
  });

  it("reads only the fixes it knows and a note's https address", () => {
    const [a, b] = decodeMemoryUsed([
      { kind: "note", id: "n1", label: "A", fix: ["exclude", "delete", "correct"], where: "javascript:alert(1)" },
      { kind: "chat", id: "c1", label: "B", fix: ["exclude"], where: "https://x.example.invalid/" },
    ]);
    expect(a.fix).toEqual(["exclude", "correct"]);
    expect(a.where).toBeUndefined();
    expect(b.where).toBeUndefined();
    // Only a recap carries its lines, and only strings.
    const [r, c] = decodeMemoryUsed([
      { kind: "recap", id: "r1", label: "R", fix: ["forget"], lines: ["Done: a", 7, "", "Open: b"] },
      { kind: "chat", id: "c2", label: "C", fix: ["exclude"], lines: ["Done: a"] },
    ]);
    expect(r.lines).toEqual(["Done: a", "Open: b"]);
    expect(c.lines).toBeUndefined();
    expect(otherFix(item("memory", "m1", "x", ["correct", "forget"]))?.action).toBe("forget");
    expect(otherFix(item("recap", "r1", "x", ["correct", "forget"]))?.words).toBe(WITHDRAW);
    expect(otherFix(item("file", "f1", "x", ["correct", "exclude"]))?.words).toBe(EXCLUDE);
  });
});

describe("the Memory page's list of what is not brought up again", () => {
  it("is hidden while it is empty", async () => {
    H.getResponses["/memory/excluded"] = { count: 0, items: [] };
    const { container } = render(<NotBroughtUp />);
    await waitFor(() => expect(H.gets).toContain("/memory/excluded"));
    await act(async () => {
      await Promise.resolve();
    });
    expect(container.textContent).toBe("");
  });

  it("lists every one with its count, and Use again has Undo", async () => {
    H.getResponses["/memory/excluded"] = {
      count: 2,
      items: [
        { id: "excl_1", kind: "chat", ref: "c1", label: "Office move", href: "/chat?thread=c1", created_at: "" },
        { id: "excl_2", kind: "note", ref: "n1", label: "Supplier list", href: "", created_at: "" },
      ],
    };
    H.postResponses["/memory/excluded/excl_1/use-again"] = { ok: true, action_id: "act-9" };
    render(<NotBroughtUp />);
    const list = await screen.findByTestId("not-brought-up-list");
    expect(within(list).getAllByTestId("not-brought-up-item")).toHaveLength(2);
    expect(screen.getByTestId("not-brought-up-count").textContent).toBe("2");
    fireEvent.click(within(list).getAllByTestId("not-brought-up-use-again")[0]);
    const undo = await screen.findByTestId("not-brought-up-undo");
    expect(H.posts[0].path).toBe("/memory/excluded/excl_1/use-again");
    expect(screen.getByTestId("not-brought-up-count").textContent).toBe("1");
    fireEvent.click(undo);
    await waitFor(() => expect(H.posts.map((p) => p.path)).toContain("/undo/act-9"));
  });

  it("says plainly when Use again cannot be undone here", async () => {
    H.getResponses["/memory/excluded"] = {
      count: 1,
      items: [{ id: "excl_1", kind: "chat", ref: "c1", label: "Office move", href: "", created_at: "" }],
    };
    H.postResponses["/memory/excluded/excl_1/use-again"] = { ok: true, action_id: "" };
    render(<NotBroughtUp />);
    fireEvent.click(await screen.findByTestId("not-brought-up-use-again"));
    expect((await screen.findByTestId("not-brought-up-no-undo")).textContent).toBe(NO_UNDO);
    expect(screen.queryByTestId("not-brought-up-undo")).toBeNull();
  });

  it("decodes only known kinds and safe links", () => {
    const got = decodeExcluded({
      count: 3,
      items: [
        { id: "a", kind: "chat", label: "x", href: "javascript:alert(1)" },
        { id: "b", kind: "secret", label: "y" },
        { id: "c", kind: "note", label: "z", href: "https://n.example.invalid/" },
      ],
    });
    expect(got?.items.map((r) => [r.id, r.href])).toEqual([
      ["a", ""],
      ["c", "https://n.example.invalid/"],
    ]);
  });
});
