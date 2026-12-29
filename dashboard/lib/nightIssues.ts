/**
 * GITHUB ISSUES INTO TONIGHT (next leaps 26-c, master plan R3.11): a folder's
 * switch "Queue issues labelled jarvis", the issues labelled by someone else
 * that wait for the user's Queue it, and a night task's "From issue #12".
 * The daemon's harness/github_issues.py and routes/night_issues.py.
 * 26-d (R4.34): the folder's other switch, "Answer review comments
 * overnight" (harness/pr_comments_night.py, routes/night_comments.py).
 *
 * D-26.2: only a label the user put on queues a task by itself; anyone
 * else's is an offer. The issue's own words never reach this screen except
 * its title (drawn as plain text) — they are kept for the model, fenced.
 */

import { post } from "@/lib/api";
import { safeExternalUrl } from "@/lib/safeExternalUrl";

/** The label that queues an issue (the daemon's github_issues.LABEL). */
export const ISSUE_LABEL = "jarvis";

/** The switch's words (VOCABULARY.md). */
export const ISSUE_SWITCH_WORDS = `Queue issues labelled ${ISSUE_LABEL}`;

/** What the switch does, said once under it. */
export const ISSUE_SWITCH_HINT =
  "Label an issue jarvis on GitHub and it joins tonight's list. Iron Jarvis reads with your GitHub CLI, every 10 minutes or less often while nothing changes, and writes nothing to GitHub.";

/** 26-d (R4.34): the folder's other switch (VOCABULARY.md). */
export const COMMENTS_SWITCH_WORDS = "Answer review comments overnight";

/** What it does, said once under it. */
export const COMMENTS_SWITCH_HINT =
  "In the night window, new review comments from people with write access are answered in their coding session, one commit each, by the session's own model on its own account. Nothing is pushed or posted until you press Push and reply; comments from anyone else wait for your tick.";

export interface IssueFolder {
  folder: string;
  on: boolean;
  label: string;
  /** "owner/repo" ("" before the first read). */
  repo: string;
  lastReadAt: string | null;
  /** Why the last read failed, in words ("" = it worked). */
  problem: string;
  /** 26-d: "Answer review comments overnight" is on for this folder. */
  comments: boolean;
}

export interface IssueOffer {
  id: string;
  folder: string;
  number: number;
  title: string;
  url: string;
  labelledBy: string;
}

export interface IssuesPart {
  label: string;
  folders: IssueFolder[];
  offers: IssueOffer[];
}

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, max = 2000): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

/** A link only to a GitHub issue page (https), else "". */
export function issueLink(raw: unknown): string {
  const safe = safeExternalUrl(raw);
  if (!safe || safe.length > 500) return "";
  try {
    const u = new URL(safe);
    if (u.protocol !== "https:") return "";
    if (u.port || u.search || u.hash) return "";
    const host = u.hostname.toLowerCase();
    const validGithubHost =
      host === "github.com" ||
      /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.github\.com$/.test(host);
    if (!validGithubHost) return "";
    if (!/^\/[^/\s]+\/[^/\s]+\/issues\/\d+$/.test(u.pathname)) return "";
    return safe;
  } catch {
    return "";
  }
}

function decodeFolder(raw: unknown): IssueFolder | null {
  const r = rec(raw);
  const folder = str(r?.folder, 1000);
  if (!folder) return null;
  return {
    folder,
    on: r?.on === true,
    label: str(r?.label, 50) || ISSUE_LABEL,
    repo: str(r?.repo, 210),
    lastReadAt: typeof r?.last_read_at === "string" ? r.last_read_at : null,
    problem: str(r?.problem, 400),
    comments: r?.comments === true,
  };
}

function decodeOffer(raw: unknown): IssueOffer | null {
  const r = rec(raw);
  const id = str(r?.id, 400);
  const number = typeof r?.number === "number" && Number.isInteger(r.number) && r.number > 0 ? r.number : 0;
  if (!id || !number) return null;
  return {
    id,
    folder: str(r?.folder, 1000),
    number,
    title: str(r?.title, 200),
    url: issueLink(r?.url),
    labelledBy: str(r?.labelled_by, 60) || "someone",
  };
}

export function decodeIssuesPart(raw: unknown): IssuesPart {
  const r = rec(raw);
  return {
    label: str(r?.label, 50) || ISSUE_LABEL,
    folders: (Array.isArray(r?.folders) ? (r?.folders as unknown[]) : [])
      .map(decodeFolder)
      .filter((f): f is IssueFolder => f !== null),
    offers: (Array.isArray(r?.offers) ? (r?.offers as unknown[]) : [])
      .map(decodeOffer)
      .filter((o): o is IssueOffer => o !== null),
  };
}

/** "Labelled by sam: queue it?" — an offer's question. */
export function offerWords(o: Pick<IssueOffer, "labelledBy">): string {
  return `Labelled by ${o.labelledBy}: queue it?`;
}

/** "From issue #12" — a night task made from an issue. */
export function fromIssueWords(issue: number): string {
  return issue > 0 ? `From issue #${issue}` : "";
}

/** Folders to show a switch for: the ones with a switch already, then the
 *  user's coding folders, each once (by its lower-cased path). */
export function switchFolders(part: IssuesPart, folders: readonly string[]): IssueFolder[] {
  const seen = new Set<string>();
  const out: IssueFolder[] = [];
  const key = (f: string) => f.replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
  for (const f of part.folders) {
    if (seen.has(key(f.folder))) continue;
    seen.add(key(f.folder));
    out.push(f);
  }
  for (const folder of folders) {
    if (!folder || seen.has(key(folder))) continue;
    seen.add(key(folder));
    out.push({ folder, on: false, label: part.label, repo: "", lastReadAt: null, problem: "", comments: false });
  }
  return out;
}

// ------------------------------------------------------------------ calls

export async function setIssueSwitch(folder: string, on: boolean): Promise<IssuesPart> {
  return decodeIssuesPart(await post<unknown>("/build/night/issues", { folder, on }));
}

/** 26-d: a folder's "Answer review comments overnight". */
export async function setCommentsSwitch(folder: string, on: boolean): Promise<IssuesPart> {
  return decodeIssuesPart(await post<unknown>("/build/night/comments", { folder, on }));
}

export async function answerIssueOffer(id: string, queue: boolean): Promise<IssuesPart> {
  return decodeIssuesPart(await post<unknown>("/build/night/issues/offer", { id, queue }));
}
