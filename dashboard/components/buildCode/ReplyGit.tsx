"use client";

/**
 * 22-b (R3.4): under the newest settled Build › Code reply, Commit and Open a
 * pull request — one press each, the message ready to edit (lib/buildAppGit,
 * the daemon's routes/build_app_git.py).
 *
 *  - The message is already there when the row shows: Iron Jarvis wrote it
 *    from the session's own record (the first message and the files), never
 *    a model. Commit is the ONE main button.
 *  - A session in the folder directly lists every changed file with a tick
 *    (other programs' changes are listed too) and commits ONLY the ticked
 *    ones; what the user staged for any other file stays staged.
 *  - A session on its own branch commits everything in its own copy of the
 *    folder; the Changes tab's Branch view has Push, Merge and Discard.
 *  - Open a pull request uses the branch's own title (editable) and is
 *    offered only when one can be opened; otherwise its one quiet line says
 *    why ("Start the next session on its own branch to open a pull
 *    request.").
 *  - (review) The pull request's link is the folder's own read for a folder
 *    session (sent only while the folder is on that pull request's branch,
 *    `buildAppGit.prLinkFor`), so a folder now on another branch is offered
 *    a pull request of its own. Once one is open, commits it lacks are said
 *    in one quiet line with one quiet Push (never a force).
 *
 * Read once per settled reply (`readKey`), never polled. Nothing is drawn
 * when the folder is not a repository or there is nothing to offer.
 */

import { memo, useCallback, useEffect, useRef, useState } from "react";
import { GitBranch, Loader2 } from "lucide-react";
import { Button } from "@/components/ui";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
import {
  COMMIT_LABEL,
  MESSAGE_FROM_RECORD,
  OPEN_PR_LABEL,
  PUSH_LABEL,
  TICKS_LINE,
  branchFilesLine,
  canCommit,
  commitAppGit,
  decodeAppGit,
  draftFor,
  getAppGit,
  ghNoteWords,
  hasGitWork,
  needsPush,
  openAppPr,
  ownChanges,
  prLinkFor,
  prLinkWords,
  pushedWords,
  unpushedLine,
  type AppGit,
} from "@/lib/buildAppGit";
import {
  BUILD_CODE_GIT,
  CHAT_CODE_GIT,
  commitSessionReplyGit,
  createPr,
  getSessionReplyGitRaw,
  gitRefusal,
  pushBranch,
  type GitRefusal,
} from "@/lib/buildGit";

/** Phase 3 (v1.791.0): injectable backend adapter so ReplyGit serves both
 *  Build › Code (default) and Chat › Code (`CHAT_CODE_REPLY_GIT`). */
export interface ReplyGitAdapter {
  getGit: (id: string) => Promise<AppGit | null>;
  draftFor?: (id: string, paths: string[]) => Promise<string>;
  commit: (
    id: string,
    message: string,
    paths: string[] | null,
  ) => Promise<{ sha: string; subject: string; note: string; files: number }>;
  openPr: (id: string, title: string, body: string) => Promise<{ url: string; number: number | null }>;
  push: (id: string) => Promise<{ remote: string; branch: string }>;
}

const DEFAULT_ADAPTER: ReplyGitAdapter = {
  getGit: getAppGit,
  draftFor,
  commit: commitAppGit,
  openPr: openAppPr,
  push: (id) => pushBranch(id, BUILD_CODE_GIT),
};

export const CHAT_CODE_REPLY_GIT: ReplyGitAdapter = {
  getGit: async (id) => decodeAppGit(await getSessionReplyGitRaw(id)),
  commit: commitSessionReplyGit,
  openPr: (id, title, body) => createPr(id, title, body, CHAT_CODE_GIT),
  push: (id) => pushBranch(id, CHAT_CODE_GIT),
};

const FIELD =
  "w-full min-w-0 rounded-lg border hairline bg-transparent px-2 py-1.5 text-[13px] text-zinc-100 outline-none placeholder:text-zinc-600 focus:border-accent/50";
const QUIET_BTN =
  "inline-flex h-7 items-center rounded-lg px-2 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-50";

/** How long the row waits for the reply's end to settle before it reads. */
export const READ_AFTER_MS = 400;

const STATUS_WORDS: Record<string, string> = {
  created: "new",
  modified: "changed",
  deleted: "deleted",
  renamed: "renamed",
};

export const ReplyGit = memo(function ReplyGit({
  sessionId,
  readKey,
  prUrl = "",
  api = DEFAULT_ADAPTER,
  onChanged,
}: {
  sessionId: string;
  /** Changes when a reply settles: the row reads the folder again. */
  readKey: string;
  /** The pull request a BRANCH session's view names ("" = none). A folder
   *  session's is the folder's own read (`prLinkFor`): this is not used. */
  prUrl?: string;
  /** Optional API adapter (defaults to Build › Code; Chat › Code passes CHAT_CODE_REPLY_GIT). */
  api?: ReplyGitAdapter;
  /** Something changed on the row (a commit, a pull request). */
  onChanged?: () => void;
}) {
  const daemonEpoch = useDaemonEpoch();
  const [git, setGit] = useState<AppGit | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [message, setMessage] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState<"" | "commit" | "pr" | "push">("");
  const [note, setNote] = useState("");
  const [refusal, setRefusal] = useState<GitRefusal | null>(null);
  const [openedUrl, setOpenedUrl] = useState("");
  const edited = useRef(false);
  const titleEdited = useRef(false);
  const seq = useRef(0);
  const draftSeq = useRef(0);
  const actSeqRef = useRef(0);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const prevSessionIdRef = useRef(sessionId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seq.current += 1;
      draftSeq.current += 1;
      actSeqRef.current += 1;
    };
  }, []);

  const read = useCallback(async () => {
    const n = ++seq.current;
    try {
      const g = await api.getGit(sessionId);
      if (!mountedRef.current || n !== seq.current) return;
      setGit(g);
      if (g) {
        setTicked(new Set(g.files.filter((f) => f.ticked).map((f) => f.rel)));
        if (!edited.current) setMessage(g.draft);
        if (!titleEdited.current) setTitle(g.prDraft.title);
      }
    } catch {
      // A folder that cannot be read draws nothing (the Changes tab says why).
      if (mountedRef.current && n === seq.current) setGit(null);
    }
  }, [sessionId, api]);
  const readRef = useRef(read);
  readRef.current = read;

  useEffect(() => {
    const switched = prevSessionIdRef.current !== sessionId;
    prevSessionIdRef.current = sessionId;
    edited.current = false;
    titleEdited.current = false;
    setNote("");
    setRefusal(null);
    // The link of a pull request opened here comes back with the read (the
    // folder's branch may have changed since).
    setOpenedUrl("");
    if (switched) {
      seq.current += 1;
      draftSeq.current += 1;
      actSeqRef.current += 1;
      busyRef.current = false;
      setBusy("");
      setGit(null);
      setTicked(new Set());
      setMessage("");
      setTitle("");
    }
    // Read once the reply's end has settled (its last rows land in a burst;
    // opened on a scratch daemon, each one asked again, one after another).
    const t = window.setTimeout(() => void read(), READ_AFTER_MS);
    return () => window.clearTimeout(t);
  }, [sessionId, read, readKey]);

  const seenEpochRef = useRef(daemonEpoch);
  useEffect(() => {
    if (daemonEpoch === seenEpochRef.current) return;
    seenEpochRef.current = daemonEpoch;
    if (!busyRef.current) void read();
  }, [daemonEpoch, read]);

  async function toggle(rel: string) {
    if (busyRef.current) return;
    const next = new Set(ticked);
    if (next.has(rel)) next.delete(rel);
    else next.add(rel);
    setTicked(next);
    if (edited.current || !api.draftFor) return;
    // The message lists the ticked files: written again for them (the
    // record's draft, no model), unless the user has edited it.
    const startedSession = sessionIdRef.current;
    const n = ++draftSeq.current;
    try {
      const m = await api.draftFor(startedSession, Array.from(next));
      if (mountedRef.current && sessionIdRef.current === startedSession && n === draftSeq.current && !edited.current) {
        setMessage(m);
      }
    } catch {
      /* the message stays as it is */
    }
  }

  async function commit() {
    if (busyRef.current || !git || busy) return;
    busyRef.current = true;
    const startedSession = sessionIdRef.current;
    const myAct = ++actSeqRef.current;
    setBusy("commit");
    setRefusal(null);
    setNote("");
    try {
      const done = await api.commit(startedSession, message, git.kind === "folder" ? Array.from(ticked) : null);
      if (!mountedRef.current || sessionIdRef.current !== startedSession || actSeqRef.current !== myAct) return;
      edited.current = false;
      setNote(`Committed ${done.sha}: ${done.subject}${done.note ? ` ${done.note}` : ""}`);
      onChanged?.();
      await readRef.current();
    } catch (e) {
      if (mountedRef.current && sessionIdRef.current === startedSession && actSeqRef.current === myAct) {
        setRefusal(gitRefusal(e, "The commit did not go through."));
      }
    } finally {
      if (sessionIdRef.current === startedSession && actSeqRef.current === myAct) {
        busyRef.current = false;
        if (mountedRef.current) setBusy("");
      }
    }
  }

  async function openPr() {
    if (busyRef.current || !git || busy) return;
    busyRef.current = true;
    const startedSession = sessionIdRef.current;
    const myAct = ++actSeqRef.current;
    setBusy("pr");
    setRefusal(null);
    setNote("");
    try {
      const made = await api.openPr(startedSession, title, git.prDraft.body);
      if (!mountedRef.current || sessionIdRef.current !== startedSession || actSeqRef.current !== myAct) return;
      const safeMade = safeExternalUrl(made.url);
      setOpenedUrl(safeMade.startsWith("https://") ? safeMade : "");
      setNote(made.number ? `Pull request #${made.number} is open.` : "The pull request is open.");
      onChanged?.();
      await readRef.current();
    } catch (e) {
      if (mountedRef.current && sessionIdRef.current === startedSession && actSeqRef.current === myAct) {
        setRefusal(gitRefusal(e, "The pull request was not opened."));
      }
    } finally {
      if (sessionIdRef.current === startedSession && actSeqRef.current === myAct) {
        busyRef.current = false;
        if (mountedRef.current) setBusy("");
      }
    }
  }

  async function push() {
    if (busyRef.current || !git || busy) return;
    busyRef.current = true;
    const startedSession = sessionIdRef.current;
    const myAct = ++actSeqRef.current;
    const n = git.unpushed;
    setBusy("push");
    setRefusal(null);
    setNote("");
    try {
      const done = await api.push(startedSession);
      if (!mountedRef.current || sessionIdRef.current !== startedSession || actSeqRef.current !== myAct) return;
      setNote(pushedWords(done.branch || git.branch, done.remote || git.remote, n));
      onChanged?.();
      await readRef.current();
    } catch (e) {
      if (mountedRef.current && sessionIdRef.current === startedSession && actSeqRef.current === myAct) {
        setRefusal(gitRefusal(e, "The push did not go through."));
      }
    } finally {
      if (sessionIdRef.current === startedSession && actSeqRef.current === myAct) {
        busyRef.current = false;
        if (mountedRef.current) setBusy("");
      }
    }
  }

  const safeHttps = (raw: unknown): string => {
    const safe = safeExternalUrl(raw);
    return safe.startsWith("https://") ? safe : "";
  };
  const link = safeHttps(openedUrl) || safeHttps(prLinkFor(git, prUrl));
  if (!git || !hasGitWork(git, link)) {
    return note ? (
      <p role="status" data-testid="code-git-note" className="mt-3 break-words text-[12px] text-zinc-400">
        {note}
      </p>
    ) : null;
  }
  // The commit part shows while the session has changes of its own (as read:
  // a tick the user takes off keeps the list, with Commit waiting).
  const toCommit = git.uncommitted > 0 && ownChanges(git);
  const gh = git.kind === "branch" ? git.status?.gh ?? null : git.gh;
  const ghReady = !!gh && gh.installed && gh.signedIn === true;
  // A pull request once there are commits the main branch lacks (files left
  // unticked do not hold it back: they are not in it).
  const prPossible = git.canPr && !link && git.ahead > 0;
  const commitReady = canCommit(git, ticked, message);

  return (
    <div
      data-testid="code-git"
      data-kind={git.kind}
      role="group"
      aria-label="Commit and pull request"
      className="mt-3 grid min-w-0 gap-2 rounded-xl bg-white/[0.03] p-3"
    >
      {toCommit ? (
        <>
          <p className="flex min-w-0 items-start gap-1.5 text-[12px] text-zinc-400">
            <GitBranch size={12} aria-hidden className="mt-[3px] shrink-0" />
            <span data-testid="code-git-files-line" className="min-w-0 break-words">
              {git.kind === "branch" ? branchFilesLine(git.uncommitted, git.branch) : TICKS_LINE}
            </span>
          </p>
          {git.kind === "folder" ? (
            <ul data-testid="code-git-files" aria-label="Changed files" className="max-h-48 min-w-0 space-y-0.5 overflow-y-auto">
              {git.files.map((f) => (
                <li key={f.rel} className="min-w-0">
                  <label className="flex min-w-0 items-start gap-2 text-[12px] text-zinc-300">
                    <input
                      type="checkbox"
                      data-testid="code-git-tick"
                      data-rel={f.rel}
                      checked={ticked.has(f.rel)}
                      disabled={!!busy}
                      onChange={() => void toggle(f.rel)}
                      className="mt-0.5 shrink-0 accent-accent"
                    />
                    <span className="min-w-0 font-mono text-[11.5px] [overflow-wrap:anywhere]">{f.rel}</span>
                    <span className="shrink-0 text-zinc-500">{STATUS_WORDS[f.status] ?? f.status}</span>
                  </label>
                </li>
              ))}
              {git.more > 0 ? (
                <li className="text-[12px] text-zinc-500">and {git.more} more, not listed (not committed from here)</li>
              ) : null}
            </ul>
          ) : null}
          <textarea
            data-testid="code-git-message"
            aria-label="Commit message"
            value={message}
            onChange={(e) => {
              edited.current = true;
              setMessage(e.target.value);
            }}
            rows={3}
            disabled={!!busy}
            className={`${FIELD} resize-y font-mono`}
          />
          <p className="text-[11px] text-zinc-500">{MESSAGE_FROM_RECORD}</p>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="primary"
              size="sm"
              data-testid="code-git-commit"
              disabled={!!busy || !commitReady}
              onClick={() => void commit()}
            >
              {busy === "commit" ? <Loader2 size={13} className="animate-spin" aria-label="Working" /> : null}
              {COMMIT_LABEL}
            </Button>
            {git.kind === "folder" && git.onMain && git.prNote ? (
              <span data-testid="code-git-pr-note" className="min-w-0 break-words text-[12px] text-zinc-500">
                {git.prNote}
              </span>
            ) : null}
          </div>
        </>
      ) : null}

      {prPossible ? (
        ghReady ? (
          <div data-testid="code-git-pr" className="grid min-w-0 gap-1.5">
            <input
              data-testid="code-git-pr-title"
              aria-label="Pull request title"
              value={title}
              onChange={(e) => {
                titleEdited.current = true;
                setTitle(e.target.value);
              }}
              disabled={!!busy}
              className={FIELD}
            />
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant={toCommit ? "secondary" : "primary"}
                size="sm"
                data-testid="code-git-open-pr"
                disabled={!!busy || !title.trim()}
                onClick={() => void openPr()}
              >
                {busy === "pr" ? <Loader2 size={13} className="animate-spin" aria-label="Working" /> : null}
                {OPEN_PR_LABEL}
              </Button>
              <span className="min-w-0 break-words text-[12px] text-zinc-500">
                Into {git.main}{git.pushed ? "" : `; pushes ${git.branch} first (never a force)`}.
              </span>
            </div>
          </div>
        ) : (
          <div data-testid="code-git-pr-fallback" className="space-y-1 text-[12px] text-zinc-400">
            <p className="break-words">{ghNoteWords(gh?.note || "") || "Pull requests are made on GitHub's own page."}</p>
            {(() => {
              const safeCompareUrl = safeHttps(git.kind === "branch" ? git.status?.compareUrl : git.compareUrl);
              return safeCompareUrl ? (
                <a
                  data-testid="code-git-compare"
                  href={safeCompareUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-accent underline-offset-2 hover:underline"
                >
                  {OPEN_PR_LABEL} on GitHub
                </a>
              ) : null;
            })()}
          </div>
        )
      ) : !toCommit && !link && git.prNote ? (
        <p data-testid="code-git-pr-note" className="break-words text-[12px] text-zinc-500">
          {git.prNote}
        </p>
      ) : null}

      {link ? (
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <a
            data-testid="code-git-pr-link"
            href={link}
            target="_blank"
            rel="noopener noreferrer"
            className="w-fit text-[12px] text-accent underline-offset-2 hover:underline"
          >
            {prLinkWords(Number(link.match(/\/pull\/(\d+)/)?.[1]) || null)}
          </a>
          {needsPush(git, link) ? (
            <>
              <span data-testid="code-git-unpushed" className="min-w-0 break-words text-[12px] text-zinc-500">
                {unpushedLine(git.unpushed, git.branch)}
              </span>
              <button
                type="button"
                data-testid="code-git-push"
                disabled={!!busy}
                onClick={() => void push()}
                className={QUIET_BTN}
              >
                {busy === "push" ? <Loader2 size={13} className="mr-1 animate-spin" aria-label="Working" /> : null}
                {PUSH_LABEL}
              </button>
            </>
          ) : null}
        </div>
      ) : null}

      {note ? (
        <p role="status" data-testid="code-git-note" className="break-words text-[12px] text-zinc-300">
          {note}
        </p>
      ) : null}
      {refusal ? (
        <div role="alert" data-testid="code-git-error" className="space-y-1 text-[12px]">
          <p className="break-words text-tone-danger">{refusal.detail}</p>
          {refusal.details ? (
            <details>
              <summary className="cursor-pointer text-zinc-500 hover:text-zinc-300">Details</summary>
              <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded-md bg-white/[0.03] p-2 font-mono text-[11px] text-zinc-400">
                {refusal.details}
              </pre>
            </details>
          ) : null}
        </div>
      ) : null}
    </div>
  );
});

export default ReplyGit;
