// @vitest-environment jsdom
/**
 * Problem reports 2c: "Send this to the Iron Jarvis team" on Improvements.
 *
 *  - the card shows the report word for word (everything that would be sent);
 *  - Copy report copies the report and its link, and sends nothing;
 *  - Send presses the card's own route, then opens the page its answer names,
 *    and ONLY when that page is this repository's issues on GitHub;
 *  - Not now presses its own route and opens nothing.
 *
 * The real ImprovementsInbox; only the network and the event socket are
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const FP = "b685288d274c";
const PREVIEW = `A fault in Iron Jarvis: read_document [${FP}]\n\n- tool: read_document\n- kind: harness`;
const ISSUE = "https://github.com/RealDealCPA-VR/Iron-Jarvis/issues/new?template=from-jarvis.yml";

const H = vi.hoisted(() => ({
  inbox: {} as unknown,
  posts: [] as string[],
  answer: {} as unknown,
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
    get: vi.fn(async (path: string) =>
      JSON.parse(JSON.stringify(path === "/improvements/night" ? { offer: null, night: null } : H.inbox)),
    ),
    post: vi.fn(async (path: string) => {
      H.posts.push(path);
      return H.answer;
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
import { ImprovementsInbox } from "@/components/improvements/ImprovementsInbox";
import { isDecisionPath, reportOpenUrl } from "@/lib/improvements";

function card() {
  return {
    id: `report:${FP}`,
    kind: "report",
    ref: FP,
    title: "Something is broken inside “read document”",
    about: "",
    why: "Seen 3 times in the last 7 days.",
    evidence: [],
    created_at: "2026-11-29T10:00:00",
    detail: null,
    accept: {
      label: "Send to the Iron Jarvis team", method: "POST", path: `/problem-reports/${FP}/send`, body: {},
      note: "Opens a ready-made report on GitHub in your browser.", confirm: false, blocked: "",
    },
    decline: {
      label: "Not now", method: "POST", path: `/problem-reports/${FP}/dismiss`, body: {},
      note: "", confirm: false, blocked: "",
    },
    home: null,
    extra: { preview: PREVIEW, copy: `${PREVIEW}\n\nFile it here: ${ISSUE}`, fingerprint: FP, page_only_accept: true },
  };
}

let opened: string[] = [];
let copied: string[] = [];

beforeEach(() => {
  H.posts = [];
  H.inbox = {
    items: [card()], groups: [{ kind: "report", label: "Problems you can send to the Iron Jarvis team", count: 1, shown: 1 }],
    total: 1, unreadable: [], hidden: [], results: [],
  };
  opened = [];
  copied = [];
  vi.spyOn(window, "open").mockImplementation((url?: string | URL) => {
    opened.push(String(url));
    return null;
  });
  Object.assign(navigator, { clipboard: { writeText: vi.fn(async (t: string) => void copied.push(t)) } });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("a problem you can send to the Iron Jarvis team", () => {
  it("shows the report word for word", async () => {
    render(<ImprovementsInbox />);
    const pre = await screen.findByTestId("improvement-report-preview");
    expect(pre.textContent).toBe(PREVIEW);
  });

  it("Copy report copies the report and its link and sends nothing", async () => {
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-report-copy"));
    await waitFor(() => expect(copied).toEqual([`${PREVIEW}\n\nFile it here: ${ISSUE}`]));
    await screen.findByText("Copied");
    expect(H.posts).toEqual([]);
    expect(opened).toEqual([]);
  });

  it("Send presses its own route, then opens the page the answer names", async () => {
    H.answer = { id: FP, status: "opened", open_url: ISSUE, existing: false, note: "A ready-made report opened." };
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-accept"));
    await waitFor(() => expect(opened).toEqual([ISSUE]));
    expect(H.posts).toEqual([`/problem-reports/${FP}/send`]);
  });

  it("never opens a page that is not this repository's issues", async () => {
    H.answer = { id: FP, status: "opened", open_url: "https://evil.example/x", note: "" };
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-accept"));
    await waitFor(() => expect(H.posts).toEqual([`/problem-reports/${FP}/send`]));
    expect(opened).toEqual([]);
    expect(reportOpenUrl({ open_url: "https://github.com/someone-else/repo/issues/1" })).toBe("");
    expect(reportOpenUrl({ open_url: "https://github.com/RealDealCPA-VR/Iron-Jarvis/issues/42" })).toBe(
      "https://github.com/RealDealCPA-VR/Iron-Jarvis/issues/42",
    );
  });

  it("Not now presses its own route and opens nothing", async () => {
    H.answer = { id: FP, status: "dismissed", note: "Iron Jarvis won't show this again unless it keeps happening." };
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-decline"));
    await waitFor(() => expect(H.posts).toEqual([`/problem-reports/${FP}/dismiss`]));
    expect(opened).toEqual([]);
  });

  it("its two routes are decisions the page may press, and nothing else under them", () => {
    expect(isDecisionPath(`/problem-reports/${FP}/send`)).toBe(true);
    expect(isDecisionPath(`/problem-reports/${FP}/dismiss`)).toBe(true);
    expect(isDecisionPath(`/problem-reports/${FP}/delete`)).toBe(false);
    expect(isDecisionPath("/problem-reports/../settings")).toBe(false);
  });
});
