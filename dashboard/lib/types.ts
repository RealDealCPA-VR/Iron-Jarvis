// Shapes mirror the Iron Jarvis daemon API (FastAPI).

export interface ProviderHealth {
  provider: string;
  available: boolean;
  class: string;
  /** v1.230.0: the logged-in CLI a keyless API provider is served through
   *  ("claude-cli" / "codex-cli"), else null/absent. Same answer /connections
   *  (`source`) and /models (`inherited_from`) give. */
  inherited_from?: string | null;
  /** v1.232.0 (audit R4): the router's circuit breaker for this provider —
   *  `open` while it is in cooldown after repeated failures, `retry_in_s`
   *  the whole seconds left (0 when closed). A turn sent to an open provider
   *  is refused by name with the same seconds, so the composer says it
   *  first. */
  circuit?: { open: boolean; retry_in_s: number };
  /** v1.234.0 (subscription CLI rows only): the CLI binary is on disk. */
  installed?: boolean;
  /** v1.234.0: the CLI's own answer — true / false / null when not confirmed.
   *  `installed && signed_in === false` is the "installed, not signed in"
   *  state Connections and the composer name explicitly. */
  signed_in?: boolean | null;
  detail?: string;
}

export interface Health {
  status: string;
  version: string;
  default_provider: string;
  default_model: string;
  /** The ACTIVE context-spine project new sessions default into (or null). */
  active_project?: { id: string; name: string; root?: string } | null;
  providers: ProviderHealth[];
  /** Harness gaps (fix 1): how many replies the daemon is writing right now
   *  — a chat's and a Build coding session's (the durable turn registry, in
   *  memory). Absent on an older Iron Jarvis. */
  replies?: { chat?: number; build?: number; /** v1.414.0: Build › Code. */ build_app?: number } | null;
  /** v1.455.0 (Wave F, item 11): workflow runs and media jobs working now
   *  (in memory). Absent on an older Iron Jarvis. */
  background?: { workflows?: number; media?: number } | null;
}

export interface Metrics {
  sessions_evaluated: number;
  avg_completion: number;
  avg_tool_success_rate: number;
  avg_latency_s: number;
  total_tool_invocations: number;
  event_count: number;
}

export interface VaultProvider {
  provider: string;
  logged_in: boolean;
}

export interface SessionView {
  id: string;
  /** Context spine: the project this session was tagged into (or null). */
  project_id?: string | null;
  task: string;
  agent_type: string;
  provider: string;
  model: string;
  status: string;
  workspace_path: string;
  summary: string;
  input_tokens?: number;
  output_tokens?: number;
  /** Who dispatched this session (e.g. "job:agents", "schedule:<name>"). */
  origin?: string | null;
  /** How the run ENDED, from the ledger (v1.227.0): a "completed" status can
   *  still be `needs_you` (an ask expired unanswered) or
   *  `completed_with_failures` (a mutating call failed). Null/absent on rows
   *  finalised before the column existed and while the run is live. */
  outcome?: SessionOutcome | null;
  /** How many steps of this run's plan were done but could NOT be checked
   *  (the intelligence plan, release 4): the check itself did not run. Null
   *  or absent for none. The badge then reads "Done, 1 step not checked". */
  unchecked_steps?: number | null;
  /** The ask this run is PAUSED on right now (v1.227.0), or null. Answered
   *  through the same `POST /chat/approvals/{approval_id}` route chat uses. */
  waiting_on?: SessionWaitingOn | null;
  /** v1.298.0 — trust posture. "low" when the run started from an unattended
   *  inbound message, or read content flagged as injection mid-run; under
   *  low trust the run cannot change memory, settings, agents or skills.
   *  Absent/null on rows from before the column existed = today's look. */
  trust?: SessionTrust | null;
  /** Why the run is in low trust ("started from an inbound email message",
   *  "read content flagged as injection from web_fetch"). */
  trust_reason?: string | null;
  /** When trust was LOWERED mid-run (ISO), or null when it started low. */
  tainted_at?: string | null;
  /** v1.351.0 (G18): the roster name the door that started it recorded
   *  ("builder" | "custom:<name>" | "remote:<name>"), or null when none was
   *  recorded (read `agent_type` then). */
  agent_name?: string | null;
  /** v1.351.0 (G18): when a restart (an update, a crash) cut the run off
   *  mid-work (ISO); cleared once continued or dismissed. */
  interrupted_at?: string | null;
  created_at: string;
  finished_at: string | null;
}

/** `Session.trust` (v1.298.0) — see the field's doc above. */
export type SessionTrust = "full" | "low";

/** `Session.outcome` — additive, set at finalize (see SessionStatusBadge). */
export type SessionOutcome = "completed" | "completed_with_failures" | "needs_you";

/** `Session.waiting_on` — the pending ask a paused run is blocked on. */
export interface SessionWaitingOn {
  approval_id: string;
  tool: string;
  /** v1.247.0: calls one answer covers (a batched ask). */
  count?: number;
  /** v1.299.0: the daemon offers "always" — allow this call AND keep
   *  allowing exactly these arguments in this run's scope for 30 days.
   *  Absent/false = the three answers of today. */
  can_always?: boolean;
  /** v1.505.0: "schedule" | "workflow" when "Always" is kept on one. */
  always_scope?: string;
  /** v1.299.0: sha256 over tool + canonical args (never the redacted display). */
  args_hash?: string;
  /** v1.352.0 (G25): can the action be undone (the daemon's verdict, the
   *  same one the ask's own event carries)? Absent = nothing to say. */
  reversible?: boolean;
  /** v1.455.0 (Wave F, item 13): why it asks and who ("model" |
   *  "iron_jarvis"), when the daemon says. Read through lib/askWhy. */
  why?: string;
  asker?: string;
}

export interface AgentRun {
  id: string;
  session_id: string;
  parent_id: string | null;
  agent_type: string;
  provider: string;
  model: string;
  state: string;
  steps: number;
  result: string;
  created_at: string;
  finished_at: string | null;
}

export interface ToolInvocation {
  id: string;
  session_id: string;
  agent_run_id: string;
  tool: string;
  args_json: string;
  verdict: string;
  ok: boolean;
  output: string;
  /** v1.232.0 (audit T5): how confined the call was, when the tool says —
   *  "sandbox" (Docker), "native-unconfined" (the policy asked for isolation
   *  and the native runtime could not give it), "native". Absent/null for
   *  tools with no runtime to report. */
  confinement?: string | null;
  created_at: string;
}

export interface Transcript {
  runs: AgentRun[];
  tools: ToolInvocation[];
  /** v1.504.0 (north-star plan 4.9): N when this run's details were removed
   *  by the "Keep activity history" clean-up after N days (its final answer
   *  is kept); null otherwise. */
  details_removed_after_days?: number | null;
}

export interface SessionDetail {
  session: SessionView;
  transcript: Transcript;
}

export interface Evaluation {
  completion: number;
  tool_success_rate: number;
  tool_calls: number;
  step_count: number;
  latency_s: number;
  cost?: number;
  review_acceptance?: number | null;
  [k: string]: unknown;
}

export interface Trace {
  type: string;
  ts: string;
  payload: Record<string, unknown>;
}

export interface Review {
  changed_files: string[];
  diff: string;
  risk: string;
  branch?: string;
  summary?: string;
  session_id?: string;
  [k: string]: unknown;
}

export interface MemoryResult {
  layer: string;
  key: string;
  text: string;
  score: number;
}

export interface Skill {
  name: string;
  description: string;
  /** Where the skill came from: builtin | user | claude | codex | custom. */
  source?: string;
  /** v1.297.0 (skill curator): who wrote it — the user, an agent mid-run, or
   *  an accepted learning-loop proposal. Absent on an older daemon. */
  created_by?: "user" | "agent" | "proposal" | "recording";
  /** v1.297.0: a pinned skill is never swept into the archive. */
  pinned?: boolean;
}

export interface SkillDetail extends Skill {
  instructions: string;
}

/** A learned-skill draft awaiting review (the skill learning loop, v1.135). */
export interface SkillProposal {
  id: string;
  /** "create" = a brand-new skill distilled from finished sessions;
   *  "refine" = an improvement to an existing skill that underperformed. */
  kind: "create" | "refine";
  skill_name: string;
  description: string;
  /** Full SKILL.md content (frontmatter + playbook) the approval would write. */
  body_md: string;
  /** Refine only: the current on-disk body, for the before/after diff. */
  prev_body_md?: string | null;
  /** Next leaps 19-c: "Used only in the folders of Hartleys." for a draft
   *  made for ONE client (absent for everyone's). */
  client_line?: string;
  status: "pending" | "approved" | "rejected";
  created_at?: string;
  decided_at?: string | null;
  [k: string]: unknown;
}

/** Rolling per-skill outcome stats maintained by the skill learning loop. */
export interface SkillStat {
  skill_name: string;
  use_count: number;
  avg_score: number | null;
  success_rate: number | null;
  last_used_at?: string | null;
}

/** GET /skills/learning — loop settings + review-queue summary. */
export interface SkillLearningOverview {
  enabled: boolean;
  auto_approve: boolean;
  proposals: SkillProposal[];
  stats: SkillStat[];
  pending_candidates?: number;
  [k: string]: unknown;
}

export interface WorkflowRun {
  id?: string;
  workflow_name?: string;
  status?: string;
  /** Context spine: the active project at run time (or null). */
  project_id?: string | null;
  session_ids_json?: string;
  started_at?: string;
  created_at?: string;
  /** Idea 39 (39-a): a run from a chat: where its end is reported. */
  reports_to?: { thread_id: string; title: string } | null;
  [k: string]: unknown;
}

/** ONE step shape for every workflow surface (v1.170.0). The engine's real
 * 9-field Step (engine.py:59-76); this type used to be re-declared in five
 * frontend places with drift between them. All fields beyond `name` optional
 * — the engine coerces absent kind→agent, on_failure→halt. */
export interface WorkflowStep {
  name: string;
  kind?: "agent" | "tool" | "ask" | "notify" | "if" | "for_each" | "wait_until" | string;
  agent?: string;
  task?: string;
  tool?: string | null;
  args?: Record<string, unknown>;
  message?: string;
  on_failure?: "halt" | "retry" | "skip" | string;
  group?: string | null;
  /** Idea 09 (09-a), an If: what it checks ({left, op, right}, or all/any). */
  condition?: Record<string, unknown>;
  /** A For each: what it works through ({files: {folder, glob}} | {from}). */
  over?: Record<string, unknown>;
  /** An If's Then lane, or a For each's steps. */
  steps?: WorkflowStep[];
  /** An If's Otherwise lane. */
  else_steps?: WorkflowStep[];
  /** A For each: how many items it works through (default 200). */
  max_items?: number;
  /** A For each: how many items at once (1 to 4). */
  parallel?: number;
  /** Idea 09 (09-c), a Wait until: what it waits for ({time}|{file}|{start}|
   *  {check}), at most how many minutes (default 43200, 30 days), and what
   *  happens when that passes ("fail" or "continue"). */
  until?: Record<string, unknown>;
  timeout_minutes?: number;
  on_timeout?: "fail" | "continue" | string;
}

/** ONE terminal-status set for run polling (v1.170.0) — the canvas, the draft
 * card, and the run history each kept their own copy with different contents.
 * `waiting` (parked on an ask) and `resuming` (answer claimed) are NOT
 * terminal; keep polling through both. */
export const WORKFLOW_RUN_TERMINAL = new Set<string>([
  "completed",
  // v1.446.0 (review item 22): finished, but a step it went on past failed.
  "completed_with_failures",
  "failed",
  "cancelled",
  "interrupted",
  "error",
]);

export interface Tool {
  name: string;
  description: string;
  input_schema?: unknown;
}

export interface IJEvent {
  id: string;
  type: string;
  session_id: string | null;
  ts: string;
  payload: Record<string, unknown>;
}

/* ---- Audit timeline + time-travel (TX-01) -------------------------------- */
/**
 * One row of the canonical audit timeline (`GET /audit`) — a unified projection
 * over the event log + tool ledger. `kind` is the coarse lane:
 * tool | token | decision | lifecycle | action.
 */
export interface AuditEntry {
  id: string;
  ts: string;
  kind: string;
  actor: string;
  session_id: string | null;
  project_id?: string | null;
  tool?: string | null;
  verdict?: string | null;
  ok?: boolean | null;
  input_tokens?: number | null;
  output_tokens?: number | null;
  cost_usd?: number | null;
  /** Recorded reversible at capture time (an inverse was journaled). */
  reversible?: boolean;
  /** Eligible to undo RIGHT NOW (reversible AND not yet undone). */
  undoable?: boolean;
  /** This action's inverse has actually been applied (do NOT infer from flags). */
  undone?: boolean;
  summary?: string;
  payload?: Record<string, unknown>;
  /** v1.351.0 (G04): the raw event type ("session.completed", …) on every
   *  entry; GET /audit takes a comma-separated list of them in `type`. */
  type?: string;
}

export interface AuditTimeline {
  entries: AuditEntry[];
  /** Keyset cursor: pass as `before=` to fetch older entries (null at the end). */
  next_cursor: string | null;
  /** Total matching rows — present only on the first page (no `before`). */
  total?: number;
}

/** Result of reversing an action (`POST /undo/{action_id}`). */
export interface UndoResult {
  undone: string;
  undo_invocation_id: string;
  tool: string;
  output: string;
}

/* ---- Secrets ------------------------------------------------------------- */
export interface SecretMeta {
  name: string;
  kind: string;
  description: string;
  has_value: boolean;
  updated_at: string | null;
}

/* ---- Integrations -------------------------------------------------------- */
export interface Integration {
  id: string;
  kind: string;
  display_name: string;
  enabled: boolean;
  configured: boolean;
  required_secrets: string[];
  /** v1.459.0: what is saved (names and addresses only, masked); absent
   *  from an older daemon. */
  config?: Record<string, unknown>;
}

export interface IntegrationTestResult {
  ok: boolean;
  detail: string;
}

/* ---- Communication channels --------------------------------------------- */
export interface NotifyResult {
  ok: boolean;
  detail: string;
}

/* ---- Webhooks ------------------------------------------------------------ */
export interface WebhookLastDelivery {
  at?: string;
  event_type?: string;
  ok?: boolean;
  signed?: boolean;
  status_code?: number | null;
  blocked?: boolean;
  error?: string;
}

export interface Webhook {
  slug: string;
  direction: string;
  target_url: string | null;
  event_types_json: string | null;
  enabled: boolean;
  created_at?: string | null;
  last_delivery?: WebhookLastDelivery | null;
  [k: string]: unknown;
}

/* ---- File search --------------------------------------------------------- */
export interface FileSearchResult {
  path: string;
  line?: number | null;
  text?: string | null;
  root?: string | null;
}

export interface Drive {
  path: string;
  label: string;
  /** "local" | "network" | "removable" — pickers badge network letters. */
  kind?: string;
}

/* ---- Terminals (live shell sessions) ------------------------------------- */
/** A live terminal session as reported by the daemon (`session.info()`). */
export interface TerminalInfo {
  id: string;
  cwd: string;
  shell: string;
  argv: string[];
  cols: number;
  rows: number;
  alive: boolean;
  exit_code: number | null;
  /** True when running on a pipe-based shell (no full TTY) — fallback path. */
  degraded?: boolean;
  /** What this pane's harness may reach through Jarvis (v1.238.0). Absent on a
   *  pane created before the field existed, which reads as nothing granted —
   *  no pane gains a capability by upgrade. Browser is ENFORCED (v1.238.0);
   *  Memory is enforced from v1.290.0 only for what a program launched in the
   *  pane can read through Jarvis's MCP link (memory_search, memory_read,
   *  ltm_search — read-only), never the pane's own chat. Files, Shell and
   *  Extensions are recorded and displayed, and the rail's copy says so rather
   *  than implying a gate that is not there. */
  capabilities?: PaneCapabilities;
  /** v1.245.0: the CLI that was running in this pane before Iron Jarvis
   *  restarted (the shell came back fresh), and the command that picks its
   *  last conversation back up ("" when there is nothing to resume). */
  resume_cli?: string | null;
  resume_command?: string;
  created_at: string;
}

/** The five per-pane capability boxes, in D20's order. Server-side is the only
 *  authority: the checkbox writes PATCH /terminals/{id} and nothing more. */
export interface PaneCapabilities {
  files?: boolean;
  shell?: boolean;
  browser?: boolean;
  extensions?: boolean;
  memory?: boolean;
}

/** A shell available on the host (`GET /terminals/shells`). */
export interface Shell {
  name: string;
  argv: string[];
}

/** An AI coding CLI (Claude Code, Codex, …) detected on this machine. */
export interface AiCli {
  id: string;
  label: string;
  command: string; // exact text to type into the shell
  provider: string;
  url: string; // install/docs page (for ones not yet installed)
  installed: boolean;
  path?: string | null;
  /**
   * The exact "run without permission prompts" flag Creative Studio appends
   * when Autopilot is on — "" for a CLI that has none. Served by the daemon
   * (terminals/ai_clis.AUTOPILOT_FLAGS) so the UI names the flag it will
   * ACTUALLY pass; the checkbox used to describe this in prose and the prose
   * went stale on both CLIs. ABSENT on older daemons.
   */
  autopilot_flag?: string;
}

/* ---- Filesystem directory browser (terminals tree panel) ----------------- */
/** A single directory child surfaced by the on-demand tree lister. */
export interface FsEntry {
  name: string;
  path: string; // absolute
  is_dir: boolean;
  is_project: string | null; // project type ("git"|"python"|"node"|…) when a project root
  size: number | null; // byte size for files; null for directories
}

/** One level of a directory listing (`GET /fs/list`). */
export interface FsListing {
  path: string;
  parent: string | null;
  entries: FsEntry[];
  /** True when the folder holds MORE children than the listing cap (2000) —
   *  the entries shown are a partial view. Absent on older daemons. */
  truncated?: boolean;
}

/* ---- Schedules ----------------------------------------------------------- */
/** A proposed (unsaved) workflow — chat's workflow_draft exit tool and the
 * thread-crystallize endpoint both return this shape (v1.120.0). */
export interface WorkflowDraftStep {
  name: string;
  agent: string;
  task: string;
  tool?: string | null;
  /** v1.121.0 — agent | tool | ask | notify (absent = agent). */
  kind?: string;
  message?: string;
}
export interface WorkflowDraft {
  name: string;
  description: string;
  steps: WorkflowDraftStep[];
  /** Rides along from a crystallized thread so Save can pin the workflow. */
  project_id?: string | null;
}

export interface Schedule {
  /** Leap 06-c: what it waits for, and "Changed since rehearsal". */
  rehearse?: unknown;
  name: string;
  cron: string;
  kind: string;
  enabled: boolean;
  /** Next leaps 38-a: paused until this day (the scheduler's wall clock), then
   *  on again by itself; null/absent = paused until turned on. */
  resume_at?: string | null;
  next_run: string | null;
  last_run: string | null;
  trigger_type?: string;
  run_at?: string | null;
  interval_seconds?: number | null;
  payload_json?: string;
  // v1.119.0 outcome truth: how the last fire went + the session it spawned.
  last_status?: string;
  last_detail?: string;
  last_session_id?: string;
  // v1.299.0 schedule knobs — payload keys the GET rows now surface. Every
  // one optional: a row from an older daemon has none of them.
  /** Skills the fire's agent always carries (validated server-side). */
  skills?: string[];
  /** The folder the agent runs in; a rules file (AGENTS.md / .ironjarvis.md)
   *  in it loads into the run. */
  workspace_root?: string;
  /** Another schedule whose last result is handed to this one. */
  context_from?: string;
  /** A command run BEFORE the agent, through the shell tool's confinement. */
  script?: ScheduleScript | null;
  /** Skip the lessons/memory/fabric injection for this fire. */
  skip_memory?: boolean;
  /** 10-c: "Send its files to my phone" (off unless ticked). */
  send_files?: boolean;
  /** Idea 39 (39-a): the record's id and the chat it reports to (null =
   *  none: made on this page, or Stop reporting). */
  id?: string;
  reports_to?: { thread_id: string; title: string } | null;
  /** Idea 39 (39-c): when it reports ("always", "changed",
   *  "changed_brief"); absent on an older daemon (every time). */
  report_when?: string;
  [k: string]: unknown;
}

/** `Schedule.script` — the pre-run command (v1.299.0). */
export interface ScheduleScript {
  command: string;
  /** Seconds; the daemon caps it at 120. */
  timeout_s?: number;
  cwd?: string;
}

/* ---- Standing grants (v1.299.0) ------------------------------------------ */
export type GrantScopeKind = "goal" | "agent" | "project" | "chat";

/** One row of GET /grants — an "always" answer, or a goal-ladder grant. */
export interface StandingGrant {
  id: string;
  scope_kind: GrantScopeKind;
  scope_id: string;
  tool: string;
  /** "" = any arguments (goal-ladder per-tool grants only). */
  args_hash: string;
  /** Redacted one-line description of the arguments. */
  label: string;
  /** Who made it ("user" on a card; "rehearsal" = Keep it on a rule's
   *  rehearsal, leap 05-c). Absent on an older daemon. */
  created_by?: string;
  created_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  uses: number;
  last_used_at: string | null;
}

/** A goal's EXACT grant offer (v1.299.0) — `grant_offers_exact` on the goal
 *  row, beside the per-tool names in `grant_offers`. Sent to
 *  PATCH /goals/{id}/grants as `add_exact: [{tool, args_hash, label}]`. */
export interface GrantOffer {
  tool: string;
  args_hash: string;
  label?: string;
  /** The receipts behind the offer (every ask approved). */
  asked?: number;
  approved?: number;
}

/** One tool of an MCP pack as GET /mcp/servers lists it (v1.299.0). */
export interface McpToolRow {
  name: string;
  write_like?: boolean;
  /** Appeared (or changed shape) AFTER the pack was first trusted — asks
   *  until POST /mcp/servers/{name}/tools/{tool}/trust clears it. */
  quarantined?: boolean;
}

/* ---- Long-term memory ---------------------------------------------------- */
export interface LtmResult {
  title: string;
  snippet: string;
  ref: string;
  source: string;
}

export interface LtmSource {
  name: string;
  kind: string;
  path?: string;
  database_id?: string;
  token_secret?: string;
  host?: string; // ssh host (remote sources)
  port?: number;
  username?: string;
  created_at?: string | null;
  [k: string]: unknown;
}

/* ---- Models -------------------------------------------------------------- */
export interface ModelOption {
  provider: string;
  model: string;
  /** Whether this entry's provider is actually connected/configured now. */
  available?: boolean;
  /** Friendly display name (custom endpoints, detected CLIs) — pickers show it
   *  instead of a raw provider id like "fleet-a1b2c3". */
  name?: string;
  /** Where the entry came from ("endpoint", "cli", …) — display hints only. */
  source?: string;
  /** WHERE IT RUNS (v1.148.0): "local" = the user's own hardware, "cli" = a
   *  flat-rate subscription CLI, "api" = a metered hosted API. Same
   *  classification /health serves, from one definition on the daemon. */
  kind?: "local" | "cli" | "api";
  /** v1.352.0 re-review (G21): whether this row's model really stays on the
   *  user's own network (the predicate the reply's receipt reads). `kind`
   *  is the routing class, so an endpoint the user pointed at a cloud
   *  server is still "local" there; this says it is not. Absent on an older
   *  daemon (the class decides, as before). */
  on_this_network?: boolean;
  /** Parameter count in billions, parsed from the model id — orders a local
   *  fleet smallest-first. Absent when the id doesn't state one. */
  size_b?: number | null;
  /** v1.263.0: the reasoning levels this model offers ("low" | "medium" |
   *  "high"), from the daemon's one table. Empty or absent = no such knob, so
   *  the composer shows no control for it. */
  reasoning?: string[];
  /** v1.330.0: the level this model runs at when NO level is sent: "low" |
   *  "medium" | "high", "off" (does not think unless asked) or "auto" (thinks
   *  as much as it decides). "" or absent = unknown (the vendor documents no
   *  default, or an older daemon), so the chip keeps its plain label. */
  reasoning_default?: string;
  /** v1.230.0: a keyless API provider served through the logged-in CLI names
   *  it here ("claude-cli" / "codex-cli") — flat-rate, so pickers label it
   *  "included", never "metered". Null/absent otherwise. */
  inherited_from?: string | null;
  /* --- v1.300.0: the Claude subscription's live picker (claude-cli, and a
   *  keyless "anthropic" served by it). All optional — absent is today's look. */
  /** Human name from the account's picker ("Opus 5.5") — menus show it in
   *  place of the raw id, and the filter matches it too. */
  label?: string;
  /** One-line description from the picker. */
  description?: string;
  /** Context window in tokens, when the picker states it (null = unknown). */
  context_window?: number | null;
  /** The model draws from pay-as-you-go usage credits on this plan. */
  usage_credits?: boolean;
  /** The CLI's own `--model` value for this row. */
  native?: string;
  /** The account pinned this model in its picker. */
  pinned?: boolean;
  /** v1.640.0: newer models ("Opus 5.5") this PC's Claude Code does not offer
   *  yet because it is out of date. On claude-cli rows; absent = up to date. */
  cli_newer?: string[];
  /** Next leaps 42-a: the paired computer that shares this model ("desk")
   *  when `source` is "peer"; the row's `label` reads "qwen3-coder · on
   *  desk". Absent for every other row. */
  peer?: string;
  /** Phase 3 (v1.791.0): cached loaded-in-memory flag for local/endpoint models. */
  loaded?: boolean | null;
  /** Per-model tool-use capability (true/false/null = unknown) for local/endpoint models. */
  tool_use?: boolean | null;
  /** Per-model vision capability (true/false/null = unknown) for local/endpoint models. */
  vision?: boolean | null;
}

/* ---- Turn usage (v1.300.0) ----------------------------------------------- */
/** Token accounting for one chat turn — the stream's done frame and the POST
 *  /chat response may both carry it. `cost_usd` on a subscription turn is the
 *  LIST-PRICE EQUIVALENT (what the same tokens would cost on the metered API),
 *  never money spent. */
export interface TurnUsage {
  input_tokens?: number;
  output_tokens?: number;
  cache_read_input_tokens?: number;
  cache_creation_input_tokens?: number;
  cost_usd?: number;
  /** Phase 3 (v1.791.0): local-model prompt prefill speed (tok/s), when reported. */
  prefill_tok_s?: number;
  /** Phase 3 (v1.791.0): local-model output decode speed (tok/s), when reported. */
  decode_tok_s?: number;
  /** True only when the Claude SUBSCRIPTION served the turn: `cost_usd` is
   *  then a list-price equivalent, not money. Metered turns omit it; mock
   *  and local turns carry `cost_usd: 0`. */
  list_price_equivalent?: boolean;
}

/** The one explanation of a subscription cost figure (v1.300.0) — the turn
 *  receipt's "~$x list" and the Usage page's subscription rows carry it.
 *  IJ harness phase 2: a codex-cli (ChatGPT plan) figure is one too, so the
 *  words name no vendor. */
export const LIST_PRICE_TITLE =
  "list-price equivalent — included in your subscription, not billed";

const TURN_USAGE_KEYS = [
  "input_tokens",
  "output_tokens",
  "cache_read_input_tokens",
  "cache_creation_input_tokens",
  "cost_usd",
  "prefill_tok_s",
  "decode_tok_s",
] as const;

/** Decode a wire `usage` object: ONLY the listed keys, ONLY finite
 *  non-negative numbers, plus `list_price_equivalent` as a BOOLEAN only.
 *  Anything else (a string, NaN, a negative, an
 *  unknown key) is dropped; nothing left → undefined. Crosses a JSON
 *  boundary, so the type alone is not a guarantee. */
export function turnUsageFrom(raw: unknown): TurnUsage | undefined {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const src = raw as Record<string, unknown>;
  const out: TurnUsage = {};
  let any = false;
  for (const k of TURN_USAGE_KEYS) {
    const v = src[k];
    if (typeof v === "number" && Number.isFinite(v) && v >= 0) {
      out[k] = v;
      any = true;
    }
  }
  if (typeof src.list_price_equivalent === "boolean") {
    out.list_price_equivalent = src.list_price_equivalent;
    any = true;
  }
  return any ? out : undefined;
}

/* ---- Projects (context spine) -------------------------------------------- */
export interface Project {
  id: string;
  name: string;
  brief: string;
  root: string;
  status: string; // active | archived
  created_at: string;
  session_count?: number;
  /** Knowledge items grounding this project (GET /projects). */
  knowledge_count?: number;
  /** Whether the project's folder still exists on disk (GET /projects). A
   *  moved/deleted root breaks file tasks — the tile flags it. */
  root_exists?: boolean;
  /** Per-project pinned defaults (workspace fields, present on GET). */
  default_provider?: string;
  default_model?: string;
  instructions?: string;
  /** Whether this is the ACTIVE project new sessions default into. */
  active?: boolean;
}

/* ---- Connections (LLM connect: API key + OAuth) -------------------------- */
export interface Connection {
  provider: string;
  display_name: string;
  method: "api_key" | "oauth" | "browser";
  /** A provider may support BOTH account-login (OAuth) and an API key. */
  supports_oauth?: boolean;
  supports_api_key?: boolean;
  oauth_help?: string;
  key_help?: string;
  /** Manual-code OAuth (Anthropic): the provider shows a code to paste back. */
  oauth_manual_code?: boolean;
  connected: boolean;
  /** "connected" | "disconnected" | "needs_auth" | "no_tools".
   *  v1.172.0 `no_tools`: the connection EXISTS (and survives restarts) but
   *  zero tools loaded, so the model can call nothing through it. `connected`
   *  stays true — the capability truth is here and in `tools_loaded`. */
  status: string;
  /** Why a non-green status holds, in the user's words (v1.172.0). */
  detail?: string;
  account: string;
  /** Where "connected" comes from (v1.230.0): "vault", "environment",
   *  "inherited from claude-cli" / "codex-cli", or "" when not connected. */
  source?: string;
  /** How a stored credential was made (v1.355.0): "oauth" | "api_key", ""
   *  otherwise. `method` is the card's PRIMARY way (Google's is now
   *  "api_key"), so the method chip reads this (ConnectionsPage
   *  authMethodShown). Absent on an older daemon. */
  connected_via?: string;
  scopes: string[];
}

export interface ConnectionTestResult {
  ok: boolean;
  detail: string;
  kind?: string;
  title?: string;
  fix?: string;
  technical?: string;
}

export interface OAuthStart {
  authorization_url: string;
  state: string;
}

/** Message the daemon's OAuth callback posts back to the dashboard window. */
export interface OAuthMessage {
  type: "ironjarvis-oauth";
  provider: string;
  ok: boolean;
}

/* ---- Onboarding / first-run / doctor ------------------------------------- */
export interface OnboardingStep {
  key: string; // connect_ai | first_session | work_with_document | teach_style | set_up_voice | connect_apps
  title: string;
  detail: string;
  done: boolean;
  action: string;
  /** Optional steps (e.g. set_up_voice, connect_apps) never gate first_run or become next_step. */
  optional?: boolean;
  /** v1.353.0: where the step is done, when the daemon names it
   *  (connect_apps → "/marketplace", the Directory). */
  href?: string;
}

/** Server-side dictation readiness, surfaced on GET /onboarding. */
export interface OnboardingVoice {
  available: boolean;
  backend: string | null; // "openai" | "custom" | null
}

export interface DoctorCheck {
  name: string;
  ok: boolean;
  detail: string;
  fix: string;
  level?: string; // "required" | "recommended"
}

export interface Doctor {
  ok: boolean;
  checks: DoctorCheck[];
}

export interface Onboarding {
  version: string;
  first_run: boolean;
  doctor: Doctor;
  checklist: OnboardingStep[];
  next_step: OnboardingStep | null;
  /** Voice readiness (daemon speech-to-text backend presence). Absent on older daemons. */
  voice?: OnboardingVoice;
}

/* ---- Documents ----------------------------------------------------------- */
export interface DocumentRead {
  path: string;
  text: string;
  /** How the text came to be (or why it couldn't) — e.g. "scanned PDF — text
   *  recovered via OCR (2 of 2 pages transcribed)". "" when a plain extract. */
  note?: string;
}

export interface DocumentWriteResult {
  path: string;
  bytes: number;
}

/* ---- Learning / lessons -------------------------------------------------- */
/** A distilled lesson the agent carries forward. `source` ∈ feedback|reflection|preference. */
export interface Lesson {
  text: string;
  source: string;
  weight: number;
  scope: string;
  created_at: string;
  id?: string;
}

export interface FeedbackResult {
  id: string;
  rating: string;
}

/* ---- Computer use (opt-in browser/desktop control; allowlist + approval) - */
export interface ComputerUseStatus {
  enabled: boolean;
  domain_allowlist: string[];
  action_allowlist: string[];
  isolation: string;
  max_steps: number;
  max_retries: number;
  pending_approvals: number;
}

/** A human-in-the-loop approval gate for a sensitive/destructive action. */
export interface Approval {
  id: string;
  run_id: string;
  action_json: string; // JSON of the proposed Action
  reason: string;
  status: string; // pending | approved | denied
  created_at: string;
}

/* ---- Your browser (the user's own Chrome/Edge, via the browser add-on) ---- *
 * v1.235.0. Distinct from Computer use above: that drives a SEPARATE headless
 * Chromium through Playwright, this drives the browser the user is logged into.
 * "add-on", never "extension" — in this product an extension is an MCP server. */

/** GET /browser/status — the Your browser card's whole truth. Never fails; it
 *  degrades to `connected: false` rather than erroring. */
export interface BrowserStatus {
  connected: boolean;
  /** off | read_only | interactive — `config.browser_access`, read live. */
  access: string;
  host_permission: boolean;
  extension_id: string;
  /** The id the daemon EXPECTS — public, and always present, unlike
   *  `extension_id`, which is whatever is connected right now. */
  expected_extension_id: string;
  /** v1.259.0: which browser paired ("Microsoft Edge" / "153"). Empty or absent
   *  means the add-on did not say — unknown, never assumed to be Chrome. */
  browser_name?: string;
  browser_version?: string;
  /** v1.261.0: the browsers the daemon found INSTALLED on this machine
   *  ("Google Chrome", "Microsoft Edge"), Chrome first — so the guided setup
   *  writes its steps for the browser the user actually has. Absent on an
   *  older daemon; empty when none was found. */
  installed_browsers?: string[];
  paired: boolean;
  /** The ABSOLUTE folder on this machine that Chrome's Load unpacked must be
   *  pointed at (v1.239.0) — the daemon's own `onboarding.doctor.browser_addon_dir()`,
   *  which is the packaged `<resources>/browser-addon` in an installed app and
   *  `extensions/chrome` in a checkout. `""` means this install could not find the
   *  add-on at all, and the card says so instead of printing a folder NAME the
   *  file picker cannot resolve. Optional because a daemon older than v1.239.0
   *  does not send the field. */
  addon_dir?: string;
  active_tab: BrowserTab | null;
  pending_pairing: BrowserPendingPairing | null;
  last_error: string | null;
  /** The time-boxed setup window opened by `POST /browser/setup/arm`
   *  (v1.240.0). While it is armed, a pending pairing from the PINNED add-on
   *  identity is completed with no second click and the host-permission
   *  directive goes out the moment the socket adopts. Optional because a daemon
   *  older than v1.240.0 does not send the field, and absent is not the same as
   *  `{armed: false}`: the first means "this install cannot arm", the second
   *  means "it can, and it is not armed right now". */
  setup?: BrowserSetupWindow;
}

/** The setup window, as the daemon reports it. `expires_in_s` counts down and
 *  is meaningless when `armed` is false. */
export interface BrowserSetupWindow {
  armed: boolean;
  expires_in_s: number;
}

/** One row of the user's real browser, as the add-on reports it. `title`/`url`
 *  are null — not "" — while site access has not been granted, because Chrome
 *  hands the add-on empty strings for both and pretending they are titles is how
 *  a card ends up displaying a blank tab as a real one. */
export interface BrowserTab {
  id: number;
  title: string | null;
  url: string | null;
  active?: boolean;
  window_id?: number;
  status?: string;
  needs_host_permission?: boolean;
  supported?: boolean;
}

/** A socket held in the restricted pairing state, waiting for the card. */
export interface BrowserPendingPairing {
  request_id: string;
  first_seen_at: string;
  /** The Chrome identity of the caller asking to pair, "" when it did not say.
   *  Pairing needs no credential by design, so this is the ONLY thing that tells
   *  the real add-on from an impostor and the card must show it. */
  extension_id: string;
}

/** POST /browser/test — a read-only round trip, never a mutation. */
export interface BrowserTestResult {
  ok: boolean;
  detail: string;
  /** The BROWSER_* code behind a failure (v1.239.0). RENDERED by the card, in its
   *  own chip beside the sentence (`browser-test-code`), so two refusals that
   *  wear the same prose are still distinguishable — by the user reading it, and
   *  in whatever they paste into a bug report. The success body carries `""` and a
   *  daemon older than v1.239.0 carries nothing at all; both mean "no code", and
   *  the chip is then absent rather than empty. */
  code?: string;
  round_trip_ms: number;
  active_tab: BrowserTab | null;
}

/* ---- Agents -------------------------------------------------------------- */

/** How a custom agent asks before acting (v1.295.0). "" = the daemon's usual
 *  approval flow; the other two are the employee's standing instruction. */
export type AgentApprovalMode = "" | "approve_for_me" | "always_ask";

/**
 * A custom agent's MONTHLY ALLOWANCE and how much of it is spent (v1.295.0).
 * Served on GET /agents rows and GET /agents/roster rows as `allowance`, or
 * null when the daemon has nothing to say. A bound of 0 means "no bound" on
 * that axis; `status` is "unlimited" when NEITHER axis is bounded, and the UI
 * then shows nothing — a meter with no ceiling is not information.
 */
export interface AgentAllowance {
  /** The month this reading is for, "YYYY-MM". */
  month: string;
  /** Token bound for the month; 0 = unbounded. */
  tokens: number;
  /** Dollar bound for the month; 0 = unbounded. */
  usd: number;
  spent_tokens: number;
  spent_usd: number;
  /** Runs counted against this month. */
  runs: number;
  /** Percent of the tighter bound used, or null when unbounded. */
  pct: number | null;
  left_tokens: number | null;
  left_usd: number | null;
  status: "unlimited" | "ok" | "warning" | "exhausted";
  /** Next leaps 46-b: at this month's pace, the day of the month it uses its
   *  allowance up (an estimate); null / absent = nothing to say. */
  runs_out_day?: number | null;
}

/** Why and when a custom agent was paused (v1.295.0); null = working. */
export interface AgentPause {
  reason: string;
  /** ISO time the pause was set. */
  at: string;
}

export interface DynamicAgent {
  name: string;
  description: string;
  provider?: string;
  model?: string;
  /** The agent's own base type ("builder", "planner", …) — what it inherits. */
  base_type?: string;
  system_prompt?: string;
  /* ---- v1.295.0 employee fields. EVERY ONE IS OPTIONAL: a daemon older
     than v1.295.0 omits them all, and the Agents page then renders exactly
     the card it rendered before — no badge, no meter, no pause control. ---- */
  /** Standing approval posture; absent/"" = ask as usual. */
  approval_mode?: AgentApprovalMode;
  /** Per-run step budget, or null for the configured default. */
  max_steps?: number | null;
  /** Who this agent reports to: "" = the user, a builtin name ("builder"),
   *  or "custom:<name>" for another custom agent. */
  reports_to?: string;
  /** Skill names granted to this agent. */
  skills?: string[];
  /** Tools this agent must NOT use, applied after the allowlist resolves. */
  deny_tools?: string[];
  /** Set while the agent is on a day off; null/absent = working. */
  paused?: AgentPause | null;
  /** This month's allowance reading, or null when the daemon reports none. */
  allowance?: AgentAllowance | null;
  /**
   * The STORED allowlist, exactly as saved. Empty means "not specified", NOT
   * "no tools" — the daemon resolves an empty list to the base type's roster
   * (v1.178.0). This is the field the Agents page PATCHes back, so it must
   * keep round-tripping the stored value; writing the inherited roster here
   * would freeze inheritance into an explicit allowlist on the first
   * unrelated save.
   */
  tools?: string[];
  /**
   * What the agent ACTUALLY holds, inheritance resolved — read-only, never
   * PATCHed back. Render THIS wherever the user is told what an agent can do:
   * showing `tools` alone said "no tools" about an agent that works, which is
   * the bug this pair of fields exists to close. ABSENT on older daemons.
   */
  effective_tools?: string[];
  /* ---- v1.394.0 (the model team). OPTIONAL like the job card: an older
     daemon omits them and the card reads as before. ---- */
  /** Team roles (lib/teamRoles): one or more make the agent a team member. */
  roles?: string[];
  /** The Iron-Proxy account its runs use ("" = Iron-Proxy's pick). */
  account?: string;
}

export interface AgentsResponse {
  builtin: string[];
  dynamic: DynamicAgent[];
}

/* -------------------------------------------------------------------------- */
/*  v1.290.0 — Safety checks (detections) + other agents' history             */
/* -------------------------------------------------------------------------- */

/** One normalized agent action (the shape the detections engine scans and the
 *  history reader emits). Every key but `action` and `session_id` is optional. */
export interface AgentEvent {
  action:
    | "command.executed"
    | "file.read"
    | "file.write"
    | "file.delete"
    | "network.request"
    | "tool.called"
    | "approval.denied"
    | "prompt.submitted"
    | "response.completed"
    | string;
  session_id: string;
  source?: "ironjarvis" | "claude-code" | "codex" | string;
  ts?: string | null;
  tool?: string;
  command?: string;
  path?: string;
  url?: string;
  /** Tool output / prompt / response text, truncated server-side (4000 chars). */
  text?: string;
  ok?: boolean | null;
  ref?: string;
  /** v1.290.0: the Claude Code subagent transcript this event came from. */
  subagent?: string;
}

export type DetectionSeverity = "low" | "medium" | "high" | "critical";

/** GET /detections/findings -> findings[] (Finding.to_dict()). */
export interface DetectionFinding {
  rule_id: string;
  title: string;
  severity: DetectionSeverity | string;
  category?: string;
  description?: string;
  /** Plain-words why this fired. */
  reason: string;
  session_id: string;
  source: "ironjarvis" | "claude-code" | "codex" | string;
  /** How many times the rule matched in that session. */
  count?: number;
  first_ts?: string | null;
  last_ts?: string | null;
  /** The evidence events. The BELL's copy (detection.finding) carries only
   *  action, tool, ref and path — never command, url or text — so nothing
   *  reading an event payload may assume those exist. */
  events: AgentEvent[];
}

export interface DetectionFindingsResponse {
  findings: DetectionFinding[];
  count: number;
  /** How many ledger events the scan read — the empty state's "N checked". */
  events_scanned: number;
  session_id: string | null;
  hours: number | null;
}

/** GET /detections/rules -> rules[] (Rule.summary()). */
export interface DetectionRule {
  id: string;
  title: string;
  severity: DetectionSeverity | string;
  description: string;
  category?: string;
  kind?: "match" | "correlation" | string;
  /** Non-empty when the rule is adapted from agent-beacon (MIT, Asymptote Labs). */
  adapted_from?: string;
}

export interface DetectionRulesResponse {
  rules: DetectionRule[];
  count: number;
}

/** GET /history/sessions -> sessions[]: a Claude Code or Codex session on this PC. */
export interface HistorySession {
  harness: "claude-code" | "codex" | string;
  id: string;
  project: string;
  title: string;
  started: string | null;
  ended: string | null;
  /** Record count (lines) in the log. */
  events: number;
  /** Tool calls in the log. */
  tools: number;
  file: string;
  size?: number;
  /** The log is over the full-read limit; only its first lines are read. */
  truncated?: boolean;
  /** Claude Code subagent transcripts folded into this session's events. */
  subagents?: number;
  /** Tool calls inside those subagent transcripts. */
  subagent_tools?: number;
}

export interface HistorySessionsResponse {
  sessions: HistorySession[];
  count: number;
}

/** GET /history/sessions/{harness}/{id}?offset=&limit= — the events are PAGED
 *  (default limit 500); the findings always cover the WHOLE session. */
export interface HistorySessionDetail {
  session: HistorySession;
  /** This page of events. */
  events: AgentEvent[];
  /** Every event in the session (the page is `events.length` of these). */
  events_total: number;
  offset: number;
  limit: number;
  findings: DetectionFinding[];
  /** Present when the detections engine could not run over this session. */
  findings_error?: string;
}

/* -------------------------------------------------------------------------- */
/*  v1.296.0 — Assignments: give an agent a job and the job waits for it      */
/* -------------------------------------------------------------------------- */

export type AssignmentStatus =
  | "queued"
  | "claimed"
  | "running"
  | "done"
  | "failed"
  | "blocked"
  | "cancelled";

/** What the assignment hands the session when it runs (all optional). */
export interface AssignmentPayload {
  allow_tools?: string[];
  workspace_root?: string;
  max_steps?: number;
  provider?: string;
  model?: string;
}

/**
 * One queued job (GET /assignments, GET /agents/{name}/inbox). The assignee
 * is a ROSTER name ("builder" | "custom:<slug>"); every timestamp is an ISO
 * string or null. `held_reason` is set while the queue is holding a queued
 * row back (the agent is paused, its allowance is spent…); `blocked_reason`
 * explains a "blocked" row, which waits for an Unblock.
 */
/** Next leaps 46-b: a queued task's look ahead (providers/forecast.clean_kept). */
export interface AssignmentForecast {
  words: string;
  held: boolean;
  moved: boolean;
  choice?: "anyway" | "wait";
  account_name?: string;
  to_name?: string;
  resets_at?: string;
}

export interface Assignment {
  id: string;
  project_id: string | null;
  assignee: string;
  task: string;
  title: string;
  priority: number;
  status: AssignmentStatus;
  /** "user" | "agent:<session>" | "project" | "api" | "retry:<id>" */
  source: string;
  reason: string;
  payload: AssignmentPayload;
  idempotency_key: string | null;
  coalesced_count: number;
  attempts: number;
  failure_count: number;
  blocked_reason: string | null;
  held_reason: string | null;
  depth: number;
  session_id: string | null;
  last_error: string | null;
  /** v1.503.0: how the job REALLY ended when its run completed short of the
   *  work (needs_you, completed_with_failures, did_nothing); null = done. */
  outcome?: string | null;
  /** Next leaps 46-b: what the look ahead said about the account it starts
   *  on — held for Start anyway / Wait for the reset, or started on another
   *  account of its group. Absent or {} = nothing to say. */
  forecast?: AssignmentForecast | Record<string, never> | null;
  /** Next leaps 42-b: where it may run ("here" | "any" | "peer:<id>"), the
   *  named computer's name, the computer it went to ("" = this PC), and the
   *  answer and files that came home from there. */
  where?: string;
  where_name?: string;
  ran_on?: string;
  result?: string;
  files?: string[];
  created_at: string | null;
  claimed_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
}

/** An agent's recent-work health (roster rows + the inbox); null = none. */
export interface AgentHealth {
  last_run_at: string | null;
  /** The daemon's outcome word for the last run ("completed", "needs_you",
   *  "failed", …) or null when it never ran. */
  last_outcome: string | null;
  last_error: string | null;
  last_wake_at: string | null;
  queued: number;
  running: number;
  blocked: number;
}

/** GET /agents/{name}/inbox. */
export interface AgentInboxView {
  assignee: string;
  inbox: {
    queued: Assignment[];
    claimed: Assignment[];
    running: Assignment[];
    blocked: Assignment[];
    recent: Assignment[];
  };
  health: AgentHealth | null;
}

/* ---- An agent's folder (v1.297.0) ----------------------------------------- */
/** One saved revision of the instructions file (GET /agents/{name}/files). */
export interface AgentFileRevision {
  id: string;
  at: string;
  reason: string;
  bytes: number;
}

/** GET /agents/{name}/files — the instructions file, the private notebook,
 *  the revision list and where the folder lives on disk. */
export interface AgentFilesView {
  name: string;
  instructions: string;
  notes: string;
  revisions: AgentFileRevision[];
  folder: string;
}

/** GET /agents/{name}/files/revisions/{id} — one revision's full text. */
export interface AgentFileRevisionText {
  id: string;
  at: string;
  reason: string;
  text: string;
}

/* ---- The reflection coach (v1.297.0) -------------------------------------- */
/** One recent run as the coach scored it. */
export interface CoachRun {
  session_id: string;
  outcome: string;
  score: number;
  tools_failed: Record<string, number>;
  denials: number;
  unanswered_asks: number;
  steps: number;
  max_steps: number;
  down_feedback: number;
  duration_s: number;
  summary: string;
}

/** A recurring problem across runs, with the lines that show it. */
export interface CoachCluster {
  category: string;
  count: number;
  weight: number;
  evidence: Array<{ session_id: string; quote: string }>;
}

export interface CoachReport {
  agent: string;
  runs: CoachRun[];
  clusters: CoachCluster[];
  /** The daemon's fixed taxonomy: category → one-line definition (what the
   *  cluster chip's tooltip says; the UI never invents a definition). */
  categories?: Record<string, string>;
}

export type CoachProposalStatus = "pending" | "accepted" | "declined" | "stale";

/** A proposed change to an agent's instructions: before → after, and why. */
export interface CoachProposal {
  id: string;
  agent: string;
  kind: string;
  target: string;
  before: string;
  after: string;
  rationale: string;
  evidence: unknown[];
  signature: string;
  status: CoachProposalStatus;
  created_at: string;
  decided_at: string | null;
}

/** GET /agents/{name}/coach. */
export interface AgentCoachView {
  report: CoachReport;
  proposals: CoachProposal[];
  last_reason: string;
}

/** POST /agents/{name}/coach — a proposal, or the sentence saying why not. */
export interface CoachAskResult {
  proposal: CoachProposal | null;
  reason: string;
}

/* ---- The skill curator (v1.297.0) ----------------------------------------- */
/** The curator's status fields. `GET /skills/curator` carries them FLAT on
 *  the view (the daemon's `SkillCurator.overview()` is `status()` with the
 *  two count fields replaced by the lists) — there is no nested `status`
 *  object on the wire. */
export interface SkillCuratorStatus {
  enabled: boolean;
  last_sweep_at: string | null;
  last_result: string | Record<string, unknown> | null;
  settings: Record<string, unknown>;
  archive_dir?: string;
}

/** A skill the next sweep would archive, and the reason it qualifies. */
export interface SkillCuratorCandidate {
  name: string;
  created_by: string;
  use_count: number;
  inject_count: number;
  last_used_at: string | null;
  age_days: number;
  idle_days: number;
  reason: string;
}

export interface SkillCuratorArchived {
  name: string;
  archived_at: string;
  description: string;
}

/** GET /skills/curator — the status fields, flat, plus the two lists. */
export interface SkillCuratorView extends SkillCuratorStatus {
  candidates: SkillCuratorCandidate[];
  archived: SkillCuratorArchived[];
}

/** POST /skills/curator/run {dry_run}. */
export interface SkillCuratorRunResult {
  dry_run?: boolean;
  archived: string[];
  /** What a dry run WOULD archive (a real run echoes its candidates here). */
  would_archive?: string[];
  kept: string[];
  backup: string | null;
}
