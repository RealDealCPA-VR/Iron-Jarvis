/**
 * v1.375.0 (IJ harness part 2, Phase 4) — a Build session on its OWN git
 * branch, on the screen:
 *
 *  - New session asks the daemon whether the folder is in a repository and
 *    then shows the switch "Work on a new branch" (on by default) — only for
 *    such a folder; a folder outside one, or a PC without git, gets no switch
 *    (and the latter a line saying why);
 *  - the header names the branch and its base;
 *  - the Changes pane gains a Branch view: one line for the branch, the whole
 *    diff against the base, and the person's buttons — Commit (the session's
 *    model drafts, the user edits), Push, Create PR (or, signed out / no
 *    GitHub CLI, the compare link), Merge into <base>… (25-c: the merge
 *    preview in place, then "Merge it", then "Remove the worktree") and
 *    Discard (two presses) — each refusal in the
 *    daemon's words with git's output folded under Details;
 *  - an agent's commit / push card says why it asks every time;
 *  - nothing pans sideways at 390 px (the rows wrap; long words break).
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    cancelled = false;
    body?: unknown;
    constructor(message: string, status = 0, _cancelled = false, body?: unknown) {
      super(message);
      this.status = status;
      if (body !== undefined) this.body = body;
    }
  }
  return {
    ApiError,
    gets: {} as Record<string, unknown>,
    posts: {} as Record<string, unknown>,
    calls: [] as { method: string; path: string; body?: unknown }[],
  };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    const hit = method === "GET" ? api.gets[path] : api.posts[`${method} ${path}`];
    const value = typeof hit === "function" ? (hit as (b: unknown) => unknown)(body) : hit;
    if (value instanceof Error) return Promise.reject(value);
    if (value === undefined && method === "GET") return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(value ?? {});
  };
  return {
    ApiError: api.ApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d),
    get: (p: string) => answer("GET", p),
    post: (p: string, b?: unknown) => answer("POST", p, b),
    put: (p: string, b?: unknown) => answer("PUT", p, b),
    patch: (p: string, b?: unknown) => answer("PATCH", p, b),
    del: (p: string) => answer("DELETE", p),
  };
});
// Review 7 of 25-c: every visible-only interval is fired by the test itself
// (`beat`), never by the clock: a merge's record is read again on a beat.
const beats = vi.hoisted(() => new Map<object, { fn: () => void; ms: number; enabled: boolean }>());
vi.mock("@/lib/useVisibleInterval", async () => {
  const React = await import("react");
  return {
    useVisibleInterval: (fn: () => void, ms: number, enabled = true) => {
      const key = React.useRef({}).current;
      beats.set(key, { fn, ms, enabled: enabled && ms > 0 });
      React.useEffect(
        () => () => {
          beats.delete(key);
        },
        [key],
      );
    },
  };
});
/** One beat of every enabled interval of `ms` now on screen. */
async function beat(ms: number) {
  await act(async () => {
    for (const b of [...beats.values()]) if (b.enabled && b.ms === ms) b.fn();
  });
}

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    checking: false,
    health: { default_provider: "mock", default_model: "mock-1", providers: [] },
    refresh: () => {},
  }),
}));
vi.mock("@/lib/useModels", () => ({ useModels: () => ({ models: [], usable: [], loading: false }) }));
vi.mock("@/components/terminal/FilesPanel", () => ({
  FilesPanel: ({ folder }: { folder: string | null }) => <div data-testid="files-panel">{folder}</div>,
}));
vi.mock("@/components/terminal/DirectoryTree", () => ({
  DirectoryTree: () => <div data-testid="tree" />,
}));

import { HarnessStartFolder } from "@/components/harness/HarnessStartFolder";
import { HarnessPanes, type SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { HarnessSession } from "@/components/harness/HarnessSession";
import { CodePanes } from "@/components/buildCode/CodePanes";
import { decodeCodeSession } from "@/lib/buildApp";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { decodeSessionView } from "@/lib/buildSessions";
import { MERGE_POLL_MS } from "@/lib/nightLand";
import { branchLine, decodeBranchStatus, statusLine } from "@/lib/buildGit";

const REPO = "C:\\work\\shop";
const WT = "C:\\work\\shop.ij-worktrees\\session-3f2a";
const BRANCH = "ij/session-3f2a";
const GIT = {
  branch: BRANCH, base: "main", base_commit: "abc123def456", worktree: WT, checkout: REPO, repo: REPO,
  merged: false, merged_into: "", removed: false, pr_url: "",
};

function rawView(over: Record<string, unknown> = {}) {
  return {
    id: "s1", title: "Cart", updated_at: "2026-10-23T10:00:00", running: false, waiting: false, archived: false,
    folder: WT, folder_name: "shop", is_project: false, project_id: null, mode: "act", plan: null, setup: {},
    messages: [], session_id: "build:s1", queued: [], turn_id: "", git: GIT, ...over,
  };
}

function status(over: Record<string, unknown> = {}) {
  return {
    exists: true, ahead: 1, behind: 0, uncommitted: 2, remote: "origin", pushed: false, unpushed: 1,
    in_base: false, base_exists: true, base_checked_out_at: REPO,
    commits: [{ sha: "1a2b3c4", subject: "Add the cart" }],
    pr_draft: { title: "Add the cart", body: "" },
    compare_url: `https://github.com/acme/shop/compare/main...${BRANCH}?expand=1`,
    gh: { installed: true, signed_in: true, note: "" },
    ...over,
  };
}

const DIFF = {
  changes: [
    { path: `${WT}\\cart.py`, rel: "cart.py", name: "cart.py", status: "created", added: 2, removed: 0,
      diff: "--- /dev/null\n+++ b/cart.py\n@@ -0,0 +1,2 @@\n+a\n+b\n" },
    { path: `${WT}\\app.py`, rel: "app.py", name: "app.py", status: "modified", added: 1, removed: 1,
      diff: "@@ -1 +1 @@\n-x = 1\n+x = 2\n" },
  ],
  files: 2, added: 3, removed: 1, truncated_files: false, base: "main", merge_base: "abc123def456",
};

const terminal: SessionTerminalApi = {
  find: () => null,
  open: async () => null,
  render: () => <div data-testid="term-body" />,
  close: () => {},
};

beforeEach(() => {
  api.gets = {
    "/build/sessions/s1/git": status(),
    "/build/sessions/s1/git/diff": DIFF,
    "/browser/status": { paired: false },
  };
  api.posts = {};
  api.calls = [];
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function view(over: Record<string, unknown> = {}) {
  const v = decodeSessionView(rawView(over));
  if (!v) throw new Error("bad fixture");
  return v;
}

function renderBranch(over: Record<string, unknown> = {}, extra: Partial<React.ComponentProps<typeof HarnessPanes>> = {}) {
  const onGone = vi.fn();
  const onChanged = vi.fn();
  render(
    <HarnessPanes
      view={view(over)}
      livePlan={null}
      terminal={terminal}
      refreshKey={0}
      undoFor={() => null}
      onUndo={async () => {}}
      onSessionChanged={onChanged}
      onSessionGone={onGone}
      {...extra}
    />,
  );
  fireEvent.click(screen.getByTestId("harness-pane-tab-changes"));
  fireEvent.click(screen.getByTestId("changes-scope-branch"));
  return { onGone, onChanged };
}

const posted = (path: string) => api.calls.filter((c) => c.method === "POST" && c.path === path);

/* ------------------------------------------------------------ New session */

// v1.412.0 (moved on purpose): New session starts at once with no folder;
// the folder is chosen under the composer (components/harness/
// HarnessStartFolder), and the branch switch is asked THERE, for a repository.
describe("choosing a folder asks about the branch only for a repository", () => {
  function renderChip(onMove = vi.fn(async (_f: string, _b?: boolean) => null as string | null)) {
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {
      isDesktop: true,
      dialog: { pickFolder: async () => ({ path: REPO }) },
    };
    render(<HarnessStartFolder folder={null} workRoot="" onMove={onMove} />);
    fireEvent.click(screen.getByTestId("harness-start-folder-choose"));
    return onMove;
  }
  afterEach(() => {
    delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
  });
  const folderPath = (p: string) => `/build/git/folder?path=${encodeURIComponent(p)}`;

  // v1.452.0 (readiness item 43, the owner's decision; moved on purpose): the
  // switch is OFF by default and says what it does in plain words.
  it("a repository: the switch is off by default, and turning it on makes a separate copy", async () => {
    api.gets[folderPath(REPO)] = { git: true, repo: true, branch: "main", can_branch: true, note: "", worktrees_dir: `${REPO}.ij-worktrees` };
    const onMove = renderChip();
    const sw = (await screen.findByTestId("harness-start-branch-switch")) as HTMLInputElement;
    expect(sw.checked).toBe(false);
    const ask = screen.getByTestId("harness-start-branch");
    expect(ask).toHaveTextContent("Work in a separate copy of the folder");
    expect(ask).toHaveTextContent("Off: changes go straight into this folder.");
    expect(ask.textContent ?? "").not.toMatch(/worktree|ij\//);
    expect(onMove).not.toHaveBeenCalled();
    fireEvent.click(sw);
    expect(ask).toHaveTextContent("Changes go to a copy of this folder, on a new branch from main.");
    expect(ask).toHaveTextContent("Your folder stays as it is until you press Keep these changes.");
    fireEvent.click(screen.getByTestId("harness-start-branch-use"));
    await waitFor(() => expect(onMove).toHaveBeenCalledWith(REPO, true));
  });

  it("the switch left off sends branch: false", async () => {
    api.gets[folderPath(REPO)] = { git: true, repo: true, branch: "main", can_branch: true, note: "", worktrees_dir: "" };
    const onMove = renderChip();
    await screen.findByTestId("harness-start-branch-switch");
    fireEvent.click(screen.getByTestId("harness-start-branch-use"));
    await waitFor(() => expect(onMove).toHaveBeenCalledWith(REPO, false));
  });

  it("v1.452.0: a folder whose git facts could not be read moves with the switch said off", async () => {
    // No answer for the folder's git read: the daemon, left to decide, would
    // make a branch by itself for a folder that can have one.
    const onMove = renderChip();
    await waitFor(() => expect(onMove).toHaveBeenCalled());
    expect(onMove.mock.calls[0]).toEqual([REPO, false]);
    expect(screen.queryByTestId("harness-start-branch")).toBeNull();
  });

  it("a folder outside a repository: no switch, no line, the folder alone is sent (exactly as before)", async () => {
    api.gets[folderPath(REPO)] = { git: true, repo: false, branch: "", can_branch: false, note: "not in a repository", worktrees_dir: "" };
    const onMove = renderChip();
    await waitFor(() => expect(onMove).toHaveBeenCalled());
    expect(onMove.mock.calls[0]).toEqual([REPO, undefined]);
    expect(screen.queryByTestId("harness-start-branch")).toBeNull();
    expect(screen.queryByTestId("harness-start-folder-note")).toBeNull();
  });

  it("no git on this PC: no switch, and a line says why", async () => {
    api.gets[folderPath(REPO)] = { git: false, repo: false, branch: "", can_branch: false, note: "", worktrees_dir: "" };
    const onMove = renderChip();
    expect(await screen.findByTestId("harness-start-folder-note")).toHaveTextContent(
      "Git is not installed on this PC, so the session works in the folder directly.",
    );
    expect(screen.queryByTestId("harness-start-branch")).toBeNull();
    await waitFor(() => expect(onMove).toHaveBeenCalledWith(REPO, undefined));
  });

  it("a repository that cannot branch says why in the daemon's words", async () => {
    api.gets[folderPath(REPO)] = { git: true, repo: true, branch: "main", can_branch: false, note: "This repository has no commits yet, so a branch cannot start from it.", worktrees_dir: "" };
    renderChip();
    expect(await screen.findByTestId("harness-start-folder-note")).toHaveTextContent("no commits yet");
    expect(screen.queryByTestId("harness-start-branch")).toBeNull();
  });
});

/* -------------------------------------------------------------- the header */

describe("the header names the branch and its base", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 200 })));
  });
  afterEach(() => vi.unstubAllGlobals());

  it("shows the branch from its base, with the worktree in the title", async () => {
    api.gets["/build/sessions/s1"] = rawView();
    api.gets["/build/accounts"] = new api.ApiError("no such route", 404);
    render(<HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />);
    const line = await screen.findByTestId("harness-branch");
    expect(line).toHaveTextContent(`${BRANCH} from main`);
    expect(line.getAttribute("title")).toContain(WT);
    expect(line.className).toContain("truncate");
  });

  it("a session that works in its folder directly has no branch line", async () => {
    api.gets["/build/sessions/s1"] = { ...rawView(), git: undefined, folder: REPO };
    api.gets["/build/accounts"] = new api.ApiError("no such route", 404);
    render(<HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />);
    await screen.findByTestId("harness-folder");
    expect(screen.queryByTestId("harness-branch")).toBeNull();
  });

  it("says when the branch was merged, and when its worktree was removed", () => {
    const g = view().git!;
    expect(branchLine({ ...g, merged: true, mergedInto: "main" })).toBe(`${BRANCH} from main · merged into main`);
    // v1.420.0 (C5.2, moved on purpose): "worktree" left the screen.
    expect(branchLine({ ...g, removed: true })).toBe(`${BRANCH} from main · its own copy of the folder removed`);
  });
});

/* ---------------------------------------------------------- the Branch view */

describe("the Branch view", () => {
  it("is offered only for a session on a branch; it shows the line and the whole diff against the base", async () => {
    render(
      <HarnessPanes view={view({ git: undefined })} livePlan={null} terminal={terminal} refreshKey={0}
        undoFor={() => null} onUndo={async () => {}} />,
    );
    fireEvent.click(screen.getByTestId("harness-pane-tab-changes"));
    expect(screen.queryByTestId("changes-scope")).toBeNull();
    cleanup();
    renderBranch();
    // The line is drawn ("Reading the branch…") before the daemon answers:
    // wait for the WORDS, never for the element (the CLAUDE.md waitFor rule).
    await waitFor(() =>
      expect(screen.getByTestId("branch-status")).toHaveTextContent(
        `1 commit on ${BRANCH} · 2 files not committed · 1 not pushed to origin`,
      ),
    );
    expect(await screen.findByText("cart.py")).toBeInTheDocument();
    expect(screen.getByText("app.py")).toBeInTheDocument();
    expect(screen.getByTestId("changes-scope-branch")).toHaveAttribute("aria-pressed", "true");
  });

  it("Commit: the session's model drafts, the user edits, and the edited words are committed", async () => {
    api.posts["POST /build/sessions/s1/git/draft"] = { drafted: true, message: "Add the cart\n\nA new page." };
    api.posts["POST /build/sessions/s1/git/commit"] = { committed: true, sha: "9f8e7d6c5b4a", subject: "Add the cart page" };
    const { onChanged } = renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByTestId("branch-commit"));
    const box = (await screen.findByTestId("branch-commit-message")) as HTMLTextAreaElement;
    await waitFor(() => expect(box.value).toBe("Add the cart\n\nA new page."));
    fireEvent.change(box, { target: { value: "Add the cart page\n\nA new page." } });
    fireEvent.click(screen.getByTestId("branch-commit-go"));
    expect(await screen.findByTestId("branch-note")).toHaveTextContent("Committed 9f8e7d6c5b4a: Add the cart page");
    expect(posted("/build/sessions/s1/git/commit")[0].body).toEqual({ message: "Add the cart page\n\nA new page." });
    expect(onChanged).toHaveBeenCalled();
    expect(screen.queryByTestId("branch-commit-box")).toBeNull();
  });

  it("the demo model drafts nothing and says so; the box waits for the user's own words", async () => {
    api.posts["POST /build/sessions/s1/git/draft"] = {
      drafted: false, message: "", note: "The demo model does not draft commit messages. Write the message yourself.",
    };
    renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByTestId("branch-commit"));
    expect(await screen.findByTestId("branch-draft-note")).toHaveTextContent("The demo model does not draft");
    expect((screen.getByTestId("branch-commit-message") as HTMLTextAreaElement).value).toBe("");
    expect(screen.getByTestId("branch-commit-go")).toBeDisabled();
  });

  it("Commit is off with nothing to commit; Push is off when the remote has every commit", async () => {
    api.gets["/build/sessions/s1/git"] = status({ uncommitted: 0, pushed: true, unpushed: 0 });
    renderBranch();
    await screen.findByText(`1 commit on ${BRANCH} · nothing waiting to commit · pushed to origin`);
    expect(screen.getByTestId("branch-commit")).toBeDisabled();
    expect(screen.getByTestId("branch-push")).toBeDisabled();
  });

  it("Push says where it went; a refusal says the daemon's words and folds git's output under Details", async () => {
    api.posts["POST /build/sessions/s1/git/push"] = { pushed: true, remote: "origin", branch: BRANCH };
    renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByTestId("branch-push"));
    expect(await screen.findByTestId("branch-note")).toHaveTextContent(`Pushed ${BRANCH} to origin.`);
    api.posts["POST /build/sessions/s1/git/push"] = new api.ApiError(
      "flattened", 409, false,
      { detail: "Git could not sign in to the remote \"origin\", so nothing was pushed.", details: "fatal: Authentication failed for 'https://***@github.com/acme/shop.git/'" },
    );
    await waitFor(() => expect(screen.getByTestId("branch-push")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("branch-push"));
    const err = await screen.findByTestId("branch-error");
    expect(err).toHaveAttribute("role", "alert");
    expect(err).toHaveTextContent("Git could not sign in to the remote \"origin\", so nothing was pushed.");
    expect(within(err).getByText("Details")).toBeInTheDocument();
    expect(screen.getByTestId("branch-error-details")).toHaveTextContent("Authentication failed");
  });

  it("Create PR, signed in: the box is prefilled, the link and the checks follow", async () => {
    api.posts["POST /build/sessions/s1/git/pr"] = { url: "https://github.com/acme/shop/pull/7", number: 7 };
    api.gets["/build/sessions/s1/git/pr"] = {
      url: "https://github.com/acme/shop/pull/7", number: 7, state: "open", words: "1 of 2 checks failed.",
      checks: { passed: 1, failed: 1, pending: 0 },
    };
    const { onChanged } = renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByTestId("branch-pr"));
    const title = (await screen.findByTestId("branch-pr-title")) as HTMLInputElement;
    expect(title.value).toBe("Add the cart");
    fireEvent.change(title, { target: { value: "Add the cart page" } });
    fireEvent.change(screen.getByTestId("branch-pr-body"), { target: { value: "Closes #3" } });
    fireEvent.click(screen.getByTestId("branch-pr-go"));
    expect(await screen.findByTestId("branch-note")).toHaveTextContent("Pull request #7 is open.");
    expect(posted("/build/sessions/s1/git/pr")[0].body).toEqual({ title: "Add the cart page", body: "Closes #3" });
    expect(await screen.findByTestId("branch-pr-checks")).toHaveTextContent("1 of 2 checks failed.");
    expect(screen.getByTestId("branch-pr-checks").className).toContain("text-tone-danger");
    expect(screen.getByTestId("branch-pr-link")).toHaveAttribute("href", "https://github.com/acme/shop/pull/7");
    expect(onChanged).toHaveBeenCalled();
  });

  it("Create PR, signed out or no GitHub CLI: the words say why and the compare link opens GitHub's page", async () => {
    api.gets["/build/sessions/s1/git"] = status({
      gh: { installed: false, signed_in: false, note: "The GitHub CLI (gh) is not installed, so Create PR opens GitHub's own page instead." },
    });
    renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByTestId("branch-pr"));
    const fb = await screen.findByTestId("branch-pr-fallback");
    expect(fb).toHaveTextContent("is not installed, so Create PR opens GitHub's own page instead.");
    expect(screen.getByTestId("branch-compare-link")).toHaveAttribute(
      "href", `https://github.com/acme/shop/compare/main...${BRANCH}?expand=1`,
    );
    expect(screen.queryByTestId("branch-pr-box")).toBeNull();
    expect(posted("/build/sessions/s1/git/pr")).toEqual([]);
  });

  // 25-c (R5.17): "Merge into main…" opens the SAME preview as Last night's
  // Merge all that passed (GET /build/merge?card=code:<id>); "Merge it"
  // merges exactly that (its id) in a copy with the tests after it; the
  // record is read while it runs; then the offer to remove the worktree.
  const LANDING = {
    id: "prev-1", folder: REPO, folder_key: REPO, folder_name: "shop", base: "main", into: `main in ${REPO}`,
    command: "", command_words: "Tests run after each: `pytest -q`",
    steps: [{ task_id: "code:s1", thread_id: "s1", title: "Cart", branch: BRANCH, head: "1a2b3c4d", ready: true,
              commits: [{ sha: "1a2b3c4", subject: "Add the cart" }], commit_count: 1,
              files: [{ path: "cart.py", status: "created", added: 2, removed: 0 }], file_count: 1, added: 2,
              removed: 0, clash: [], clash_words: "" }],
    left: [], merged: [], ready: 1, green: 1, total: 1, blocked: "", words: "1 of 1 passed their tests.",
    button: "Merge it",
  };
  const RECORD = (state: string) => ({
    id: "land_1", night: "board", folder: REPO, base: "main", into: `main in ${REPO}`, state,
    steps: [{ task_id: "code:s1", title: "Cart", branch: BRANCH, state: state === "merged" ? "merged" : "testing" }],
    merged: state === "merged" ? 1 : 0, words: state === "merged" ? "Merged 1 branch into main." : "Merging…",
    undo: { how: "put_back", words: "Undo puts main back at abc1234, exactly as it was before.", button: "Undo: put main back at abc1234" },
  });

  it("Merge into main… shows the preview, Merge it merges exactly it, then offers to remove the worktree", async () => {
    api.gets["/build/merge?card=code%3As1"] = { night: "", landings: [LANDING], refused: [], merges: [] };
    api.posts["POST /build/merge"] = { merge: RECORD("running") };
    api.gets["/build/night/land/land_1"] = RECORD("merged");
    api.posts["POST /build/sessions/s1/git/discard"] = { moved: true, trash: "C:\\home\\trash\\x", note: `The worktree is in Iron Jarvis's trash and the branch ${BRANCH} is kept.` };
    const { onGone } = renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByRole("button", { name: "Merge into main…" }));
    const card = await screen.findByTestId("branch-merge-card");
    // The preview, before any press: its files, its tests, nothing posted.
    expect(await within(card).findByTestId("merge-files-code:s1")).toHaveTextContent("cart.py");
    expect(within(card).getByTestId("merge-command")).toHaveTextContent("pytest -q");
    expect(posted("/build/merge")).toEqual([]);
    expect(posted("/build/sessions/s1/git/merge")).toEqual([]);
    fireEvent.click(within(card).getByRole("button", { name: "Merge it" }));
    await waitFor(() => expect(posted("/build/merge")).toHaveLength(1));
    expect(posted("/build/merge")[0].body).toEqual({ cards: ["code:s1"], night: "", preview_id: "prev-1" });
    // The record is read again on the poll's beat while it runs; merged, the
    // result line and the offer.
    expect(await within(card).findByTestId("branch-merge-running")).toBeInTheDocument();
    expect(screen.queryByTestId("branch-merged")).toBeNull();
    await beat(MERGE_POLL_MS);
    const offer = await screen.findByTestId("branch-merged");
    expect(within(card).getByTestId("merge-result")).toHaveTextContent("Merged 1 branch into main.");
    fireEvent.click(within(offer).getByRole("button", { name: "Remove its copy of the folder" }));
    expect(posted("/build/sessions/s1/git/discard")).toEqual([]);
    fireEvent.click(within(offer).getByRole("button", { name: "Confirm remove" }));
    await waitFor(() => expect(onGone).toHaveBeenCalled());
    expect(posted("/build/sessions/s1/git/discard")[0].body).toEqual({ confirm: true, after_merge: true });
    // The old one-press git merge is never used by this button.
    expect(posted("/build/sessions/s1/git/merge")).toEqual([]);
  });

  it("review: a branch that moved since the preview is refused in words and the card shows what is true now", async () => {
    api.gets["/build/merge?card=code%3As1"] = { night: "", landings: [LANDING], refused: [], merges: [] };
    api.posts["POST /build/merge"] = new api.ApiError("Something changed since you looked at main: nothing was merged.", 409, false, {
      detail: "Something changed since you looked at main: nothing was merged.",
      preview: { night: "", landings: [{ ...LANDING, id: "prev-2" }], refused: [], merges: [] },
    });
    renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByRole("button", { name: "Merge into main…" }));
    const card = await screen.findByTestId("branch-merge-card");
    fireEvent.click(await within(card).findByRole("button", { name: "Merge it" }));
    expect(await within(card).findByTestId("branch-merge-problem")).toHaveTextContent("Something changed since you looked");
    expect(screen.queryByTestId("branch-merged")).toBeNull();
    // The next press is the new preview's id.
    api.posts["POST /build/merge"] = { merge: RECORD("merged") };
    fireEvent.click(within(card).getByRole("button", { name: "Merge it" }));
    await waitFor(() => expect(posted("/build/merge")).toHaveLength(2));
    expect((posted("/build/merge")[1].body as { preview_id: string }).preview_id).toBe("prev-2");
  });

  // Review 6 of 25-c: the merge's Undo takes back what the view said about
  // the merge, wherever the Undo is made (the card, the record line, chat),
  // and the merge's record (its result, its Undo, why an Undo is refused)
  // stays on the Branch view in every state chat's words send the person
  // there in.
  const RECORDS = "/build/merge?card=code%3As1&records=1";
  const UNDONE = {
    ...RECORD("merged"), undone: true, undo_how: "put_back",
    undo_words: "Undone: main is back at abc1234, exactly as it was. Nothing was pushed.",
  };
  async function mergeThroughCard() {
    api.gets["/build/merge?card=code%3As1"] = { night: "", landings: [LANDING], refused: [], merges: [] };
    api.posts["POST /build/merge"] = { merge: RECORD("merged") };
    api.gets["/build/night/land/land_1"] = RECORD("merged");
    renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByRole("button", { name: "Merge into main…" }));
    const card = await screen.findByTestId("branch-merge-card");
    // The record line reads the merge it made once it ends.
    api.gets[RECORDS] = { merges: [RECORD("merged")] };
    fireEvent.click(await within(card).findByRole("button", { name: "Merge it" }));
    await screen.findByTestId("branch-merged");
    expect(screen.getByTestId("branch-note")).toHaveTextContent("Merged into main.");
    expect(screen.queryByRole("button", { name: "Merge into main…" })).toBeNull();
    return card;
  }
  function saysNotMerged() {
    expect(screen.queryByTestId("branch-merged")).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove its copy of the folder" })).toBeNull();
    expect(screen.queryByTestId("branch-note")).toBeNull();
  }

  it("review 6: an Undo from the merge card takes back 'The work is in main' and Merge into main… comes back", async () => {
    const card = await mergeThroughCard();
    api.posts["POST /build/night/land/land_1/undo"] = UNDONE;
    fireEvent.click(await within(card).findByRole("button", { name: "Undo: put main back at abc1234" }));
    fireEvent.click(within(card).getByRole("button", { name: "Undo this merge?" }));
    expect(await within(card).findByTestId("merge-undone")).toHaveTextContent("Undone: main is back at abc1234");
    await waitFor(() => expect(screen.queryByTestId("branch-merged")).toBeNull());
    saysNotMerged();
    expect(posted("/build/night/land/land_1/undo")[0].body).toEqual({ how: "put_back" });
    // The branch is read again (not in main): it can be merged again.
    expect(await screen.findByRole("button", { name: "Merge into main…" })).toBeInTheDocument();
  });

  it("review 6: an Undo from the record line (the card closed) takes back the same", async () => {
    const card = await mergeThroughCard();
    fireEvent.click(within(card).getByRole("button", { name: "Close" }));
    const line = await screen.findByTestId("branch-merge-record");
    expect(within(line).getByTestId("merge-result")).toHaveTextContent("Merged 1 branch into main.");
    api.posts["POST /build/night/land/land_1/undo"] = UNDONE;
    fireEvent.click(await within(line).findByRole("button", { name: "Undo: put main back at abc1234" }));
    fireEvent.click(within(line).getByRole("button", { name: "Undo this merge?" }));
    await waitFor(() => expect(screen.queryByTestId("branch-merged")).toBeNull());
    saysNotMerged();
    expect(await screen.findByRole("button", { name: "Merge into main…" })).toBeInTheDocument();
  });

  it("review 6: an Undo made elsewhere (chat) is read on the next read, and the view stops saying it is merged", async () => {
    const card = await mergeThroughCard();
    fireEvent.click(within(card).getByRole("button", { name: "Close" }));
    const line = await screen.findByTestId("branch-merge-record");
    // Its Undo, read from the record before chat undid it.
    expect(await within(line).findByRole("button", { name: "Undo: put main back at abc1234" })).toBeInTheDocument();
    api.gets[RECORDS] = { merges: [UNDONE] };
    api.gets["/build/night/land/land_1"] = UNDONE;
    fireEvent.click(screen.getByRole("button", { name: "Read the branch again" }));
    expect(await within(screen.getByTestId("branch-merge-record")).findByTestId("merge-undone")).toHaveTextContent(
      "Undone: main is back at abc1234",
    );
    expect(within(screen.getByTestId("branch-merge-record")).queryByRole("button", { name: /^Undo/ })).toBeNull();
    await waitFor(() => expect(screen.queryByTestId("branch-merged")).toBeNull());
    saysNotMerged();
    expect(posted("/build/night/land/land_1/undo")).toEqual([]);
  });

  it("review 6: an Undo pressed after chat already undid it is refused, and the record read says undone: said here too", async () => {
    const card = await mergeThroughCard();
    api.posts["POST /build/night/land/land_1/undo"] = new api.ApiError("That merge was undone already.", 409, false, {
      detail: "That merge was undone already.",
    });
    fireEvent.click(await within(card).findByRole("button", { name: "Undo: put main back at abc1234" }));
    api.gets["/build/night/land/land_1"] = UNDONE;
    fireEvent.click(within(card).getByRole("button", { name: "Undo this merge?" }));
    expect(await within(card).findByTestId("merge-undone")).toHaveTextContent("Undone: main is back at abc1234");
    await waitFor(() => expect(screen.queryByTestId("branch-merged")).toBeNull());
    saysNotMerged();
  });

  it("review 6: a merged session's Branch view shows its merge, its Undo, and why an Undo is refused", async () => {
    api.gets["/build/sessions/s1/git"] = status({ in_base: true, uncommitted: 0 });
    api.gets[RECORDS] = { merges: [RECORD("merged")] };
    api.gets["/build/night/land/land_1"] = RECORD("merged");
    renderBranch({ git: { ...GIT, merged: true, merged_into: "main" } });
    const line = await screen.findByTestId("branch-merge-record");
    expect(within(line).getByTestId("merge-result")).toHaveTextContent("Merged 1 branch into main.");
    expect(await within(line).findByRole("button", { name: "Undo: put main back at abc1234" })).toBeInTheDocument();
    // "Merge into main…" is gone (it is merged); the record is not a preview.
    expect(screen.queryByRole("button", { name: "Merge into main…" })).toBeNull();
    expect(api.calls.filter((c) => c.path === "/build/merge?card=code%3As1")).toEqual([]);
    cleanup();
    // An Undo that cannot run says why, here (chat sends the person here).
    const why = "Your checkout of main at C:\\work\\shop has changes that are not committed, so Undo cannot run now.";
    api.gets["/build/night/land/land_1"] = { ...RECORD("merged"), undo: { how: "refused", words: why, button: "" } };
    renderBranch({ git: { ...GIT, merged: true, merged_into: "main" } });
    const again = await screen.findByTestId("branch-merge-record");
    expect(await within(again).findByTestId("merge-undo-refused")).toHaveTextContent(why);
    expect(within(again).queryByRole("button", { name: /^Undo/ })).toBeNull();
  });

  it("review 6: a merge started from chat is said here while it runs, and read until it ends", async () => {
    api.gets[RECORDS] = { merges: [RECORD("running")] };
    api.gets["/build/night/land/land_1"] = RECORD("running");
    renderBranch();
    const line = await screen.findByTestId("branch-merge-record");
    await waitFor(() => expect(line).toHaveTextContent("Merging"));
    // It ends: its record says merged, in both reads (the record, and the
    // session's records read again once it ended).
    api.gets["/build/night/land/land_1"] = RECORD("merged");
    api.gets[RECORDS] = { merges: [RECORD("merged")] };
    expect(screen.queryByTestId("merge-result")).toBeNull();
    await beat(MERGE_POLL_MS);
    expect(await within(screen.getByTestId("branch-merge-record")).findByTestId("merge-result")).toHaveTextContent(
      "Merged 1 branch into main.",
    );
    // Read until it ends, and no more: its poll is off once it ended.
    expect([...beats.values()].filter((b) => b.ms === MERGE_POLL_MS && b.enabled)).toEqual([]);
  });

  it("review 6: once its copy of the folder was removed, its merge and its Undo are still here", async () => {
    api.gets[RECORDS] = { merges: [RECORD("merged")] };
    api.gets["/build/night/land/land_1"] = RECORD("merged");
    renderBranch({ git: { ...GIT, removed: true, merged: true, merged_into: "main" } });
    expect(await screen.findByTestId("pane-branch-removed")).toBeInTheDocument();
    const line = await screen.findByTestId("branch-merge-record");
    expect(within(line).getByTestId("merge-result")).toHaveTextContent("Merged 1 branch into main.");
    expect(await within(line).findByRole("button", { name: "Undo: put main back at abc1234" })).toBeInTheDocument();
    expect(api.calls.filter((c) => c.path.startsWith("/build/sessions/s1/git"))).toEqual([]);
  });

  // Review 7 of 25-c: the same in Build › Code, through its own Changes pane
  // (CodePanes): a session whose copy of the folder was removed still offers
  // Branch, and its merge's result and Undo are there.
  it("review 7: in Build › Code, once its copy of the folder was removed, Branch still shows its merge and its Undo", async () => {
    const records = "/build/merge?card=tool%3Aapp_1&records=1";
    api.gets[records] = { merges: [RECORD("merged")] };
    api.gets["/build/night/land/land_1"] = RECORD("merged");
    api.gets["/build/app/sessions/app_1/changes"] = { source: "none", words: "", changes: [] };
    const session = decodeCodeSession({
      id: "app_1", harness: "claude-code", folder: WT, title: "Cart", account: "", model: "", effort: "", mode: "ask",
      harness_session_id: "", created_at: "2026-10-30T09:00:00Z", updated_at: "2026-10-30T09:00:00Z",
      archived_at: "2026-10-30T10:00:00Z", last_error: "",
      git: { ...GIT, removed: true, merged: true, merged_into: "main" },
    });
    if (!session) throw new Error("bad fixture");
    render(<CodePanes session={session} tools={[]} events={[]} running={false} />);
    fireEvent.click(await screen.findByTestId("code-changes-scope-branch"));
    expect(await screen.findByTestId("pane-branch-removed")).toHaveTextContent(`The branch ${BRANCH} is kept`);
    const line = await screen.findByTestId("branch-merge-record");
    expect(within(line).getByTestId("merge-result")).toHaveTextContent("Merged 1 branch into main.");
    api.posts["POST /build/night/land/land_1/undo"] = UNDONE;
    fireEvent.click(await within(line).findByRole("button", { name: "Undo: put main back at abc1234" }));
    fireEvent.click(within(line).getByRole("button", { name: "Undo this merge?" }));
    expect(await within(line).findByTestId("merge-undone")).toHaveTextContent("Undone: main is back at abc1234");
    expect(posted("/build/night/land/land_1/undo")[0].body).toEqual({ how: "put_back" });
    // A removed copy reads no git (its folder is gone).
    expect(api.calls.filter((c) => c.path.startsWith("/build/app/sessions/app_1/git"))).toEqual([]);
  });

  it("review 7: while the merge card is open, its merge's result and Undo are drawn once, by the card", async () => {
    const card = await mergeThroughCard();
    expect(await within(card).findByRole("button", { name: "Undo: put main back at abc1234" })).toBeInTheDocument();
    // The record line has read the same merge (closing the card shows it at
    // once, with no read in between), yet while the card is open it is the
    // card's alone: one result, one Undo. (The daemon's answers here resolve
    // at once: one turn of the event loop lets every read land.)
    await act(async () => {
      await new Promise<void>((r) => setTimeout(r, 0));
    });
    expect(screen.getAllByTestId("merge-result")).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Undo: put main back at abc1234" })).toHaveLength(1);
    const reads = api.calls.filter((c) => c.path === RECORDS).length;
    fireEvent.click(within(card).getByRole("button", { name: "Close" }));
    expect(within(screen.getByTestId("branch-merge-record")).getByTestId("merge-result")).toHaveTextContent(
      "Merged 1 branch into main.",
    );
    expect(api.calls.filter((c) => c.path === RECORDS)).toHaveLength(reads);
  });

  it("review 7: Keep these changes after an undone merge stays merged when the undone record is read again", async () => {
    const card = await mergeThroughCard();
    api.posts["POST /build/night/land/land_1/undo"] = UNDONE;
    api.gets[RECORDS] = { merges: [UNDONE] };
    api.gets["/build/night/land/land_1"] = UNDONE;
    fireEvent.click(await within(card).findByRole("button", { name: "Undo: put main back at abc1234" }));
    fireEvent.click(within(card).getByRole("button", { name: "Undo this merge?" }));
    await within(card).findByTestId("merge-undone");
    await waitFor(() => expect(screen.queryByTestId("branch-merged")).toBeNull());
    fireEvent.click(within(card).getByRole("button", { name: "Close" }));
    // Keep these changes merges through /git/merge: no record of its own.
    api.posts["POST /build/sessions/s1/git/commit"] = { committed: true, sha: "9f8e7d6c5b4a", subject: "Add the cart" };
    api.posts["POST /build/sessions/s1/git/merge"] = { merged: true, into: "main", where: REPO, commit: "aa11" };
    fireEvent.click(await screen.findByTestId("branch-keep"));
    expect(await screen.findByTestId("branch-merged")).toHaveTextContent("The work is in main.");
    // The branch is read again: the newest record is still the undone one.
    const reads = api.calls.filter((c) => c.path === RECORDS).length;
    fireEvent.click(screen.getByRole("button", { name: "Read the branch again" }));
    await waitFor(() => expect(api.calls.filter((c) => c.path === RECORDS)).toHaveLength(reads + 1));
    await act(async () => {
      await new Promise<void>((r) => setTimeout(r, 0));
    });
    expect(within(screen.getByTestId("branch-merge-record")).getByTestId("merge-undone")).toBeInTheDocument();
    // Keep's merge stands: the view still says so, with its offer.
    expect(screen.getByTestId("branch-merged")).toHaveTextContent("The work is in main.");
    expect(screen.getByRole("button", { name: "Remove its copy of the folder" })).toBeInTheDocument();
    expect(screen.getByTestId("branch-note")).toHaveTextContent(`Kept: the changes are in main in ${REPO}.`);
  });

  it("review: Discard's second press says nothing more when everything is committed", async () => {
    api.gets["/build/sessions/s1/git"] = status({ uncommitted: 0 });
    api.posts["POST /build/sessions/s1/git/discard"] = { moved: true, trash: "C:\\home\\trash\\x", note: "kept" };
    renderBranch();
    await screen.findByText(`1 commit on ${BRANCH} · nothing waiting to commit · 1 not pushed to origin`);
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByRole("button", { name: "Confirm discard" })).toBeTruthy();
  });

  // v1.452.0 (readiness item 43, the owner's decision): ONE press brings the
  // work back into the folder the session started from.
  it("Keep these changes commits (the session's title, no model call) then merges, in one press", async () => {
    api.posts["POST /build/sessions/s1/git/commit"] = { committed: true, sha: "9f8e7d6c5b4a", subject: "Add the cart" };
    api.posts["POST /build/sessions/s1/git/merge"] = { merged: true, into: "main", where: REPO, commit: "aa11", offer_remove: true };
    const { onChanged } = renderBranch();
    await screen.findByText("cart.py");
    const keep = screen.getByTestId("branch-keep");
    expect(keep).toHaveTextContent("Keep these changes");
    expect(keep.className).toContain("btn-accent");
    // It is the first press in the row.
    expect(screen.getByTestId("branch-actions").querySelector("button")).toBe(keep);
    fireEvent.click(keep);
    expect(await screen.findByTestId("branch-note")).toHaveTextContent(
      `Committed 9f8e7d6c5b4a. Kept: the changes are in main in ${REPO}.`,
    );
    expect(posted("/build/sessions/s1/git/draft")).toEqual([]);
    expect(posted("/build/sessions/s1/git/commit")[0].body).toEqual({ message: "Add the cart" });
    expect(posted("/build/sessions/s1/git/merge")).toHaveLength(1);
    expect(await screen.findByTestId("branch-merged")).toBeInTheDocument();
    expect(screen.queryByTestId("branch-keep")).toBeNull();
    expect(onChanged).toHaveBeenCalled();
  });

  it("Keep these changes with everything committed only merges", async () => {
    api.gets["/build/sessions/s1/git"] = status({ uncommitted: 0 });
    api.posts["POST /build/sessions/s1/git/merge"] = { merged: true, into: "main", where: "", commit: "aa11" };
    renderBranch();
    await screen.findByText(`1 commit on ${BRANCH} · nothing waiting to commit · 1 not pushed to origin`);
    fireEvent.click(screen.getByTestId("branch-keep"));
    expect(await screen.findByTestId("branch-note")).toHaveTextContent(
      "Kept: the changes are in main. It is not checked out anywhere, so no folder changed.",
    );
    expect(posted("/build/sessions/s1/git/commit")).toEqual([]);
  });

  it("a merge refused after Keep's commit says both: what was committed, and the daemon's words", async () => {
    api.posts["POST /build/sessions/s1/git/commit"] = { committed: true, sha: "9f8e7d6c5b4a", subject: "Add the cart" };
    api.posts["POST /build/sessions/s1/git/merge"] = new api.ApiError("x", 409, false, {
      detail: "Merging would clash in app.py. Nothing was changed: bring main's changes into this branch and settle them first, then merge.",
    });
    renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByTestId("branch-keep"));
    const err = await screen.findByTestId("branch-error");
    expect(err).toHaveTextContent("Committed 9f8e7d6c5b4a. Merging would clash in app.py. Nothing was changed");
    expect(screen.queryByTestId("branch-merged")).toBeNull();
  });

  it("Keep these changes is not offered when there is nothing to bring back", async () => {
    api.gets["/build/sessions/s1/git"] = status({ ahead: 0, in_base: true, uncommitted: 0 });
    renderBranch();
    await screen.findByText(`0 commits on ${BRANCH} · nothing waiting to commit · 1 not pushed to origin`);
    expect(screen.queryByTestId("branch-keep")).toBeNull();
  });

  // Review (v1.455.0, Wave F item 14): the next-step box's "Keep these
  // changes" arrives as a branchPress; the Branch view makes it only when its
  // OWN fresh read says there is work to bring back (the box's facts can be a
  // read older), never a merge the daemon would answer "Nothing to merge".
  it("review: the box's Keep press runs Keep when there is work to bring back", async () => {
    api.posts["POST /build/sessions/s1/git/commit"] = { committed: true, sha: "9f8e7d6c5b4a", subject: "Add the cart" };
    api.posts["POST /build/sessions/s1/git/merge"] = { merged: true, into: "main", where: REPO, commit: "aa11" };
    renderBranch({}, { branchPress: { kind: "keep", n: 1 } });
    await waitFor(() => expect(posted("/build/sessions/s1/git/merge")).toHaveLength(1));
    expect(posted("/build/sessions/s1/git/commit")).toHaveLength(1);
  });

  it("review: the box's Keep press does nothing when the Branch view's read has nothing to keep", async () => {
    api.gets["/build/sessions/s1/git"] = status({ ahead: 0, in_base: true, uncommitted: 0 });
    renderBranch({}, { branchPress: { kind: "keep", n: 1 } });
    await screen.findByText(`0 commits on ${BRANCH} · nothing waiting to commit · 1 not pushed to origin`);
    await act(async () => {});
    expect(posted("/build/sessions/s1/git/merge")).toEqual([]);
    expect(posted("/build/sessions/s1/git/commit")).toEqual([]);
  });

  it("a clash is said on the preview before any press, and nothing can be pressed", async () => {
    // 25-c: the preview says the clash (the daemon's words); its landing has
    // no id, so there is no Merge it.
    api.gets["/build/merge?card=code%3As1"] = {
      night: "",
      landings: [{
        id: "", folder: REPO, folder_name: "shop", base: "main", into: `main in ${REPO}`, ready: 0, total: 1,
        steps: [{ task_id: "code:s1", title: "Cart", branch: BRANCH, ready: false, commits: [], files: [],
                  clash: ["app.py"], clash_words: "Merging would clash in app.py." }],
        left: [], merged: [], blocked: "", button: "",
      }],
      refused: [], merges: [],
    };
    renderBranch();
    await screen.findByText("cart.py");
    fireEvent.click(screen.getByRole("button", { name: "Merge into main…" }));
    const card = await screen.findByTestId("branch-merge-card");
    expect(await within(card).findByTestId("merge-clash-code:s1")).toHaveTextContent("Merging would clash in app.py.");
    expect(within(card).queryByRole("button", { name: "Merge it" })).toBeNull();
    expect(posted("/build/merge")).toEqual([]);
    expect(screen.queryByTestId("branch-merged")).toBeNull();
  });

  it("Merge is not offered when there is nothing to merge", async () => {
    api.gets["/build/sessions/s1/git"] = status({ ahead: 0, in_base: true });
    renderBranch();
    await screen.findByTestId("branch-status");
    await screen.findByText(`0 commits on ${BRANCH} · 2 files not committed · 1 not pushed to origin`);
    expect(screen.queryByRole("button", { name: "Merge into main…" })).toBeNull();
  });

  it("Discard takes two presses, keeps the branch, and archives the session", async () => {
    api.posts["POST /build/sessions/s1/git/discard"] = { moved: true, trash: "C:\\home\\trash\\x", note: "kept" };
    const { onGone } = renderBranch();
    await screen.findByText("cart.py");
    const discard = screen.getByRole("button", { name: "Discard" });
    expect(discard.getAttribute("title")).toContain(`the branch ${BRANCH} stays`);
    fireEvent.click(discard);
    expect(posted("/build/sessions/s1/git/discard")).toEqual([]);
    // Review (v1.375.0): the second press names the work not committed (the
    // fixture's status has 2 files) — it goes to the trash with the folder.
    fireEvent.click(screen.getByRole("button", { name: "Confirm: 2 uncommitted files go to the trash" }));
    await waitFor(() => expect(onGone).toHaveBeenCalled());
    expect(posted("/build/sessions/s1/git/discard")[0].body).toEqual({ confirm: true, after_merge: false });
  });

  it("a removed worktree says so and offers nothing", async () => {
    renderBranch({ git: { ...GIT, removed: true } });
    expect(await screen.findByTestId("pane-branch-removed")).toHaveTextContent(`The branch ${BRANCH} is kept`);
    expect(screen.queryByTestId("branch-actions")).toBeNull();
    expect(api.calls.filter((c) => c.path.startsWith("/build/sessions/s1/git"))).toEqual([]);
  });

  it("nothing pans sideways at 390 px: the rows wrap and long words break", async () => {
    window.innerWidth = 390;
    renderBranch();
    await screen.findByText("cart.py");
    expect(screen.getByTestId("branch-actions").className).toContain("flex-wrap");
    expect(screen.getByTestId("branch-status").className).toContain("min-w-0");
    expect(screen.getByTestId("pane-branch").className).toContain("min-w-0");
    fireEvent.click(screen.getByTestId("branch-push"));
    expect(await screen.findByTestId("branch-note")).toHaveClass("break-words");
  });
});

/* ------------------------------------------------- the agent's commit card */

describe("an agent's commit or push card says why it asks every time", () => {
  it("names the branch rule, not the local-only one, and offers Allow once and Deny only", () => {
    render(
      <ApprovalCard
        approval={{ id: "a1", callId: "c1", tool: "shell", args: { command: "git push origin HEAD" },
                    onceOnly: true, onceReason: "git", costNote: "This pushes to origin. Every push from a session's branch asks you first." }}
        docked
      />,
    );
    expect(screen.getByTestId("approval-git-once")).toHaveTextContent("asks you every time");
    // Review (v1.375.0): true for every kind that cards, not commit / push only.
    expect(screen.getByTestId("approval-git-once")).toHaveTextContent(/git setting.*throws work away/);
    expect(screen.queryByTestId("approval-local-only")).toBeNull();
    expect(screen.getByTestId("approval-cost")).toHaveTextContent("This pushes to origin.");
    expect(screen.getByRole("button", { name: "Allow once" })).toBeInTheDocument();
    expect(screen.queryByTestId("approval-scope")).toBeNull();
  });
});

describe("the card arrives through the session's own stream", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("an approval frame with once_reason git draws the branch rule on the docked card", async () => {
    let ctl!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({ start(c) { ctl = c; } });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } })));
    api.gets["/build/sessions/s1"] = rawView();
    api.gets["/build/accounts"] = new api.ApiError("no such route", 404);
    render(<HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />);
    await screen.findByTestId("harness-empty");
    const box = screen.getByTestId("harness-input") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "Commit it" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect((globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.length).toBe(1));
    const frame = {
      id: "ap1", call_id: "c1", tool: "shell", args: { command: "git commit -am wip" },
      once_only: true, once_reason: "git", cost_note: `This makes a commit on ${BRANCH}. Every commit asks you first.`,
    };
    await act(async () => {
      ctl.enqueue(new TextEncoder().encode(`event: approval\ndata: ${JSON.stringify(frame)}\n\n`));
    });
    const card = await screen.findByTestId("chat-approval-card");
    expect(within(card).getByTestId("approval-git-once")).toHaveTextContent("asks you every time");
    expect(within(card).queryByTestId("approval-local-only")).toBeNull();
    expect(within(card).getByTestId("approval-cost")).toHaveTextContent(`This makes a commit on ${BRANCH}.`);
    await act(async () => {
      ctl.close();
    });
  });
});

describe("the decoders whitelist", () => {
  it("drops a compare link that is not a web page", () => {
    expect(decodeBranchStatus({ compare_url: "javascript:alert(1)" })!.compareUrl).toBe("");
    expect(statusLine(decodeBranchStatus({ remote: "" })!, BRANCH)).toBe(
      `0 commits on ${BRANCH} · nothing waiting to commit · no remote`,
    );
  });
});
