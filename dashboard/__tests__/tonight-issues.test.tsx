/**
 * 26-c (R3.11): GitHub issues on the Tonight list (lib/nightIssues,
 * components/harness/TonightIssues, the task row in TonightList).
 *
 *  - an issue labelled by someone else (D-26.2) is an OFFER: "Labelled by
 *    sam: queue it?", its number and title as plain text; Queue it posts
 *    queue true, Not now queue false — nothing else is sent;
 *  - a task made from an issue says "From issue #12" with its title, and a
 *    link only to a GitHub issue page;
 *  - each folder has ONE switch "Queue issues labelled jarvis" (folded, off
 *    until pressed); pressing it posts {folder, on}; a refusal is said under
 *    that folder; a folder that is on says its repository and why a read
 *    failed;
 *  - an older Iron Jarvis that sends no `issues` shows no offers and an
 *    empty part.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    list: null as unknown,
    calls: [] as [string, string, unknown][],
    refuse: "" as string,
  };
});
vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(["GET", p, undefined]);
    if (p === "/build/night") return Promise.resolve(api.list);
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: (p: string, b?: unknown) => {
    api.calls.push(["POST", p, b]);
    if (api.refuse) return Promise.reject(new api.ApiError(api.refuse, 409));
    return Promise.resolve({ label: "jarvis", folders: [], offers: [] });
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({ ok: true }),
}));
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], usable: [], data: { models: [] }, loading: false, error: null, reload: () => {} }),
}));

import { TonightList } from "@/components/harness/TonightList";
import { decodeList } from "@/lib/nightShift";
import { ISSUE_SWITCH_WORDS, decodeIssuesPart, issueLink, switchFolders } from "@/lib/nightIssues";

function task(id: string, over: Record<string, unknown> = {}) {
  return {
    id, folder: "C:\\work\\shop", words: `Task ${id}`, provider: "", model: "", team: false, try_on: [],
    position: 1, state: "queued", thread_id: "", turn_id: "", branch: "", notes: [],
    created_at: "2026-11-30T18:00:00Z", updated_at: "2026-11-30T18:00:00Z", started_at: null, ended_at: null,
    ...over,
  };
}

const OFFER = {
  id: "github.com/acme/proj#14", folder: "C:\\work\\shop", ref: "acme/proj#14", number: 14,
  title: "<b>Make the cart faster</b>", url: "https://github.com/acme/proj/issues/14", labelled_by: "sam",
  state: "offered", task_id: "", created_at: null,
};

function listOf(tasks: unknown[], issues: Record<string, unknown> | null = {}) {
  const base: Record<string, unknown> = {
    tasks,
    window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
    limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
    emergency_stop: false,
    room: { on: true, ready: null, engine: "", reason: "", asks: [] },
  };
  if (issues !== null) base.issues = { label: "jarvis", folders: [], offers: [], ...issues };
  return base;
}

beforeEach(() => {
  api.calls = [];
  api.refuse = "";
  api.list = listOf([]);
});
afterEach(() => cleanup());

const posts = (path: string) => api.calls.filter(([m, p]) => m === "POST" && p === path).map(([, , b]) => b);

describe("Tonight's GitHub issues", () => {
  it("an issue labelled by someone else is offered, and only your press queues it", async () => {
    api.list = listOf([], { folders: [{ folder: "C:\\work\\shop", on: true, label: "jarvis", repo: "acme/proj", last_read_at: null, problem: "" }], offers: [OFFER] });
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    const row = await screen.findByTestId("tonight-offer-14");
    expect(row.textContent).toContain("Labelled by sam: queue it?");
    // The title is plain text: never markup.
    expect(row.textContent).toContain("#14 <b>Make the cart faster</b>");
    expect(row.querySelector("b")).toBeNull();
    expect(posts("/build/night/issues/offer")).toEqual([]);
    fireEvent.click(screen.getByTestId("tonight-offer-queue-14"));
    await waitFor(() => expect(posts("/build/night/issues/offer")).toEqual([{ id: OFFER.id, queue: true }]));
    // The row stays busy (both buttons disabled) until that answer lands; a
    // click on a disabled button does nothing, so wait for Not now to work.
    const notNow = () => screen.getByTestId("tonight-offer-not-now-14") as HTMLButtonElement;
    await waitFor(() => expect(notNow().disabled).toBe(false), { timeout: 10_000 });
    fireEvent.click(notNow());
    await waitFor(() =>
      expect(posts("/build/night/issues/offer")).toEqual([{ id: OFFER.id, queue: true }, { id: OFFER.id, queue: false }]),
    );
    // Nothing else was sent: no switch, no task.
    expect(posts("/build/night/issues")).toEqual([]);
    expect(posts("/build/night")).toEqual([]);
  });

  it("a task made from an issue says From issue #12 with its title and its page", async () => {
    api.list = listOf([
      task("t1", { words: "Work on GitHub issue #12.", source: "github_issue", source_ref: "acme/proj#12", issue: 12,
        source_title: "Fix the login page", source_url: "https://github.com/acme/proj/issues/12" }),
      task("t2", { source: "", issue: 7, source_title: "not an issue task" }),
    ]);
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    const from = await screen.findByTestId("tonight-from-issue-t1");
    expect(from.textContent).toContain("From issue #12: Fix the login page");
    expect(from.querySelector("a")?.getAttribute("href")).toBe("https://github.com/acme/proj/issues/12");
    expect(screen.queryByTestId("tonight-from-issue-t2")).toBeNull();
    // An issue task runs on one model: its edit form does not offer Try on
    // (the daemon refuses it too); an ordinary task's form still does.
    fireEvent.click(screen.getByTestId("tonight-edit-t1"));
    const issueForm = await screen.findByTestId("tonight-how");
    const values = (sel: HTMLElement) => Array.from((sel as HTMLSelectElement).options).map((o) => o.value);
    expect(values(issueForm)).not.toContain("try");
    expect(values(issueForm)).toContain("team");
    cleanup();
    api.list = listOf([task("t2")]);
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("tonight-edit-t2"));
    expect(values(await screen.findByTestId("tonight-how"))).toContain("try");
  });

  it("each folder has one switch, off until pressed; pressing posts the folder", async () => {
    api.list = listOf([task("t1")]);
    render(<TonightList folders={["C:\\work\\shop", "c:/work/shop/", "D:\\code\\api"]} onOpenSession={vi.fn()} />);
    // 26-d: each folder also has "Answer review comments overnight" (its own
    // test file); the issues switch is one per folder.
    const switches = (await screen.findAllByRole("switch")).filter((s) =>
      (s.getAttribute("data-testid") ?? "").startsWith("tonight-issue-switch-"),
    );
    expect(switches).toHaveLength(2);
    expect(switches.every((s) => s.getAttribute("aria-checked") === "false")).toBe(true);
    expect(screen.getByTestId("tonight-issue-switches").textContent).toContain(`${ISSUE_SWITCH_WORDS} · shop`);
    fireEvent.click(screen.getByTestId("tonight-issue-switch-api"));
    await waitFor(() => expect(posts("/build/night/issues")).toEqual([{ folder: "D:\\code\\api", on: true }]));
  });

  it("a refusal is said under its folder, and a folder that is on says its repository and a failed read", async () => {
    api.list = listOf([], {
      folders: [{ folder: "C:\\work\\shop", on: true, label: "jarvis", repo: "acme/proj", last_read_at: null,
        problem: "The GitHub CLI is not signed in, so issues could not be read. Sign in with gh auth login." }],
    });
    api.refuse = "This folder's repository has no remote on GitHub, so there are no issues to queue from it.";
    render(<TonightList folders={["C:\\work\\shop", "D:\\code\\api"]} onOpenSession={vi.fn()} />);
    const shop = await screen.findByTestId("tonight-issue-switch-shop");
    expect(shop.getAttribute("aria-checked")).toBe("true");
    const box = screen.getByTestId("tonight-issue-switches");
    expect(box.textContent).toContain("acme/proj");
    expect(box.textContent).toContain("not signed in");
    fireEvent.click(screen.getByTestId("tonight-issue-switch-api"));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("no remote on GitHub");
    expect(alert.closest("[data-testid='tonight-issue-folder']")?.getAttribute("data-folder")).toBe("D:\\code\\api");
  });

  it("an older Iron Jarvis sends no issues: no offers, an empty part", async () => {
    api.list = listOf([task("t1")], null);
    render(<TonightList folders={[]} onOpenSession={vi.fn()} />);
    await screen.findByTestId("tonight-window");
    expect(screen.queryByTestId("tonight-offers")).toBeNull();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(decodeList(api.list).issues).toEqual({ label: "jarvis", folders: [], offers: [] });
  });

  it("decoders whitelist: a link only to a GitHub issue page, offers need an id and a number", () => {
    expect(issueLink("https://github.com/acme/proj/issues/12")).toBe("https://github.com/acme/proj/issues/12");
    expect(issueLink("javascript:alert(1)")).toBe("");
    expect(issueLink("https://evil.example/acme/proj/issues/12")).toBe("");
    expect(issueLink("http://github.com/acme/proj/issues/12")).toBe("");
    const part = decodeIssuesPart({ offers: [{ id: "", number: 3 }, { id: "x", number: 0 }, { ...OFFER, url: "https://x.y/z" }] });
    expect(part.offers).toHaveLength(1);
    expect(part.offers[0].url).toBe("");
    expect(switchFolders(part, ["C:\\a", "c:/a"]).map((f) => f.folder)).toEqual(["C:\\a"]);
  });
});
