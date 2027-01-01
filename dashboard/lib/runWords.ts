/**
 * v1.352.0 (readiness audit G19): what a helper agent's run DID, in the words
 * a person reads, never the tool ids the ledger keeps.
 *
 * The card under an agent's reply (components/chat/RunResultCard) listed its
 * tools as raw ids ("history_search ×83") and its errors as raw output
 * ("memory_read — missing required: layer…"), and the settled helper-agent
 * row (components/chat/AgentRunRow) said nothing about the work at all. Both
 * now read their lines here:
 *
 *   "Searched your chats 83 times"   (the steps that worked, counted)
 *   "One memory lookup failed"       (the steps that failed, counted apart)
 *
 * THE WORDS COME FROM lib/stepWords FIRST. A tool that table knows by kind
 * (read_file → "Read 2 files", web_search → "Searched the web 3 times") is
 * said exactly as the chat's own "Worked for …" line says it, so the two can
 * never drift apart. Only the agent-side built-ins stepWords does not know
 * (history_search, memory_read, consult, worklist_done …) get a phrase here,
 * each by EXACT name and true to what that tool does. Any other name (a custom
 * tool an agent made, a connected app's tool) is said by its OWN name with the
 * underscores turned to spaces ("Used rename real file"), never described in
 * words the app cannot vouch for; the raw id always stays in the row's title.
 *
 * A failed call is counted once, as failed, and never as work done (the G07
 * rule lib/stepWords keeps): 80 searches that worked and 3 that failed read
 * "Searched your chats 80 times" and "3 chat searches failed".
 *
 * Plain data, no React: imported by the card, the row and the tests.
 */

import { STEP_WORDS } from "@/lib/stepWords";
import { toolKind, type WorkKind } from "@/lib/workTarget";
import { appNameWords, appToolNameWords, appToolParts } from "@/lib/toolWords";

/** An agent-side built-in the shared step table does not know by kind:
 *  `did` is the phrase for one call, `noun` names one call when it failed
 *  ("One chat search failed"), `nouns` its plural when not just "+s". */
interface AgentToolWords {
  did: string;
  noun: string;
  nouns?: string;
}

/**
 * Built-ins only, by EXACT name (src/iron_jarvis/**: each phrase says only
 * what that tool does). A count reads "<did> 3 times".
 */
const AGENT_TOOLS: Readonly<Record<string, AgentToolWords>> = {
  // search/tools.py: every past conversation (chats, messaging threads, the
  // agent rooms, finished sessions).
  history_search: { did: "Searched your chats", noun: "chat search", nouns: "chat searches" },
  // v1.444.0: the browser's downloads (tools/download_tools.py).
  downloads_list: { did: "Listed your browser's downloads", noun: "downloads list", nouns: "downloads lists" },
  download_manage: { did: "Changed where a downloaded file is", noun: "download change", nouns: "download changes" },
  // memory/tools.py: layered memory, one entry by layer + key / by meaning.
  memory_read: { did: "Looked up a memory", noun: "memory lookup" },
  memory_search: { did: "Searched its memory", noun: "memory search", nouns: "memory searches" },
  memory_write: { did: "Saved to its memory", noun: "memory save" },
  memory_propose: { did: "Suggested something to remember", noun: "memory suggestion" },
  // memory/recall.py: everything Jarvis knows, ranked by meaning.
  recall: { did: "Searched everything Jarvis knows", noun: "recall" },
  recall_lessons: { did: "Checked its lessons", noun: "lesson check" },
  // ltm/tools.py: the user's long-term knowledge base.
  ltm_search: { did: "Searched your knowledge base", noun: "knowledge base search", nouns: "knowledge base searches" },
  ltm_append: { did: "Added to your knowledge base", noun: "knowledge base note" },
  // brain/tools.py (v1.406.0): the Brain Profile's primary memory base.
  brain_search: { did: "Searched your memory base", noun: "memory base search", nouns: "memory base searches" },
  brain_read: { did: "Read a note from your memory base", noun: "memory base note" },
  brain_save: { did: "Saved a note to your memory base", noun: "memory base note" },
  brain_change: { did: "Changed a note in your memory base", noun: "memory base change" },
  // filesearch/tools.py: across the configured roots, broader than grep.
  file_search: { did: "Searched your drives", noun: "drive search", nouns: "drive searches" },
  file_outline: { did: "Checked a file's outline", noun: "file outline" },
  symbol_info: { did: "Looked up a symbol in code", noun: "symbol lookup" },
  // computeruse/tools.py: an isolated browser context.
  browse: { did: "Opened a web page", noun: "web page visit" },
  web_extract: { did: "Read part of a web page", noun: "web page read" },
  // documents/*: spreadsheet query, document compare.
  excel_query: { did: "Queried a workbook", noun: "workbook query", nouns: "workbook queries" },
  compare_documents: { did: "Compared documents", noun: "document compare" },
  // agents/*: the team.
  consult: { did: "Asked a teammate for advice", noun: "request for advice", nouns: "requests for advice" },
  // v1.604.0 (the team talks): a worker's question to its team lead.
  ask_lead: { did: "Asked the team lead a question", noun: "question to the team lead", nouns: "questions to the team lead" },
  // Next leaps 41-b: a task another computer sent asks that computer's person.
  ask_sender: { did: "Asked the computer that sent the task a question", noun: "question to the computer that sent the task", nouns: "questions to the computer that sent the task" },
  // v1.606.0: a worker's note for the rest of its team.
  tell_team: { did: "Added a note for the team", noun: "note for the team", nouns: "notes for the team" },
  // v1.805.0 (Native Swarm): twin agents/mission.py _RUN_TOOL_WORDS.
  swarm_plan: { did: "Updated the swarm plan", noun: "swarm plan update" },
  swarm_spawn: { did: "Started a swarm worker", noun: "swarm worker start" },
  swarm_post: { did: "Posted a message on the swarm board", noun: "swarm board message" },
  swarm_read: { did: "Read the swarm board", noun: "swarm board read" },
  swarm_wait: { did: "Waited for the swarm board", noun: "swarm board wait" },
  swarm_merge: { did: "Merged a swarm worker's changes", noun: "swarm merge" },
  swarm_retire: { did: "Stopped a swarm worker", noun: "swarm worker stop" },
  delegate: { did: "Handed work to a teammate", noun: "hand-off" },
  spawn_agent: { did: "Started a helper agent", noun: "helper agent start" },
  message_agent: { did: "Messaged a teammate", noun: "message to a teammate", nouns: "messages to a teammate" },
  blackboard_post: { did: "Posted a note for the team", noun: "team note" },
  blackboard_read: { did: "Read the team's notes", noun: "team notes read" },
  worklist_add: { did: "Listed the items to work through", noun: "worklist update" },
  worklist_next: { did: "Picked the next item to work on", noun: "worklist pick" },
  worklist_done: { did: "Finished an item on its list", noun: "worklist item" },
  worklist_status: { did: "Checked its list", noun: "worklist check" },
  // skills/*, learning/*, agents/files.py.
  skill_search: { did: "Looked for a skill", noun: "skill search", nouns: "skill searches" },
  skill_load: { did: "Loaded a skill", noun: "skill load" },
  remember_preference: { did: "Noted a preference", noun: "preference note" },
  notebook: { did: "Updated its notebook", noun: "notebook update" },
  // guide/tools.py: the bundled docs and the user's own setup.
  guide_search: { did: "Searched the Iron Jarvis guide", noun: "guide search", nouns: "guide searches" },
  guide_read: { did: "Read the Iron Jarvis guide", noun: "guide read" },
  app_search: { did: "Searched your Iron Jarvis setup", noun: "setup search", nouns: "setup searches" },
  app_status: { did: "Checked your Iron Jarvis setup", noun: "setup check" },
  // v1.359.0 integrate (lane 9A review): every other registered built-in, in
  // the Python twin's words (agents/mission._RUN_TOOL_WORDS; the tool-lines
  // fixture holds the two equal), so no line reads a built-in's spaced id.
  app_health: { did: "Checked how Iron Jarvis is doing", noun: "health check" },
  assign_work: { did: "Queued a task for a teammate", noun: "queued task" },
  batch_documents: { did: "Worked through a folder of documents", noun: "document batch", nouns: "document batches" },
  capability_propose: { did: "Suggested a new ability for Iron Jarvis", noun: "ability suggestion" },
  change_undo: { did: "Undid what it changed", noun: "undo" },
  changes_list: { did: "Listed its recent changes", noun: "change listing" },
  channel_connect: { did: "Connected a messaging channel", noun: "channel connection" },
  channel_toggle: { did: "Switched a messaging channel's listening", noun: "channel switch", nouns: "channel switches" },
  chat_local_only: { did: "Changed Local only for this chat", noun: "Local only change" },
  // v1.438.0 (chat-first plan Wave 4 group B; twin: agents/mission.py).
  model_server_add: { did: "Added a model server", noun: "model server addition" },
  model_server_default: { did: "Set the default model", noun: "default model change" },
  model_server_remove: { did: "Removed a model server", noun: "model server removal" },
  account_add: { did: "Added an account", noun: "account addition" },
  memory_base_add: { did: "Added a memory base", noun: "memory base addition" },
  // v1.448.0 (Wave A item 4; twin: agents/mission.py).
  mcp_server_add: { did: "Added an extension", noun: "extension addition" },
  web_service_add: { did: "Saved a web service", noun: "web service addition" },
  code_load: { did: "Opened a saved script", noun: "script read" },
  code_run: { did: "Ran a saved script", noun: "saved script run" },
  code_search: { did: "Searched its saved scripts", noun: "script search", nouns: "script searches" },
  computer_use_status: { did: "Checked the computer control settings", noun: "computer control check" },
  config_change: { did: "Changed a setting", noun: "setting change" },
  config_change_protected: { did: "Changed a protected setting", noun: "protected setting change" },
  config_list: { did: "Looked up your settings", noun: "settings lookup" },
  config_secret: { did: "Asked for a key", noun: "key request" },
  config_set: { did: "Changed a setting", noun: "setting change" },
  config_undo: { did: "Undid a change", noun: "undo" },
  create_agent: { did: "Created a new agent", noun: "agent creation" },
  delegate_remote: { did: "Handed work to another computer", noun: "hand-off to another computer", nouns: "hand-offs to another computer" },
  excel_accounts_diff: { did: "Compared a workbook's accounts", noun: "account compare" },
  excel_formula_check: { did: "Checked a formula", noun: "formula check" },
  calculate: { did: "Worked out the figures", noun: "calculation" },
  // Capability search plan, Phase 1. Twin: agents/mission.py _RUN_TOOL_WORDS.
  find_capability: { did: "Looked up what Iron Jarvis can do", noun: "capability lookup" },
  // v1.470.0 (agents/mission.py _RUN_TOOL_WORDS is the twin).
  tool_script: { did: "Ran a script over its tools", noun: "tool script" },
  // v1.806.0 (agents/mission.py _RUN_TOOL_WORDS is the twin).
  run_data_script: { did: "Ran a data script", noun: "data script" },
  excel_trace: { did: "Traced how a number is built", noun: "number trace" },
  excel_reconcile: { did: "Matched two lists of transactions", noun: "transaction match" },
  // v1.564.0 (idea 31-a; twin: agents/mission.py _RUN_TOOL_WORDS).
  stack_plan: { did: "Made a sorting plan", noun: "sorting plan" },
  // Idea 31-b (twin: agents/mission.py _RUN_TOOL_WORDS).
  files_move: { did: "Moved several files at once", noun: "move of several files", nouns: "moves of several files" },
  stack_apply: { did: "Saved the documents sorted from a scan", noun: "save of sorted documents", nouns: "saves of sorted documents" },
  // Idea 33-a (twin: agents/mission.py _RUN_TOOL_WORDS).
  transcribe_recording: { did: "Made a transcript and notes from a recording", noun: "recording transcript" },
  code_handoff_start: { did: "Handed work to another coding tool", noun: "hand-off to another coding tool" },
  code_handoff_check: { did: "Checked on a helper coding tool", noun: "helper check" },
  code_handoff_stop: { did: "Stopped a helper coding tool", noun: "helper stop" },
  code_handoff_list: { did: "Listed the coding tools that can help", noun: "helper listing" },
  chat_record: { did: "Saved a chat to the work record", noun: "saved chat" },
  work_search: { did: "Looked up earlier work", noun: "work lookup" },
  // Next leaps 44-a: another app hands Jarvis a task over the connector.
  jarvis_task_start: { did: "Started a task another app handed in", noun: "task from another app" },
  jarvis_task_check: { did: "Checked on a task another app handed in", noun: "task check" },
  jarvis_task_stop: { did: "Stopped a task another app handed in", noun: "task stop" },
  // Next leaps 44-b: another app asks to run one of your saved workflows.
  jarvis_workflow_start: { did: "Ran a saved workflow another app asked for", noun: "workflow from another app" },
  work_history: { did: "Looked up earlier work", noun: "work lookup" },
  // The intelligence plan, release 6.
  chat_fullness: { did: "Looked up what is filling this chat", noun: "fullness lookup" },
  // The intelligence plan, release 8.
  kept_result_read: { did: "Read more of a long result", noun: "read of a long result", nouns: "reads of a long result" },
  // The intelligence plan, release 5.
  checks_list: { did: "Looked up what Iron Jarvis checked", noun: "check lookup" },
  excel_live_look: { did: "Looked at the workbook open in Excel", noun: "look at Excel", nouns: "looks at Excel" },
  excel_live_edit: { did: "Changed the workbook open in Excel", noun: "change in Excel", nouns: "changes in Excel" },
  // Idea 32-a (twin: agents/mission.py _RUN_TOOL_WORDS).
  word_live_look: { did: "Looked at the document open in Word", noun: "look at Word", nouns: "looks at Word" },
  word_live_edit: { did: "Changed the document open in Word", noun: "change in Word", nouns: "changes in Word" },
  // Idea 32-b (twin: agents/mission.py _RUN_TOOL_WORDS).
  slides_live_look: { did: "Looked at the deck open in PowerPoint", noun: "look at PowerPoint", nouns: "looks at PowerPoint" },
  slides_live_edit: { did: "Changed the deck open in PowerPoint", noun: "change in PowerPoint", nouns: "changes in PowerPoint" },
  excel_sheet_spec: { did: "Captured a sheet's layout", noun: "sheet layout capture" },
  goal_add: { did: "Added a goal", noun: "goal addition" },
  // Leap 08-a. Twin: agents/mission._RUN_TOOL_WORDS.
  goal_start: { did: "Started a goal", noun: "goal start" },
  goal_delete: { did: "Dropped a goal", noun: "goal removal" },
  goal_list: { did: "Checked your goals", noun: "goal check" },
  schedule_list: { did: "Listed your schedules", noun: "schedule listing" },
  // Leap 06-a. Twin: mission._RUN_TOOL_WORDS.
  rehearse: { did: "Ran a rehearsal", noun: "rehearsal" },
  // Leap 05-b. Twin: agents/mission.py _RUN_TOOL_WORDS.
  start_list: { did: "Listed what runs on its own", noun: "list of what runs on its own" },
  goal_update: { did: "Updated a goal", noun: "goal update" },
  grant_revoke: { did: "Took back an always-allow", noun: "always-allow removal" },
  integration_list: { did: "Listed your web services", noun: "service listing" },
  integration_test: { did: "Tested a web service", noun: "web service test" },
  list_agents: { did: "Listed the agents", noun: "agent listing" },
  notify: { did: "Sent a notification", noun: "notification" },
  pack_restart: { did: "Restarted an extension", noun: "extension restart" },
  pack_status: { did: "Checked your extensions", noun: "extension check" },
  pane_list: { did: "Listed your terminals", noun: "terminal listing" },
  pane_read: { did: "Read a terminal", noun: "terminal read" },
  pane_send: { did: "Typed into a terminal", noun: "terminal entry", nouns: "terminal entries" },
  pane_spawn: { did: "Opened a terminal", noun: "new terminal" },
  pane_wait: { did: "Waited for a terminal", noun: "terminal wait" },
  pixio_generate: { did: "Made an image, video or sound", noun: "media generation" },
  pixio_models: { did: "Listed the media models", noun: "media model listing" },
  pixio_params: { did: "Checked a media model's options", noun: "media model check" },
  pixio_status: { did: "Checked on a media generation", noun: "media check" },
  pixio_upload: { did: "Published a file for a media generation", noun: "media upload" },
  provider_rescan: { did: "Looked again for your models", noun: "model rescan" },
  redact_scan: { did: "Scanned a document for private details", noun: "private details scan" },
  reflex_create: { did: "Made a rule", noun: "rule creation" },
  reflex_delete: { did: "Removed a rule", noun: "rule removal" },
  reflex_update: { did: "Changed a rule", noun: "rule change" },
  run_doctor: { did: "Ran the health checks", noun: "health check run" },
  schedule_create: { did: "Made a schedule", noun: "schedule creation" },
  schedule_delete: { did: "Removed a schedule", noun: "schedule removal" },
  schedule_update: { did: "Changed a schedule", noun: "schedule change" },
  secret_list: { did: "Listed your saved keys", noun: "key listing" },
  secret_set: { did: "Saved a key", noun: "key save" },
  sentinel_add: { did: "Set up a watcher", noun: "watcher setup" },
  sentinel_delete: { did: "Removed a watcher", noun: "watcher removal" },
  sentinel_update: { did: "Switched a watcher on or off", noun: "watcher switch", nouns: "watcher switches" },
  skill_create: { did: "Saved a new skill", noun: "skill save" },
  // v1.473.0 (agents/mission.py _RUN_TOOL_WORDS is the twin).
  skill_update: { did: "Changed a skill", noun: "skill change" },
  apply_changes: { did: "Made a batch of file changes", noun: "batch of file changes", nouns: "batches of file changes" },
  tool_create: { did: "Made a new tool", noun: "tool creation" },
  tool_delete: { did: "Removed a custom tool", noun: "tool removal" },
  tool_list: { did: "Listed the custom tools", noun: "tool listing" },
  web_action: { did: "Acted on a web page", noun: "web page action" },
  web_look: { did: "Looked at a web page", noun: "web page look" },
  // Next leaps 07-a: the Jarvis browser's two chat tools.
  jarvis_browser_status: { did: "Checked the Jarvis browser", noun: "Jarvis browser check" },
  jarvis_browser_open: { did: "Opened the Jarvis browser for you to sign in", noun: "Jarvis browser window" },
  jarvis_browser_site: { did: "Set what the Jarvis browser may do on a site", noun: "Jarvis browser site" },
  // Next leaps 07-b: a recorded task run from its schedule.
  browser_replay: { did: "Ran a recorded task in the Jarvis browser", noun: "recorded task run" },
  webhook_add: { did: "Added a webhook", noun: "webhook addition" },
  webhook_delete: { did: "Removed a webhook", noun: "webhook removal" },
  webhook_update: { did: "Changed a webhook", noun: "webhook change" },
  workflow_create: { did: "Saved a workflow", noun: "workflow save" },
  workflow_delete: { did: "Removed a workflow", noun: "workflow removal" },
  workflow_list: { did: "Listed your workflows", noun: "workflow listing" },
  workflow_run: { did: "Started a workflow", noun: "workflow start" },
  workflow_schedule: { did: "Scheduled a workflow", noun: "workflow schedule" },
  workflow_update: { did: "Changed a workflow", noun: "workflow change" },
  workflow_put_back: { did: "Put an earlier version of a workflow back", noun: "workflow put back" },
  workflow_versions: { did: "Listed a workflow's earlier versions", noun: "workflow versions listing" },
  document_versions: { did: "Listed a document's earlier versions", noun: "document versions listing" },
  restore_document_version: { did: "Put an earlier version of a document back", noun: "document put back" },
  app_connect: { did: "Connected an app", noun: "app connection" },
  // v1.435.0 (chat-first plan Wave 3 group H; twin: agents/mission.py).
  app_switch: { did: "Switched an app on or off", noun: "app switch", nouns: "app switches" },
  app_disconnect: { did: "Disconnected an app", noun: "app disconnect" },
  app_import: { did: "Added an app from another program", noun: "app import" },
  channel_remove: { did: "Removed a notification destination", noun: "destination removal" },
  channel_alerts: { did: "Changed which alerts a destination gets", noun: "alert choice" },
  generate_media: { did: "Made an image, video or sound", noun: "media generation" },
  // v1.364.0 (IJ harness Phase 1): the new coding tools lib/workTarget does
  // not word by kind (agents/mission.py _RUN_TOOL_WORDS is the twin).
  apply_patch: { did: "Applied a patch", noun: "patch", nouns: "patches" },
  plan_update: { did: "Updated its plan", noun: "plan update" },
  process_read: { did: "Read a running program's output", noun: "program output read" },
  process_write: { did: "Typed into a running program", noun: "program input" },
  process_stop: { did: "Stopped a running program", noun: "program stop" },
  mcp_list_resources: { did: "Listed an app's resources", noun: "resource listing" },
  mcp_read_resource: { did: "Read an app's resource", noun: "resource read" },
  app_tools_find: { did: "Looked up an app's tools", noun: "tool look-up" },
  // v1.367.0 (IJ harness Phase 4): a Build session's question and plan door.
  ask_user: { did: "Asked you a question", noun: "question" },
  exit_plan_mode: { did: "Presented its plan for approval", noun: "plan for approval" },
  // v1.371.0: looking at the user's dev server (harness/page_shot).
  page_screenshot: { did: "Took a screenshot of a page", noun: "page screenshot" },
  // v1.376.0 (IJ harness part 2, Phase 5): the agent's own browser
  // (harness/page_act; agents/mission.py _RUN_TOOL_WORDS is the twin).
  page_open: { did: "Opened a page in its browser", noun: "page opening" },
  page_click: { did: "Clicked on a page in its browser", noun: "page click" },
  page_type: { did: "Typed into a page in its browser", noun: "page entry", nouns: "page entries" },
  page_read: { did: "Read the page in its browser", noun: "page read" },
  // v1.421.0 (Wave 1, A4): the team reviewer's read-only git
  // (harness/git_read; agents/mission.py _RUN_TOOL_WORDS is the twin).
  git_read: { did: "Looked something up in git", noun: "git lookup" },
  // v1.435.0 (chat-first plan Wave 3 group G): projects and the user's own
  // agents from chat (agents/mission.py _RUN_TOOL_WORDS is the twin).
  project_create: { did: "Made a project", noun: "project creation" },
  project_update: { did: "Changed a project", noun: "project change" },
  project_archive: { did: "Changed whether a project is archived", noun: "project archive" },
  project_focus: { did: "Switched the focused project", noun: "focus switch" },
  agent_create: { did: "Made an agent", noun: "agent creation" },
  agent_update: { did: "Changed an agent", noun: "agent change" },
  agent_pause: { did: "Switched an agent on or off", noun: "agent switch" },
  agent_delete: { did: "Removed an agent", noun: "agent removal" },
  // v1.438.0 (chat-first plan Wave 4 group C): preferences, lessons and
  // personas from chat (agents/mission.py _RUN_TOOL_WORDS is the twin).
  preference_list: { did: "Listed your kept preferences", noun: "preference list" },
  preference_edit: { did: "Changed a kept preference", noun: "preference change" },
  preference_forget: { did: "Forgot a kept preference", noun: "preference removal" },
  lesson_add: { did: "Added a lesson", noun: "lesson" },
  persona_create: { did: "Made a chat persona", noun: "persona creation" },
  persona_update: { did: "Changed a chat persona", noun: "persona change" },
  persona_delete: { did: "Removed or reset a chat persona", noun: "persona removal" },
  // v1.499.0 (leap 3 Phase 3): your clients from chat (agents/mission.py
  // _RUN_TOOL_WORDS is the twin).
  // v1.506.0 (north-star 6.2, 6.3): the Improvements page and a backup,
  // from chat (agents/mission.py _RUN_TOOL_WORDS is the twin).
  suggestion_list: { did: "Listed the waiting suggestions", noun: "suggestion list" },
  suggestion_answer: { did: "Answered a suggestion", noun: "suggestion answer" },
  // 18-a: the results of the changes you accepted (mission.py is the twin).
  change_results: { did: "Checked the results of changes you accepted", noun: "results check" },
  // 17-b: the night review run now (mission.py is the twin).
  night_review_run: { did: "Ran the night review", noun: "night review" },
  backup_now: { did: "Backed up Iron Jarvis", noun: "backup" },
  // Next leaps 41-a: what a paired computer may do here.
  peer_allows: { did: "Listed what your paired computers may do", noun: "paired computers list" },
  peer_allow_off: { did: "Switched off something a paired computer may do", noun: "paired computer switch" },
  // Next leaps 41-c: this chat sent to a paired computer.
  send_to_computer: { did: "Sent this chat to another computer", noun: "chat sent to another computer" },
  // Next leaps 44-a: which other apps may hand Jarvis tasks.
  app_tasks: { did: "Listed which other apps may hand Jarvis tasks", noun: "other apps list" },
  app_tasks_off: { did: "Stopped an app handing Jarvis tasks", noun: "other app switch" },
  // Next leaps 35-a: other programs' windows on this PC.
  desktop_windows: { did: "Listed the programs with a window open", noun: "open programs list" },
  desktop_look: { did: "Read a program's window", noun: "program window read" },
  desktop_programs: { did: "Listed which programs Jarvis may read", noun: "programs list" },
  desktop_program_off: { did: "Stopped Jarvis reading a program", noun: "program switch" },
  // Next leaps 35-b: acting in another program's window.
  desktop_press: { did: "Pressed a control in a program's window", noun: "program window press" },
  desktop_type: { did: "Typed in a program's window", noun: "program window typing" },
  desktop_choose: { did: "Chose an item in a program's window", noun: "program window choice" },
  desktop_key: { did: "Pressed a key in a program's window", noun: "program window key" },
  // Next leaps 35-c: a saved desktop task (mission.py is the twin).
  desktop_save_task: { did: "Saved a recorded task from a program's window", noun: "recorded task" },
  desktop_replay: { did: "Ran a recorded task in a program's window", noun: "recorded task run" },
  // Next leaps 11-a: your paired phones (mission.py is the twin).
  phone_status: { did: "Looked at your paired phones", noun: "paired phones list" },
  phone_switch_off: { did: "Switched off a paired phone", noun: "paired phone switch" },
  // 10-c: a file sent to the phone. Twin: mission._RUN_TOOL_WORDS.
  phone_send: { did: "Sent a file to your phone", noun: "file sent to your phone" },
  // Next leaps 43-a: the model library.
  model_library: { did: "Looked at which models fit this PC", noun: "model library" },
  model_download: { did: "Started downloading a model", noun: "model download" },
  // Next leaps 43-b: Load, Unload, Remove.
  model_load: { did: "Loaded a model", noun: "model load" },
  model_unload: { did: "Unloaded a model", noun: "model unload" },
  model_remove: { did: "Removed a model", noun: "model removal" },
  // Next leaps 43-d: try a model on your last questions.
  model_try: { did: "Started a model try on your last questions", noun: "model try" },
  // The intelligence plan, release 9. Twin: agents/mission.py.
  model_report: { did: "Looked at what your own models are good at", noun: "model check" },
  model_measure: { did: "Started measuring one of your own models", noun: "model measure" },
  // Next leaps 46-a: what everything cost.
  usage_report: { did: "Looked up what your work cost", noun: "cost lookup" },
  // Next leaps 04-b: a folder's open item closed or reopened from chat. A call
  // that works may only list, or answer Not yet, so the words claim neither.
  open_item_close: { did: "Looked over this folder's open items", noun: "open item check" },
  open_item_reopen: { did: "Looked over this folder's open items", noun: "open item check" },
  // Next leaps 28-a: the folder's coding record.
  coding_record: { did: "Looked up how each model did in this folder", noun: "coding record" },
  // Plug-in plan P1a–P1c: what you plugged in (agents/mission.py is the twin).
  plugin_list: { did: "Listed what you plugged in", noun: "list of what you plugged in" },
  plugin_inspect: { did: "Checked something to plug in", noun: "check of something to plug in" },
  plugin_scope_set: { did: "Changed which project uses an extension or web service", noun: "project scope change" },
  // Next leaps 15-b: what memory gave a reply, and That's wrong.
  memory_used: { did: "Looked up what memory gave a reply", noun: "memory lookup" },
  memory_fix: { did: "Changed something memory gave a reply", noun: "memory fix" },
  client_list: { did: "Listed your clients", noun: "client list" },
  client_answer: { did: "Noted whether a name is one of your clients", noun: "client answer" },
  client_update: { did: "Changed one of your clients", noun: "client change" },
  client_preference_add: { did: "Saved a preference for one client", noun: "client preference" },
  client_preference_change: { did: "Changed a preference kept for one client", noun: "client preference change" },
  client_preference_forget: { did: "Forgot a preference kept for one client", noun: "client preference removal" },
  // v1.438.0 (chat-first plan Wave 4 group A): the night shift and a folder's
  // coding settings from chat (agents/mission.py _RUN_TOOL_WORDS is the twin).
  night_task_add: { did: "Queued a coding task for tonight", noun: "night task" },
  night_task_list: { did: "Listed tonight's tasks", noun: "night list" },
  night_task_cancel: { did: "Cancelled a task queued for tonight", noun: "night task cancel" },
  night_task_move: { did: "Changed the order of tonight's tasks", noun: "night order" },
  build_folder_show: { did: "Looked up a folder's coding settings", noun: "folder settings lookup" },
  build_defaults_set: { did: "Set a folder's defaults for new coding sessions", noun: "folder defaults" },
  build_defaults_clear: { did: "Cleared a folder's defaults for new coding sessions", noun: "folder defaults" },
  build_team_set: { did: "Set a folder's coding team", noun: "folder team" },
  build_team_clear: { did: "Stopped using a coding team in a folder", noun: "folder team" },
  // 22-a (R1.9): Iron Jarvis's check after each Build › Code reply.
  build_checks_set: { did: "Switched tests after each Build › Code reply on or off in a folder", noun: "folder tests switch" },
  coding_reply_check: { did: "Looked up whether a coding reply's tests passed", noun: "test result lookup" },
  // 29-e (R5.22): what a Build › Code session's tool reports about its own protection.
  coding_tool_protection: { did: "Looked up what a coding tool reports about its protection", noun: "protection lookup" },
  // Next leaps 12-a: the phone's card before coding work starts.
  code_start: { did: "Asked on your phone before starting coding work in a folder", noun: "coding work card" },
  // Next leaps 12-b: what you started from the phone, and carrying it on.
  code_list: { did: "Listed the coding work you started from your phone today", noun: "coding work list" },
  code_carry_on: { did: "Asked on your phone before carrying coding work on in the same session", noun: "carry-on card" },
  // Next leaps 23-c: the council asked in chat.
  council_start: { did: "Started the council on a coding task in a folder", noun: "council" },
  // 25-c (R5.17): merge from chat.
  night_land_preview: { did: "Looked at what would be merged", noun: "merge preview" },
  night_land: { did: "Merged coding branches that passed", noun: "merge" },
  night_land_undo: { did: "Undid a merge of coding branches", noun: "merge Undo" },
  // 26-a (R2.16): a pull request's review comments.
  pr_comments_list: { did: "Read the review comments on a pull request", noun: "review comments lookup" },
  pr_comments_quiet: { did: "Switched telling you about a pull request's review comments", noun: "review comments switch" },
  // 24-a (R3.6): the board's Coding view.
  coding_board: { did: "Looked at the board's coding work", noun: "board lookup" },
  // 29-a (R3.9): a folder's sealed room for night tasks.
  night_room_set: { did: "Answered whether a folder's night tasks use the sealed room", noun: "sealed room answer" },
  coding_session_sealed: { did: "Switched the sealed room on or off for a coding session", noun: "sealed room switch" },
  night_issues_set: { did: "Changed a folder's GitHub switches for tonight", noun: "GitHub switch change" },
  // Next leaps 46-b (R3.31): the answer to a night task held for its account.
  night_task_answer: { did: "Answered a task that waits for its account", noun: "task answer" },
  // C5: PC Chat controls for queued tasks, coding sessions, and team objectives.
  // Twin: agents/mission.py _RUN_TOOL_WORDS.
  assignment_list: { did: "Listed queued tasks", noun: "task queue list" },
  assignment_manage: { did: "Updated the task queue", noun: "task queue update" },
  coding_session_list: { did: "Listed your coding sessions", noun: "coding session list" },
  coding_session_start: { did: "Started a coding session", noun: "coding session start" },
  coding_session_steer: { did: "Sent a note to a coding session", noun: "coding session note" },
  mission_list: { did: "Listed your team objectives", noun: "team objective list" },
  mission_start: { did: "Started a team objective", noun: "team objective start" },
  // Option B: on-demand sealed micro-apps in the chat side canvas.
  // Twin: agents/mission.py _RUN_TOOL_WORDS.
  microapp_render: { did: "Opened an interactive view", noun: "interactive view" },
  microapp_update: { did: "Updated an interactive view", noun: "interactive view update" },
};

/** One failed call of a KNOWN step kind (lib/stepWords), as a noun. A kind
 *  this table does not name (one a later wave adds) uses the tool's own name. */
const KIND_NOUN: Partial<Record<WorkKind, { noun: string; nouns?: string }>> = {
  read: { noun: "file read" },
  make: { noun: "file save" },
  change: { noun: "file change" },
  folder: { noun: "folder listing" },
  search: { noun: "file search", nouns: "file searches" },
  web: { noun: "web search", nouns: "web searches" },
  page: { noun: "web page read" },
  command: { noun: "command" },
  // v1.358.0 (lane 8C): a browser step and a call to a saved web service
  // (they read "browser click call" / "rest call call" before).
  browser: { noun: "browser step" },
  service: { noun: "web service call" },
  // v1.376.0: the agent's own browser (lib/workTarget "site").
  site: { noun: "step in its browser" },
};

/** v1.358.0 (lane 8C): the agent-side built-ins this file words by exact
 *  name, for the cross-language pin (agents/mission.py `_RUN_TOOL_WORDS` is
 *  their Python twin; tests/test_one_receipt_v13580.py and
 *  __tests__/one-receipt-v13580.test.tsx hold both to one fixture). */
export const AGENT_TOOL_NAMES: readonly string[] = Object.keys(AGENT_TOOLS);

function has<T extends object>(table: T, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(table, key);
}

function capFirst(s: string): string {
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : s;
}

function count(n: unknown): number {
  return typeof n === "number" && Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
}

/**
 * A tool id said by its own name: underscores to spaces, a connected app's
 * `mcp__<app>__<tool>` as "<app>: <tool>". Never an invented description.
 * Empty / non-string → "a tool".
 *
 * v1.358.0 (lane 8C): an app's tool reads in the SAME words the work line
 * and the approval card use (lib/toolWords appNameWords / appToolNameWords:
 * "github: list open issues", never "github: listOpenIssues").
 */
export function toolOwnName(tool: unknown): string {
  const id = typeof tool === "string" ? tool.trim() : "";
  if (!id) return "a tool";
  const parts = appToolParts(id);
  if (parts) return `${appNameWords(parts.app)}: ${appToolNameWords(parts.tool)}`;
  const app = APP_TOOL.exec(id);
  if (app) {
    const server = app[1].replace(/_/g, " ").replace(/\s+/g, " ").trim();
    const name = app[2].replace(/_/g, " ").replace(/\s+/g, " ").trim();
    return server && name ? `${server}: ${name}` : id;
  }
  return id.replace(/_/g, " ").replace(/\s+/g, " ").trim() || id;
}

/** A connected app's tool id (`mcp__<app>__<tool>`). Said by its OWN name
 *  here, app and tool both ("gmail: search messages"): a per-run count of
 *  "used an app" would hide which app ran. */
const APP_TOOL = /^mcp__(.+?)__(.+)$/;

/** The kind lib/stepWords says a tool in its own words, or null: the
 *  catch-all "tool", and a connected app's tool (said by its own name). */
function sharedKind(tool: string): WorkKind | null {
  if (APP_TOOL.test(tool)) return null;
  const kind = toolKind(tool);
  return kind !== "tool" && STEP_WORDS[kind] ? kind : null;
}

/**
 * The calls of `tool` that WORKED, counted: "Searched your chats 83 times",
 * "Read 2 files", "Used rename real file". Null for no calls.
 */
export function toolDidWords(tool: string, n: number, name?: unknown): string | null {
  const c = count(n);
  if (!c) return null;
  const id = typeof tool === "string" ? tool.trim() : "";
  if (has(AGENT_TOOLS, id)) {
    const w = AGENT_TOOLS[id];
    return c === 1 ? w.did : `${w.did} ${c} times`;
  }
  const kind = sharedKind(id);
  if (kind) return capFirst(STEP_WORDS[kind].count(c));
  const own = `Used ${rowName(name) || toolOwnName(id)}`;
  return c === 1 ? own : `${own} ${c} times`;
}

/** The daemon's own words for a connected app's tool on a `tools_used` /
 *  `tools_failed` row (v1.359.0 integrate, lane 9A review: `name`,
 *  agents/outcome._tool_row — "Gmail › search messages", the catalog's name,
 *  the words the run's "Step by step" and the chat footnote use). Only a
 *  short plain string counts; anything else reads as no name. */
export function rowName(name: unknown): string {
  if (typeof name !== "string") return "";
  const n = name.replace(/\s+/g, " ").trim();
  return n && n.length <= 160 && !/[\u0000-\u001f\u007f<>]/.test(n) ? n : "";
}

/**
 * The calls of `tool` that FAILED, counted: "One memory lookup failed",
 * "3 chat searches failed", "One rename real file call failed". Null for none.
 */
export function toolFailedWords(tool: string, n: number, name?: unknown): string | null {
  const c = count(n);
  if (!c) return null;
  const { noun, nouns } = failedNouns(tool, name);
  if (c === 1) return `One ${noun} failed`;
  return `${c} ${nouns ?? `${noun}s`} failed`;
}

/** One failed call of `tool` as a noun ("memory lookup", "file read",
 *  "rename real file call"), with its plural when not just "+s". */
function failedNouns(tool: unknown, name?: unknown): { noun: string; nouns?: string } {
  const id = typeof tool === "string" ? tool.trim() : "";
  if (has(AGENT_TOOLS, id)) return AGENT_TOOLS[id];
  const kind = sharedKind(id);
  const k = kind ? KIND_NOUN[kind] : undefined;
  return k ?? { noun: `${rowName(name) || toolOwnName(id)} call` };
}

/** ONE failed call, said first on its error row: "Memory lookup failed",
 *  "File read failed", "Rename real file call failed". */
export function stepFailedWords(tool: unknown): string {
  return `${capFirst(failedNouns(tool).noun)} failed`;
}

/** One line of what a run did, for the card's chips and the settled row. */
export interface RunActionLine {
  /** The raw tool id: the record, kept in the row's title. */
  tool: string;
  text: string;
  failed: boolean;
}

/**
 * The run's work as lines, in the order `used` lists the tools (the ledger
 * lists them by name, agents/outcome.session_result): for each
 * tool, the calls that worked ("Searched your chats 80 times"), then the ones
 * that failed ("3 chat searches failed"). `used` counts every call of a tool
 * (the ledger's `tools_used`), `failed` the failed ones (`tools_failed`), so a
 * failed call is said once, as failed. Junk entries are skipped.
 */
export function runActionLines(
  used: ReadonlyArray<{ tool?: unknown; count?: unknown; name?: unknown }> | null | undefined,
  failed?: ReadonlyArray<{ tool?: unknown; count?: unknown; name?: unknown }> | null,
): RunActionLine[] {
  const bad = new Map<string, number>();
  for (const f of Array.isArray(failed) ? failed : []) {
    if (f && typeof f.tool === "string" && f.tool.trim()) bad.set(f.tool, count(f.count));
  }
  const out: RunActionLine[] = [];
  const seen = new Set<string>();
  for (const u of Array.isArray(used) ? used : []) {
    if (!u || typeof u.tool !== "string" || !u.tool.trim() || seen.has(u.tool)) continue;
    seen.add(u.tool);
    const total = count(u.count);
    const nBad = Math.min(bad.get(u.tool) ?? 0, total);
    const ok = toolDidWords(u.tool, total - nBad, u.name);
    if (ok) out.push({ tool: u.tool, text: ok, failed: false });
    const no = toolFailedWords(u.tool, nBad, u.name);
    if (no) out.push({ tool: u.tool, text: no, failed: true });
  }
  return out;
}

/* ----------------------------------------- one step of a run (v1.358.0) */

function lowerFirst(s: string): string {
  return s ? s.charAt(0).toLowerCase() + s.slice(1) : s;
}

/** "a chat search", "an …": the article a noun takes. */
function withArticle(noun: string): string {
  return /^[aeiou]/i.test(noun) ? `an ${noun}` : `a ${noun}`;
}

/**
 * v1.358.0 (wave 8, lane 8C, G19): ONE call of `tool`, as the words after
 * the agent's name in a run's step-by-step log ("Builder searched your
 * chats", "Builder used gmail: search messages", "Builder tried a memory
 * lookup and it failed"). The same words the run card's lines use
 * (toolDidWords / the failed nouns above), so the log never reads a tool id
 * ("Builder used history search").
 *
 * agents/mission.py `tool_line` says a tool its own word table does not
 * know in exactly these words: the Python twin, held equal to this function
 * by ONE fixture (dashboard/__tests__/fixtures/tool-lines-v13580.json,
 * written by tests/test_one_receipt_v13580.py and read back here by
 * __tests__/one-receipt-v13580.test.tsx).
 */
export function toolStepLine(tool: unknown, ok: boolean): string {
  const id = typeof tool === "string" ? tool.trim() : "";
  if (ok) return lowerFirst(toolDidWords(id, 1) ?? `Used ${toolOwnName(id)}`);
  // A tool this file names a call of ("chat search", "file read") fails as
  // that call; any other tool (a custom one, a connected app's) by its own
  // name.
  if (has(AGENT_TOOLS, id) || (sharedKind(id) && KIND_NOUN[sharedKind(id)!])) {
    return `tried ${withArticle(failedNouns(id).noun)} and it failed`;
  }
  return `tried ${toolOwnName(id)} and it failed`;
}
