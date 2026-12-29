"use client";

/**
 * The BRANCH view of a Build session's Changes pane (v1.375.0, IJ harness
 * part 2 Phase 4) — for a session that works on its own git branch in a
 * worktree beside the repository (the user's decisions 1–3).
 *
 *  - one line for the branch: its commits, the files not committed yet, and
 *    whether the remote has it;
 *  - the whole diff against its base (where they meet), committed and not,
 *    in the Changes pane's one scrolling review (`ChangesReview`, v1.405.0);
 *  - the person's buttons, each a POST to the daemon (routes/build_git.py):
 *    Commit (the session's model drafts the message, the user edits it),
 *    Push (never a force), Create PR (GitHub CLI signed in; otherwise the
 *    compare link opens GitHub's own page), Merge into <base>… (25-c: the
 *    SAME preview and merge as Last night's "Merge all that passed" opens in
 *    place — its commits, files and clash before any press; "Merge it"
 *    merges exactly that in a copy with the tests after it, with Undo;
 *    components/harness/BranchMerge; the session's newest merge, its result
 *    and its Undo, stays on this view in every state: BranchMergeRecord) —
 *    then "Remove the
 *    worktree" — and Discard (two presses: the worktree goes to the trash,
 *    the branch stays, the session is archived);
 *  - v1.452.0 (readiness item 43, the owner's decision): ONE press, "Keep
 *    these changes", first in the row — Commit (a plain message, no model
 *    call) then Merge into <base>, through the same two routes, so the work
 *    comes back into the folder the session started from.
 *
 * A refusal shows the daemon's own sentence; git's output (masked by the
 * daemon) folds under Details. A pull request's checks are read when asked
 * and on a slow poll while this view is on screen — never a tight loop.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { GitBranch, Loader2, RefreshCw } from "lucide-react";
import { decodeChanges, type FileChange } from "@/components/chat/ChangedFiles";
import { ChangesReview } from "@/components/harness/ChangesReview";
import { BranchMerge, BranchMergeRecord } from "@/components/harness/BranchMerge";
import { sessionCard } from "@/lib/mergeAny";
import type { MergeRecord } from "@/lib/nightLand";
import { ConfirmButton } from "@/components/ui";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import {
  PR_POLL_MS,
  commitBranch,
  createPr,
  discardBranch,
  draftCommit,
  getBranchChangesRaw,
  getBranchStatus,
  getPr,
  gitRefusal,
  KEEP_CHANGES_LABEL,
  keepCommitMessage,
  mergeBranch,
  moreFiles,
  pushBranch,
  statusLine,
  BUILD_CODE_GIT,
  CHAT_CODE_GIT,
  type BranchStatus,
  type GitRefusal,
  type GitRoot,
  type PrInfo,
  type SessionGit,
} from "@/lib/buildGit";
import { ciTone, ciWatchWords, getCiView, type CiView } from "@/lib/ciWatch";
import { OPEN_PR_LABEL, ghNoteWords } from "@/lib/buildAppGit";
import { getPrComments, type PrComment } from "@/lib/prComments";

const ACTION =
  "inline-flex h-7 items-center gap-1 rounded-md px-2 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-40";
const FIELD =
  "w-full min-w-0 rounded-lg border hairline bg-transparent px-2 py-1.5 text-[13px] text-zinc-100 outline-none placeholder:text-zinc-600 focus:border-accent/50";

type Mode = "idle" | "commit" | "pr";

/** v1.406.0 part 4: the next-step box's Commit / "Open a pull request" — the
 *  same press as the buttons below (a new `n` presses it once more). */
export interface BranchPress {
  /** v1.455.0 (Wave F, item 14): "keep" = the box's "Keep these changes". */
  kind: "commit" | "pr" | "keep";
  n: number;
}

export function BranchView({
  sessionId,
  git,
  refreshKey,
  onChanged,
  onArchived,
  press = null,
  onPressed,
  comments = false,
  root = CHAT_CODE_GIT,
  watchCi = true,
  commentsKey,
}: {
  /** 22-b: where a comment on a changed block waits: the key the message
   *  box reads (Build › Code's is `code:<id>`, lib/codeComments). Chat ›
   *  Code's is the thread id. */
  commentsKey?: string;
  /** 22-b: whose git routes (Build › Code's sessions are on
   *  `/build/app/sessions`, with the same answers). */
  root?: GitRoot;
  /** Read Iron Jarvis's pull-request watch (Chat › Code's sessions only). */
  watchCi?: boolean;
  /** The session's thread id. */
  sessionId: string;
  /** v1.544.0: offer "Comment" on each changed block (this Iron Jarvis
   *  takes comments with a message). */
  comments?: boolean;
  /** v1.406.0 part 4: a press asked for from the next-step box. */
  press?: BranchPress | null;
  /** The press was made (or could not be: nothing to commit). */
  onPressed?: () => void;
  git: SessionGit;
  /** Bumped when a turn ends (the branch is read again). */
  refreshKey: number;
  /** The session's view changed (merged, pushed, a pull request). */
  onChanged?: () => void;
  /** The worktree was removed and the session archived. */
  onArchived?: () => void;
}) {
  const daemonEpoch = useDaemonEpoch();
  const [status, setStatus] = useState<BranchStatus | null>(null);
  const [changes, setChanges] = useState<FileChange[] | null>(null);
  const [more, setMore] = useState(false);
  const [readError, setReadError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<GitRefusal | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("idle");
  const [message, setMessage] = useState("");
  const [draftNote, setDraftNote] = useState("");
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [prFallback, setPrFallback] = useState(false);
  const [pr, setPr] = useState<PrInfo | null>(null);
  const safeHttps = (raw: unknown): string => {
    const safe = safeExternalUrl(raw);
    return safe.startsWith("https://") ? safe : "";
  };
  const [prUrl, setPrUrl] = useState(() => safeHttps(git.prUrl));
  // `record`/`note`: a merge made by the merge card (25-c) — its record's id,
  // and the note it put on screen.
  const [merged, setMerged] = useState<{ into: string; where: string; record?: string; note?: string } | null>(null);
  // 25-c: the merge card (the preview) is open in place.
  const [merging, setMerging] = useState(false);
  const [round, setRound] = useState(0);
  // Review 6 of 25-c: an Undo of the merge this view made (from its card, its
  // record line or chat) takes back "The work is in main" and its offer to
  // remove the folder, and "Merge into main…" comes back once the branch is
  // read again. A merge made another way (Keep these changes) is not a record.
  const mergedRef = useRef(merged);
  mergedRef.current = merged;
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const prevSessionIdRef = useRef(sessionId);
  const mergeUndone = useCallback((m: MergeRecord) => {
    const cur = mergedRef.current;
    if (!m.undone || !cur?.record || cur.record !== m.id) return;
    setMerged(null);
    setNote((n) => (n === cur.note ? null : n));
  }, []);

  const removed = git.removed;
  // Review (v1.378.0): only the NEWEST read is drawn — a read that started
  // before an action and answers after the next one must not put the old
  // branch back on the line.
  const readSeq = useRef(0);
  const prSeq = useRef(0);

  const load = useCallback(async () => {
    if (removed) return;
    const seq = ++readSeq.current;
    try {
      const [st, raw] = await Promise.all([getBranchStatus(sessionId, root), getBranchChangesRaw(sessionId, root)]);
      if (!mountedRef.current || seq !== readSeq.current) return;
      setStatus(st);
      setChanges(decodeChanges(raw));
      setMore(moreFiles(raw));
      setReadError(null);
    } catch (e) {
      if (!mountedRef.current || seq !== readSeq.current) return;
      setReadError(gitRefusal(e, "The branch could not be read.").detail);
    }
  }, [sessionId, removed, root]);
  const loadRef = useRef(load);
  loadRef.current = load;

  useEffect(() => {
    void load();
  }, [load, refreshKey, round, daemonEpoch]);

  const readPr = useCallback(async () => {
    const seq = ++prSeq.current;
    try {
      const info = await getPr(sessionId, root);
      if (!mountedRef.current || seq !== prSeq.current) return;
      if (info) {
        setPr(info);
        const safe = safeHttps(info.url);
        if (safe) setPrUrl(safe);
      }
    } catch (e) {
      if (!mountedRef.current || seq !== prSeq.current) return;
      setRefusal(gitRefusal(e, "The pull request could not be read."));
    }
  }, [sessionId, root]);

  useEffect(() => {
    if (prUrl && !removed) void readPr();
  }, [prUrl, removed, readPr, daemonEpoch]);
  // A pull request's checks change on GitHub's own time: read slowly, only
  // while the window is on screen.
  useVisibleInterval(() => void readPr(), PR_POLL_MS, !!prUrl && !removed);

  // v1.439.0 (chat-first Wave 6): where Iron Jarvis's pull-request watch
  // stands (GET /build/sessions/{id}/ci — no GitHub call). Read with the
  // pull request: when this view opens, after a turn, and on the same slow
  // visible-only clock. A failed read keeps the last line (it is a hint, not
  // a verdict) and an older daemon's 404 shows nothing.
  const [ci, setCi] = useState<CiView | null>(null);
  const ciSeq = useRef(0);
  const readCi = useCallback(async () => {
    const seq = ++ciSeq.current;
    try {
      const view = await getCiView(sessionId);
      if (mountedRef.current && seq === ciSeq.current) setCi(view);
    } catch {
      /* keep what was shown */
    }
  }, [sessionId]);
  // Review (v1.439.0): a MERGED session's watch is over — the daemon's pass
  // skips any session whose facts carry `merged_at` (`_tend`), so its record
  // stays frozen at whatever it last said ("watching", "starts a fix…"),
  // which would read as a promise nobody keeps. No read, no line.
  const ciLive = watchCi && !!prUrl && !removed && !git.merged && !merged;
  useEffect(() => {
    if (ciLive) void readCi();
  }, [ciLive, readCi, refreshKey]);
  useVisibleInterval(() => void readCi(), PR_POLL_MS, ciLive);
  const ciWords = ci && ciLive ? ciWatchWords(ci) : "";
  // 22-b review (G8): inside Build › Code the press has that page's one word,
  // the one the row under the reply uses ("Open a pull request").
  const buildCode = root === BUILD_CODE_GIT;
  const prPress = buildCode ? OPEN_PR_LABEL : "Create PR";
  const prGo = buildCode ? OPEN_PR_LABEL : "Create pull request";
  const ghNote = buildCode ? ghNoteWords(status?.gh.note || "") : status?.gh.note || "";
  // 26-a (R2.16): the review comments Iron Jarvis read from the pull request
  // (no GitHub call), pinned on their lines below. Read with the watch: when
  // this view opens, after a turn, and on the same slow visible-only clock.
  const [github, setGithub] = useState<PrComment[]>([]);
  const ghSeq = useRef(0);
  const readGithub = useCallback(async () => {
    const seq = ++ghSeq.current;
    try {
      const view = await getPrComments(sessionId);
      if (mountedRef.current && seq === ghSeq.current) setGithub(view.comments);
    } catch {
      /* keep what was shown */
    }
  }, [sessionId]);
  // The comments are the watch's (Chat › Code's sessions only): a Build ›
  // Code session's pull request (22-b) is not watched, so it reads nothing.
  const ghLive = watchCi && !buildCode && !!prUrl && !removed;
  useEffect(() => {
    if (ghLive) void readGithub();
  }, [ghLive, readGithub, refreshKey]);
  useVisibleInterval(() => void readGithub(), PR_POLL_MS, ghLive);

  const actSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      readSeq.current += 1;
      prSeq.current += 1;
      ciSeq.current += 1;
      ghSeq.current += 1;
      actSeqRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevSessionIdRef.current === sessionId) return;
    prevSessionIdRef.current = sessionId;
    readSeq.current += 1;
    prSeq.current += 1;
    ciSeq.current += 1;
    ghSeq.current += 1;
    actSeqRef.current += 1;
    busyRef.current = false;
    setBusy(null);
    setStatus(null);
    setChanges(null);
    setMore(false);
    setReadError(null);
    setRefusal(null);
    setNote(null);
    setMode("idle");
    setMessage("");
    setDraftNote("");
    setTitle("");
    setBody("");
    setPrFallback(false);
    setPr(null);
    setPrUrl(safeHttps(git.prUrl));
    setMerged(null);
    setMerging(false);
    setCi(null);
    setGithub([]);
  }, [sessionId, git.prUrl]);

  async function act(name: string, fn: (stillLive: () => boolean) => Promise<string | null>) {
    if (busyRef.current) return;
    busyRef.current = true;
    const startedSession = sessionIdRef.current;
    const myAct = ++actSeqRef.current;
    const stillLive = () =>
      mountedRef.current && sessionIdRef.current === startedSession && actSeqRef.current === myAct;
    setBusy(name);
    setRefusal(null);
    setNote(null);
    let said: string | null = null;
    try {
      said = await fn(stillLive);
    } catch (e) {
      if (stillLive()) setRefusal(gitRefusal(e));
    }
    // Review (v1.378.0, the walkthrough): the branch is read again BEFORE the
    // note says what happened, so "Committed …" never sits beside the line
    // from before the commit (and a grey Push).
    try {
      if (stillLive()) await loadRef.current();
    } finally {
      if (sessionIdRef.current === startedSession && actSeqRef.current === myAct) {
        busyRef.current = false;
        if (mountedRef.current) {
          if (said) setNote(said);
          setBusy(null);
        }
      }
    }
  }

  async function startCommit() {
    if (busyRef.current) return;
    setMode("commit");
    setMessage("");
    setDraftNote("");
    await act("draft", async (stillLive) => {
      const d = await draftCommit(sessionId, root);
      if (!stillLive()) return null;
      setMessage(d.message);
      setDraftNote(d.drafted ? "" : d.note);
      return null;
    });
  }

  async function doCommit() {
    await act("commit", async (stillLive) => {
      const done = await commitBranch(sessionId, message, root);
      if (!stillLive()) return null;
      setMode("idle");
      onChanged?.();
      return `Committed ${done.sha}: ${done.subject}${done.note ? ` ${done.note}` : ""}`;
    });
  }

  function startPr() {
    setRefusal(null);
    setNote(null);
    const gh = status?.gh;
    if (!gh || !gh.installed || gh.signedIn !== true) {
      setPrFallback(true);
      setMode("idle");
      return;
    }
    setPrFallback(false);
    setTitle(status?.prDraft.title || git.branch);
    setBody(status?.prDraft.body || "");
    setMode("pr");
  }

  async function doPr() {
    await act("pr", async (stillLive) => {
      const made = await createPr(sessionId, title, body, root);
      if (!stillLive()) return null;
      setMode("idle");
      setPrUrl(safeHttps(made.url));
      onChanged?.();
      return made.number ? `Pull request #${made.number} is open.` : "The pull request is open.";
    });
  }

  // v1.452.0 (readiness item 43): "Keep these changes" — what is not
  // committed yet is committed (a plain message from the session's title,
  // no model call), then the branch is merged into its base: the Commit and
  // Merge buttons' own routes, so a refusal is the daemon's sentence and a
  // merge that cannot go through cleanly changes nothing. A commit that
  // landed before a refused merge is said beside the refusal.
  async function keep() {
    await act("keep", async (stillLive) => {
      let committed = "";
      if ((status?.uncommitted ?? 0) > 0) {
        const c = await commitBranch(sessionId, keepCommitMessage(status?.prDraft.title ?? ""), root);
        if (!stillLive()) return null;
        committed = `Committed ${c.sha}.`;
      }
      try {
        const done = await mergeBranch(sessionId, root);
        if (!stillLive()) return null;
        setMerged({ into: done.into, where: done.where });
        onChanged?.();
        const kept = done.where
          ? `Kept: the changes are in ${done.into} in ${done.where}.`
          : `Kept: the changes are in ${done.into}. It is not checked out anywhere, so no folder changed.`;
        return committed ? `${committed} ${kept}` : kept;
      } catch (e) {
        if (!stillLive()) return null;
        if (!committed) throw e;
        const r = gitRefusal(e);
        setRefusal({ ...r, detail: `${committed} ${r.detail}` });
        onChanged?.();
        return null;
      }
    });
  }

  // v1.406.0 part 4: the next-step box pressed Commit / "Open a pull
  // request": the SAME press as the buttons here, made once the branch has
  // been read (a press that arrives before the read waits for it) and only
  // when that button would be enabled.
  const pressDone = useRef(0);
  useEffect(() => {
    if (!press || press.n === pressDone.current || !status || busy) return;
    pressDone.current = press.n;
    onPressed?.();
    if (press.kind === "commit" && status.uncommitted > 0) void startCommit();
    else if (press.kind === "pr" && status.ahead > 0 && git.base) startPr();
    // v1.455.0 (Wave F, item 14): the box's "Keep these changes" is THIS
    // view's one press, made only when its button would be shown.
    else if (press.kind === "keep" && canKeep) void keep();
    // startCommit / startPr read the state of this render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [press, status, busy]);

  const base = git.base;
  // Review (v1.375.0): hidden as soon as a merge answers, not when the
  // branch is read again — a second press only met "Nothing to merge".
  const canMerge = !!status && status.ahead > 0 && status.baseExists && !status.inBase && !!base && !merged;
  // v1.452.0: "Keep these changes" shows while there is work to bring back.
  const canKeep =
    !!status &&
    !!base &&
    status.baseExists &&
    !merged &&
    !git.merged &&
    (status.uncommitted > 0 || (status.ahead > 0 && !status.inBase));
  // Review (v1.375.0): the second press of Discard says what goes with the
  // worktree when some of its work is not committed (it is in the trash,
  // not lost — the title says where).
  const uncommitted = status?.uncommitted ?? 0;
  const discardConfirm =
    uncommitted > 0
      ? `Confirm: ${uncommitted === 1 ? "1 uncommitted file goes" : `${uncommitted} uncommitted files go`} to the trash`
      : "Confirm discard";

  const card = sessionCard(sessionId, root);
  const recordKey = `${refreshKey}:${round}`;
  const bumpRound = () => {
    setRound((n) => n + 1);
    onChanged?.();
  };

  if (removed) {
    return (
      <div className="min-w-0 space-y-2">
        <p data-testid="pane-branch-removed" className="text-[13px] text-zinc-400">
          This session&apos;s own copy of the folder was removed. The branch {git.branch} is kept in the repository.
        </p>
        {/* Review 6 of 25-c: its merge's result and Undo stay here. */}
        <BranchMergeRecord card={card} readKey={recordKey} onChanged={bumpRound} />
      </div>
    );
  }

  return (
    <div data-testid="pane-branch" className="min-w-0 space-y-2">
      <div className="flex min-w-0 items-start gap-2">
        <p
          data-testid="branch-status"
          className="flex min-w-0 flex-1 items-start gap-1.5 text-[12px] leading-relaxed text-zinc-400"
        >
          <GitBranch size={12} aria-hidden className="mt-[3px] shrink-0" />
          <span className="min-w-0 break-words">
            {status ? statusLine(status, git.branch) : readError ? "" : "Reading the branch…"}
          </span>
        </p>
        <button
          type="button"
          aria-label="Read the branch again"
          title="Read the branch again"
          onClick={() => setRound((n) => n + 1)}
          className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
        >
          <RefreshCw size={13} />
        </button>
      </div>
      {status && status.pressed.length ? (
        // Next leaps 11-b: a press made on a paired phone, from the record.
        <p data-testid="branch-pressed" className="min-w-0 break-words text-[12px] text-zinc-500">
          {status.pressed.join(" ")}
        </p>
      ) : null}

      {readError ? (
        <p role="alert" data-testid="branch-read-error" className="text-[12px] text-tone-danger">
          {readError}
        </p>
      ) : null}

      <div data-testid="branch-actions" className="flex flex-wrap items-center gap-1">
        {canKeep ? (
          <button
            type="button"
            data-testid="branch-keep"
            disabled={!!busy}
            title={`Commits what is not committed yet, then merges ${git.branch} into ${base}, the branch your folder started from. Refused with nothing merged when it cannot go through cleanly.`}
            onClick={() => void keep()}
            className="btn-accent text-xs"
          >
            {KEEP_CHANGES_LABEL}
          </button>
        ) : null}
        <button
          type="button"
          data-testid="branch-commit"
          disabled={!!busy || !status || status.uncommitted === 0}
          title={status && status.uncommitted === 0 ? "Nothing to commit" : "Commit everything not committed yet"}
          onClick={() => void startCommit()}
          className={ACTION}
        >
          Commit
        </button>
        <button
          type="button"
          data-testid="branch-push"
          disabled={!!busy || !status || status.ahead === 0 || status.pushed}
          title={
            status && !status.remote
              ? "This repository has no remote"
              : status?.pushed
                ? "The remote has every commit"
                : `Push ${git.branch}`
          }
          onClick={() =>
            void act("push", async (stillLive) => {
              const done = await pushBranch(sessionId, root);
              if (!stillLive()) return null;
              onChanged?.();
              return `Pushed ${done.branch || git.branch} to ${done.remote}.`;
            })
          }
          className={ACTION}
        >
          Push
        </button>
        <button
          type="button"
          data-testid="branch-pr"
          disabled={!!busy || !status || status.ahead === 0 || !base}
          title={base ? `A pull request into ${base}` : "This session started from a commit, not a branch"}
          onClick={startPr}
          className={ACTION}
        >
          {prPress}
        </button>
        {canMerge ? (
          <button
            type="button"
            data-testid="branch-merge"
            aria-expanded={merging}
            disabled={!!busy}
            onClick={() => setMerging((v) => !v)}
            title={`Shows what merging ${git.branch} into ${base} would do (its commits, its files, a clash) before anything is merged.`}
            className={ACTION}
          >
            {`Merge into ${base}…`}
          </button>
        ) : null}
        <ConfirmButton
          disabled={!!busy}
          onConfirm={() =>
            act("discard", async (stillLive) => {
              const done = await discardBranch(sessionId, false, root);
              if (!stillLive()) return null;
              onArchived?.();
              return done.note || "Its copy of the folder is in the trash.";
            })
          }
          label="Discard"
          confirmLabel={discardConfirm}
          title={`This session's own copy of the folder goes to Iron Jarvis's trash; the branch ${git.branch} stays.`}
        />
        {busy ? <Loader2 size={13} aria-label="Working" className="animate-spin text-zinc-500" /> : null}
      </div>
      {merging && base ? (
        // 25-c: the same preview and merge as Merge all that passed; it
        // stays open once merged, so its result line and Undo stay here.
        <BranchMerge
          card={card}
          base={base}
          onClose={() => setMerging(false)}
          onChanged={bumpRound}
          onMerged={(m) => {
            const said = `Merged into ${m.base || base}.`;
            setMerged({ into: m.base || base, where: "", record: m.id, note: said });
            setNote(said);
          }}
          onUndone={mergeUndone}
        />
      ) : null}
      {/* Review 6 of 25-c: the newest merge's result and Undo, in every state
          (the card shows its own while it is open). */}
      <BranchMergeRecord
        card={card}
        readKey={recordKey}
        hidden={merging && !!base}
        onChanged={bumpRound}
        onRecord={mergeUndone}
      />

      {mode === "commit" ? (
        <div data-testid="branch-commit-box" className="space-y-1.5 rounded-xl bg-white/[0.03] p-2">
          {busy === "draft" ? (
            <p className="flex items-center gap-1.5 text-[12px] text-zinc-500">
              <Loader2 size={12} className="animate-spin" /> Drafting a message…
            </p>
          ) : null}
          {draftNote ? (
            <p data-testid="branch-draft-note" className="text-[12px] text-zinc-400">
              {draftNote}
            </p>
          ) : null}
          <textarea
            data-testid="branch-commit-message"
            aria-label="Commit message"
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            rows={4}
            placeholder="What changed, in one line, then any detail"
            className={`${FIELD} resize-y font-mono`}
          />
          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              data-testid="branch-commit-go"
              disabled={!!busy || !message.trim()}
              onClick={() => void doCommit()}
              className="btn-accent text-xs"
            >
              Commit
            </button>
            <button type="button" onClick={() => setMode("idle")} className={ACTION}>
              Cancel
            </button>
          </div>
        </div>
      ) : null}

      {mode === "pr" ? (
        <div data-testid="branch-pr-box" className="space-y-1.5 rounded-xl bg-white/[0.03] p-2">
          <input
            data-testid="branch-pr-title"
            aria-label="Pull request title"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            className={FIELD}
          />
          <textarea
            data-testid="branch-pr-body"
            aria-label="Pull request description"
            value={body}
            onChange={(e) => setBody(e.target.value)}
            rows={4}
            className={`${FIELD} resize-y`}
          />
          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              data-testid="branch-pr-go"
              disabled={!!busy || !title.trim()}
              onClick={() => void doPr()}
              className="btn-accent text-xs"
            >
              {prGo}
            </button>
            <button type="button" onClick={() => setMode("idle")} className={ACTION}>
              Cancel
            </button>
          </div>
        </div>
      ) : null}

      {prFallback ? (
        <div data-testid="branch-pr-fallback" className="space-y-1 text-[12px] text-zinc-400">
          <p>{ghNote || "Pull requests are made on GitHub's own page."}</p>
          {(() => {
            const safeCompareUrl = safeHttps(status?.compareUrl);
            return safeCompareUrl ? (
              <a
                data-testid="branch-compare-link"
                href={safeCompareUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="text-accent underline-offset-2 hover:underline"
              >
                Open a pull request on GitHub
              </a>
            ) : (
              <p>This remote is not on GitHub, so there is no page to open from here.</p>
            );
          })()}
        </div>
      ) : null}

      {(() => {
        const safePrHref = safeHttps(prUrl);
        return safePrHref ? (
          <div data-testid="branch-pr-row" className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[12px]">
            <a
              data-testid="branch-pr-link"
              href={safePrHref}
              target="_blank"
              rel="noopener noreferrer"
              className="text-accent underline-offset-2 hover:underline"
            >
              {pr?.number ? `Pull request #${pr.number}` : "The pull request"}
            </a>
            {pr?.words ? (
              <span
                data-testid="branch-pr-checks"
                className={pr.checks.failed ? "text-tone-danger" : pr.checks.pending ? "text-tone-warn" : "text-zinc-400"}
              >
                {pr.words}
              </span>
            ) : null}
            <button
              type="button"
              data-testid="branch-pr-check"
              onClick={() => {
                void readPr();
                if (ciLive) void readCi();
              }}
              className={ACTION}
            >
              Check again
            </button>
          </div>
        ) : null;
      })()}
      {ciLive && ciWords && ci?.watch ? (
        <p
          data-testid="branch-ci-watch"
          data-state={ci.watch.state}
          className={`break-words text-[12px] ${ciTone(ci.watch) === "warn" ? "text-tone-warn" : "text-zinc-500"}`}
        >
          {ciWords}
        </p>
      ) : null}

      {note ? (
        <p role="status" data-testid="branch-note" className="break-words text-[12px] text-zinc-300">
          {note}
        </p>
      ) : null}
      {refusal ? (
        <div role="alert" data-testid="branch-error" className="space-y-1 text-[12px]">
          <p className="break-words text-tone-danger">{refusal.detail}</p>
          {refusal.details ? (
            <details>
              <summary className="cursor-pointer text-zinc-500 hover:text-zinc-300">Details</summary>
              <pre
                data-testid="branch-error-details"
                className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded-md bg-white/[0.03] p-2 font-mono text-[11px] text-zinc-400"
              >
                {refusal.details}
              </pre>
            </details>
          ) : null}
        </div>
      ) : null}

      {merged ? (
        <div data-testid="branch-merged" className="flex flex-wrap items-center gap-2 text-[12px] text-zinc-400">
          <span>The work is in {merged.into}. This session&apos;s own copy of the folder is no longer needed.</span>
          <ConfirmButton
            disabled={!!busy}
            onConfirm={() =>
              act("remove", async (stillLive) => {
                const done = await discardBranch(sessionId, true, root);
                if (!stillLive()) return null;
                onArchived?.();
                return done.note || "Its copy of the folder is in the trash.";
              })
            }
            label="Remove its copy of the folder"
            confirmLabel="Confirm remove"
            title={`This session's own copy of the folder goes to Iron Jarvis's trash; the branch ${git.branch} stays.`}
          />
        </div>
      ) : null}

      {changes === null ? null : changes.length === 0 ? (
        <p data-testid="branch-no-changes" className="text-[13px] text-zinc-400">
          No changes against {base || "the commit it started from"} yet.
        </p>
      ) : (
        // v1.405.0: the branch's whole diff, every file inline (no Undo:
        // committed work is not in the undo journal).
        <ChangesReview
          changes={changes}
          sessionId={commentsKey || sessionId}
          more={more}
          comments={comments}
          commentView="branch"
          github={ghLive ? github : undefined}
        />
      )}
    </div>
  );
}
