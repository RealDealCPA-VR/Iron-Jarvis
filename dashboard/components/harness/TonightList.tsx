"use client";

/**
 * Coding sessions › TONIGHT (v1.398.0, night shift N1 — docs/NIGHT-SHIFT-PLAN.md).
 *
 * One calm list of coding tasks queued for the night. Each task is a folder,
 * the user's words and how it runs (the default model, one model, the model
 * team, or "try on" 2–3 models). Inside the night window Iron Jarvis starts
 * each one by itself as a NEW coding session on its own branch — at most N at
 * a time, never two in one folder — and the row says Queued / Working /
 * Done / Failed / Needs you / Stopped, with what happened folded under it.
 *
 * Queued rows can be moved up or down (the order they start in), edited,
 * cancelled (never starts) or removed (two presses). A running task can be
 * opened or stopped; an ended one opened or removed. No new card styles: the
 * session list's own row look, the calm Badge and ConfirmButton.
 *
 * v1.400.8 (the user): "Try it on several models" is the coding session box's
 * own grouped list (components/harness/TryOnModels, lib/tryOnMenu) — one row
 * per provider, local first, each marked where it runs and opening its models
 * in place, each model marked local or cloud, no model twice — instead of one
 * flat checkbox per GET /models row.
 */

import { AccountChoice } from "@/components/AccountChoice";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ArrowDown, ArrowUp, GitBranch, Loader2, Moon, Plus } from "lucide-react";
import { Badge, ConfirmButton } from "@/components/ui";
import { CHOOSE_FOLDER_WORDS, useFolderPicker } from "@/components/folders/FolderChip";
import { fetchFolderGit, initRepo, repoMadeWords, type FolderGit } from "@/lib/buildGit";
import { TryOnModels } from "@/components/harness/TryOnModels";
import { SealedRoomCard } from "@/components/harness/SealedRoomCard";
import { TonightIssues } from "@/components/harness/TonightIssues";
import { fromIssueWords } from "@/lib/nightIssues";
import { fencedWords, runsItselfWords, sealedWords } from "@/lib/sealedRoom";
import { MAX_ATTEMPTS, togglePick, type TryOnPick } from "@/lib/buildAttempts";
import { toolLabel } from "@/lib/buildAppLinks";
import { toolPick, type CouncilTool } from "@/lib/council";
import { modelPickWords } from "@/lib/onboarding";
import { pickEntry, tryOnGroups } from "@/lib/tryOnMenu";
import { useModels } from "@/lib/useModels";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import type { ModelOption } from "@/lib/types";
import {
  ANY_MODEL_WORDS,
  EMERGENCY_LINE,
  FROM_PHONE_WORDS,
  fromComputerWords,
  NIGHT_POLL_MS,
  PLAN_FROM_WORDS,
  START_ANYWAY,
  WAIT_FOR_RESET,
  addNight,
  asksForecast,
  asksWait,
  cancelNight,
  chooseForecast,
  editNight,
  folderName,
  forecastWords,
  howItRunsWords,
  listNight,
  mainChangedWords,
  moveNight,
  nightCouncilTools,
  nightLimitsLine,
  nightRulesLine,
  nightStateWords,
  removeNight,
  taskTitle,
  type NightCouncilTool,
  type NightDraft,
  type NightList,
  type NightPick,
  type NightPlanTask,
  type NightTask,
} from "@/lib/nightShift";

const QUIET_BUTTON =
  "inline-flex min-h-7 items-center gap-1 rounded-lg px-2 py-1 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-40";

function errorWords(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function pickKey(p: NightPick): string {
  return p.tool ? `tool::${p.tool}` : `${p.provider}::${p.model}`;
}

/** Next leaps 23-e: the council's list, said where it is picked. At night a
 *  coding tool starts only if Iron Jarvis can tell it is on your plan
 *  (harness/council_night.sign_in_refusal: not its own settings file), works
 *  in its own copy, and what it asks for besides changing files there is
 *  declined. */
export const COUNCIL_LEGEND = `Pick 2 or ${MAX_ATTEMPTS}: your coding tools or models. Each works in its own copy of the folder; in the morning you keep one.`;
/** Next leaps 46-c: what "Any model" lets tonight's plan do (D-46.1, D-46.2). */
export const ANY_MODEL_LINE =
  "Tonight's plan may start it on another account of its group, or on one of your own local models when none has room.";
/** 46-c: the lead of the plan's line. */
export const PLAN_LEAD = "Tonight's plan:";
export const COUNCIL_NIGHT_LINE =
  "At night a coding tool starts only if Iron Jarvis can tell it is on your plan. It changes files in its own copy without asking; anything else it asks for is declined, and its attempt waits for you.";

/** A pick's name: a coding tool's, or the model menu's. */
function pickName(p: NightPick, models: readonly ModelOption[], tools?: readonly CouncilTool[]): string {
  if (p.tool) return tools?.find((t) => t.id === p.tool)?.label ?? toolLabel(p.tool);
  return modelPickWords(p, models);
}

// Next leaps 46-c (D-46.2): "any" = Any model (tonight's plan may place it).
type How = "default" | "any" | "team" | "try" | `model:${string}`;

/** v1.449.0 (Wave D item 36): how long the form waits after the folder
 *  changes before it asks whether it is a repository. */
export const REPO_CHECK_MS = 400;

/** Said under a folder that is not a git repository. */
export const NOT_A_REPO_WORDS =
  "This folder is not a git repository. A night task works on a branch of its own, so it needs one.";

/** The one press that makes it one. */
export const MAKE_REPO_WORDS = "Make this folder a repository";

interface RepoState {
  kind: "unknown" | "ok" | "not_repo" | "cannot_branch" | "made";
  busy: boolean;
  note: string;
  error: string;
}

function repoKindOf(info: FolderGit | null): RepoState {
  const blank = { busy: false, note: "", error: "" };
  // No answer, or no git on this PC: the daemon's own check says it at Add.
  if (!info || !info.git) return { kind: "unknown", ...blank };
  if (!info.repo) return { kind: "not_repo", ...blank };
  if (!info.canBranch) return { kind: "cannot_branch", ...blank, note: info.note };
  return { kind: "ok", ...blank };
}

function howOf(d: NightDraft): How {
  if ((d.tryOn ?? []).length) return "try";
  if (d.team) return "team";
  if (d.provider) return `model:${pickKey({ provider: d.provider, model: d.model ?? "" })}`;
  if (d.anyModel) return "any";
  return "default";
}

/** The add / edit fields (one form for both). */
export function TaskForm({
  initial,
  folders,
  models,
  submitLabel,
  onSubmit,
  onCancel,
  oneModel = false,
}: {
  initial: NightDraft;
  folders: readonly string[];
  models: readonly ModelOption[];
  submitLabel: string;
  /** 26-c: a task from a GitHub issue runs on one model (the daemon refuses
   *  Try on for it), so the form does not offer it. */
  oneModel?: boolean;
  onSubmit: (draft: NightDraft) => Promise<string | null>;
  onCancel: () => void;
}) {
  const [folder, setFolder] = useState(initial.folder);
  const [words, setWords] = useState(initial.words);
  const [how, setHow] = useState<How>(howOf(initial));
  const [tryOn, setTryOn] = useState<NightPick[]>(initial.tryOn ?? []);
  const epoch = useDaemonEpoch();
  // 23-e: the coding tools the council may ask (installed and signed in),
  // read when the council is picked; one the night's rules refuse is shown
  // unpickable with the daemon's reason (review: never a pick that can only fail).
  const [tools, setTools] = useState<NightCouncilTool[]>([]);
  // v1.424.0 (D6): the account its session runs on ("" = its vendor's Default).
  const [account, setAccount] = useState(initial.account ?? "");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const folderRef = useRef(folder.trim());
  folderRef.current = folder.trim();
  const repoAsk = useRef(0);
  const makeRepoBusyRef = useRef(false);
  const makeRepoGenRef = useRef(0);
  const prevFolderRef = useRef(folder.trim());
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      repoAsk.current += 1;
      makeRepoGenRef.current += 1;
    };
  }, []);
  useEffect(() => {
    if (how !== "try") return;
    let live = true;
    void nightCouncilTools().then((t) => {
      if (live && mountedRef.current) setTools(t);
    });
    return () => {
      live = false;
    };
  }, [how, epoch]);
  const picker = useFolderPicker({ folder: folder.trim() || null, onPick: setFolder, testId: "tonight-folder-picker" });
  // v1.449.0 (Wave D item 36): is the folder a repository a night task can
  // branch from? Read a moment after the folder settles (GET
  // /build/git/folder); "not a repository" offers ONE press that makes it one.
  const [repoState, setRepoState] = useState<RepoState>({ kind: "unknown", busy: false, note: "", error: "" });
  useEffect(() => {
    const path = folder.trim();
    if (prevFolderRef.current !== path) {
      prevFolderRef.current = path;
      makeRepoGenRef.current += 1;
      makeRepoBusyRef.current = false;
      setRepoState({ kind: "unknown", busy: false, note: "", error: "" });
    }
    const n = ++repoAsk.current;
    if (!path) {
      setRepoState({ kind: "unknown", busy: false, note: "", error: "" });
      return;
    }
    const timer = setTimeout(() => {
      if (!mountedRef.current || makeRepoBusyRef.current) return;
      void fetchFolderGit(path).then((info) => {
        if (!mountedRef.current || n !== repoAsk.current || folderRef.current !== path || makeRepoBusyRef.current) return;
        setRepoState(repoKindOf(info));
      });
    }, REPO_CHECK_MS);
    return () => clearTimeout(timer);
  }, [folder, epoch]);

  async function makeRepo() {
    const path = folder.trim();
    if (!path || makeRepoBusyRef.current || repoState.busy) return;
    const mine = ++makeRepoGenRef.current;
    repoAsk.current += 1;
    makeRepoBusyRef.current = true;
    setRepoState((s) => ({ ...s, busy: true, error: "" }));
    try {
      const made = await initRepo(path);
      if (!mountedRef.current || makeRepoGenRef.current !== mine || folderRef.current !== path) return;
      repoAsk.current++;
      setRepoState({ kind: made.canBranch ? "made" : "cannot_branch", busy: false, note: repoMadeWords(made), error: "" });
    } catch (e) {
      if (!mountedRef.current || makeRepoGenRef.current !== mine || folderRef.current !== path) return;
      repoAsk.current++;
      setRepoState((s) => ({ ...s, busy: false, error: errorWords(e) }));
    } finally {
      if (makeRepoGenRef.current === mine) {
        makeRepoBusyRef.current = false;
      }
    }
  }
  // A night task never runs on Local only (it has no such switch); the demo
  // model is left out, as in the box's Try on.
  const groups = useMemo(() => tryOnGroups(models, false), [models]);
  // The picks in the list's own words; a pick saved before the list changed
  // (no group lists it) keeps the model menu's words and can be removed.
  const picked = useMemo<TryOnPick[]>(
    () =>
      tryOn.map((p) =>
        p.tool
          ? { provider: "", model: "", tool: p.tool, label: pickName(p, models, tools) }
          : { ...p, label: pickEntry(groups, p)?.model.label ?? modelPickWords(p, models) },
      ),
    [tryOn, groups, models, tools],
  );
  const setPicks = (next: readonly TryOnPick[]) =>
    setTryOn(next.map(({ provider, model, tool }) => (tool ? { provider: "", model: "", tool } : { provider, model })));

  async function submit() {
    if (busy || busyRef.current) return;
    const draft: NightDraft = { folder: folder.trim(), words: words.trim() };
    // 46-c: an edit always says whether it is "Any model" (a cleared choice
    // is sent as false); a new task sends it only when chosen.
    if (how === "any" || initial.anyModel !== undefined) draft.anyModel = how === "any";
    if (how === "team") draft.team = true;
    else if (how === "try") draft.tryOn = tryOn;
    else if (how.startsWith("model:")) {
      const [provider, model] = how.slice("model:".length).split("::");
      draft.provider = provider;
      draft.model = model ?? "";
      draft.account = account;
    }
    // 46-c review: the account choice shows only beside a model, so an edit
    // to Any model, your default model, the team or the council clears it
    // (an account the form no longer shows is never kept, nor refused beside
    // Any model).
    if (!how.startsWith("model:") && initial.account !== undefined) draft.account = "";
    busyRef.current = true;
    setBusy(true);
    setProblem(null);
    try {
      const err = await onSubmit(draft);
      if (err && mountedRef.current) setProblem(err);
    } catch (e) {
      if (mountedRef.current) setProblem(errorWords(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <form
      data-testid="tonight-form"
      className="space-y-2 rounded-xl px-1 py-2"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <div className="space-y-1">
        <label htmlFor="tonight-folder-box" className="block text-[12px] text-zinc-400">
          Folder
        </label>
        <div className="flex items-center gap-1.5">
          <input
            id="tonight-folder-box"
            value={folder}
            onChange={(e) => setFolder(e.target.value)}
            list="tonight-folders"
            placeholder="A folder in a git repository"
            data-testid="tonight-folder"
            className="field min-w-0 flex-1 py-1.5 text-[13px]"
          />
          {/* v1.449.0 (Wave D item 36): the shared picker — Windows' own
              folder dialog in the desktop app, the folder tree otherwise. */}
          <button
            type="button"
            onClick={() => void picker.choose()}
            disabled={picker.asking}
            data-testid="tonight-folder-choose"
            className={QUIET_BUTTON}
          >
            {CHOOSE_FOLDER_WORDS}
          </button>
        </div>
        {picker.dialog}
        <datalist id="tonight-folders">
          {folders.map((f) => (
            <option key={f} value={f} />
          ))}
        </datalist>
        {repoState.kind === "not_repo" ? (
          <div data-testid="tonight-not-repo" className="space-y-1 text-[12px] text-zinc-400">
            <p>{NOT_A_REPO_WORDS}</p>
            <button
              type="button"
              onClick={() => void makeRepo()}
              disabled={repoState.busy}
              data-testid="tonight-make-repo"
              className={QUIET_BUTTON}
            >
              {repoState.busy ? <Loader2 size={12} className="animate-spin" /> : <GitBranch size={12} aria-hidden />}
              {MAKE_REPO_WORDS}
            </button>
          </div>
        ) : repoState.kind === "cannot_branch" ? (
          <p data-testid="tonight-cannot-branch" className="text-[12px] text-tone-warn">
            {repoState.note}
          </p>
        ) : repoState.kind === "made" ? (
          <p role="status" data-testid="tonight-repo-made" className="text-[12px] text-zinc-400">
            {repoState.note}
          </p>
        ) : null}
        {repoState.error ? (
          <p role="alert" data-testid="tonight-make-repo-problem" className="text-[12px] text-tone-danger">
            {repoState.error}
          </p>
        ) : null}
      </div>
      <label className="block space-y-1">
        <span className="text-[12px] text-zinc-400">What to do</span>
        <textarea
          value={words}
          onChange={(e) => setWords(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void submit();
            }
          }}
          rows={3}
          placeholder="Fix the failing tests in the parser and say what you changed."
          data-testid="tonight-words"
          className="field w-full resize-y py-1.5 text-[13px]"
        />
      </label>
      <label className="block space-y-1">
        <span className="text-[12px] text-zinc-400">Runs on</span>
        <select
          value={how}
          onChange={(e) => setHow(e.target.value as How)}
          data-testid="tonight-how"
          className="field w-full py-1.5 text-[13px]"
        >
          <option value="default">Your default model</option>
          {/* 46-c: tonight's plan may start it on another account of its
              group or on one of your own local models. */}
          <option value="any">{ANY_MODEL_WORDS}</option>
          {models.map((m) => (
            <option key={pickKey(m)} value={`model:${pickKey(m)}`} title={`${m.provider} · ${m.model}`}>
              {modelPickWords(m, models)}
            </option>
          ))}
          <option value="team">Your model team</option>
          {oneModel && how !== "try" ? null : <option value="try">Ask the council</option>}
        </select>
      </label>
      {how === "any" ? (
        <p data-testid="tonight-any-model" className="text-[12px] text-zinc-500">
          {ANY_MODEL_LINE}
        </p>
      ) : null}
      {how.startsWith("model:") ? (
        <AccountChoice
          provider={how.slice("model:".length).split("::")[0]}
          models={models}
          value={account}
          onChange={setAccount}
          testId="tonight-account"
          ariaLabel="Account this task runs on"
        />
      ) : null}
      {how === "try" ? (
        <fieldset data-testid="tonight-try-on" className="space-y-1">
          <legend className="text-[12px] text-zinc-400">{COUNCIL_LEGEND}</legend>
          <p data-testid="tonight-council-night" className="text-[12px] text-zinc-500">
            {COUNCIL_NIGHT_LINE}
          </p>
          {tools.length ? (
            <div data-testid="tonight-council-tools" role="group" aria-label="Coding tools" className="px-1">
              <p className="pb-0.5 text-[11px] uppercase tracking-wide text-zinc-500">Coding tools</p>
              <ul className="grid gap-0.5">
                {tools.map((t) => {
                  const on = picked.some((p) => p.tool === t.id);
                  const full = !on && picked.length >= MAX_ATTEMPTS;
                  // Not at night: unpickable, said why (an old pick can still be unticked).
                  const off = !on && !t.night;
                  return (
                    <li key={t.id}>
                      <label
                        data-testid="tonight-council-tool"
                        data-tool={t.id}
                        data-night={t.night ? "yes" : "no"}
                        title={full ? `At most ${MAX_ATTEMPTS} attempts` : off ? t.why : undefined}
                        className={`flex min-h-8 min-w-0 items-center gap-2 rounded-lg px-1.5 py-1 text-[12px] text-zinc-200 ${off ? "cursor-default" : "cursor-pointer hover:bg-white/[0.05]"} ${full || off ? "opacity-50" : ""}`}
                      >
                        <input
                          type="checkbox"
                          checked={on}
                          disabled={full || off}
                          onChange={() => setPicks(togglePick(picked, toolPick(t)))}
                          className="h-3.5 w-3.5 shrink-0 accent-[var(--accent)]"
                        />
                        <span className="min-w-0">
                          <span className="block truncate">{t.label}</span>
                          {t.night ? null : (
                            <span data-testid="tonight-council-tool-why" className="block text-[11px] text-zinc-500">
                              {t.why}
                            </span>
                          )}
                        </span>
                      </label>
                    </li>
                  );
                })}
              </ul>
              <p className="pt-1 text-[11px] uppercase tracking-wide text-zinc-500">Models</p>
            </div>
          ) : null}
          <TryOnModels
            groups={groups}
            picks={picked}
            onChange={setPicks}
            localOnly={false}
            layout="inline"
            className="rounded-xl border border-white/[0.06] p-1"
            listClassName="max-h-72"
          />
        </fieldset>
      ) : null}
      {problem ? (
        <p role="alert" data-testid="tonight-problem" className="text-[12px] text-tone-danger">
          {problem}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="submit"
          disabled={busy || !folder.trim() || !words.trim()}
          data-testid="tonight-submit"
          className="inline-flex min-h-8 items-center gap-1.5 rounded-lg bg-accent/15 px-3 py-1 text-[13px] text-zinc-100 transition-colors hover:bg-accent/25 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : null}
          {submitLabel}
        </button>
        <button type="button" onClick={onCancel} className={QUIET_BUTTON}>
          Close
        </button>
      </div>
    </form>
  );
}

function TaskRow({
  task,
  first,
  last,
  folders,
  models,
  planned = null,
  onChanged,
  onOpenSession,
}: {
  task: NightTask;
  first: boolean;
  last: boolean;
  folders: readonly string[];
  models: readonly ModelOption[];
  /** 46-c: what tonight's plan does with this task (moves it, puts it on a
   *  local model, or holds it for its account's reset); null = as it is set. */
  planned?: NightPlanTask | null;
  onChanged: () => void;
  onOpenSession: (threadId: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevTaskIdRef = useRef(task.id);
  const words = nightStateWords(task.state);
  const nameOf = (p: NightPick) => pickName(p, models);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevTaskIdRef.current === task.id) return;
    prevTaskIdRef.current = task.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setEditing(false);
    setProblem(null);
  }, [task.id]);

  async function act(fn: () => Promise<unknown>) {
    if (busyRef.current || busy) return;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy(true);
    setProblem(null);
    try {
      await fn();
      if (!mountedRef.current || genRef.current !== mine) return;
      onChanged();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setProblem(errorWords(e));
      onChanged();
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  if (editing) {
    return (
      <li data-testid={`tonight-task-${task.id}`} className="py-1">
        <TaskForm
          initial={{
            folder: task.folder,
            words: task.words,
            provider: task.provider,
            model: task.model,
            team: task.team,
            tryOn: task.tryOn,
            account: task.account,
            anyModel: task.anyModel,
          }}
          oneModel={Boolean(task.issue)}
          folders={folders}
          models={models}
          submitLabel="Save"
          onSubmit={async (draft) => {
            const mine = genRef.current;
            try {
              await editNight(task.id, draft);
              if (!mountedRef.current || genRef.current !== mine) return null;
              setEditing(false);
              onChanged();
              return null;
            } catch (e) {
              if (!mountedRef.current || genRef.current !== mine) return null;
              return errorWords(e);
            }
          }}
          onCancel={() => setEditing(false)}
        />
      </li>
    );
  }

  return (
    <li data-testid={`tonight-task-${task.id}`} data-state={task.state} className="space-y-1 rounded-[10px] px-2 py-2">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <Badge value={words.word} tone={words.tone} keepCase data-testid={`tonight-state-${task.id}`} data-status={task.state} />
        <span className="min-w-0 flex-1 break-words text-[13px] text-zinc-200">{taskTitle(task.words)}</span>
      </div>
      <p className="break-words text-[12px] text-zinc-500">
        {folderName(task.folder)}
        {task.branch ? ` · ${task.branch}` : ""} · {howItRunsWords(task, nameOf)}
        {/* Next leaps 12-a: started from the phone with Start (it runs now,
            not in the night window; its ending goes to the phone). */}
        {task.fromPhone ? <span data-testid={`tonight-from-phone-${task.id}`}>{` · ${FROM_PHONE_WORDS}`}</span> : null}
        {/* Next leaps 12-c: started by a paired computer (its ending goes
            home to it). */}
        {task.fromComputer ? (
          <span data-testid={`tonight-from-computer-${task.id}`}>{` · ${fromComputerWords(task.fromComputer)}`}</span>
        ) : null}
        {/* 26-c: made from a GitHub issue — its number, its title (plain
            text) and its page; the issue's words are only for the model. */}
        {task.issue ? (
          <span data-testid={`tonight-from-issue-${task.id}`}>
            {` · ${fromIssueWords(task.issue)}`}
            {task.issueTitle ? `: ${task.issueTitle}` : ""}
            {task.issueUrl ? (
              <>
                {" "}
                <a href={task.issueUrl} target="_blank" rel="noopener noreferrer" className="hover:text-zinc-300">
                  On GitHub
                </a>
              </>
            ) : null}
          </span>
        ) : null}
      </p>
      {task.mainChanged ? (
        // v1.398.0 review: never folded, never by hue alone — the icon and
        // the words say it (its commands are not confined to its branch).
        <p data-testid={`tonight-main-changed-${task.id}`} className="flex items-start gap-1.5 break-words text-[12px] font-medium text-tone-warn">
          <AlertTriangle size={13} aria-hidden="true" className="mt-[2px] shrink-0" />
          <span className="min-w-0">{mainChangedWords(task)}</span>
        </p>
      ) : null}
      {/* Next leaps 46-b: which account it starts on, and why — never
          folded; a held task waits for one of the two presses below. */}
      {forecastWords(task.forecast) ? (
        <p data-testid={`tonight-forecast-${task.id}`} className="break-words text-[12px] text-zinc-400">
          {forecastWords(task.forecast)}
        </p>
      ) : task.state === "queued" && planned ? (
        // 46-c: tonight's plan for it, before it starts (said once it starts
        // or is held by the line above instead).
        <p data-testid={`tonight-plan-${task.id}`} className="break-words text-[12px] text-zinc-400">
          {planned.words}
        </p>
      ) : null}
      {/* 29-a: the sealed sentence (read from the record), and the changed
          files that run by themselves once the work is taken — never folded. */}
      {sealedWords(task.notes) ? (
        <p data-testid={`tonight-sealed-${task.id}`} className="break-words text-[12px] text-zinc-400">
          {sealedWords(task.notes)}
        </p>
      ) : null}
      {/* 29-f: the fenced sentence (Windows), never called sealed. */}
      {fencedWords(task.notes) ? (
        <p data-testid={`tonight-fenced-${task.id}`} className="break-words text-[12px] text-zinc-400">
          {fencedWords(task.notes)}
        </p>
      ) : null}
      {runsItselfWords(task.notes) ? (
        <p data-testid={`tonight-runs-itself-${task.id}`} className="flex items-start gap-1.5 break-words text-[12px] text-tone-warn">
          <AlertTriangle size={13} aria-hidden="true" className="mt-[2px] shrink-0" />
          <span className="min-w-0">{runsItselfWords(task.notes)}</span>
        </p>
      ) : null}
      {task.notes.length ? (
        <details className="text-[12px] text-zinc-400" data-testid={`tonight-notes-${task.id}`}>
          <summary className="cursor-pointer select-none text-zinc-500 hover:text-zinc-300">
            What happened ({task.notes.length})
          </summary>
          <ul className="mt-1 space-y-0.5 pl-3">
            {task.notes.map((n, i) => (
              <li key={`${n.kind}-${i}`} className="break-words">
                {n.text}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      <div className="flex flex-wrap items-center gap-1">
        {asksForecast(task) ? (
          <>
            <button
              type="button"
              disabled={busy}
              data-testid={`tonight-start-anyway-${task.id}`}
              onClick={() => void act(() => chooseForecast(task.id, "anyway"))}
              className={QUIET_BUTTON}
            >
              {START_ANYWAY}
            </button>
            {asksWait(task) ? (
              <button
                type="button"
                disabled={busy}
                data-testid={`tonight-wait-reset-${task.id}`}
                onClick={() => void act(() => chooseForecast(task.id, "wait"))}
                className={QUIET_BUTTON}
              >
                {WAIT_FOR_RESET}
              </button>
            ) : null}
          </>
        ) : null}
        {task.state === "queued" ? (
          <>
            <button
              type="button"
              disabled={first || busy}
              aria-label={`Move “${taskTitle(task.words)}” up`}
              data-testid={`tonight-up-${task.id}`}
              onClick={() => void act(() => moveNight(task.id, "up"))}
              className={QUIET_BUTTON}
            >
              <ArrowUp size={12} aria-hidden /> Up
            </button>
            <button
              type="button"
              disabled={last || busy}
              aria-label={`Move “${taskTitle(task.words)}” down`}
              data-testid={`tonight-down-${task.id}`}
              onClick={() => void act(() => moveNight(task.id, "down"))}
              className={QUIET_BUTTON}
            >
              <ArrowDown size={12} aria-hidden /> Down
            </button>
            <button type="button" disabled={busy} data-testid={`tonight-edit-${task.id}`} onClick={() => setEditing(true)} className={QUIET_BUTTON}>
              Edit
            </button>
            <button
              type="button"
              disabled={busy}
              data-testid={`tonight-cancel-${task.id}`}
              onClick={() => void act(() => cancelNight(task.id))}
              className={QUIET_BUTTON}
            >
              Cancel
            </button>
          </>
        ) : null}
        {task.threadId && task.state !== "queued" ? (
          <button
            type="button"
            data-testid={`tonight-open-${task.id}`}
            onClick={() => onOpenSession(task.threadId)}
            className={QUIET_BUTTON}
          >
            Open
          </button>
        ) : null}
        {task.state === "running" ? (
          <ConfirmButton
            variant="calm"
            label="Stop"
            confirmLabel="Stop it?"
            disabled={busy}
            onConfirm={() => act(() => cancelNight(task.id))}
          />
        ) : (
          <ConfirmButton variant="calm" label="Remove" confirmLabel="Remove it?" disabled={busy} onConfirm={() => act(() => removeNight(task.id))} />
        )}
      </div>
      {problem ? (
        <p role="alert" className="text-[12px] text-tone-danger">
          {problem}
        </p>
      ) : null}
    </li>
  );
}

export function TonightList({
  folders,
  onOpenSession,
}: {
  /** The folders the user's coding sessions use (the folder box offers them). */
  folders: readonly string[];
  onOpenSession: (threadId: string) => void;
}) {
  const epoch = useDaemonEpoch();
  const [list, setList] = useState<NightList | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const { usable } = useModels();
  const mountedRef = useRef(true);
  const refreshSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      refreshSeqRef.current += 1;
    };
  }, []);

  const refresh = useCallback(async () => {
    const seq = ++refreshSeqRef.current;
    try {
      const next = await listNight();
      if (!mountedRef.current || seq !== refreshSeqRef.current) return;
      setList(next);
      setLoadError(null);
    } catch (e) {
      if (!mountedRef.current || seq !== refreshSeqRef.current) return;
      setLoadError(
        e && typeof e === "object" && "status" in e && (e as { status?: number }).status === 404
          ? "This version of Iron Jarvis has no night list yet."
          : errorWords(e),
      );
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh, epoch]);
  useVisibleInterval(() => void refresh(), NIGHT_POLL_MS);

  const queued = useMemo(() => (list?.tasks ?? []).filter((t) => t.state === "queued"), [list]);

  return (
    <section data-testid="tonight" aria-labelledby="tonight-title" className="mx-auto w-full max-w-[768px] space-y-3 px-1">
      <header className="space-y-1">
        <h2 id="tonight-title" className="flex items-center gap-2 text-[15px] font-medium text-zinc-100">
          <Moon size={14} aria-hidden /> Tonight
        </h2>
        {list ? (
          <>
            <p data-testid="tonight-window" className="text-[13px] text-zinc-300">
              {list.window.words}
            </p>
            <p className="text-[12px] text-zinc-500">{nightLimitsLine(list)}</p>
            <p data-testid="tonight-rules" className="text-[12px] text-zinc-500">
              {nightRulesLine(list)}
            </p>
          </>
        ) : null}
        {list?.emergencyStop ? (
          <p role="status" data-testid="tonight-emergency" className="text-[12px] text-tone-warn">
            {EMERGENCY_LINE}
          </p>
        ) : null}
        {/* Next leaps 46-c (R5.39): tonight's plan, before the window opens. */}
        {list?.plan && queued.length ? (
          <div data-testid="tonight-plan" className="space-y-0.5">
            <p className="break-words text-[13px] text-zinc-300">
              <span className="text-zinc-400">{PLAN_LEAD}</span> {list.plan.words}
            </p>
            <p className="text-[12px] text-zinc-500">{PLAN_FROM_WORDS}</p>
          </div>
        ) : null}
      </header>

      {adding ? (
        <TaskForm
          initial={{ folder: folders[0] ?? "", words: "" }}
          folders={folders}
          models={usable}
          submitLabel="Add to tonight"
          onSubmit={async (draft) => {
            try {
              await addNight(draft);
              setAdding(false);
              void refresh();
              return null;
            } catch (e) {
              return errorWords(e);
            }
          }}
          onCancel={() => setAdding(false)}
        />
      ) : (
        <button
          type="button"
          data-testid="tonight-add"
          onClick={() => setAdding(true)}
          className="flex h-8 items-center gap-2 rounded-[10px] px-2.5 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          <Plus size={14} aria-hidden /> Add a task
        </button>
      )}

      {/* 29-a: ONE card per folder of a queued task whose sealed room has
          not been set up (only where a room works on this PC). */}
      {(list?.room.asks ?? []).map((ask) => (
        <SealedRoomCard key={ask.folder} ask={ask} onAnswered={() => void refresh()} />
      ))}

      {/* 26-c: issues labelled by someone else wait here for Queue it; each
          folder's "Queue issues labelled jarvis" switch is folded. */}
      {list ? <TonightIssues part={list.issues} folders={folders} onChanged={() => void refresh()} /> : null}

      {loadError ? (
        <p role="alert" className="px-2 text-[12px] text-tone-danger">
          {loadError}
        </p>
      ) : list === null ? (
        <p className="flex items-center gap-1.5 px-2 text-[12px] text-zinc-500">
          <Loader2 size={12} className="animate-spin" /> Reading tonight’s list…
        </p>
      ) : list.tasks.length === 0 ? (
        <p data-testid="tonight-empty" className="px-2 text-[13px] text-zinc-500">
          Nothing is queued for tonight. Add a task, and Iron Jarvis starts it in the night window on a branch of its
          own; you find it here in the morning.
        </p>
      ) : (
        <ol data-testid="tonight-tasks" className="divide-y divide-white/[0.05]">
          {list.tasks.map((t) => (
            <TaskRow
              key={t.id}
              task={t}
              first={queued[0]?.id === t.id}
              last={queued[queued.length - 1]?.id === t.id}
              folders={folders}
              models={usable}
              planned={list.plan?.tasks[t.id] ?? null}
              onChanged={() => void refresh()}
              onOpenSession={onOpenSession}
            />
          ))}
        </ol>
      )}
    </section>
  );
}
