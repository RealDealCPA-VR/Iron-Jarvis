"use client";

/**
 * v1.418.0 (fix plan C2.6): Chat › Code STARTS AT THE COMPOSER.
 *
 * The empty view and New session are this box with the caret in it, and one
 * row of chips under it, the way Build › Code starts (components/buildCode/
 * StartComposer): Folder (Choose… = Windows' own picker in the desktop app,
 * the app's folder tree in a browser — components/folders/FolderChip),
 * "Work in a separate copy of the folder" (v1.452.0: off by default; only
 * for a folder in a git repository that can
 * start one), the approvals posture, the model, and Local only.
 *
 * NOTHING EXISTS ON THE DAEMON UNTIL SEND: Send makes the session with ONE
 * `POST /build/sessions` carrying everything the chips say, and the words go
 * to that session as its first message (the host hands them over). There is
 * no empty session to move, and nothing to clean up when the user leaves.
 * A refusal (a folder the daemon will not use) is said in words, nothing is
 * made, and the words stay in the box.
 *
 * v1.437.0 (the user: "Try on is not available at all in a new chat, and
 * neither are Team, effort or the account"): the box carries THE SESSION
 * COMPOSER'S OWN ROW — the same components in the same one-row toolbar
 * inside the box, with its fit rules (lib/toolbarFit `HARNESS_FIT_ORDER`):
 * the permission chip (with Plan), "Try on…" (HarnessTryOn), Team
 * (HarnessTeam, in its `draft` form: there is no session yet), the effort
 * chip (only where the chosen model offers levels) and the model menu WITH
 * the accounts (components/chat/ModelMenu + lib/harnessModelMenu
 * `companyMenu` — the same folded list the session's composer reads, never a
 * second one). Under the box stay the folder chip, the branch switch, Local
 * only and the folder's defaults. Everything still rides the ONE create
 * (`startCreateBody`: the account, the effort, Plan, the team) and the "Try
 * on…" picks ride the first message (`try_on`). Try on needs a folder in a
 * git repository that can start a branch, and a session that does not start
 * by planning: otherwise its chip says why (`tryOnAvailability`) instead of
 * opening the list. Under Local only the model menu, "Try on…" and the team
 * list offer only models that stay on this PC or your network.
 *
 * The owner: "The native harness does not allow for / skill invocation and it
 * should be there at the beginning and at any point in development." The box
 * has the session's own "/" MENU (components/harness/HarnessComposerMenus
 * `SlashMenu`, lib/buildComposer `slashRows`): your skills (`GET /skills`),
 * the chosen folder's skills and Claude Code's commands for it
 * (`GET /build/start/slash`, the session routes' own rows). A pick puts
 * "/name " at the START of the box, the one place a session runs a typed
 * "/name words" (lib/buildComposer `resolveTyped`); the new session reads
 * its first message exactly that way, so nothing new rides the create.
 */

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { ArrowUp, GitBranch, House, Loader2, Lock } from "lucide-react";
// 29-b (R4.33): the start box's "Sealed room" switch and the folder's card.
import { SealedRoomCard } from "@/components/harness/SealedRoomCard";
import { ROOM_NAME, SEALED_START_TITLE, type RoomAsk } from "@/lib/sealedRoom";
import { FolderChip } from "@/components/folders/FolderChip";
import { PickUpCard } from "@/components/work/PickUpCard";
import { CONTINUE_SENTENCE, continuedTitle } from "@/lib/pickUp";
import { PermissionChip } from "@/components/chat/PermissionChip";
import {
  ModelMenu,
  ReasoningChip,
  modelTriggerOf,
  reasoningLevelsOf,
  reasoningRowFor,
} from "@/components/chat/ModelMenu";
import { RemoteChip } from "@/components/RemoteChip";
import { TryOnControl } from "@/components/harness/HarnessTryOn";
import { TeamControl, type KnownMembers } from "@/components/harness/HarnessTeam";
import {
  BRANCH_SWITCH_LABEL,
  branchSwitchWords,
  fetchFolderGit,
  folderGitLine,
  initRepo,
  type FolderGit,
  type RepoMade,
} from "@/lib/buildGit";
import { couldnt, failureOf, serverSentence } from "@/lib/loadFailed";
import { folderOnShare } from "@/lib/codeEditor";
import { useModels } from "@/lib/useModels";
import { useDaemon } from "@/lib/daemon";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { modelRowName } from "@/lib/onboarding";
import type { PermissionMode } from "@/lib/permissionLevels";
import { friendlyModelName } from "@/lib/friendlyModelName";
import { staysOnThisNetwork } from "@/lib/localOnly";
import { reasoningDefaultOf } from "@/lib/reasoningChip";
import { HARNESS_FIT_ORDER, fitStepOn, useToolbarFit, type FitStep } from "@/lib/toolbarFit";
import { cliVendorOf, companyMenu } from "@/lib/harnessModelMenu";
import { fetchAccounts, type AccountsView, type BuildAccount } from "@/lib/buildAccounts";
import { sameRow, type TryOnPick } from "@/lib/buildAttempts";
import { councilTools, type CouncilTool } from "@/lib/council";
import { teamPatch, type TeamNames } from "@/lib/sessionTeam";
import { useFolderDefaults } from "@/components/folders/FolderDefaultsPanel";
import {
  SAVE_DEFAULTS_LABEL,
  codeDefaultsWords,
  folderBaseName,
  saveFolderDefaults,
  sameCodeDefaults,
  usingDefaultsLine,
  type CodeDefaults,
} from "@/lib/folderDefaults";
import { HARNESS_COLUMN, HARNESS_COMPOSER_BOX } from "@/components/harness/harnessLook";
import { AtMenu, PickedChips, SlashInvoking, SlashMenu } from "@/components/harness/HarnessComposerMenus";
import { get } from "@/lib/api";
import { slashTokenAt, spliceToken, tokenAt } from "@/lib/slash";
import { useProjectFilesState } from "@/lib/atMenuFiles";
import {
  atMenuRows,
  decodeCommands,
  decodeSkills,
  expandAtPick,
  leadingSlash,
  READ_LIMIT_WORDS,
  READ_PER_MESSAGE,
  resolveTyped,
  slashRows,
  type AtFile,
  type CustomCommand,
  type SkillOption,
  type SlashRow,
} from "@/lib/buildComposer";
import { BUILD_CODE_PLACE, TO_BUILD_CODE_LEAD, buildCodeHref } from "@/lib/buildApp";
import { PANE_COMPOSER_CARD, paneSendClass } from "@/components/terminal/paneChatLook";
import {
  AttachButton,
  AttachmentChips,
  pastedFiles,
  useHarnessAttachments,
  type HarnessFile,
} from "@/components/harness/HarnessAttachments";

/** 29-b: Try on makes more sessions, each on its own copy, which the sealed
 *  room does not cover yet. */
export const SEALED_NO_TRY_ON =
  "Try on cannot be used with the sealed room yet. Turn one of them off, then press Send.";

/** What Send hands the host: the create's fields and the first message. */
export interface StartRequest {
  /** "" = no folder (the session makes its own with this message). */
  folder: string;
  /** Only when the branch switch was shown. */
  branch?: boolean;
  provider?: string;
  model?: string;
  /** v1.437.0: the Iron-Proxy account the model was picked under (the model
   *  menu's accounts). Omitted: the daemon's own rule — the Default account
   *  of the vendor the model uses. */
  account?: string;
  /** The reasoning level: the effort chip's (v1.437.0), else — untouched —
   *  the folder's while the model chip shows the folder's own model
   *  (v1.426.0, E5). */
  reasoning?: string;
  approval_mode?: PermissionMode;
  /** v1.437.0: the session starts by planning (the permission chip's Plan). */
  mode?: "plan";
  /** v1.437.0: the team set in the box (null = work alone). Omitted: the
   *  folder's saved team, which the create applies by itself. */
  team?: TeamNames | null;
  /** v1.437.0 review: what the box knows about each member it put on the
   *  team (the model it runs on) — never sent; a refused first message's
   *  team comes back named by its models, and Local only can take a cloud
   *  member back. */
  teamMembers?: KnownMembers;
  local_only?: boolean;
  /** 29-b (R4.33): start the session with its sealed room on (it then works
   *  on its own copy of the folder). Only when the switch was shown. */
  sealed?: boolean;
  /** v1.437.0: the models the FIRST MESSAGE is tried on ("Try on…") — it
   *  rides that message (`try_on`), never the create. */
  tryOn?: TryOnPick[];
  /** Next leaps 04-a: the session's name, given at its create (the pick-up
   *  card's Continue names it after the work it continues, never after the
   *  fixed sentence its first message is). Omitted: named by that message. */
  title?: string;
  text: string;
  files: HarnessFile[];
  /** Phase 3 (v1.791.0): "@" files picked on the start screen once a folder is selected. */
  atFiles?: AtFile[];
}

/** The create's body for a request (what rides `POST /build/sessions` beside
 *  the folder). Only what the user chose rides it — an untouched chip leaves
 *  the daemon's default. Pure. */
export function startCreateBody(req: StartRequest): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (req.title) out.title = req.title;
  if (typeof req.branch === "boolean") out.branch = req.branch;
  if (req.provider) out.provider = req.provider;
  if (req.model) out.model = req.model;
  // v1.437.0: an account names a model's vendor — never one without a model.
  if (req.account && req.provider) out.account = req.account;
  if (req.reasoning) out.reasoning = req.reasoning;
  if (req.approval_mode) out.approval_mode = req.approval_mode;
  if (req.mode === "plan") out.mode = "plan";
  // v1.437.0: present = the team the box set (null = work alone, explicitly —
  // the folder's saved team is then NOT applied); omitted = the folder's.
  // v1.805.0: use `teamPatch` so `mode: "swarm"` is preserved and omitted on `"standard"`.
  if (req.team !== undefined) {
    out.team = teamPatch(req.team).team;
  }
  if (req.local_only) out.local_only = true;
  // 29-b: a sealed session works on its own copy: the branch rides with it.
  if (req.sealed) {
    out.sealed = true;
    out.branch = true;
  }
  return out;
}

/** v1.437.0: whether "Try on…" can be used in the new-session box, and why
 *  not in words. `settled` = the answer is known (false only while the
 *  folder's git facts are still being read: picks made before are kept until
 *  then). The daemon's own refusal is `harness/attempts.NEEDS_GIT`: each
 *  attempt works on its own branch. Pure. */
export function tryOnAvailability(o: {
  folder: string | null;
  git: FolderGit | null;
  gitKnown: boolean;
  plan: boolean;
}): { why: string; settled: boolean; plain?: true } {
  if (!o.folder) return { why: TRY_ON_NEEDS_FOLDER, settled: true };
  if (!o.gitKnown) return { why: TRY_ON_CHECKING, settled: false };
  if (!o.git) return { why: TRY_ON_UNREAD, settled: true };
  // Next leaps 23-d: a folder that is not a repository (or a PC without Git)
  // gets the council on PLAIN COPIES — usable, and it says so.
  const plain = !o.git.git || !o.git.repo;
  if (!plain && !o.git.canBranch) {
    return { why: `${o.git.note || TRY_ON_NO_BRANCH_LEAD} ${TRY_ON_NEEDS_BRANCH}`, settled: true };
  }
  if (o.plan) return { why: TRY_ON_PLANNING, settled: true };
  return plain ? { why: "", settled: true, plain: true } : { why: "", settled: true };
}

// v1.455.0 (0j.4 item 33): Try on explains itself in the user's words — each
// model works in its OWN COPY of the folder and you keep the one you like —
// never "git repository" / "branch". A folder that is not set up for copies
// yet gets the press that sets it up (`TRY_ON_SET_UP`, POST /build/git/init).
export const TRY_ON_NEEDS_FOLDER =
  "The council lets several models each work in their own copy of a folder, and you keep the one you like. Choose a folder first.";
export const TRY_ON_CHECKING = "Checking whether this folder is ready for the council…";
export const TRY_ON_UNREAD = "Iron Jarvis could not check this folder, so the council is off for now.";
/** Next leaps 23-d: the line above the list in a folder that is not a
 *  repository — the council works there on plain copies. */
export const TRY_ON_NOT_A_REPO =
  "This folder is not a repository, so each attempt works on a plain copy. Keep copies its changed files into your folder, and your replaced files go to the trash first.";
/** The offer under TRY_ON_NOT_A_REPO (the existing press, POST /build/git/init). */
export const TRY_ON_SET_UP = "Make this folder a repository";
const TRY_ON_NO_BRANCH_LEAD = "This folder cannot make a separate copy right now.";
const TRY_ON_NEEDS_BRANCH = "The council needs one for each attempt.";

/** What the set-up press says when it worked (the daemon's own note when it
 *  did nothing). Plain words: the first copy is Git's first commit. */
export function tryOnSetUpWords(r: RepoMade): string {
  if (!r.made) return r.note || "This folder was already set up.";
  const head = "Done: this folder is a repository now, with a first saved copy of its files.";
  if (r.leftOut.length === 0) return head;
  const names = r.leftOut.slice(0, 3).map((x) => x.path).join(", ");
  const more = r.leftOut.length > 3 ? ` and ${r.leftOut.length - 3} more` : "";
  return `${head} Left out of it: ${names}${more}.`;
}
export const TRY_ON_PLANNING =
  "This session starts by planning. Turn Plan off to ask the council with your first message.";
/** The daemon's WORDS_ONLY refusal, said before anything is made. */
export const TRY_ON_WORDS_ONLY =
  "The council takes the message's words only. Remove the attached files, or clear the council.";
/** The model menu's one line under Local only: it lists only those models. */
export const START_LOCAL_ONLY_MENU_LINE = "Local only: models on this PC or your network";

/** v1.437.0: what turning Local only on left out (a model picked before that
 *  leaves this PC, models picked to try on), in words. Pure. */
export function localOnlyDroppedWords(names: readonly string[]): string {
  if (!names.length) return "";
  const one = names.length === 1;
  return `${names.join(", ")} ${one ? "leaves" : "leave"} this PC, so ${one ? "it is" : "they are"} not used while Local only is on.`;
}

/** v1.418.0 review: is a refusal about the FOLDER (said on the folder chip)
 *  — the create's own folder and branch refusals — or about something else
 *  (Iron Jarvis not answering, the model, a team: said under the box, never
 *  in red on a folder the user chose rightly). Pure. */
export function isFolderProblem(words: string): boolean {
  // v1.437.0: the daemon's refusal of the "Try on…" picks names a git folder
  // ("Trying on several models needs a git folder…") — it is about Try on,
  // said under the box, never in red on the folder chip.
  if (/\btry(ing)? (this |it )?on\b/i.test(words)) return false;
  return /\b(folder|branch|repositor(y|ies)|worktree)\b/i.test(words);
}

/** v1.418.0 review: what the composer opens with when the view sends the
 *  user BACK to it — a first message the daemon refused before its turn
 *  started (the session the start made is removed): the words, the files
 *  and every chip as they were, and the refusal. */
export interface StartSeed {
  request: StartRequest;
  problem: string;
}

/** v1.418.0 review: New session / Ctrl+N / a folder's "+" pressed while the
 *  composer is ALREADY open: it keeps the words (it is never opened afresh
 *  over them) — `folder` (when given) becomes the chosen folder, and the
 *  caret goes back in the box. `n` counts the presses. */
export interface StartAgain {
  n: number;
  folder: string | null;
}

/** The posture a new session starts with when the chip is not touched (the
 *  daemon's default for a session: "Ask first"). */
export const START_DEFAULT_POSTURE: PermissionMode = "approve_for_me";

const CHIP =
  "inline-flex h-7 min-w-0 items-center gap-1 rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";

export function HarnessStartComposer({
  initialFolder = null,
  pickFrom = null,
  workRoot = "",
  seed = null,
  again = null,
  onStart,
  roomAsk = null,
  onRoomAnswered,
}: {
  /** 29-b: a sealed start refused because the folder's room is not set up
   *  yet: the folder's card (its yes keeps the answer; Send again starts). */
  roomAsk?: RoomAsk | null;
  onRoomAnswered?: () => void;
  /** v1.418.0 review: open with what a refused first message held. */
  seed?: StartSeed | null;
  /** v1.418.0 review: New session pressed again while this box is open. */
  again?: StartAgain | null;
  /** A folder chosen before the box opened (a folder heading's "+"). */
  initialFolder?: string | null;
  /** Where Choose… opens when no folder is chosen. */
  pickFrom?: string | null;
  /** Where a session with no folder keeps its files. */
  workRoot?: string;
  /** Make the session and send the words; resolves to the refusal in words,
   *  or null once the session is made. */
  onStart: (req: StartRequest) => Promise<string | null>;
}) {
  const boxRef = useRef<HTMLTextAreaElement | null>(null);
  const seeded = seed?.request ?? null;
  const [text, setText] = useState(seeded?.text ?? "");
  const [folder, setFolder] = useState<string | null>(seeded ? seeded.folder || null : initialFolder || null);
  const [git, setGit] = useState<FolderGit | null>(null);
  /** v1.437.0: the folder `git` was read for (until then Try on waits). */
  const [gitFor, setGitFor] = useState<string | null>(null);
  const [gitNote, setGitNote] = useState<string | null>(null);
  // v1.455.0 (0j.4 item 33): "Set this folder up for Try on" — bumping the
  // nonce reads the folder's facts again after the set-up.
  const [gitNonce, setGitNonce] = useState(0);
  const [setUpBusy, setSetUpBusy] = useState(false);
  const [setUpNote, setSetUpNote] = useState<string | null>(null);
  // v1.452.0 (readiness item 43): OFF unless the user turns it on — a
  // folder-first session works straight in the folder.
  const [onBranch, setOnBranch] = useState(seeded?.branch ?? false);
  const [posture, setPosture] = useState<PermissionMode | null>(seeded?.approval_mode ?? null);
  const [pick, setPick] = useState(seeded?.provider ? `${seeded.provider}::${seeded.model ?? ""}` : "");
  // v1.437.0: the account the model was picked under ("" = the daemon's rule).
  const [account, setAccount] = useState(seeded?.account ?? "");
  // v1.437.0: the effort chip's level — null = untouched (the folder's, while
  // the folder's own model is shown; else the model's own default).
  const [effort, setEffort] = useState<string | null>(seeded?.reasoning || null);
  const [plan, setPlan] = useState(seeded?.mode === "plan");
  // v1.437.0: undefined = untouched (the folder's saved team).
  const [team, setTeam] = useState<TeamNames | null | undefined>(seeded?.team);
  // v1.437.0 review: the model each member the box put on the team runs on.
  const [teamMembers, setTeamMembers] = useState<KnownMembers>(seeded?.teamMembers ?? {});
  const [tryOn, setTryOn] = useState<TryOnPick[]>(seeded?.tryOn ?? []);
  // Next leaps 23-a: the council chip lists the coding tools here too (read
  // when its list first opens); a pick with one rides the first message, and
  // the new session shows the council's start card before anything starts.
  const [councilToolRows, setCouncilToolRows] = useState<CouncilTool[]>([]);
  const councilToolsRead = useRef(false);
  const loadCouncilTools = useCallback(() => {
    if (councilToolsRead.current) return;
    councilToolsRead.current = true;
    void councilTools().then(setCouncilToolRows);
  }, []);
  const [localOnly, setLocalOnly] = useState(!!seeded?.local_only);
  // 29-b (R4.33): OFF unless the user turns it on (it downloads and sets up).
  const [sealed, setSealed] = useState(!!seeded?.sealed);
  const [localNote, setLocalNote] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [accounts, setAccounts] = useState<AccountsView | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(seed?.problem || null);
  // The branch switch as the user left it (a seed's own answer survives the
  // folder's git read that resets it to off).
  const branchKeptRef = useRef<boolean | null>(typeof seeded?.branch === "boolean" ? seeded.branch : null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const att = useHarnessAttachments();
  const catalog = useModels();
  const usable = catalog.usable;
  const daemon = useDaemon();
  const defaultProvider = daemon.health?.default_provider ?? "";
  const defaultModel = daemon.health?.default_model ?? "";
  // v1.437.0: the session composer's own one-row toolbar rules.
  const [fitRef, fitLevel] = useToolbarFit(HARNESS_FIT_ORDER);
  const fitOn = (step: FitStep) => fitStepOn(HARNESS_FIT_ORDER, fitLevel, step);
  // v1.426.0 (E5): the folder's defaults for new sessions. A chip the user
  // touched (or a refused first message's own choice) wins; an untouched one
  // shows the folder's value.
  const folderDefaults = useFolderDefaults(folder);
  const codeDefaults = folderDefaults?.code ?? null;
  const pickTouchedRef = useRef(!!seeded?.provider);
  const postureTouchedRef = useRef(!!seeded?.approval_mode);
  const [defaultsNote, setDefaultsNote] = useState<string | null>(null);

  // The caret is in the box the moment the composer shows.
  useEffect(() => {
    boxRef.current?.focus({ preventScroll: true });
    // v1.418.0 review: a refused first message's pictures come back too.
    if (seeded?.files.length) att.restore(seeded.files);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // v1.418.0 review: pressed New session (or a folder's "+") again while
  // open — the words stay; a folder given becomes the chosen one.
  const againN = again?.n ?? 0;
  useEffect(() => {
    if (!againN) return;
    if (again?.folder) {
      setProblem(null);
      setFolder(again.folder);
    }
    boxRef.current?.focus({ preventScroll: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [againN]);

  // A folder's git facts decide whether the branch switch shows (only a
  // repository that can start a branch asks).
  useEffect(() => {
    let live = true;
    setGit(null);
    setGitFor(null);
    setGitNote(null);
    if (!folder) return;
    void fetchFolderGit(folder).then((info) => {
      if (!live) return;
      setGit(info);
      setGitFor(folder);
      setGitNote(folderGitLine(info));
      const keptBranch = branchKeptRef.current;
      branchKeptRef.current = null;
      setOnBranch(keptBranch ?? false);
    });
    return () => {
      live = false;
    };
  }, [folder, gitNonce]);
  // A different folder forgets the last set-up's note.
  useEffect(() => {
    setSetUpNote(null);
  }, [folder]);
  async function setUpForTryOn() {
    if (!folder || setUpBusy) return;
    setSetUpBusy(true);
    try {
      const r = await initRepo(folder);
      setSetUpNote(tryOnSetUpWords(r));
      setGitNonce((n) => n + 1);
    } catch (e) {
      const f = failureOf(e);
      setSetUpNote(serverSentence(f) ? f.message ?? "" : couldnt("set this folder up", f));
    } finally {
      setSetUpBusy(false);
    }
  }
  const canBranch = !!folder && !!git && git.repo && git.canBranch;
  // v1.452.0 (readiness item 43): the daemon makes a branch by itself when
  // the create says nothing and the folder can have one. While this folder's
  // git facts are not known yet (or could not be read) the switch is not
  // shown, so the create says "off" out loud instead of saying nothing.
  const gitKnownHere = !!folder && gitFor === folder && !!git;

  // v1.437.0: the Iron-Proxy accounts (GET /build/accounts — the session's
  // own list), read when the box opens and each time the model menu opens.
  // An Iron Jarvis with no list (a 404: `fetchAccounts` answers null) shows
  // none and is not asked again.
  const readAccounts = useCallback(async () => {
    try {
      setAccounts(await fetchAccounts());
    } catch {
      // v1.437.0 review: a read that got no answer (Iron Jarvis still
      // starting — the empty Code view IS this box — or offline) keeps the
      // list it last read (none before the first answer) and is asked again
      // when the menu opens; only a 404 means "no list". It used to stop
      // asking for good.
    }
  }, []);
  useEffect(() => {
    void readAccounts();
  }, [readAccounts]);
  const accountsKnownMissing = accounts === null;
  useEffect(() => {
    if (menuOpen && !accountsKnownMissing) void readAccounts();
    // Each opening, not each answer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [menuOpen]);

  const options = useMemo(
    () => usable.map((m) => ({ value: `${m.provider}::${m.model}`, label: modelRowName(m, catalog.models) })),
    [usable, catalog.models],
  );

  // v1.426.0 (E5): an untouched model / approval chip follows the folder —
  // its defaults when it has them (a model only while it can answer), the
  // app's own when it has none (a folder chosen after another one).
  // v1.426.0 review: the hook's value only — it hears every save in this
  // window (the folder heading's panel too); a copy of this box's own last
  // save would keep defaults the panel just cleared.
  const shownDefaults = codeDefaults;
  const defaultPick = shownDefaults?.provider ? `${shownDefaults.provider}::${shownDefaults.model ?? ""}` : "";
  // v1.426.0 review (lane B): under Local only an untouched chip never takes a
  // folder model that leaves this PC and your own network — the session's
  // first message would only be refused (this view has no "send once"); the
  // words say why. (v1.437.0: the model menu no longer offers it under Local
  // only either.)
  const defaultRow = defaultPick ? usable.find((m) => `${m.provider}::${m.model}` === defaultPick) : undefined;
  const defaultLeaves = localOnly && !!defaultRow && !staysOnThisNetwork(defaultRow);
  const defaultPickUsable = !!defaultPick && options.some((o) => o.value === defaultPick) && !defaultLeaves;
  useEffect(() => {
    if (!pickTouchedRef.current) {
      setPick(defaultPickUsable ? defaultPick : "");
      setAccount("");
    }
    if (!postureTouchedRef.current) setPosture(shownDefaults?.approval_mode ?? null);
    // `localOnly`: a pick Local only took back follows the folder again.
  }, [defaultPick, defaultPickUsable, shownDefaults?.approval_mode, localOnly]);
  useEffect(() => {
    setDefaultsNote(null);
  }, [folder]);
  // The folder's reasoning level rides the create only while the model chip
  // shows the folder's own model (a level is a model's) — and (v1.437.0) the
  // effort chip is untouched: a level the user picked wins.
  const folderReasoning = shownDefaults?.reasoning && pick && pick === defaultPick ? shownDefaults.reasoning : "";
  const reasoning = effort ?? folderReasoning;

  // ---- v1.437.0: the model menu WITH the accounts (the session's own menu).
  // Under Local only it lists only the models that stay on this PC or your
  // network: this view has no "send once to the cloud".
  const menuModels = useMemo(
    () => (localOnly ? catalog.models.filter((m) => staysOnThisNetwork(m)) : catalog.models),
    [catalog.models, localOnly],
  );
  const [pickProvider, pickModel] = pick ? pick.split("::") : ["", ""];
  // The account the session would start on: the one picked with the model,
  // else the Default of that model's vendor (the create's own rule). A pick
  // with no vendor (an API key, a local model, the default) has none.
  const vendor = cliVendorOf(pickProvider);
  const startAccount: BuildAccount | null = useMemo(() => {
    if (!accounts || !vendor) return null;
    const group = accounts.groups[vendor] ?? [];
    return (account ? group.find((a) => a.id === account) : group.find((a) => a.isDefault)) ?? null;
  }, [accounts, vendor, account]);
  const companies = useMemo(
    () => companyMenu(menuModels, accounts, startAccount, pick),
    [menuModels, accounts, startAccount, pick],
  );
  const modelPart = modelTriggerOf(pick, catalog.models, defaultProvider, defaultModel);
  const trigger = startAccount ? { ...modelPart, account: startAccount.name } : modelPart;
  // The effort chip: the levels of the row the pick runs on, looked up in the
  // folded list first (the session composer's rule).
  const reasoningRow =
    reasoningRowFor(companies.choice, companies.models, defaultProvider, defaultModel) ??
    reasoningRowFor(pick, catalog.models, defaultProvider, defaultModel);
  const levels = reasoningLevelsOf(reasoningRow);
  const reasoningDef = reasoningDefaultOf(reasoningRow);
  // A level the newly picked model does not offer is dropped (Build › Code's
  // rule) — a model that offers none takes none: the chip then shows the
  // model's own default, or is not there at all.
  const levelsKey = levels.join(",");
  const prevPickRef = useRef(pick);
  useEffect(() => {
    if (prevPickRef.current === pick) return;
    prevPickRef.current = pick;
    const offered = levelsKey ? levelsKey.split(",") : [];
    setEffort((e) => (e && !offered.includes(e) ? "" : e));
  }, [pick, levelsKey]);

  // ---- v1.437.0: "Try on…" — a folder in a git repository that can start a
  // branch, a session that does not start by planning.
  const tryOnState = tryOnAvailability({ folder, git, gitKnown: !!folder && gitFor === folder, plan });
  const tryOnBlocked = !!tryOnState.why && tryOnState.settled;
  // Picks made while it could be used go once it definitely cannot (another
  // folder, Plan on): never sent to be refused.
  useEffect(() => {
    if (tryOnBlocked && tryOn.length) setTryOn([]);
  }, [tryOnBlocked, tryOn.length]);
  const teamSet = !!team && team.workers.length > 0;

  /** The catalog row a pick spells (the folded list first: a keyless API's
   *  model picked under its CLI). */
  const rowOf = (value: string) =>
    companies.models.find((m) => `${m.provider}::${m.model}` === value) ??
    catalog.models.find((m) => `${m.provider}::${m.model}` === value);

  /** Local only: nothing chosen that leaves this PC stays chosen — a model
   *  the user picked, models picked to try on, (v1.437.0 review) a team member
   *  the box put on the team — and the words say what went. */
  function toggleLocalOnly() {
    const next = !localOnly;
    setLocalOnly(next);
    setLocalNote(null);
    if (!next) return;
    const left: string[] = [];
    if (pick && pickTouchedRef.current && !staysOnThisNetwork(rowOf(pick))) {
      left.push(trigger.text);
      pickTouchedRef.current = false;
      setPick("");
      setAccount("");
    }
    // v1.437.0 review: "leaves this PC" is the catalog row's own answer —
    // never "not offered right now": a local model whose box is down for a
    // moment (`available: false`) was taken back as leaving this PC. A model
    // the catalog does not list is left to the daemon, which refuses a cloud
    // model in a Local only session before anything starts.
    const leavesThisPc = (p: { provider: string; model: string }) => {
      const row = catalog.models.find((r) => sameRow(r, p));
      return !!row && !staysOnThisNetwork(row);
    };
    // Next leaps 23-a: a coding tool picked for the council works in the
    // cloud (the daemon refuses it under Local only): taken back too.
    const kept = tryOn.filter((p) => !p.tool && !leavesThisPc(p));
    if (kept.length !== tryOn.length) {
      left.push(...tryOn.filter((p) => !kept.includes(p)).map((p) => p.label || friendlyModelName(p.model)));
      setTryOn(kept);
    }
    // v1.437.0 review: a member picked in the box on a model that leaves this
    // PC goes too (the team list offers only what stays). A member the box
    // knows nothing about (the folder's saved team, untouched) is the daemon's
    // to keep local: a piece is never handed to a model that leaves.
    if (team) {
      const leaves = (name: string) => {
        const m = teamMembers[name];
        return !!m && leavesThisPc(m);
      };
      const gone = [...team.workers, ...(team.reviewer ? [team.reviewer] : [])].filter(leaves);
      if (gone.length) {
        left.push(...gone.map((n) => teamMembers[n]?.label || friendlyModelName(teamMembers[n]?.model ?? n)));
        const workers = team.workers.filter((w) => !leaves(w));
        const reviewer = team.reviewer && !leaves(team.reviewer) ? team.reviewer : "";
        // No worker left: the session works alone (a reviewer checks workers).
        setTeam(workers.length ? { workers, reviewer } : null);
      }
    }
    if (left.length) setLocalNote(localOnlyDroppedWords(left));
  }
  const modelName = (provider: string, model: string) =>
    options.find((o) => o.value === `${provider}::${model}`)?.label ?? friendlyModelName(model || provider);
  const defaultsWords = codeDefaultsWords(shownDefaults, modelName);
  const chosen: CodeDefaults | null = (() => {
    const [p, m] = pick ? pick.split("::") : ["", ""];
    const out: CodeDefaults = {
      ...(p ? { provider: p, ...(m ? { model: m } : {}) } : {}),
      // v1.437.0 review: a level is a MODEL's — the box applies the folder's
      // level only while its own model is shown (`folderReasoning`), so a
      // level saved with no model (the effort chip on the default model)
      // would be said as the folder's default and never used.
      ...(p && reasoning ? { reasoning } : {}),
      ...(posture ? { approval_mode: posture } : {}),
    };
    return Object.keys(out).length ? out : null;
  })();
  const offerSave = !!folder && !!chosen && posture !== "yolo" && !sameCodeDefaults(chosen, shownDefaults ?? null);

  async function saveDefaults() {
    if (!folder || !chosen) return;
    setDefaultsNote(null);
    try {
      await saveFolderDefaults(folder, "code", chosen);
    } catch (e) {
      setDefaultsNote(e instanceof Error && e.message ? e.message : "The defaults were not saved.");
    }
  }

  /** `override`: the words to send instead of the box's, and `title` the
   *  session's name (the pick-up card's Continue sends its one fixed
   *  sentence and names the session after the work it continues, next
   *  leaps 04-a). */
  async function send(override?: string, title?: string) {
    if (busyRef.current) return;
    if (att.busyRef.current) {
      att.whenSettled(() => void send(override, title));
      return;
    }
    const words = (override ?? boxRef.current?.value ?? text).trim();
    const files = att.filesRef.current;
    const pickedAt = atFilesRef.current;
    if (!words && !files.length && !pickedAt.length) return;
    // v1.437.0: the picks ride the first message unless Try on definitely
    // cannot be used here (while the folder is still being read they go: the
    // daemon decides).
    const trying = tryOn.length > 0 && !tryOnBlocked;
    if (trying && (files.length || pickedAt.length)) {
      setProblem(TRY_ON_WORDS_ONLY);
      return;
    }
    const sealing = sealed && canBranch;
    if (trying && sealing) {
      setProblem(SEALED_NO_TRY_ON);
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setProblem(null);
    try {
      const err = await onStart({
        folder: folder ?? "",
        ...(canBranch ? { branch: onBranch } : folder && !gitKnownHere ? { branch: false } : {}),
        ...(pickProvider ? { provider: pickProvider, model: pickModel ?? "" } : {}),
        ...(pickProvider && account ? { account } : {}),
        ...(reasoning ? { reasoning } : {}),
        ...(posture ? { approval_mode: posture } : {}),
        ...(plan ? { mode: "plan" as const } : {}),
        ...(team !== undefined ? { team } : {}),
        ...(team && Object.keys(teamMembers).length ? { teamMembers } : {}),
        ...(localOnly ? { local_only: true } : {}),
        ...(sealing ? { sealed: true, branch: true } : {}),
        ...(trying ? { tryOn } : {}),
        ...(title ? { title } : {}),
        ...(pickedAt.length ? { atFiles: pickedAt } : {}),
        text: words,
        files,
      });
      if (err && mountedRef.current) setProblem(err);
    } catch (e) {
      if (mountedRef.current) {
        setProblem(e instanceof Error ? e.message : String(e));
      }
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  // ------------------------------------------------------------ the "/" & "@" menus
  // The caret, so the menu opens on the "/word" or "@word" it sits in; Escape
  // waves it away until the words change.
  const [caret, setCaret] = useState(0);
  const [slashDismissed, setSlashDismissed] = useState(false);
  const [atDismissed, setAtDismissed] = useState(false);
  const [atFiles, setAtFiles] = useState<AtFile[]>([]);
  const atFilesRef = useRef<AtFile[]>([]);
  atFilesRef.current = atFiles;
  const prevFolderForAt = useRef<string | null>(folder);
  useEffect(() => {
    if (prevFolderForAt.current !== folder) {
      prevFolderForAt.current = folder;
      atFilesRef.current = [];
      setAtFiles([]);
    }
  }, [folder]);
  const [menuActive, setMenuActive] = useState(0);
  const menuIdBase = useId();
  // Your skills: read once. The folder's skills and Claude Code's commands:
  // read for the folder chosen NOW (a list read for another folder is never
  // shown: until the new one answers the menu says it is loading).
  const [yourSkills, setYourSkills] = useState<SkillOption[] | null>(null);
  const [startLists, setStartLists] = useState<{
    folder: string;
    skills: SkillOption[];
    custom: CustomCommand[];
    note: string;
  } | null>(null);
  const yoursAsked = useRef(false);
  const yoursFailed = useRef(false);
  const listsAsked = useRef<string | null>(null);
  const listsFailed = useRef(false);
  const listsSeqRef = useRef(0);
  const [slashRetry, setSlashRetry] = useState(0);
  const slashToken = !busy && !slashDismissed ? slashTokenAt(text, caret) : null;
  const atToken = !busy && !slashToken && !atDismissed && !!folder ? tokenAt(text, caret, "@") : null;
  const leading = !busy ? leadingSlash(text) : null;
  const wantsLists = !!slashToken || !!leading;
  const listFolder = folder ?? "";
  const listFolderRef = useRef(listFolder);
  listFolderRef.current = listFolder;
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    let retry = false;
    if (yoursFailed.current) {
      yoursAsked.current = false;
      yoursFailed.current = false;
      retry = true;
    }
    if (listsFailed.current) {
      listsAsked.current = null;
      listsFailed.current = false;
      retry = true;
    }
    if (retry) setSlashRetry((n) => n + 1);
  }, [epoch]);
  useEffect(() => {
    if (!wantsLists) return;
    if (!yoursAsked.current) {
      yoursAsked.current = true;
      yoursFailed.current = false;
      get<unknown>("/skills")
        .then((r) => {
          if (!mountedRef.current) return;
          yoursFailed.current = false;
          setYourSkills(decodeSkills(r, "yours"));
        })
        .catch(() => {
          if (!mountedRef.current) return;
          yoursFailed.current = true;
          setYourSkills((cur) => cur ?? []);
        });
    }
    if (listsAsked.current === listFolder) return;
    listsAsked.current = listFolder;
    listsFailed.current = false;
    const reqFolder = listFolder;
    const seq = ++listsSeqRef.current;
    const q = reqFolder ? `?folder=${encodeURIComponent(reqFolder)}` : "";
    get<unknown>(`/build/start/slash${q}`)
      .then((r) => {
        if (!mountedRef.current) return;
        if (seq !== listsSeqRef.current || listFolderRef.current !== reqFolder) {
          if (listsAsked.current === reqFolder) listsAsked.current = null;
          return;
        }
        const o = r && typeof r === "object" ? (r as { note?: unknown; commands_note?: unknown }) : {};
        const note = [o.note, o.commands_note].filter((x): x is string => typeof x === "string" && !!x).join(" ");
        listsFailed.current = false;
        setStartLists({ folder: reqFolder, skills: decodeSkills(r, "folder"), custom: decodeCommands(r), note });
      })
      // An older Iron Jarvis (no such route) or one that is away: your own
      // skills still list, and a reconnect retries when it failed.
      .catch(() => {
        if (!mountedRef.current) return;
        if (seq !== listsSeqRef.current || listFolderRef.current !== reqFolder) {
          if (listsAsked.current === reqFolder) listsAsked.current = null;
          return;
        }
        listsFailed.current = true;
        setStartLists((cur) =>
          cur && cur.folder === reqFolder ? cur : { folder: reqFolder, skills: [], custom: [], note: "" },
        );
      });
  }, [wantsLists, listFolder, slashRetry]);
  const lists = startLists && startLists.folder === listFolder ? startLists : null;
  // Claude Code recognizes its custom commands only at the START of a
  // message, so they are offered only for a "/word" there.
  const atStart = !!slashToken && !text.slice(0, slashToken.start).trim();
  const slashList: SlashRow[] = slashToken
    ? slashRows(slashToken.query, [], lists?.skills ?? null, yourSkills, null, atStart ? (lists?.custom ?? null) : null)
    : [];
  const slashLoading = yourSkills === null || lists === null;
  const folderFiles = useProjectFilesState(!!atToken, folder || null);
  const atList = atToken
    ? atMenuRows(folderFiles.listing, atToken.query, atFiles.map((f) => f.path), undefined, { includeFolders: true })
    : { rows: [] as AtFile[], more: 0 };
  const atLoading = !!atToken && !!folder && folderFiles.listing === null && !folderFiles.failed;
  const menuListId = slashToken ? `${menuIdBase}-slash` : atToken ? `${menuIdBase}-at` : undefined;
  const menuRowCount = slashToken ? slashList.length : atToken ? atList.rows.length : 0;
  const activeRow = Math.min(menuActive, Math.max(menuRowCount - 1, 0));
  // After "/name " — what Send will run, said above the box (the session's
  // own line), from the same lists the new session reads it with.
  const invoking =
    !slashToken && !atToken && leading?.hasSpace
      ? resolveTyped(text, [], lists?.skills ?? null, yourSkills, lists?.custom ?? null)
      : null;
  const menuWord = slashToken ? `/${slashToken.query}` : atToken ? `@${atToken.query}` : "";
  useEffect(() => {
    setMenuActive(0);
  }, [menuWord]);

  function pickAt(f: AtFile) {
    const tok = tokenAt(text, caret, "@");
    if (!tok) return;
    setAtDismissed(false);
    const nextText = spliceToken(text, tok);
    setText(nextText);
    setCaret(tok.start);
    requestAnimationFrame(() => {
      const el = boxRef.current;
      if (el) {
        el.focus();
        el.selectionStart = el.selectionEnd = tok.start;
      }
    });
    const expanded = expandAtPick(f, folderFiles.listing, []);
    const fresh = expanded.filter((item) => !atFilesRef.current.some((x) => x.path === item.path));
    if (!fresh.length) return;
    const room = READ_PER_MESSAGE - (att.held() + atFilesRef.current.length);
    if (room <= 0) {
      setProblem(READ_LIMIT_WORDS);
      return;
    }
    const toAdd = fresh.slice(0, room);
    if (fresh.length > room) setProblem(READ_LIMIT_WORDS);
    setAtFiles((cur) => [...cur, ...toAdd]);
  }

  /** A row picked: "/name " goes to the START of the box (the words already
   *  written follow it), the one place the new session runs a typed
   *  "/name words"; the caret waits after it for the words. */
  function pickSlash(row: SlashRow) {
    const tok = slashTokenAt(text, caret);
    if (!tok || row.kind === "command") return;
    const name = row.kind === "custom" ? row.command.name : (row.skill.invoke ?? row.skill.name);
    const rest = `${text.slice(0, tok.start)} ${text.slice(tok.end)}`.replace(/\s+/g, " ").trim();
    const next = `/${name} ${rest}`;
    const at = name.length + 2;
    setText(next);
    setCaret(at);
    setSlashDismissed(false);
    // The key's own select event can still report the caret where it was
    // (inside the old "/word"), so the caret is set again once it has moved.
    requestAnimationFrame(() => {
      const el = boxRef.current;
      if (el) {
        el.focus();
        el.selectionStart = el.selectionEnd = at;
      }
      setCaret(at);
    });
  }

  /** The menu's keys, asked before the box's own: ↑↓ move, Enter or Tab
   *  picks (Enter waits while a list is still read), Escape closes the menu
   *  without touching the words. True when the key was handled. */
  function onMenuKey(e: React.KeyboardEvent<HTMLTextAreaElement>): boolean {
    if (!slashToken && !atToken) return false;
    if (e.key === "Escape") {
      e.preventDefault();
      if (slashToken) setSlashDismissed(true);
      else setAtDismissed(true);
      return true;
    }
    const n = menuRowCount;
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && n > 0) {
      e.preventDefault();
      setMenuActive((activeRow + (e.key === "ArrowDown" ? 1 : n - 1)) % n);
      return true;
    }
    if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
      if (n > 0) {
        e.preventDefault();
        if (slashToken) pickSlash(slashList[activeRow]);
        else pickAt(atList.rows[activeRow]);
        return true;
      }
      if (e.key === "Enter" && (slashToken ? slashLoading : atLoading)) {
        e.preventDefault();
        return true;
      }
    }
    return false;
  }

  const folderProblem = problem && isFolderProblem(problem) ? problem : null;
  const otherProblem = problem && !folderProblem ? problem : null;
  const ready = !busy && (!!text.trim() || att.files.length > 0 || atFiles.length > 0);
  const noFolderTitle = workRoot
    ? `No folder: the session keeps its files in a new folder in ${workRoot}, made with your first message.`
    : "No folder: the session keeps its files in a new folder, made with your first message.";

  return (
    <div data-testid="harness-new-composer" className={`flex h-full min-h-[240px] flex-col justify-center px-1 ${HARNESS_COLUMN}`}>
      <p className="mb-3 text-center text-[14px] font-medium text-zinc-200">What should we build?</p>
      <div data-dock-composer="" className={`flex ${PANE_COMPOSER_CARD}`}>
        {/* The "/" & "@" menus — above the box, never over it (the session's own). */}
        {slashToken ? (
          <SlashMenu
            listId={menuListId ?? ""}
            rows={slashList}
            active={activeRow}
            loading={slashLoading}
            note={lists?.note ?? ""}
            onPick={pickSlash}
            onHover={setMenuActive}
          />
        ) : atToken ? (
          <AtMenu
            listId={menuListId ?? ""}
            rows={atList.rows}
            more={atList.more}
            active={activeRow}
            loading={atLoading}
            failed={folderFiles.failed}
            onPick={pickAt}
            onHover={setMenuActive}
          />
        ) : invoking ? (
          <SlashInvoking target={invoking} />
        ) : null}
        <PickedChips
          skill={null}
          files={atFiles}
          onRemoveSkill={() => {}}
          onRemoveFile={(i) => setAtFiles((cur) => cur.filter((_, k) => k !== i))}
        />
        <AttachmentChips files={att.files} uploading={att.uploading} onRemove={att.remove} />
        {att.problem ? (
          <p role="alert" className="px-3 pt-1 text-[12px] text-tone-warn">
            {att.problem}
          </p>
        ) : null}
        {otherProblem ? (
          <p data-testid="harness-new-problem" role="alert" className="px-3 pt-2 text-[12px] text-tone-danger">
            {otherProblem}
          </p>
        ) : null}
        <textarea
          ref={boxRef}
          aria-label="Message"
          data-testid="harness-new-box"
          placeholder={folder ? `Build in ${folder}…` : "Ask for anything to build or change…"}
          value={text}
          rows={2}
          disabled={busy}
          aria-controls={menuListId}
          aria-activedescendant={menuListId && menuRowCount > 0 ? `${menuListId}-row-${activeRow}` : undefined}
          onChange={(e) => {
            setText(e.target.value);
            setCaret(e.target.selectionStart ?? e.target.value.length);
            setSlashDismissed(false);
            setAtDismissed(false);
          }}
          onSelect={(e) => setCaret(e.currentTarget.selectionStart ?? 0)}
          onPaste={(e) => {
            const pasted = pastedFiles(e.clipboardData);
            if (!pasted.length) return;
            e.preventDefault();
            void att.add(pasted, { pasted: true });
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (onMenuKey(e)) return;
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void send();
            }
          }}
          className={HARNESS_COMPOSER_BOX}
        />
        {/* v1.437.0: the session composer's own row (HarnessSession's
            `harness-composer-toolbar`): one fit group in HARNESS_FIT_ORDER —
            `data-fit-row` keeps it one line while it fits, a step per
            `data-fit-<step>`, the right group shrinking through the model's
            name; none (a phone, a box too narrow) wraps as before. */}
        <div
          ref={fitRef}
          data-testid="harness-new-toolbar"
          className="group/fit flex min-w-0 flex-wrap items-center gap-1 px-2 pb-2 data-[fit-row]:flex-nowrap"
        >
          <AttachButton onPick={(files) => void att.add(files)} disabled={busy} />
          <PermissionChip
            id="harness-new-posture"
            value={posture ?? START_DEFAULT_POSTURE}
            onChange={(m) => {
              postureTouchedRef.current = true;
              setPosture(m);
            }}
            disabled={busy}
            iconOnlyOnPhone
            iconOnly={fitOn("ask")}
            // Plan lives in the permission chip, as in the session.
            planMode={plan}
            onPlanChange={(on) => setPlan(on)}
          />
          {/* Try the first message on up to three models, each on its own
              branch — or, where it cannot be used yet, the reason why. */}
          <TryOnControl
            models={catalog.models}
            localOnly={localOnly}
            picks={tryOn}
            onChange={setTryOn}
            disabled={busy}
            iconOnly={fitOn("tryon")}
            teamSet={teamSet}
            unavailable={tryOnState.why}
            tools={councilToolRows}
            onOpen={loadCouncilTools}
            // Next leaps 23-d: a folder that is not a repository gets the
            // council on plain copies, said above the list, with the offer to
            // make it a repository first (v1.455.0's press).
            note={tryOnState.plain ? TRY_ON_NOT_A_REPO : ""}
            fix={
              // Review: never on a network share — the daemon refuses to set
              // one up by its spelling, so the press would be dead there —
              // and never without Git (nothing could make the repository).
              tryOnState.plain && git?.git && !folderOnShare(folder ?? "")
                ? { label: TRY_ON_SET_UP, busy: setUpBusy, onPress: () => void setUpForTryOn() }
                : undefined
            }
            fixNote={setUpNote}
          />
          {/* The new session's team, before the session exists: untouched,
              the folder's saved team (the create applies it by itself). */}
          <TeamControl
            threadId=""
            folder={folder ?? ""}
            noFolder={!folder}
            team={null}
            teamSetup={null}
            leadWords={trigger.text}
            models={catalog.models}
            localOnly={localOnly}
            disabled={busy}
            onView={() => {}}
            draft={{
              team,
              onChange: setTeam,
              known: teamMembers,
              onKnown: (name, facts) => setTeamMembers((k) => ({ ...k, [name]: facts })),
            }}
          />
          <div
            data-testid="harness-new-actions"
            className="ml-auto flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1 group-data-[fit-row]/fit:flex-nowrap group-data-[fit-row]/fit:justify-start group-data-[fit-row]/fit:pl-3"
          >
            {levels.length > 0 ? (
              <ReasoningChip
                levels={levels}
                value={reasoning}
                def={reasoningDef}
                short={fitOn("short")}
                disabled={busy}
                onChange={(level) => setEffort(level)}
              />
            ) : null}
            {/* The model menu WITH the accounts (the session's own). */}
            <div data-testid="harness-new-model" data-choice={pick} data-account={account || undefined} className="flex min-w-0">
              <ModelMenu
                open={menuOpen}
                onOpenChange={setMenuOpen}
                choice={pick}
                models={menuModels}
                trigger={trigger}
                onPick={(v, acct) => {
                  pickTouchedRef.current = true;
                  setPick(v);
                  setAccount(v ? (acct ?? "") : "");
                }}
                disabled={busy}
                disabledTitle="Starting the session…"
                localOnlyLine={localOnly ? START_LOCAL_ONLY_MENU_LINE : null}
                companies={companies}
                recordFolder={folder}
              />
            </div>
            {/* Remote: asks for your OK also go to your phone (lib/remoteAsks). */}
            <RemoteChip testId="harness-new-remote" />
            <button
              type="button"
              data-testid="harness-new-send"
              aria-label="Send"
              title="Start the session and send"
              disabled={!ready}
              onClick={() => void send()}
              className={paneSendClass(ready)}
            >
              {busy ? <Loader2 size={15} className="animate-spin" /> : <ArrowUp size={15} strokeWidth={2.4} />}
            </button>
          </div>
        </div>
      </div>
      <div data-testid="harness-new-chips" className="flex min-w-0 flex-wrap items-start gap-1 px-2 pt-1.5">
        <FolderChip
          folder={folder}
          onPick={(p) => {
            setProblem(null);
            setFolder(p);
          }}
          onClear={folder ? () => setFolder(null) : undefined}
          problem={folderProblem}
          disabled={busy}
          startAt={pickFrom}
          noFolderTitle={noFolderTitle}
          testId="harness-new-folder"
        />
        <button
          type="button"
          data-testid="harness-new-local-only"
          aria-pressed={localOnly}
          disabled={busy}
          onClick={toggleLocalOnly}
          title={
            localOnly
              ? "Local only is on: nothing in this session goes to a cloud model without your OK"
              : "Keep this session on this PC: nothing goes to a cloud model without your OK"
          }
          className={`${CHIP} ${localOnly ? "font-medium text-tone-success shadow-[0_0_0_1px_rgb(var(--tone-success)/0.45),0_0_12px_rgb(var(--tone-success)/0.25)]" : ""}`}
        >
          <House size={13} aria-hidden />
          Local only
        </button>
        {/* 29-b (R4.33): the session's sealed room, from its start (only
            where it can have its own copy of the folder). */}
        {canBranch ? (
          <button
            type="button"
            data-testid="harness-new-sealed"
            aria-pressed={sealed}
            disabled={busy}
            onClick={() => setSealed((v) => !v)}
            title={SEALED_START_TITLE}
            className={`${CHIP} ${sealed ? "font-medium text-tone-success shadow-[0_0_0_1px_rgb(var(--tone-success)/0.45)]" : ""}`}
          >
            <Lock size={13} aria-hidden />
            {ROOM_NAME}
          </button>
        ) : null}
        {canBranch ? (
          <label
            data-testid="harness-new-branch"
            className={`group flex w-full min-w-0 cursor-pointer items-start gap-2 rounded-2xl border px-3 py-1.5 text-[12px] transition-colors focus-within:ring-1 focus-within:ring-accent/60 ${
              onBranch || sealed
                ? "border-accent/40 bg-accent/[0.1] text-zinc-100"
                : "border-white/[0.08] bg-white/[0.03] text-zinc-300 hover:bg-white/[0.06]"
            } ${busy || sealed ? "opacity-75" : ""}`}
          >
            <input
              type="checkbox"
              data-testid="harness-new-branch-switch"
              checked={onBranch || sealed}
              disabled={busy || sealed}
              onChange={(e) => setOnBranch(e.target.checked)}
              className="sr-only"
            />
            <GitBranch
              size={13}
              aria-hidden
              className={`mt-0.5 shrink-0 ${onBranch || sealed ? "text-accent-soft" : "text-zinc-500"}`}
            />
            <span className="min-w-0">
              {BRANCH_SWITCH_LABEL}
              <span className="block text-[11px] text-zinc-500">{branchSwitchWords(onBranch, git?.branch ?? "")}</span>
            </span>
          </label>
        ) : gitNote ? (
          <span data-testid="harness-new-folder-note" className="self-center px-1 text-[11px] text-zinc-500">
            {gitNote}
          </span>
        ) : null}
        {roomAsk && sealed ? (
          <div data-testid="harness-new-sealed-ask" className="w-full px-1">
            <SealedRoomCard ask={roomAsk} forSession onAnswered={() => onRoomAnswered?.()} />
          </div>
        ) : null}
        {/* v1.437.0: what turning Local only on left out, in words. */}
        {localNote ? (
          <span data-testid="harness-new-local-note" role="status" className="w-full px-2 text-[11px] text-zinc-500">
            {localNote}
          </span>
        ) : null}
        {/* v1.426.0 (E5): this folder's defaults for new sessions, in words,
            and the press that makes the chips above them. */}
        {folder && (defaultsWords || offerSave || defaultsNote) ? (
          <span data-testid="harness-new-folder-defaults" className="flex w-full min-w-0 flex-wrap items-center gap-x-2 px-2 text-[11px] text-zinc-500">
            {defaultsWords ? (
              <span data-testid="harness-new-folder-defaults-words">
                {usingDefaultsLine(folderBaseName(folder), defaultsWords)}
                {defaultLeaves
                  ? ` ${modelName(shownDefaults?.provider ?? "", shownDefaults?.model ?? "")} leaves this PC, so it is not used while Local only is on.`
                  : defaultPick && !defaultPickUsable
                    ? ` ${modelName(shownDefaults?.provider ?? "", shownDefaults?.model ?? "")} cannot answer right now, so the default model does.`
                    : ""}
              </span>
            ) : null}
            {offerSave ? (
              <button
                type="button"
                data-testid="harness-new-save-defaults"
                disabled={busy}
                onClick={() => void saveDefaults()}
                className="rounded-md px-1 text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
              >
                {SAVE_DEFAULTS_LABEL}
              </button>
            ) : null}
            {defaultsNote ? (
              <span role="alert" className="text-tone-danger">
                {defaultsNote}
              </span>
            ) : null}
          </span>
        ) : null}
      </div>
      {/* Next leaps 04-a (build-out plan R2.1): what was done in this folder
          last time, with Continue (the session starts with one fixed
          sentence; its turn is told the folder's earlier work through the
          work block; a folder inside a project gets no card, `chatCode`,
          because the session's turns are told the project's own recent
          activity instead). Steps aside while the box holds words or files,
          a file still going up included (a Continue held for an upload
          would go WITH that file). */}
      <div data-testid="harness-new-pick-up" className="px-2 pt-1.5 empty:hidden">
        <PickUpCard
          folder={folder}
          local={localOnly}
          chatCode
          hidden={!!text.trim() || att.files.length > 0 || att.uploading}
          disabled={busy}
          onContinue={(card) => send(CONTINUE_SENTENCE, continuedTitle(card))}
        />
      </div>
      {/* v1.445.0 (ease-of-use review, item 11): the two Code views point at
          each other — here Jarvis writes the code; Build › Code runs the
          user's own Claude Code or Codex. */}
      <p data-testid="harness-to-build-code" className="mt-2 px-2 text-[11px] text-zinc-500">
        {TO_BUILD_CODE_LEAD}{" "}
        <Link
          href={buildCodeHref()}
          className="rounded-sm text-zinc-400 underline decoration-white/20 underline-offset-2 transition-colors hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          {BUILD_CODE_PLACE}
        </Link>
        .
      </p>
    </div>
  );
}

export default HarnessStartComposer;
