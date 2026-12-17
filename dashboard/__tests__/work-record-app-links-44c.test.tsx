/**
 * Next leaps 44-c (idea 44, master plan R5.36): the draft appears in both.
 *
 * A task Claude desktop handed Jarvis and the Claude desktop chat it came
 * from point at each other in the work record (the daemon's
 * `workmap/app_links`): the run reads "From Claude desktop, in the chat
 * “…”" (opening the chat's own row on the Memory page), and the chat reads
 * "Handed to Jarvis: “…”" (opening the run). One row component draws both,
 * on the Memory page, a focused piece and a client's page.
 */

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import { EntryRow } from "@/components/memory/WorkByFolder";
import { HANDED_LEAD, LINKS_SHOWN, askedInLead, decodeEntries, decodeLinks } from "@/lib/workRecord";

const CHAT_ID = "outside:claude-chat:r:rchat_1";
const RUN = {
  id: "run:session_1", kind: "run", ref: "session_1", title: "ask what we decided for Hartley's and draft the follow-up",
  tool: "", origin: "app:claude-desktop", outcome: "completed", local_only: false,
  files: [{ name: "follow-up.md", path: "C:\\Projects\\Hartleys follow-up\\follow-up.md", how: "made" }],
  files_total: 1, note: "", updated_at: null, link: "/sessions/session_1",
  linked: [{ how: "asked_in", app: "claude-desktop", title: "Hartley's follow-up",
             href: "/memory?work=" + encodeURIComponent(CHAT_ID) }],
};
const CHAT = {
  id: CHAT_ID, kind: "outside", ref: "claude-chat:r:rchat_1", title: "Hartley's follow-up", tool: "Claude Chat",
  origin: "", outcome: "", local_only: false, files: [], files_total: 0, note: "Jarvis drafted the follow-up.",
  updated_at: null, link: "",
  linked: [{ how: "handed", app: "claude-desktop", title: "ask what we decided for Hartley's and draft the follow-up",
             href: "/sessions/session_1" }],
};

afterEach(cleanup);

function row(raw: object) {
  const [entry] = decodeEntries({ entries: [raw] }).entries;
  render(
    <ul>
      <EntryRow entry={entry} />
    </ul>,
  );
  return entry;
}

describe("the run and the chat point at each other", () => {
  it("the run says which app asked and opens the chat it came from", () => {
    row(RUN);
    const line = screen.getByTestId("work-asked-in");
    expect(line.textContent).toBe("From Claude desktop, in the chat “Hartley's follow-up”");
    const link = within(line).getByRole("link");
    expect(link.getAttribute("href")).toBe("/memory?work=" + encodeURIComponent(CHAT_ID));
    expect(screen.queryByTestId("work-handed")).toBeNull();
  });

  it("the chat says what it handed Jarvis and opens the run", () => {
    row(CHAT);
    const line = screen.getByTestId("work-handed");
    expect(line.textContent).toBe(`${HANDED_LEAD} “ask what we decided for Hartley's and draft the follow-up”`);
    expect(within(line).getByRole("link").getAttribute("href")).toBe("/sessions/session_1");
    expect(screen.queryByTestId("work-asked-in")).toBeNull();
  });

  it("a run from an app with no chat on record still says which app asked", () => {
    row({ ...RUN, linked: [] });
    expect(screen.getByTestId("work-asked-in").textContent).toBe("From Claude desktop");
  });

  it("a chat that is not on record is named without a link", () => {
    row({ ...RUN, linked: [{ ...RUN.linked[0], href: "" }] });
    const line = screen.getByTestId("work-asked-in");
    expect(line.textContent).toBe("From Claude desktop, in the chat “Hartley's follow-up”");
    expect(within(line).queryByRole("link")).toBeNull();
  });

  it("two chats and two tasks are each named and opened", () => {
    row({ ...RUN, linked: [RUN.linked[0], { ...RUN.linked[0], title: "Second", href: "/memory?work=x" }] });
    expect(screen.getByTestId("work-asked-in").textContent).toBe(
      "From Claude desktop, in the chats “Hartley's follow-up”, “Second”",
    );
    cleanup();
    row({ ...CHAT, linked: [CHAT.linked[0], { ...CHAT.linked[0], title: "Tidy", href: "/sessions/s2" }] });
    expect(within(screen.getByTestId("work-handed")).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
      "/sessions/session_1",
      "/sessions/s2",
    ]);
  });

  it("a row of any other kind says nothing new", () => {
    row({ ...RUN, origin: "schedule:nightly", linked: [] });
    expect(screen.queryByTestId("work-asked-in")).toBeNull();
    cleanup();
    row({ ...CHAT, linked: [] });
    expect(screen.queryByTestId("work-handed")).toBeNull();
  });
});

describe("decoding", () => {
  it("keeps only links it can show, opens only addresses inside the app, and at most the cap", () => {
    const got = decodeLinks([
      { how: "asked_in", app: "codex", title: "Plan", href: "https://elsewhere.example/x" },
      { how: "other", title: "x", href: "/a" },
      { how: "handed", title: "", href: "/a" },
      "not a link",
      ...Array.from({ length: LINKS_SHOWN + 3 }, (_, i) => ({ how: "handed", title: `t${i}`, href: `/sessions/s${i}` })),
    ]);
    expect(got[0]).toEqual({ how: "asked_in", app: "codex", title: "Plan", href: "" });
    expect(got).toHaveLength(LINKS_SHOWN);
  });

  it("an older daemon's row (no origin, no links) decodes to none", () => {
    const { origin: _o, linked: _l, ...old } = RUN;
    const [entry] = decodeEntries({ entries: [old] }).entries;
    expect(entry.origin).toBe("");
    expect(entry.linked).toEqual([]);
    expect(askedInLead(entry)).toBe("");
  });
});
