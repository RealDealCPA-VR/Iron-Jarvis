/**
 * v1.314.0 (UX wave 2, approval-card-tool-ids): what a tool DOES, in the few
 * plain words a busy person can decide on — "save a file", not `write_file`.
 *
 * Used where the app asks for consent (the mid-turn approval card), so the
 * words must stay TRUE to the tool: each entry describes only what that tool
 * id does. An id this map does not know returns null and the caller falls
 * back to the exact id — never an invented description. The exact id always
 * stays on the card too (a <code> chip, the aria-label): it is the record of
 * what will run, and what a "this conversation" grant is keyed on.
 *
 * Phrases complete "The assistant wants to … — your call."
 *
 * Readiness 12A (G24): a built-in this table does not list reads in the
 * generated words of every registered built-in (lib/builtinToolWords, from
 * agents/mission.card_words — no imports, so this file stays dependency-free).
 */

import { BUILTIN_CARD_WORDS } from "@/lib/builtinToolWords";

const WORDS: Record<string, string> = {
  write_file: "save a file",
  edit_file: "change a file",
  // rename_file renames OR moves one file (tools/builtins.py: a `new_path`
  // that is a path puts it in another folder) — the consent lead must stay
  // true for a move too (v1.314.0 review).
  rename_file: "rename or move a file",
  // v1.444.0: a file the browser downloaded (tools/download_tools.py).
  download_manage: "rename, move or copy a file your browser downloaded",
  // Built-ins ONLY. An agent-authored custom tool (tools/dynamic.py — e.g. a
  // `rename_real_file` CommandTool) runs whatever argv template its author
  // wrote, so the app cannot vouch for it in its own words: it falls back to
  // "run <its id>" on purpose (v1.314.0 review).
  shell: "run a command",
  repl: "run some code",
  run_code: "run some code",
  // web_fetch fetches a page and hands its TEXT back (tools/webfetch.py) —
  // nothing opens on the user's screen, so "read", not "open".
  web_fetch: "read a web page",
  web_search: "search the web",
  // v1.357.0 (G84): one call to a web service the user saved in Settings ›
  // Connections (integrations/tools.RestCallTool); the card's own arguments
  // name the service, the method and the path. (REST_CALL_TOOL below.)
  rest_call: "call one of your saved web services",
  // v1.406.0 (Brain Profiles, brain/tools.py): a save the profile wants
  // asked, and every structural change to a note (agents/mission.ASK_WORDS).
  brain_save: "save a note to your memory base",
  brain_change: "change a note in your memory base",
  // Calm UI redesign S3: the chat's settings tools (settings/tools.py). Only
  // the two ask-tier ones ever reach a card; both change one setting, and
  // the card's own arguments name which one.
  config_change: "change a setting",
  config_change_protected: "change a protected setting",
  // Redesign S5: the user's records from chat (settings/records.py); each
  // has an Undo on the reply.
  schedule_update: "change a schedule",
  schedule_delete: "remove a schedule",
  workflow_update: "change a saved workflow",
  workflow_put_back: "put an earlier version of a workflow back",
  workflow_versions: "list a workflow's earlier versions",
  document_versions: "list a document's earlier versions",
  restore_document_version: "put an earlier version of a document back",
  workflow_delete: "remove a saved workflow",
  workflow_schedule: "put a saved workflow on a schedule",
  channel_toggle: "turn a channel's two-way messages on or off",
  channel_connect: "add a notification channel",
  app_connect: "connect an app",
  // v1.435.0 (chat-first plan Wave 3 group H, settings/records_apps).
  app_switch: "turn an app on or off",
  app_disconnect: "disconnect an app",
  app_import: "add an app from another program on this PC",
  channel_remove: "remove a notification destination",
  channel_alerts: "choose which alerts a destination gets",
  // AUDIT §6.3: the rest of the records, and "undo that".
  webhook_update: "change a webhook",
  webhook_delete: "remove a webhook",
  sentinel_update: "pause or resume a watcher",
  sentinel_delete: "remove a watcher",
  goal_update: "change a goal",
  goal_delete: "drop a goal",
  // Leap 08-a: a goal one of your agents keeps at until it is done.
  goal_start: "start a goal an agent keeps at until it is done",
  reflex_create: "add a rule that acts on its own",
  reflex_update: "change a rule that acts on its own",
  reflex_delete: "remove a rule that acts on its own",
  config_undo: "undo your last change",
  // v1.435.0 (Wave 3 group I): the change history's undo, and Local only for
  // a chat (its card shows when turning it OFF).
  change_undo: "undo what it changed",
  chat_local_only: "change Local only for this chat",
  // v1.438.0 (chat-first plan Wave 4 group B, settings/records_connections).
  model_server_add: "add a model server",
  model_server_default: "set the default model to one of a model server's",
  model_server_remove: "remove a model server",
  account_add: "add an account",
  memory_base_add: "add a memory base",
  // v1.448.0 (Wave A item 4, settings/records_tools).
  mcp_server_add: "add an extension",
  web_service_add: "save a web service",
  // v1.350.0: the daemon's own plan approval (agents/runtime.py
  // PLAN_APPROVAL_TOOL), not a registry tool: its arguments are the plan's
  // steps. No custom tool may take this name (tools/dynamic.py
  // RESERVED_TOOL_NAMES), so these words stay true.
  approve_plan: "follow this plan",
  // v1.358.0 (integrate, re-audit L7 + G41): the document writers and the
  // media maker read "run write_document" / "run generate_media" here while
  // the desktop toast already said these words. ONE table: desktop/main.js
  // TOOL_WORDS and fixtures/desktop-tool-words-v13580.json say the same, and
  // agents/mission.ASK_WORDS (the activity log + chat refusal footnote)
  // repeats them (tests/test_receipt_seams_v13520 pins it equal).
  write_document: "create a document",
  excel_edit: "edit a workbook",
  excel_live_edit: "change a workbook that is open in Excel",
  // Idea 32-a: a change to the document open in Word.
  word_live_edit: "change a document that is open in Word",
  // Idea 32-b: a change to the deck open in PowerPoint.
  slides_live_edit: "change a deck that is open in PowerPoint",
  // v1.564.0 (idea 31-a): the plan card's Confirm answers this ask.
  stack_apply: "save the documents sorted from a scan",
  files_move: "move several files at once",
  generate_media: "make an image, video or sound",
  // v1.364.0 (IJ harness Phase 1): the two that ask (a long-running program
  // and typing into it), and an app's resource read, which a local-only turn
  // cards. desktop/main.js TOOL_WORDS and agents/mission.ASK_WORDS say the
  // same (pinned equal).
  process_start: "start a program that keeps running",
  process_write: "type into a running program",
  mcp_read_resource: "read something from one of your apps",
  // v1.577.0: looks up more of an extension's tools for the reply.
  app_tools_find: "look up more of an app's tools",
  // v1.364.0 review: the IJ harness editors card under "Ask before file
  // edits" (chat_turn.STRICT_ASK_TOOLS), so the card says what they do.
  multi_edit: "change a file",
  apply_patch: "change files with a patch",
  notebook_edit: "change a notebook",
  // v1.367.0 (IJ harness Phase 4): a Build session's plan door — its
  // once-only card asks to start working on the plan it shows.
  exit_plan_mode: "start working on this plan",
  // v1.371.0: a screenshot of a local page other than the one the Browser
  // pane shows asks first (harness/page_shot).
  page_screenshot: "take a screenshot of a page on your computer or network",
  // v1.376.0 (IJ harness part 2, Phase 5): the agent's own browser
  // (harness/page_act). Opening a page that is not the Browser's asks; a
  // local-only session cards every open, click and typed entry.
  page_open: "open a page on your computer or network in its browser",
  page_click: "click on a page in its browser",
  page_type: "type into a page in its browser",
  page_read: "read the page in its browser",
  // v1.372.0 (IJ harness part 2, Phase 1): a Build session starts helper
  // agents (harness/helpers); both doors are ask-tier, so their card says
  // what starting one does.
  delegate: "hand part of the work to a helper agent",
  spawn_agent: "start a helper agent",
  // v1.435.0 (chat-first plan Wave 3 group G): projects and the user's own
  // agents from chat (settings/records_projects.py). desktop/main.js
  // TOOL_WORDS and agents/mission.ASK_WORDS say the same (pinned equal).
  project_create: "make a project",
  project_update: "change a project",
  project_archive: "archive or bring back a project",
  project_focus: "switch the focused project",
  agent_create: "make an agent",
  agent_update: "change an agent",
  agent_pause: "pause or resume an agent",
  agent_delete: "remove an agent",
  // v1.438.0 (chat-first plan Wave 4 group C): preferences, lessons and
  // personas from chat (settings/records_self.py). desktop/main.js
  // TOOL_WORDS and agents/mission.ASK_WORDS say the same (pinned equal).
  preference_edit: "change one of your kept preferences",
  preference_forget: "forget one of your kept preferences",
  // Next leaps 15-b: That's wrong from chat.
  memory_fix: "fix something memory gave a reply",
  lesson_add: "add a lesson to your preferences",
  persona_create: "make a chat persona",
  persona_update: "change a chat persona",
  persona_delete: "remove or reset a chat persona",
  // v1.499.0 (leap 3 Phase 3): your clients from chat
  // (settings/records_clients.py). agents/mission.ASK_WORDS says the same
  // (pinned equal).
  client_answer: "say whether a name is one of your clients",
  // v1.506.0 (north-star 6.2): answering one waiting suggestion from chat
  // (inbox/tools.py). agents/mission.ASK_WORDS says the same (pinned equal).
  suggestion_answer: "answer a suggestion on the Improvements page",
  // 17-b: the night review run now (improve/tools.py; mission.ASK_WORDS twin).
  night_review_run: "run the night review now",
  // Next leaps 41-a: a paired computer's switch, turned off from chat.
  peer_allow_off: "turn off something a paired computer may do here",
  // Next leaps 41-c: this chat sent to a paired computer.
  send_to_computer: "send this chat to another computer",
  // Next leaps 44-a: an app's "hand Jarvis tasks" switch, turned off from chat.
  app_tasks_off: "stop an app handing Jarvis tasks",
  // Next leaps 11-a: a paired phone, switched off from chat.
  phone_switch_off: "switch off a paired phone",
  phone_send: "send a file to your phone",
  // Next leaps 43-a: a model downloaded into a model server.
  model_download: "download a model into your model server",
  // Next leaps 43-b: a model removed from a model server.
  model_remove: "remove a model from your model server",
  // Next leaps 04-b: what a call of each may do. agents/mission.ASK_WORDS
  // says the same (pinned equal).
  open_item_close: "close an open item",
  open_item_reopen: "reopen an open item",
  client_update: "change one of your clients",
  client_preference_add: "keep a preference for one client",
  client_preference_change: "change a preference kept for one client",
  client_preference_forget: "forget a preference kept for one client",
  // v1.438.0 (chat-first plan Wave 4 group A): the night shift and a folder's
  // coding settings (settings/records_build.py). desktop/main.js TOOL_WORDS
  // and agents/mission.ASK_WORDS say the same (pinned equal).
  night_task_add: "queue a coding task for tonight",
  night_task_cancel: "cancel a task queued for tonight",
  night_task_move: "change the order of tonight's tasks",
  build_defaults_set: "set a folder's defaults for new coding sessions",
  build_defaults_clear: "clear a folder's defaults for new coding sessions",
  build_team_set: "set a folder's coding team",
  build_team_clear: "stop using a coding team in a folder",
  // 22-a (R1.9): Iron Jarvis's check after each Build › Code reply.
  build_checks_set: "turn tests after each Build › Code reply on or off in a folder",
  // 29-a (R3.9): a folder's sealed room for night tasks.
  night_room_set: "answer whether a folder's night tasks use the sealed room",
  coding_session_sealed: "turn the sealed room on or off for a coding session",
  // Next leaps 12-a: the phone's card before coding work starts.
  code_start: "ask on your phone before starting coding work in a folder",
  // Next leaps 12-b: what you started from the phone, and carrying it on.
  code_list: "list the coding work you started from your phone today",
  code_carry_on: "ask on your phone before carrying coding work on in the same session",
  // Next leaps 23-c: the council asked in chat (its card is the start card).
  council_start: "start the council on a coding task in a folder",
  // 25-c (R5.17): merge from chat (its card is the merge preview), and its Undo.
  night_land: "merge coding branches that passed into the branch each started from",
  night_land_undo: "undo a merge of coding branches",
  // 26-a (R2.16): "Stop telling me about comments here" from chat.
  pr_comments_quiet: "stop or start telling you about new review comments on a pull request",
  night_issues_set: "turn a folder's GitHub switches for tonight on or off (issues labelled jarvis, review comments answered overnight), or set an issue aside",
  // Next leaps 46-b (R3.31): the two presses on a task held for its account (Tonight, an agent's inbox), from chat.
  night_task_answer: "start a task that waits for its account anyway, or wait for that account's reset",
};

// The 15 built-in browser tools, by EXACT name (src/iron_jarvis/browser/
// tools.py). Never a `browser_` prefix: an agent may create a custom
// CommandTool under any name the built-ins do not already use
// (tools/dynamic.py), so `browser_backup` would be a command of its author's
// choosing — described as "act in a browser tab" on a consent card, that is
// a lie (v1.314.0 review). An unknown name falls back to "run <its id>".
//
// v1.352.0 (G22): exported, so the work line (lib/workTarget's `browser`
// kind) reads the SAME fourteen names the approval card does.
export const BROWSER_TOOLS: ReadonlySet<string> = new Set([
  "browser_get_status",
  "browser_list_tabs",
  "browser_get_active_tab",
  "browser_read_page",
  "browser_get_elements",
  "browser_screenshot",
  "browser_activate_tab",
  "browser_scroll",
  "browser_create_tab",
  "browser_close_tab",
  "browser_click",
  "browser_type",
  "browser_press_key",
  "browser_navigate",
  "browser_fill_form",
]);

/** v1.315.0: true only for the 15 BUILT-IN browser tools, by exact name —
 *  never a `browser_` prefix and never trimmed or case-folded (`Browser_click`
 *  is not one). The approval card offers "Allow for this tab" only for these:
 *  the daemon grants tabs to the real acting browser tools alone, so the
 *  button on any other tool would promise something that cannot happen. */
export function isBuiltinBrowserTool(tool: string): boolean {
  return typeof tool === "string" && BROWSER_TOOLS.has(tool);
}

/** Next leaps 35-b: the four tools that act in another program's window
 *  (src/iron_jarvis/desktop/acting.py), by exact name. Their once-per-program
 *  card asks about ACTING, separately from reading (D-35.2). */
const DESKTOP_ACTING_TOOLS: ReadonlySet<string> = new Set([
  "desktop_press",
  "desktop_type",
  "desktop_choose",
  "desktop_key",
]);

export function isDesktopActingTool(tool: string): boolean {
  return typeof tool === "string" && DESKTOP_ACTING_TOOLS.has(tool);
}

/** v1.350.0: the daemon's own plan approval (agents/runtime.py
 *  PLAN_APPROVAL_TOOL): approved or declined, nothing wider, and a name no
 *  custom tool may take. The one definition the card, the chat page and the
 *  bell share. */
export const PLAN_TOOL = "approve_plan";

/** v1.369.0 (IJ harness Phase 6): a Build session's plan door (Claude
 *  Code's ExitPlanMode, daemon harness/session_tools.py): the session asks to
 *  leave plan mode and start working on the plan it shows. Once-only on every
 *  surface — Allow once or Deny, never "Always" (the daemon cards it alone, in
 *  every posture). Its arguments may be EMPTY: the plan is then the reply the
 *  user read above the card. */
export const EXIT_PLAN_TOOL = "exit_plan_mode";

/** v1.358.0 (wave 8, lane 8C): the call to one of the user's saved web
 *  services (integrations/tools.RestCallTool, v1.357.0 G84). The ONE place
 *  its name is written on the dashboard: the approval card's words above, the
 *  work line's `service` kind (lib/workTarget) and its words (lib/stepWords:
 *  "Called crm", counted "called a web service") all key on it, so it never
 *  reads "Ran rest_call" / "ran 1 tool" again. */
export const REST_CALL_TOOL = "rest_call";

/** v1.358.0 (lane 8C): the saved web service a REST call named, as words:
 *  the tool takes the service's name or the "<name> (<id>)" form its own
 *  spec lists, and the row says only the name ("crm"). One line, no control
 *  characters; "" when nothing usable was given. The caller still makes it
 *  safe to show (lib/workTarget cleanTarget). */
export function serviceNameWords(raw: unknown): string {
  if (typeof raw !== "string") return "";
  const flat = raw.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim();
  // "<name> (<id>)": the id is the record, the name is what the user typed.
  const named = /^(.+?)\s*\([^()]*\)$/.exec(flat);
  return (named ? named[1] : flat).trim();
}

/** v1.352.0 (G22): what the browser tool did, said after "Used your
 *  browser" — its own name without the `browser_` prefix ("click", "read
 *  page"). Built-ins only (exact names); null for anything else. */
export function browserActionWords(tool: string): string | null {
  if (!isBuiltinBrowserTool(tool)) return null;
  return tool.slice("browser_".length).replace(/_/g, " ");
}

/* ------------------------------------------------- connected apps (v1.352.0) */

/** The longest pack name / tool phrase a row shows (the full id is in the
 *  title). */
const APP_NAME_MAX = 40;
const APP_TOOL_MAX = 60;

function cutWords(s: string, max: number): string {
  return s.length > max ? `${s.slice(0, max - 1).trimEnd()}…` : s;
}

/** A control character (a line break, a NUL, DEL) anywhere in the text. */
function hasControlChar(s: string): boolean {
  for (let i = 0; i < s.length; i += 1) {
    const c = s.charCodeAt(i);
    if (c < 0x20 || c === 0x7f) return true;
  }
  return false;
}

/**
 * A connected app's tool, read from its registry name `mcp__<pack>__<tool>`
 * (mcp/tools.py: `f"mcp__{server_name}__{remote_name}"`): the pack's name as
 * the Tools page shows it, and the tool's own name. Null for any other name
 * — a built-in, a custom tool, or a malformed id (no pack, no tool, or
 * anything that is not one line of plain characters). The split is at the
 * FIRST `__` after the prefix, as the registry joins them.
 */
export function appToolParts(tool: string): { app: string; tool: string } | null {
  if (typeof tool !== "string" || !tool.startsWith("mcp__")) return null;
  const rest = tool.slice("mcp__".length);
  const cut = rest.indexOf("__");
  if (cut <= 0) return null;
  const app = rest.slice(0, cut);
  const name = rest.slice(cut + 2);
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(app)) return null;
  if (!name.trim() || hasControlChar(name)) return null;
  return { app, tool: name };
}

/** A tool's own name as words: "search_messages" → "search messages",
 *  "listOpenIssues" → "list open issues", "get-file" → "get file"; an
 *  acronym keeps its case ("get_PR" → "get PR"). Cut to one short line. */
export function appToolNameWords(name: string): string {
  const words = name
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .split(/[\s_-]+/)
    .filter(Boolean)
    .map((w) => (/^[A-Z][a-z]+$/.test(w) ? w.toLowerCase() : w));
  return cutWords(words.join(" ") || name, APP_TOOL_MAX);
}

/** The pack's name for a row, one short line. v1.358.0 (lane 8C): an
 *  underscore in the pack's id reads as a space ("google_drive" →
 *  "google drive"), as the run card always said it; agents/mission.py
 *  `app_name_words` is the Python twin (pinned equal). */
export function appNameWords(app: string): string {
  const words = app.replace(/_/g, " ").replace(/\s+/g, " ").trim();
  return cutWords(words || app, APP_NAME_MAX);
}

/** Plain words for a tool id, or null when this map does not know it. */
/** The words this file's own table (or the browser rule) gives a tool —
 *  never the generated fallback. The chat's tools menu reads these first
 *  and then the KIND of a tool ("Read files"), because a tool turned on for
 *  the chat is said by what it does in general, while the generated words
 *  name one call ("read a file"). Null when neither knows the tool. */
export function ownToolWords(tool: string): string | null {
  const id = (tool || "").trim();
  if (!id) return null;
  if (Object.prototype.hasOwnProperty.call(WORDS, id)) return WORDS[id];
  if (isBuiltinBrowserTool(id)) return "act in a browser tab";
  return null;
}

export function toolWords(tool: string): string | null {
  const id = (tool || "").trim();
  if (!id) return null;
  if (Object.prototype.hasOwnProperty.call(WORDS, id)) return WORDS[id];
  // The built-in browser tools act in a tab of the browser the user
  // connected; the card's tab answer and note say the rest.
  if (isBuiltinBrowserTool(id)) return "act in a browser tab";
  // Readiness 12A (G24): every OTHER registered built-in, in the words of
  // the one source (agents/mission.card_words, generated into
  // lib/builtinToolWords by scripts/gen_tool_words.py) — the card read "run
  // assign_work" for the ~110 built-ins this file's table did not list.
  // Built-ins only, by exact name: a custom tool still falls through to null.
  if (Object.prototype.hasOwnProperty.call(BUILTIN_CARD_WORDS, id)) return BUILTIN_CARD_WORDS[id];
  // v1.352.0 (G22): a connected app's tool is named by its app and its own
  // words — "use gmail (search messages)" — read straight off its id, so
  // nothing is invented; the exact id stays on the card beside it.
  const app = appToolParts(id);
  if (app) return `use ${appNameWords(app.app)} (${appToolNameWords(app.tool)})`;
  return null;
}
