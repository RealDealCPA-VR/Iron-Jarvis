// @vitest-environment jsdom
/**
 * Next leaps 20-c (build-out plan R5.11, idea 20 "Every 'I can't' becomes a
 * suggestion"): a note for the next version, on Improvements.
 *
 *  - a thing you asked for that you kept as a note waits at the foot, under
 *    "Asked for, not in Iron Jarvis yet", a quiet group in no count, never
 *    "answered where it lives";
 *  - "Copy for the makers" reads the note's own text (a GET of its own
 *    address, only when pressed) and copies it, posting nothing; a refusal
 *    says the daemon's sentence;
 *  - with a source folder named, "Build it tonight" says what it does,
 *    spends and sends before the press, asks twice, and posts only the
 *    note's own `/build`; blocked, it says why and posts nothing;
 *  - an address that is not the note's own is no copy and no decision.
 *
 * The real ImprovementsInbox; only the network and the event socket are
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const GID = "missgroup_0a1b2c3d4e5f";
const NOTE =
  "A request for the next version of Iron Jarvis: send a fax\nAsked for 3 times; each time Iron Jarvis had no feature for it.\nIron Jarvis also looked it up as: fax a document; fax machine";
const SAYS =
  "Queues one night task in your source folder that tries to build it on a branch of its own; Iron Jarvis commits it there and nothing is merged or pushed. It spends the plan usage of the model the night shift uses for that folder (a pay-per-use model only within your monthly limit), and the note for the makers, Local only ways left out, is sent to that model.";
const NOTHING =
  "Every way this request was put names someone or repeats your own words, so there is nothing to copy.";

const H = vi.hoisted(() => ({
  inbox: {} as unknown,
  posts: [] as string[],
  gets: [] as string[],
  refuse: "" as string,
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
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      if (path === "/improvements/night") return { offer: null, night: null };
      if (path === `/capability/misses/${GID}/note-text`) {
        if (H.refuse) throw new ApiError(H.refuse, 409);
        return { id: GID, text: NOTE, chars: NOTE.length };
      }
      return JSON.parse(JSON.stringify(H.inbox));
    }),
    post: vi.fn(async (path: string) => {
      H.posts.push(path);
      return { id: GID, status: "queued", note: "Queued for tonight. It waits under Fixes to Iron Jarvis itself." };
    }),
    put: vi.fn(async () => ({})),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import type React from "react";
import { ImprovementsInbox, PRESS_AGAIN, SECOND_PRESS_AFTER_MS } from "@/components/improvements/ImprovementsInbox";
import { decodeInbox, groupsToShow, isDecisionPath, makersNote, type ImprovementItem } from "@/lib/improvements";

function note(accept: Record<string, unknown> | null = null, extra: Record<string, unknown> = {}) {
  return {
    id: `missing_note:${GID}`,
    kind: "missing_note",
    ref: GID,
    title: "Asked 3 times: send a fax",
    about: "",
    why: "Kept as a note for the next version on 20 November. Copy for the makers copies the request, how many times you asked and the words Iron Jarvis looked it up with, never your own words, and you send it yourself: Iron Jarvis sends nothing.",
    evidence: [],
    created_at: "2026-11-20T10:00:00",
    detail: null,
    accept,
    decline: null,
    home: null,
    extra: { count: 3, note_path: `/capability/misses/${GID}/note-text`, copy_label: "Copy for the makers", ...extra },
  };
}

function build(blocked = "") {
  return {
    label: "Build it tonight", method: "POST", path: `/capability/misses/${GID}/build`, body: {},
    note: SAYS, confirm: true, blocked,
  };
}

function inbox(items: unknown[]) {
  return {
    items,
    groups: [{ kind: "missing_note", label: "Asked for, not in Iron Jarvis yet", count: items.length, shown: items.length, quiet: true }],
    total: 0,
    unreadable: [],
    hidden: [],
    results: [],
  };
}

let copied: string[] = [];

beforeEach(() => {
  H.posts = [];
  H.gets = [];
  H.refuse = "";
  H.inbox = inbox([note()]);
  copied = [];
  Object.assign(navigator, { clipboard: { writeText: vi.fn(async (t: string) => void copied.push(t)) } });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("a note for the next version", () => {
  it("waits at the foot under its heading, in no count, and is never 'answered where it lives'", async () => {
    render(<ImprovementsInbox />);
    const group = await screen.findByTestId("improvements-group-missing_note");
    expect(group.textContent).toContain("Asked for, not in Iron Jarvis yet");
    expect(within(group).getByText("Asked 3 times: send a fax")).toBeTruthy();
    expect(within(group).queryByTestId("improvement-offer-only")).toBeNull();
    expect(within(group).queryByTestId("improvement-accept")).toBeNull();
    const shown = groupsToShow(decodeInbox(H.inbox), new Set());
    expect(shown.map((g) => [g.kind, g.quiet, g.waiting])).toEqual([["missing_note", true, 1]]);
  });

  it("Copy for the makers reads the note's own text only when pressed and copies it, posting nothing", async () => {
    render(<ImprovementsInbox />);
    const copy = await screen.findByTestId("improvement-makers-copy");
    expect(copy.textContent).toBe("Copy for the makers");
    expect(H.gets).not.toContain(`/capability/misses/${GID}/note-text`);
    fireEvent.click(copy);
    await waitFor(() => expect(copied).toEqual([NOTE]));
    await screen.findByText("Copied");
    expect(H.posts).toEqual([]);
  });

  it("a note with nothing to copy says the daemon's sentence and copies nothing", async () => {
    H.refuse = NOTHING;
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-makers-copy"));
    expect((await screen.findByTestId("improvement-makers-said")).textContent).toBe(NOTHING);
    expect(screen.getByTestId("improvement-makers-copy").textContent).toBe("Could not copy");
    expect(copied).toEqual([]);
  });

  it("Build it tonight says what it does, spends and sends, asks twice, and posts the note's own route", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    H.inbox = inbox([note(build())]);
    render(<ImprovementsInbox />);
    expect((await screen.findByTestId("improvement-does")).textContent).toBe(SAYS);
    const press = screen.getByTestId("improvement-accept") as HTMLButtonElement;
    expect(press.textContent).toBe("Build it tonight");
    fireEvent.click(press);
    expect(H.posts).toEqual([]);
    expect(press.textContent).toBe(PRESS_AGAIN);
    now += SECOND_PRESS_AFTER_MS + 1;
    fireEvent.click(press);
    await waitFor(() => expect(H.posts).toEqual([`/capability/misses/${GID}/build`]));
    await waitFor(() =>
      expect(screen.getByTestId("improvements-note").textContent).toBe(
        "Queued for tonight. It waits under Fixes to Iron Jarvis itself.",
      ),
    );
  });

  it("a blocked Build it tonight says why and posts nothing", async () => {
    const off = "Build it tonight needs Self-development, which is off.";
    H.inbox = inbox([note(build(off))]);
    render(<ImprovementsInbox />);
    expect((await screen.findByTestId("improvement-blocked")).textContent).toBe(off);
    const press = screen.getByTestId("improvement-accept") as HTMLButtonElement;
    expect(press.disabled).toBe(true);
    fireEvent.click(press);
    expect(H.posts).toEqual([]);
  });

  it("only the note's own address is a copy, and /build its only new decision", () => {
    const item = decodeInbox(inbox([note()])).items[0] as ImprovementItem;
    expect(makersNote(item)).toEqual({ path: `/capability/misses/${GID}/note-text`, label: "Copy for the makers" });
    expect(makersNote({ ...item, extra: { ...item.extra, note_path: "/settings" } })).toBeNull();
    expect(makersNote({ ...item, extra: { ...item.extra, note_path: "/capability/misses/missgroup_other/note-text" } })).toBeNull();
    expect(makersNote({ ...item, kind: "missing" })).toBeNull();
    expect(isDecisionPath(`/capability/misses/${GID}/build`)).toBe(true);
    expect(isDecisionPath(`/capability/misses/${GID}/note-text`)).toBe(false);
    expect(isDecisionPath(`/capability/misses/${GID}/build/x`)).toBe(false);
  });
});
