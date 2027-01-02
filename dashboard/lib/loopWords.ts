/**
 * BACKGROUND TASKS IN THE USER'S WORDS (v1.355.0, product-readiness G32).
 *
 * The daemon keys every background loop (and every boot step) by an engine
 * name in `loop_health` (daemon/app.py `_tick`): `slack_socket`, `fleet`,
 * `rehydrate_goals`. The bell, Everything › Status and the home line used to
 * print that name ("Background task slack_socket has been failing for 12
 * min") and link to the chat home. This file is the ONE place that says, for
 * each name:
 *
 *   - `label`   what the task does for the user ("Slack messages");
 *   - `problem` the failure as one plain sentence, no full stop ("Slack
 *               messages aren't arriving");
 *   - `href`    where its fix lives (the channels page for Slack, the phone
 *               and the calendar; Fleet for model servers; Connections for the
 *               account switcher; Schedules; the team view for queued jobs;
 *               Creative for media; Everything › Status when there is no
 *               better door);
 *   - `still`   what keeps working while it is down, as a sentence, or ""
 *               when the app cannot vouch for it (a model-server or account
 *               problem can stop chat itself, so those say nothing).
 *
 * An unknown name reads "A background task isn't working" and opens Status;
 * the engine name is never shown (callers keep it in a hover title).
 * tests/test_background_names_v13550.py reads daemon/app.py and fails when a
 * loop or boot step the daemon can report has no row here (or a row names a
 * loop that no longer exists): a new loop ships with its words.
 *
 * Dependency-free apart from lib/mission (runtime-free: one type-only import): the bell is on
 * every page and ~71 test files mock lib/api wholesale.
 */

import { agentsPath } from "./mission";
// v1.406.0 review: the coding sessions' loops open the chat page's Code view
// (where the sessions, Tonight and Last night live now), never Build.
import { CODE_VIEW_HREF } from "./chatSurface";
// v1.422.0: Build › Code's own carry-on loop opens Build › Code.
import { buildCodeHref } from "./buildAppLinks";

/** Everything › Status: the page that lists every failing task by name. */
export const STATUS_HREF = "/everything#status";

/** What keeps working while a background task is down (the usual case). */
export const CHAT_STILL_WORKS = "Chat keeps working.";

/** The question the home line's "Ask Jarvis" puts in the composer. It arms
 *  the health readers (app_health, run_doctor, pack_status — the failure
 *  vocabulary in tools/autoselect), so the answer reads the app's own health
 *  instead of guessing. Prefilled, never sent (the consent rule). */
export const HEALTH_QUESTION = "Why is a background task failing?";

export interface LoopWords {
  label: string;
  problem: string;
  href: string;
  still: string;
}

interface Row {
  label: string;
  problem: string;
  href: string;
  /** Absent = CHAT_STILL_WORKS; "" = say nothing. */
  still?: string;
}

const TEAM = agentsPath({ kind: "team" });

const ROWS: Readonly<Record<string, Row>> = {
  // Loops that run all the time.
  slack_socket: {
    label: "Slack messages",
    problem: "Slack messages aren't arriving",
    href: "/channels",
    still: "Chat and your other channels keep working.",
  },
  inbound: { label: "Phone messages", problem: "Phone messages aren't arriving", href: "/channels" },
  calendar: { label: "Calendar", problem: "Your calendar isn't updating", href: "/channels" },
  scheduler: { label: "Schedules", problem: "Schedules aren't starting", href: "/schedules" },
  fleet: {
    label: "Model servers",
    problem: "Your model servers can't be checked",
    href: "/fleet",
    still: "",
  },
  iron_proxy: {
    label: "Account switcher",
    problem: "The account switcher isn't answering",
    href: "/connections",
    still: "",
  },
  build_accounts: {
    label: "Resume when ready",
    problem: "Coding sessions waiting for an account to reset aren't being checked",
    href: CODE_VIEW_HREF,
  },
  // v1.439.0: the accounts a reply runs on have their usage re-read from
  // their own CLI every few minutes.
  account_usage: {
    label: "Account usage",
    problem: "The usage left on the accounts in use isn't being checked",
    href: "/connections",
  },
  // v1.391.0 (long jobs, Phase 2): the boot's pass that carries on a coding
  // session's reply a restart cut off while it worked.
  build_resume: {
    label: "Carry on after a restart",
    problem: "Coding sessions cut off by a restart weren't carried on",
    href: CODE_VIEW_HREF,
  },
  // v1.422.0 (Wave 2, B3 + B5): Build › Code carrying on by itself — a reply
  // a restart cut off (once, through the tool's own resume) and a reply
  // waiting for its account's limit to reset (or moving within the group).
  build_app_carry: {
    label: "Carry on by itself (Build › Code)",
    problem: "Build › Code sessions cut off by a restart or an account's limit aren't being carried on",
    href: buildCodeHref(),
  },
  // v1.398.0 (night shift N1): the loop that starts the Tonight list's
  // coding tasks inside the night window and settles them when they end.
  night_shift: {
    label: "Night shift",
    problem: "Tonight's coding tasks aren't being started or checked",
    href: CODE_VIEW_HREF,
  },
  // v1.406.0 part 3: the loop that watches a coding session's pull request
  // and fixes a failing check (reviewed before it is pushed).
  ci_watch: {
    label: "Pull request checks",
    problem: "Your pull requests' checks aren't being watched",
    href: CODE_VIEW_HREF,
  },
  // v1.492.0: the loop that writes a short recap of a chat or coding session
  // once it has gone quiet.
  work_recaps: {
    label: "Work recaps",
    problem: "Recaps of your finished work aren't being written",
    href: "/memory",
  },
  // Next leaps 04-d: counts each client's work by month and by year for its
  // page (no model; paused while a reply is written).
  rollups: {
    label: "Months and years on client pages",
    problem: "Client pages' months and years aren't being counted",
    href: "/clients",
    still: "Each client's page still counts them when you open it.",
  },
  // 17-a: the night review — inside the night window, while Iron Jarvis is
  // idle, it looks at yesterday's work and leaves suggestions in Improvements.
  night_review: {
    label: "Night review",
    problem: "Last night's review of what went wrong isn't running",
    href: "/improvements",
  },
  // 18-a: once a day, the results of the changes you accepted are counted
  // from the records (no model) and shown on Improvements. The pass fails
  // its health row when ONE kind or one change could not be read, while
  // the rest are counted: "Some", never a row that says none are.
  change_results: {
    label: "Results of changes you accepted",
    problem: "Some results of changes you accepted aren't being counted",
    href: "/improvements",
  },
  // Next leaps 16-a: search by meaning's paced pass (looks for search models
  // while the offer is unanswered; reads memory again with a new one).
  meaning_search: {
    label: "Search by meaning",
    problem: "Search by meaning isn't reading your memory again with its search model",
    href: "/settings?focus=meaning_search",
  },
  // The intelligence plan, release 9: your own models tried while the PC is idle.
  model_trials: {
    label: "Trying your own models",
    problem: "Your own models aren't being tried while the PC is idle",
    href: "/fleet",
  },
  // v1.499.0: the pass that notices names in your folder names that may be clients.
  work_clients: {
    label: "Clients in your folders",
    problem: "Names in your folders aren't being looked at for clients",
    href: "/clients",
  },
  // Next leaps 03-a: the pass that leaves suggestions from your own record.
  work_notices: {
    label: "Suggestions about your work",
    problem: "Your work isn't being looked at for suggestions",
    href: "/improvements",
  },
  // Next leaps 03-c: the mail and the calendar, each read only while its
  // switch is on; a row of its own when it can't be read, opening the page
  // that fixes it (mailboxes: Channels; the calendar link: Rules).
  notice_mail: {
    label: "Suggestions from your mail",
    problem: "Your mail can't be read for suggestions",
    href: "/channels",
  },
  notice_calendar: {
    label: "Suggestions from your calendar",
    problem: "Your calendar can't be read for suggestions",
    // The calendar link is set and removed on Rules, not Channels.
    href: "/reflex",
  },
  dispatcher: { label: "Queued tasks", problem: "Queued tasks aren't starting", href: TEAM },
  autonomy: { label: "Autonomy", problem: "Work Jarvis plans on its own isn't being checked", href: "/autonomy" },
  sentinels: { label: "Watchers", problem: "Your watchers aren't checking", href: "/sentinels" },
  lesson_compaction: { label: "Lessons", problem: "Your lessons aren't being tidied", href: "/lessons" },
  skill_curator: { label: "Skills", problem: "Your skills aren't being tidied", href: "/skills" },
  auto_backup: { label: "Backups", problem: "Backups aren't being made", href: STATUS_HREF },
  backup_mirror: {
    label: "Backup copy",
    problem: "The backup copy to your other drive failed",
    href: STATUS_HREF,
  },
  fts_backfill: { label: "Chat search", problem: "Older chats aren't searchable yet", href: STATUS_HREF },
  // v1.433.0 (L2): the 30-second pass that keeps each Build terminal's
  // history on disk, so a restart brings it back.
  terminal_snapshot: {
    label: "Saving your terminals' history for after a restart",
    problem: "Your terminals' history isn't being saved for after a restart",
    href: "/terminals",
    still: "Your terminals keep working; only their history after a restart is at risk.",
  },
  // Steps that run once when Iron Jarvis starts.
  requeue_assignments: {
    label: "Queued tasks",
    problem: "Queued tasks weren't picked back up after the restart",
    href: TEAM,
  },
  reconcile_media_jobs: {
    label: "Pictures and media",
    problem: "Media you asked for wasn't checked after the restart",
    href: "/creative",
  },
  // Idea 33-a: a recording being turned into text when Iron Jarvis stopped.
  reconcile_recordings: {
    label: "Recordings",
    problem: "A recording you handed in wasn't started again after the restart",
    href: "/chat",
  },
  warm_opencode: {
    label: "OpenCode models",
    problem: "OpenCode's models weren't loaded",
    href: "/connections",
    still: "",
  },
  probe_cli_logins: {
    label: "Sign-in check",
    problem: "Your sign-ins weren't checked when Iron Jarvis started",
    href: "/connections",
    still: "",
  },
  reconcile_tool_calls: {
    label: "Cut-off steps",
    problem: "Steps the restart cut off weren't tidied up",
    href: STATUS_HREF,
  },
  reconcile_chat_turns: {
    label: "Cut-off replies",
    problem: "Replies the restart cut off weren't tidied up",
    href: STATUS_HREF,
  },
  // v1.529.0 (owner decision 4): the model calls a cut-off reply had made.
  settle_open_model_calls: {
    label: "Cut-off replies' usage",
    problem: "The usage of replies the restart cut off wasn't counted",
    href: "/usage",
  },
  // v1.532.0 (fourth review D1): keys in titles saved by older versions are
  // masked once at start (workmap/masked_once.py).
  mask_stored_work: {
    label: "Hidden keys in saved titles",
    problem: "Keys in titles saved by an older version weren't hidden yet",
    href: "/memory",
  },
  // Next leaps 41-a (D-41.1): the switches of computers paired before them
  // are settled once at start (peers/store.settle_older).
  settle_paired_computers: {
    label: "Your other computers",
    problem: "What computers paired before this version may do wasn't settled yet",
    href: "/settings?section=connections-computers",
  },
  // Next leaps 11-a: the door a paired phone opens Iron Jarvis through
  // (phone/door.py), running only while "Let a paired phone reach this PC"
  // is on.
  phone_door: {
    label: "Your phone",
    problem: "Your phone can't reach Iron Jarvis",
    href: "/settings?section=connections-phone",
  },
  // v1.538.0 (fourth review group 29): the program Claude desktop, Claude
  // Code and Codex start to reach Iron Jarvis is put in place at start.
  refresh_bridge: {
    label: "Connected apps",
    problem: "The program your connected apps use to reach Iron Jarvis wasn't updated",
    href: "/chat",
  },
  reconcile_sessions: {
    label: "Cut-off tasks",
    problem: "Tasks the restart cut off weren't tidied up",
    href: "/sessions",
  },
  notify_interrupted_comm: {
    label: "Phone messages",
    problem: "Your phone wasn't told about a task the restart cut off",
    href: "/channels",
  },
  rehydrate_goals: { label: "Goals", problem: "Your goals weren't loaded", href: "/autonomy" },
  rehydrate_reviews: { label: "Reviews", problem: "Reviews waiting for you weren't loaded", href: "/kanban" },
  revalidate_active_project: {
    label: "Active project",
    problem: "Your active project wasn't checked",
    href: "/projects",
  },
  reconcile_workflow_runs: {
    label: "Workflows",
    problem: "Workflow runs the restart cut off weren't tidied up",
    href: "/workflows",
  },
  prune_workflow_runs: { label: "Workflows", problem: "Old workflow runs weren't cleared", href: "/workflows" },
  // Idea 09 (09-c): the keeper that carries on a workflow waiting until something.
  wait_until: {
    label: "Workflows",
    problem: "Workflows that wait aren't being carried on",
    href: "/workflows",
  },
  // Idea 08 (08-c): the waker that reads a watched web page and starts a
  // goal's held try.
  goal_wake: {
    label: "Goals",
    problem: "Goals that watch a web page aren't being woken",
    href: "/autonomy",
  },
  // Next leaps 20-a (D-20.1): the things you asked for that Iron Jarvis can't
  // do yet are removed after 90 days, at start-up and once a day.
  prune_capability_misses: {
    label: "Things you asked for",
    problem: "Things you asked for weren't cleared after 90 days",
    href: "/improvements",
  },
  reconcile_proposals: {
    label: "Autonomy",
    problem: "Plans the restart cut off weren't tidied up",
    href: "/autonomy",
  },
  rehydrate_webhooks: { label: "Webhooks", problem: "Your webhooks weren't turned back on", href: "/webhooks" },
  rehydrate_terminals: {
    label: "Build terminals",
    problem: "Your Build terminals weren't brought back",
    href: "/terminals",
  },
  seed_starter_templates: {
    label: "Starter templates",
    problem: "The starter templates weren't added",
    href: "/templates",
  },
  // v1.806.0: local custom script tools discovered on start-up.
  custom_script_tools: {
    label: "Custom script tools",
    problem: "Your custom script tools weren't loaded",
    href: "/plugins",
  },
  // v1.837.0: idle memory trimming while Iron Jarvis is quiet.
  idle_memory_trim: {
    label: "Idle memory cleanup",
    problem: "Idle memory cleanup isn't running",
    href: STATUS_HREF,
  },
};

const UNKNOWN: Row = { label: "A background task", problem: "A background task isn't working", href: STATUS_HREF };

/** Each known task's name in the user's words. */
export const LOOP_LABELS: Readonly<Record<string, string>> = Object.fromEntries(
  Object.entries(ROWS).map(([k, r]) => [k, r.label]),
);

/** Where each known task's fix lives. */
export const LOOP_HREF: Readonly<Record<string, string>> = Object.fromEntries(
  Object.entries(ROWS).map(([k, r]) => [k, r.href]),
);

/** The words for one loop_health key. Never throws, never returns the key. */
export function loopWords(name: unknown): LoopWords {
  const key = typeof name === "string" ? name.trim() : "";
  const row = (key && Object.prototype.hasOwnProperty.call(ROWS, key) ? ROWS[key] : undefined) ?? UNKNOWN;
  return {
    label: row.label,
    problem: row.problem,
    href: row.href,
    still: row.still ?? CHAT_STILL_WORKS,
  };
}

/** "<problem>. <still>" — one line for a row's body or a note. */
export function loopSentence(name: unknown): string {
  const w = loopWords(name);
  return w.still ? `${w.problem}. ${w.still}` : `${w.problem}.`;
}
