/**
 * A Build session's own git BRANCH (v1.375.0, IJ harness part 2 Phase 4) —
 * the screen's reading of the daemon's routes/build_git.py.
 *
 * The user's decisions: a new session in a git folder works on its own branch
 * `ij/<name>` in a worktree beside the repository (a switch on New session
 * works in the folder directly); the Branch view shows the whole diff against
 * the base; Commit (the session's model drafts the message, the user edits
 * it), Push (never a force), Create PR (GitHub CLI signed in; otherwise the
 * compare link), Merge into <base> (a normal merge, refused in words when it
 * cannot go cleanly) and Discard (the worktree to the trash, the branch kept)
 * are each a person's press.
 *
 * Every decoder WHITELISTS (a field the daemon did not promise dies here).
 * Kept OUTSIDE lib/api.ts (~71 test files mock it wholesale).
 */

import { pressedLines } from "@/lib/phonePresses";
import { ApiError, get, post } from "@/lib/api";
import { safeExternalUrl } from "@/lib/safeExternalUrl";

function safeHttpsUrl(raw: unknown, max = 2000): string {
  if (typeof raw !== "string") return "";
  const safe = safeExternalUrl(raw);
  if (!safe || safe.length > max) return "";
  return safe.startsWith("https://") ? safe : "";
}

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, max = 2000): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

function num(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0;
}

// ------------------------------------------------------------ New session

/**
 * v1.452.0 (readiness item 43, the owner's decision of 2026-11-08): the
 * owner works folder-first, so a new coding session works STRAIGHT IN the
 * folder by default. The switch is OFF unless the user turns it on (New
 * session's box and an empty session's folder chip), and it says what it
 * does without the word "worktree". When it is on, the Branch view's one
 * press "Keep these changes" brings the work back into the folder.
 */
export const BRANCH_SWITCH_LABEL = "Work in a separate copy of the folder";

/** The line under the switch: what on and off each do. `from` = the branch
 *  the copy starts from ("" when the folder is on no branch). */
export function branchSwitchWords(on: boolean, from: string): string {
  return on
    ? `Changes go to a copy of this folder, on a new branch from ${from || "the current commit"}. Your folder stays as it is until you press Keep these changes.`
    : "Off: changes go straight into this folder.";
}

/** The Branch view's one press: commit what is not committed yet, then merge
 *  the branch into the branch the session started from. */
export const KEEP_CHANGES_LABEL = "Keep these changes";

/** The commit message "Keep these changes" writes (no model call). */
export function keepCommitMessage(title: string): string {
  const t = title.replace(/\s+/g, " ").trim();
  return t ? t.slice(0, 200) : "Changes from a coding session";
}

/** What New session knows about a folder (GET /build/git/folder). */
export interface FolderGit {
  /** git is installed on this PC. */
  git: boolean;
  /** The folder is inside a git repository. */
  repo: boolean;
  /** The branch checked out there ("" when detached). */
  branch: string;
  /** A session can start its own branch here. */
  canBranch: boolean;
  /** Why not, in words ("" when it can). */
  note: string;
  /** Where the session's worktree would go. */
  worktreesDir: string;
}

export function decodeFolderGit(raw: unknown): FolderGit | null {
  const r = rec(raw);
  if (!r) return null;
  return {
    git: r.git === true,
    repo: r.repo === true,
    branch: str(r.branch, 200),
    canBranch: r.can_branch === true,
    note: str(r.note, 400),
    worktreesDir: str(r.worktrees_dir, 1000),
  };
}

/** The folder's git facts, or null (an older Iron Jarvis, a refusal). */
export async function fetchFolderGit(path: string): Promise<FolderGit | null> {
  try {
    return decodeFolderGit(await get<unknown>(`/build/git/folder?path=${encodeURIComponent(path)}`));
  } catch {
    return null;
  }
}

/** v1.449.0 (Wave D item 36): POST /build/git/init — what making a folder a
 *  repository did. */
export interface RepoMade {
  /** A repository was made now (false: the folder already was one). */
  made: boolean;
  /** A night task can branch from it now. */
  canBranch: boolean;
  /** Files the first commit left out (secret-named, too big, …), by path. */
  leftOut: { path: string; why: string }[];
  note: string;
}

export function decodeRepoMade(raw: unknown): RepoMade {
  const r = rec(raw);
  const left = Array.isArray(r?.left_out) ? (r?.left_out as unknown[]) : [];
  return {
    made: r?.made === true,
    canBranch: r?.can_branch === true,
    leftOut: left
      .map((x) => rec(x))
      .filter((x): x is Record<string, unknown> => !!x && typeof x.path === "string")
      .map((x) => ({ path: str(x.path, 1000), why: str(x.why, 300) }))
      .slice(0, 50),
    note: str(r?.note, 400),
  };
}

/** Make `path` a git repository with one first commit (the daemon decides;
 *  a refusal comes back as the thrown ApiError's message). */
export async function initRepo(path: string): Promise<RepoMade> {
  return decodeRepoMade(await post<unknown>("/build/git/init", { path }));
}

/** The note after "Make this folder a repository". */
export function repoMadeWords(r: RepoMade): string {
  if (!r.made) return r.note || "This folder is already a git repository.";
  const head = "Done: this folder is a git repository now, with a first commit of its files.";
  if (r.leftOut.length === 0) return head;
  const names = r.leftOut.slice(0, 3).map((x) => x.path).join(", ");
  const more = r.leftOut.length > 3 ? ` and ${r.leftOut.length - 3} more` : "";
  return `${head} Left out of it: ${names}${more}.`;
}

/** The line New session shows for a folder (null = nothing to say: a folder
 *  outside a repository, or no answer). */
export function folderGitLine(info: FolderGit | null): string | null {
  if (!info) return null;
  if (!info.git) return "Git is not installed on this PC, so the session works in the folder directly.";
  if (!info.repo) return null;
  if (!info.canBranch) return info.note || "This repository cannot start a branch here, so the session works in the folder directly.";
  return null;
}

// --------------------------------------------------------------- a session

/** `git` on a session's view (null = it works in its folder directly). */
export interface SessionGit {
  branch: string;
  base: string;
  baseCommit: string;
  worktree: string;
  checkout: string;
  repo: string;
  merged: boolean;
  mergedInto: string;
  removed: boolean;
  prUrl: string;
}

export function decodeSessionGit(raw: unknown): SessionGit | null {
  const r = rec(raw);
  const branch = str(r?.branch, 300);
  if (!r || !branch) return null;
  return {
    branch,
    base: str(r.base, 300),
    baseCommit: str(r.base_commit, 40),
    worktree: str(r.worktree, 1000),
    checkout: str(r.checkout, 1000),
    repo: str(r.repo, 1000),
    merged: r.merged === true,
    mergedInto: str(r.merged_into, 300),
    removed: r.removed === true,
    prUrl: safeHttpsUrl(r.pr_url, 1000),
  };
}

/** The header's words: "ij/fix-3f2a from main" (and what became of it). */
export function branchLine(g: SessionGit): string {
  const from = g.base ? ` from ${g.base}` : "";
  const end = g.removed ? " · its own copy of the folder removed" : g.merged ? ` · merged into ${g.mergedInto || g.base}` : "";
  return `${g.branch}${from}${end}`;
}

export interface GhState {
  installed: boolean;
  signedIn: boolean | null;
  note: string;
}

export interface BranchStatus {
  exists: boolean;
  ahead: number;
  behind: number;
  uncommitted: number;
  remote: string;
  pushed: boolean;
  unpushed: number;
  inBase: boolean;
  baseExists: boolean;
  baseCheckedOutAt: string;
  commits: { sha: string; subject: string }[];
  prDraft: { title: string; body: string };
  compareUrl: string;
  gh: GhState;
  /** Next leaps 11-b: the presses made on a paired phone, as the session's
   *  record says them ("Pushed, pressed on Pocket."), from the daemon's own
   *  words (phone/presses.pressed_lines). */
  pressed: string[];
}

export function decodeBranchStatus(raw: unknown): BranchStatus | null {
  const r = rec(raw);
  if (!r) return null;
  const gh = rec(r.gh) ?? {};
  const draft = rec(r.pr_draft) ?? {};
  return {
    exists: r.exists === true,
    ahead: num(r.ahead),
    behind: num(r.behind),
    uncommitted: num(r.uncommitted),
    remote: str(r.remote, 200),
    pushed: r.pushed === true,
    unpushed: num(r.unpushed),
    inBase: r.in_base === true,
    baseExists: r.base_exists === true,
    baseCheckedOutAt: str(r.base_checked_out_at, 1000),
    commits: (Array.isArray(r.commits) ? r.commits : [])
      .map((c) => rec(c))
      .filter((c): c is Record<string, unknown> => !!c)
      .map((c) => ({ sha: str(c.sha, 40), subject: str(c.subject, 300) }))
      .filter((c) => c.sha)
      .slice(0, 20),
    prDraft: { title: str(draft.title, 250), body: str(draft.body, 20_000) },
    // Only a web page on GitHub is ever opened from here.
    compareUrl: safeHttpsUrl(r.compare_url, 2000),
    gh: {
      installed: gh.installed === true,
      signedIn: gh.signed_in === true ? true : gh.signed_in === false ? false : null,
      note: str(gh.note, 400),
    },
    pressed: pressedLines(r.pressed),
  };
}

/** One line for the branch: commits, files not committed, the remote. */
export function statusLine(s: BranchStatus, branch: string): string {
  const commits = `${s.ahead} commit${s.ahead === 1 ? "" : "s"} on ${branch}`;
  const files = s.uncommitted
    ? `${s.uncommitted} file${s.uncommitted === 1 ? "" : "s"} not committed`
    : "nothing waiting to commit";
  const remote = !s.remote
    ? "no remote"
    : s.pushed
      ? `pushed to ${s.remote}`
      : s.unpushed
        ? `${s.unpushed} not pushed to ${s.remote}`
        : `not on ${s.remote} yet`;
  return `${commits} · ${files} · ${remote}`;
}

export interface PrInfo {
  url: string;
  number: number | null;
  state: string;
  words: string;
  checks: { passed: number; failed: number; pending: number };
}

export function decodePr(raw: unknown): PrInfo | null {
  const r = rec(raw);
  if (!r) return null;
  const checks = rec(r.checks) ?? {};
  return {
    url: safeHttpsUrl(r.url, 1000),
    number: typeof r.number === "number" ? r.number : null,
    state: str(r.state, 40),
    words: str(r.words, 300),
    checks: { passed: num(checks.passed), failed: num(checks.failed), pending: num(checks.pending) },
  };
}

// ------------------------------------------------------------- the actions

/** A refusal in the daemon's words, and git's own output (masked) to fold
 *  under Details. */
export interface GitRefusal {
  detail: string;
  details: string;
}

export function gitRefusal(e: unknown, fallback = "That did not go through."): GitRefusal {
  if (e instanceof ApiError) {
    const body = rec(e.body);
    return {
      detail: str(body?.detail, 2000) || e.message || fallback,
      details: str(body?.details, 8000),
    };
  }
  return { detail: e instanceof Error && e.message ? e.message : fallback, details: "" };
}

/** Where a session's git routes live: Chat › Code's coding sessions
 *  (`/build/sessions`, routes/build_git.py) or, 22-b, Build › Code's
 *  (`/build/app/sessions`, routes/build_app_git.py — the same answers). */
export type GitRoot = "/build/sessions" | "/build/app/sessions";
export const CHAT_CODE_GIT: GitRoot = "/build/sessions";
export const BUILD_CODE_GIT: GitRoot = "/build/app/sessions";

function base(id: string): string {
  return `/build/sessions/${encodeURIComponent(id)}/git`;
}

/** 22-b: Build › Code's own (lib/buildAppGit reads the rest of them). */
function appBase(id: string): string {
  return `/build/app/sessions/${encodeURIComponent(id)}/git`;
}

/** Each address is written out whole for each root, so the route check
 *  (tests/test_wave6_dead_code_v14390.py, a static read) sees its caller. */
function at(root: GitRoot, chat: string, app: string): string {
  return root === BUILD_CODE_GIT ? app : chat;
}

export async function getBranchStatus(id: string, root: GitRoot = CHAT_CODE_GIT): Promise<BranchStatus | null> {
  return decodeBranchStatus(await get<unknown>(at(root, `${base(id)}`, `${appBase(id)}`)));
}

/** The Branch view's answer, raw — the Changes pane's own `decodeChanges`
 *  (components/chat/ChangedFiles) reads it, so this file stays free of the
 *  component tree (lib/buildSessions imports it). */
export async function getBranchChangesRaw(id: string, root: GitRoot = CHAT_CODE_GIT): Promise<unknown> {
  return get<unknown>(at(root, `${base(id)}/diff`, `${appBase(id)}/diff`));
}

export function moreFiles(raw: unknown): boolean {
  return rec(raw)?.truncated_files === true;
}

export interface CommitDraft {
  drafted: boolean;
  message: string;
  note: string;
}

export async function draftCommit(id: string, root: GitRoot = CHAT_CODE_GIT): Promise<CommitDraft> {
  const r = rec(await post<unknown>(at(root, `${base(id)}/draft`, `${appBase(id)}/draft`), {})) ?? {};
  return { drafted: r.drafted === true, message: str(r.message, 5000), note: str(r.note, 400) };
}

export async function commitBranch(
  id: string,
  message: string,
  root: GitRoot = CHAT_CODE_GIT,
): Promise<{ sha: string; subject: string; note: string }> {
  const r = rec(await post<unknown>(at(root, `${base(id)}/commit`, `${appBase(id)}/commit`), { message })) ?? {};
  return { sha: str(r.sha, 40), subject: str(r.subject, 300), note: str(r.note, 400) };
}

export async function pushBranch(id: string, root: GitRoot = CHAT_CODE_GIT): Promise<{ remote: string; branch: string }> {
  const r = rec(await post<unknown>(at(root, `${base(id)}/push`, `${appBase(id)}/push`), {})) ?? {};
  return { remote: str(r.remote, 200), branch: str(r.branch, 300) };
}

export async function createPr(
  id: string,
  title: string,
  body: string,
  root: GitRoot = CHAT_CODE_GIT,
): Promise<{ url: string; number: number | null }> {
  const r = rec(await post<unknown>(at(root, `${base(id)}/pr`, `${appBase(id)}/pr`), { title, body })) ?? {};
  const url = str(r.url, 1000);
  return { url: /^https:\/\//.test(url) ? url : "", number: typeof r.number === "number" ? r.number : null };
}

export async function getPr(id: string, root: GitRoot = CHAT_CODE_GIT): Promise<PrInfo | null> {
  return decodePr(await get<unknown>(at(root, `${base(id)}/pr`, `${appBase(id)}/pr`)));
}

export async function mergeBranch(id: string, root: GitRoot = CHAT_CODE_GIT): Promise<{ into: string; where: string; commit: string }> {
  const r = rec(await post<unknown>(at(root, `${base(id)}/merge`, `${appBase(id)}/merge`), {})) ?? {};
  return { into: str(r.into, 300), where: str(r.where, 1000), commit: str(r.commit, 40) };
}

export async function discardBranch(
  id: string,
  afterMerge = false,
  root: GitRoot = CHAT_CODE_GIT,
): Promise<{ trash: string; note: string }> {
  const r =
    rec(
      await post<unknown>(at(root, `${base(id)}/discard`, `${appBase(id)}/discard`), {
        confirm: true,
        after_merge: afterMerge,
      }),
    ) ?? {};
  return { trash: str(r.trash, 1000), note: str(r.note, 400) };
}

/** How often an open pull request's checks are read while the Branch view is
 *  on screen (slow — never a tight loop). */
export const PR_POLL_MS = 60_000;

/** Phase 3 (v1.791.0): payload for reversing one hunk inside a Chat › Code
 *  session's folder (`POST /build/sessions/{thread_id}/undo-hunk`). */
export interface HunkUndoPayload {
  path: string;
  old_start: number;
  new_start: number;
  old_lines: string[];
  new_lines: string[];
}

export async function undoSessionHunk(
  id: string,
  payload: HunkUndoPayload,
): Promise<{ undone: boolean; path: string; actionId: string }> {
  const r =
    rec(
      await post<unknown>(`/build/sessions/${encodeURIComponent(id)}/undo-hunk`, payload),
    ) ?? {};
  return {
    undone: r.undone === true || r.ok === true,
    path: str(r.path, 1000),
    actionId: str(r.action_id, 200),
  };
}

/** Phase 3 (v1.791.0): inline ReplyGit read for Chat › Code sessions (branch
 *  and folder alike). Literal route string kept for static route checks. */
export async function getSessionReplyGitRaw(id: string): Promise<unknown> {
  return get<unknown>(`/build/sessions/${encodeURIComponent(id)}/git/reply`);
}

/** Phase 3 (v1.791.0): inline ReplyGit commit for Chat › Code sessions. */
export async function commitSessionReplyGit(
  id: string,
  message: string,
  paths: string[] | null,
): Promise<{ sha: string; subject: string; note: string; files: number }> {
  const r =
    rec(
      await post<unknown>(
        `/build/sessions/${encodeURIComponent(id)}/git/reply-commit`,
        paths ? { message, paths } : { message },
      ),
    ) ?? {};
  return {
    sha: str(r.sha, 40),
    subject: str(r.subject, 300),
    note: str(r.note, 400),
    files: num(r.files),
  };
}
