"use client";

// SSE consumer for token-by-token CHAT streaming (FX-01). The daemon's
// streaming chat endpoint emits Server-Sent Events on the wire schema:
//
//   token     {"text":"…"}
//   tool_call {"id","name","status":"started"|"finished","ok"?,"args"?,"output"?,
//              "detail"?: {"input","output"}}  (detail: finished frames, v1.349.0;
//              a finished work_history frame also "data": {"rows"}, 13-b)
//   approval  {"id","call_id","tool","args"?,"timeout_s"?}   (v1.187.0)
//   approval_resolved {"id","call_id","tool","decision"}     (v1.187.0)
//   meta      {"provider","model"}
//   round     {"round":n,"steer"?:text}                       (steer: v1.278.0)
//   phase     {"phase":"recalling"|"reading_files"|"summarizing"|"choosing_tools"}
//                                                              (v1.312.0)
//   done      {"reply","provider","model","tools_used","denied_tools","usage",
//              "adapted": {model,changes}|null, "unread_steers"?: [text],
//              ...}                                   (unread_steers: v1.287.0)
//   error     {"detail","status"?}  (+ "code","provider","model" on a
//              "local only" refusal: code "local_only", v1.332.0)
//   thinking  {"text":"…"}  reasoning deltas, display-only, any round (v1.323.0)
//   (done also carries "truncated": bool since v1.323.0 — the answer ran out
//    of output tokens; "folder_rules" and "thread_refs" since v1.326.0;
//    "refit" {dropped}|null and "approved" [{tool, decision, count?}] since
//    v1.355.0 — lib/turnRecovery; and error carries "fix_kind"/"fix_provider"
//    when one press fixes the failure)
//   mcp_elicitation {id,call_id,pack,message,fields}   an app asks the user
//   mcp_sampling    {id,call_id,pack,system,messages,max_tokens,model,model_id,more?}
//   mcp_progress    {call_id,pack,progress,total,message}
//   mcp_resolved    {id,kind,outcome}                  (all four: v1.324.0)
//
// with a ": keepalive" comment every ~15s of idle. This library turns that raw
// byte stream into typed events (`streamSSE`) and drives one chat turn from a
// React component (`useChatStream`). It is purely additive — the non-streaming
// POST /chat path is untouched.

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { decodeProviderWait, dropCodePoints } from "@/lib/buildPatience";
import * as apiClient from "./api";
import { API_BASE, ApiError, flattenDetail, ijToken } from "./api";
import { onPhoneDoor } from "./phoneDoor";

function optionalPhoneSignedOut(): typeof apiClient.phoneSignedOut | undefined {
  try {
    if (!Object.prototype.hasOwnProperty.call(apiClient, "phoneSignedOut")) return undefined;
    return typeof apiClient.phoneSignedOut === "function" ? apiClient.phoneSignedOut : undefined;
  } catch {
    return undefined;
  }
}

function optionalPhoneRefusedWords(): string {
  try {
    if (Object.prototype.hasOwnProperty.call(apiClient, "PHONE_REFUSED_WORDS")) {
      const words = apiClient.PHONE_REFUSED_WORDS;
      if (typeof words === "string" && words) return words;
    }
  } catch {
    /* partial mock of ./api */
  }
  return "Open this on your PC.";
}
// v1.354.0 (G30): a chat bubble says "Iron Jarvis", never "the daemon".
import { OFFLINE_WORDS } from "./offlineWords";
import { VIEWER_HEADER, noteFollowing, noteNotFollowing } from "./chatAway";
import { turnUsageFrom, type TurnUsage, type WorkflowDraft } from "@/lib/types";
import { decodeSuggestion, type ChatSuggestion } from "./preferences";
import { decodeConfigCards, type ConfigCard } from "./configCards";
import {
  decodeElicitation,
  decodeProgress,
  decodeResolved,
  decodeResourceReceipts,
  decodeSampling,
  foldToolProgress,
  resolveAsk,
  settleAsks,
  upsertAsk,
  type McpAsk,
  type McpElicitationAsk,
  type McpProgress,
  type McpResolvedFrame,
  type McpSamplingAsk,
  type ResourceReceipt,
} from "./mcpInteract";
import { decodeFolderRules, decodeThreadRefs, type ThreadRefReceipt } from "./turnReads";
import { decodeApproved, decodeRefit, type ApprovedCall, type TurnRefit } from "./turnRecovery";
import { decodeBrainReceipt, type BrainReceipt } from "./brainProfiles";
import { decodeClientQuestion, type ChatClientQuestion } from "./clients";
import { decodeReviewLine, type ReviewLine } from "./reviewLine";
import { decodeWorkNotice, type ChatWorkNotice } from "./workNotice";
import { decodeRepeatLine, type ChatRepeatLine } from "./repeatLine";
import { decodeMemoryUsed, decodeUsedMore, type MemoryUsedItem } from "./memoryUsed";
import { decodeChecked, type CheckedMark } from "./checked";
import { decodeDoubleCheck, type DoubleCheckMark } from "./doubleCheck";
import {
  decodeOfficeAudit,
  officeAuditToCheckedMark,
  type OfficeAuditMark,
} from "./v1806Client";
import { stepTarget } from "./workTarget";
import { capStepDetails, cleanStepDetail, type StepDetail } from "./stepDetail";
import { onceReasonOf, type OnceReason } from "./onceReason";
import { decodeCouncilPlan, type CouncilPlan } from "./council";
import { decodeMergeAsk, type MergeAsk } from "./mergeAny";
import { WORK_HISTORY_TOOL, decodeWorkRows, type WorkHistoryRowData } from "./workHistory";

// v1.324.0: type-only re-exports (they erase — a mock of this module with a
// fixed export list is unaffected). The runtime helpers live in mcpInteract.
export type { McpAsk, McpProgress, ResourceReceipt } from "./mcpInteract";

// ------------------------------------------------------------------ wire types

/** A single decoded SSE frame. Discriminated on `type` (the event name). */
export type SSEEvent =
  /** v1.417.0 (C2.4): `check: "finish"` marks a frame of the finish check's
   *  own round (Iron Jarvis's bookkeeping, never the reply) — on token,
   *  thinking, reset, round and tool_call frames. Absent everywhere else. */
  | { type: "token"; text: string; check?: "finish" }
  /** v1.323.0: a REASONING delta — the model's thinking, shown in its own
   *  quiet disclosure and never part of the reply. May arrive in any round,
   *  interleaved with tokens. Not work (no side effects), so not `committed`. */
  | { type: "thinking"; text: string; check?: "finish" }
  /** v1.311.0 (W3-1): "discard the reply text streamed so far; the tokens
   *  that follow replace it" — the daemon's streamed language rewrite. The
   *  daemon may send a `reason`; nothing here needs it. */
  | { type: "reset"; check?: "finish"; drop?: number }
  /** v1.384.0: a TAGGED follow's first frame (Build's page asks for one,
   *  daemon/durable_turns): `resumed` false = the frames after it are the
   *  WHOLE turn from its start (drop what you hold); true = only what came
   *  after the resume position the page sent. */
  | { type: "resume"; resumed: boolean; running: boolean; startedAt?: number }
  /** v1.384.0: the STORED part of a tagged follow ended — what follows is
   *  live. A page draws everything up to here in ONE pass. */
  | { type: "caught_up"; id: string }
  | {
      type: "tool_call";
      id: string;
      name: string;
      status: "started" | "finished";
      ok?: boolean;
      args?: Record<string, unknown>;
      output?: string;
      /** v1.349.0: what a FINISHED call did, as the daemon saves it — its
       *  redacted input and its output, masked and cut (lib/stepDetail).
       *  Whitelisted to exactly those two strings; absent on started frames
       *  and from an older daemon. */
      detail?: StepDetail;
      /** v1.390.0: a step Iron Jarvis ran itself (decoded since v1.417.0). */
      check?: "finish";
      /** Next leaps 13-b: a finished `work_history` step's rows (its
       *  `data.rows`, lib/workHistory), drawn under the reply. Absent on
       *  every other step. */
      workRows?: WorkHistoryRowData[];
      /** Next leaps 16-a: a finished `file_search` step that carried the
       *  search-by-meaning offer. Absent on every other step. */
      meaningOffer?: boolean;
    }
  | {
      /** The turn is PAUSED on a tool that needs the user's approval
       *  (v1.187.0). The daemon holds the call until POST
       *  /chat/approvals/{id} answers or the wait times out. */
      type: "approval";
      id: string;
      call_id: string;
      tool: string;
      args?: Record<string, unknown>;
      timeout_s?: number;
      /** ONE ask for a batch (v1.247.0): how many calls it covers, and up
       *  to three of their (redacted) argument sets. Absent = one call. */
      count?: number;
      examples?: Record<string, unknown>[];
      /** v1.299.0: the daemon offers "always" (this call AND exactly these
       *  arguments in this scope for 30 days); `args_hash` names the set. */
      can_always?: boolean;
      args_hash?: string;
      /** v1.332.0: a "local only" chat's card for a tool that reaches past
       *  this PC. It offers "Allow once" and "Deny" only. */
      once_only?: boolean;
      /** v1.375.0: WHY a card asks every time — "git": a commit or push on a
       *  Build session's own branch; v1.376.0 review: "page" — a click in the
       *  agent's browser that reads as deleting, sending or paying. Absent for
       *  a local-only card. */
      once_reason?: string;
      /** v1.346.0: what the call would SPEND, in the daemon's words ("Generate
       *  1 image on Pixio for 12 credits (your price)"). Sent only when the
       *  tool quoted a price; the card shows it as one quiet line. */
      cost_note?: string;
      /** v1.352.0 (G25): can the action be undone? `true` for a tool that
       *  keeps an inverse, `false` for one that does not (or never said);
       *  ABSENT for a read-only tool and the plan ask (nothing to undo). */
      reversible?: boolean;
      /** v1.417.0 (C1.7): WHY this call asks, in the daemon's one sentence
       *  (the once-only reason, "not in this chat's grants", an automatic
       *  rule's words). Absent from an older daemon. */
      why?: string;
      /** v1.417.0 (C1.7): who asks — the model, or Iron Jarvis itself (its
       *  own finish-check re-run, a project checker). */
      asker?: "model" | "iron_jarvis";
      /** v1.433.0 (A16): the tool is NEW in its app (or changed) since the
       *  user added the app — the daemon never offers "Always" for it, and
       *  the card says so in one line. A real `true` only. */
      quarantined?: boolean;
      /** Next leaps 20-b: this card asks to use an extension that is not on
       *  for this chat ("Allow for this chat" turns it on here). */
      use_extension?: { id: string; name: string };
      /** Next leaps 23-c: the council's start card, shown in full (decoded;
       *  absent on every other card and when it cannot be read). */
      start_card?: CouncilPlan;
      /** 25-c: chat's merge card (its card IS the merge preview), decoded
       *  from the same `start_card` field; absent on every other card. */
      merge_card?: MergeAsk;
      /** H-16: this card names a coding session's changes on this PC's own
       *  screen (`send_to_computer`); a real `true` only, never the names. */
      names_on_pc?: boolean;
    }
  | {
      /** The pause above ended — by a click or by the timeout. */
      type: "approval_resolved";
      id: string;
      call_id: string;
      tool: string;
      decision: "once" | "conversation" | "deny" | "tab" | "timeout";
    }
  | { type: "meta"; provider: string; model: string }
  | { type: "round"; round: number; steer?: string; check?: "finish" }
  /** v1.312.0 (W4-1/W4-3): the daemon now opens the response at once and
   *  prepares the turn INSIDE it, naming each stage as it starts — before
   *  the first token. Only the four known stages decode; anything else is
   *  dropped, so a newer daemon's stage can never show a wrong word. */
  | { type: "phase"; phase: PrepStep }
  /** Next leaps 42-a: the model's computer said the message waits (a paired
   *  computer's own work goes first): its words for the live line, or null
   *  once it is asked (`provider_wait`, the same frame a coding reply's
   *  wait uses, lib/buildPatience). */
  | { type: "provider_wait"; words: string | null }
  | {
      type: "done";
      reply: string;
      provider?: string;
      model?: string;
      /** SERVER-side route disclosure (v1.165.0): who was asked, who actually
       *  answered, and why. The client used to infer this by comparing against
       *  the user's EXPLICIT pick, so a downgraded default-route turn (the
       *  mock's "Done. Wrote RESULT.md" incident) surfaced nothing. */
      route?: {
        requested?: string;
        provider: string;
        model?: string;
        reason?: string;
        /** v1.228.0: on a failover, the provider that failed + why. */
        from?: string;
        why?: string;
        /** v1.387.0: a reply cut off at the output limit this turn
         *  (`lib/turnRecovery.decodeCutOff` reads it). */
        cut_off?: { times?: number; recovered?: boolean } | null;
        /** v1.406.0 part 2: the calls Accept edits / Auto let through with
         *  no card (`lib/turnRecovery.decodeAutoApproved` reads it). */
        auto_approved?: { count?: number; calls?: { tool?: string; rule?: string; why?: string }[] } | null;
      };
      tools_used?: string[];
      denied_tools?: string[];
      /** v1.282.0: the preference sentences this turn kept. */
      remembered?: string[];
      /** v1.305.0: a repeated correction the daemon proposes keeping as a
       *  standing preference. The daemon sends the key on every turn (null
       *  when it has nothing to ask); the decode keeps only a valid shape. */
      suggestion?: ChatSuggestion;
      /** v1.499.0: "Is Hartleys a client?" under the reply. The daemon sends
       *  the key on every turn (null when it asks nothing); the decode keeps
       *  only a valid shape with a client id. */
      client_question?: ChatClientQuestion;
      /** 17-b: "3 suggestions from last night" under the reply. The daemon
       *  sends the key on every turn (null when there is nothing to say);
       *  the decode keeps only the line's own shape (lib/reviewLine). */
      review_line?: ReviewLine;
      /** 03-b: a suggestion Iron Jarvis noticed in this folder's work, under
       *  the reply. The daemon sends the key on every turn (null when there
       *  is nothing to say); the decode keeps only the line's own shape
       *  (lib/workNotice). */
      work_notice?: ChatWorkNotice;
      /** Next leaps 19-c: "This is the third time you've done this" under
       *  the reply. The daemon sends the key on every turn (null when there
       *  is nothing to say); the decode keeps only the line's own shape
       *  (lib/repeatLine). */
      repeat_line?: ChatRepeatLine;
      /** Next leaps 15-a: what the reply was given from memory. The daemon
       *  sends the key on every turn ([] when nothing); the decode keeps only
       *  valid items (lib/memoryUsed). */
      used?: MemoryUsedItem[];
      /** ... and how many more it was given than `used` names (the cap of
       *  24; kept only when above 0 beside a non-empty `used`). */
      used_more?: number;
      /** The intelligence plan, release 5: what Iron Jarvis checked on the
       *  files this reply made. The daemon sends the key ONLY for a reply
       *  that made or changed a file; the decode keeps a valid shape
       *  (lib/checked). */
      checked?: CheckedMark;
      /** The intelligence plan, 5b: the once-only offer of a second model's
       *  double-check, or the one started after this reply (lib/doubleCheck).
       *  Only beside `checked`. */
      double_check?: DoubleCheckMark;
      /** Structured Office deliverable audit (`done_frame.office_audit`). */
      office_audit?: OfficeAuditMark;
      /** Calm UI redesign S3/S4: "Setting changed" and secure credential
       *  cards. The daemon sends the key on every turn (possibly []). */
      config_cards?: ConfigCard[];
      /** v1.298.0: the turn's trust posture ("full" | "low"), the daemon's
       *  reason, and its one-line note ("low trust: 4 tools kept away").
       *  All optional on the wire; absent on older daemons. */
      trust?: string;
      trust_reason?: string;
      trust_note?: string;
      /** SERVER-derived doors into the surfaces this turn touched (v1.199.0)
       *  — executed-ok tools only, files excluded (the ArtifactsRail owns
       *  files). The client renders, never derives. */
      doors?: { href: string; label: string }[];
      /** ABSOLUTE paths of documents this turn created/edited (preview). */
      documents?: string[];
      /** The turn decided it needs the full agent (v1.108.0 — one surface). */
      escalate?: boolean;
      escalate_reason?: string;
      /** Validated roster target for the hand-off (v1.139.0): "researcher",
       *  "custom:<slug>", "remote:<name>" — null/absent keeps the default. */
      escalate_agent?: string | null;
      /** The turn proposed a reusable workflow instead of prose (v1.120.0). */
      workflow_draft?: WorkflowDraft | null;
      /** The turn RAN a saved workflow via the workflow_run tool (v1.170.0) —
       *  render the live run chip under the reply. */
      workflow_run?: { run_id: string; name: string } | null;
      /** The capability ENVELOPE bent this turn to fit a measured-weak model
       *  (v1.202.0): {model, changes:["tool_cap:<n>", ...]}. The daemon sends
       *  the key on EVERY turn (null when nothing bent — the common case);
       *  the decoder keeps only the bent shape, so absent ≡ null here. */
      adapted?: { model?: string; changes: string[] } | null;
      /** Token accounting (v1.300.0 adds the cache fields + `cost_usd`, the
       *  list-price equivalent on a subscription turn). Numbers only. */
      usage?: TurnUsage;
      /** Context-window accounting for this turn (v1.146.0). */
      context?: ContextUsage | null;
      /** v1.287.0: steer notes the turn accepted but never READ (it ended
       *  before another step came round). Absent when there were none. */
      unread_steers?: string[];
      /** v1.323.0: the answer stopped because it ran out of output tokens.
       *  Only a real `true` decodes; anything else leaves the key absent. */
      truncated?: boolean;
      /** v1.378.0 review: the reply is the sentence of a "write your answer"
       *  nudge the provider's safety check DECLINED — no Regenerate under it.
       *  Only a real `true` decodes (the daemon sends the key only then). */
      refused?: boolean;
      /** v1.324.0: the app resources attached to this turn, as read — the
       *  daemon sends the key on every turn (possibly []). */
      resources?: ResourceReceipt[];
      /** v1.326.0 (wired v1.327.0): the project folder's instruction files
       *  this turn followed (["AGENTS.md", "CLAUDE.md"]) — lib/turnReads. */
      folder_rules?: string[];
      /** v1.326.0 (wired v1.327.0): the saved chats this message pointed to
       *  with "@", read or left out — lib/turnReads. */
      thread_refs?: ThreadRefReceipt[];
      /** v1.355.0 (G55): older messages left out to retry a too-long
       *  refusal — lib/turnRecovery. Absent when the daemon sent null. */
      refit?: TurnRefit;
      /** v1.355.0 (G64): the cards the user allowed this turn — absent when
       *  there were none. */
      approved?: ApprovedCall[];
      /** v1.344.0: on an ESCALATING turn, what the chat lane already ran
       *  this turn, so the agent does not redo those reads. Whitelisted per
       *  row (`decodePriorToolResults`); absent when the daemon sent none or
       *  every row was junk. */
      prior_tool_results?: PriorToolResult[];
      /** v1.406.0: what the brain profile did this turn (searched first,
       *  the guide, notes saved or not) — lib/brainProfiles. Absent when the
       *  daemon sent null (no profile applied). */
      brain?: BrainReceipt;
      /** v1.417.0 (C2.4): the finish check's record (a Build turn's), raw —
       *  the screen decodes it (lib/buildSessions decodeFinish). Absent when
       *  the daemon sent none. */
      finish?: Record<string, unknown>;
    }
  | {
      type: "error";
      detail: string;
      status?: number;
      offline?: boolean;
      /** v1.332.0: "local_only" when a local-only chat refused a cloud model,
       *  with the provider and model it did not send to. */
      code?: string;
      provider?: string;
      model?: string;
      /** v1.354.0 (G28): the daemon's plain words beside `detail`
       *  (chat_turn.error_payload, both lanes) — the headline, what to do,
       *  and the server's own text masked. Absent from an older daemon and
       *  from the page's own offline / stall frames. */
      title?: string;
      fix?: string;
      technical?: string;
      /** v1.355.0 (G29): the ONE press that fixes it — "sign_in" (with the
       *  CLI's provider id) or "key" (with the provider) — from the same
       *  typed facts as the headline (`chat_turn.fix_action`). */
      fix_kind?: string;
      fix_provider?: string;
      /** v1.499.3: steer notes the turn accepted and never read before it
       *  FAILED — handed back like the done frame's. Absent when none. */
      unread_steers?: string[];
      /** v1.510.0 (L4): what the turn already did before it failed — the
       *  daemon's sentence (`chat_turn.failed_work_keys`, from the journal),
       *  the steps that ran and the files they made or changed (absolute).
       *  Absent when no step ran. */
      kept_note?: string;
      tools_used?: string[];
      documents?: string[];
    }
  /** v1.324.0: an installed app asks the USER something (MCP elicitation)
   *  or asks to use the turn's model (MCP sampling) — the decoded ask. */
  | { type: "mcp_elicitation"; ask: McpElicitationAsk }
  | { type: "mcp_sampling"; ask: McpSamplingAsk }
  /** v1.324.0: a running app tool's progress, keyed by the tool call id. */
  | {
      type: "mcp_progress";
      call_id: string;
      pack: string;
      progress: number;
      total: number | null;
      message: string;
    }
  /** v1.324.0: an app's ask ended (answered, refused, or the turn stopped). */
  | ({ type: "mcp_resolved" } & McpResolvedFrame);

/** A tool invocation as shown live in the UI — one card per tool call id,
 *  upgraded in place from `running` (started frame) to `done` (finished frame). */
export interface ToolCard {
  id: string;
  name: string;
  status: "running" | "done";
  ok?: boolean;
  args?: Record<string, unknown>;
  output?: string;
  /** v1.323.0: CLIENT clock (Date.now()) when the started frame arrived —
   *  kept when the finished frame merges in. Absent when no started frame
   *  was seen. */
  startedAt?: number;
  /** v1.323.0: CLIENT clock when the finished frame arrived. */
  endedAt?: number;
  /** v1.324.0: the app's latest progress report for this call (an
   *  `mcp_progress` frame with this call id). Absent when none came. */
  progress?: McpProgress;
  /** v1.349.0: the finished frame's masked detail (its input and output),
   *  the ONLY part of a call a step saves. `args` and `output` above stay
   *  on this screen. */
  detail?: StepDetail;
  /** Next leaps 13-b: a finished `work_history` step's rows (lib/workHistory),
   *  which the page saves on the reply as `workRows`. */
  workRows?: WorkHistoryRowData[];
  /** Next leaps 16-a: this file_search step carried the search-by-meaning
   *  offer; the page saves `meaningOffer` on the reply. */
  meaningOffer?: boolean;
}

/** One tool step of a finished turn, in call order (v1.323.0): the receipt
 *  shows each with its duration. `ok` null = the daemon never said; `ms` null
 *  = a start or end was not seen. */
export interface TurnStep {
  name: string;
  ok: boolean | null;
  ms: number | null;
  /** v1.329.0: what the step was done to, in a few SAFE words ("harbor.xlsx",
   *  "pier 9 hours", "example.com") — lib/workTarget. Absent when there is
   *  nothing safe to say, and on every step saved before v1.329.0. */
  target?: string;
  /** v1.349.0: what the step did, its masked input and output (the daemon's
   *  `detail`, lib/stepDetail), appended LAST; the work row opens to show
   *  it. Absent when the daemon sent none, past the message's budget
   *  (STEP_DETAILS_MAX / STEP_DETAILS_CHARS), and on older steps. */
  detail?: StepDetail;
}

/** When a turn started, said its first word, and ended — CLIENT clock (ms
 *  epoch). `firstTokenAt` is null when no token frame arrived. */
export interface TurnTiming {
  startedAt: number;
  firstTokenAt: number | null;
  endedAt: number;
}

/** v1.344.0: one tool call the chat lane already made in the turn that
 *  escalates — the daemon's own display shapes (redacted args, a masked
 *  output head), never the raw call. The page hands the list to POST
 *  /sessions as `prior_tool_results` so the agent starts where the chat
 *  stopped. The caps are the contract's and are applied here too, because
 *  the frame is untrusted input where the user is standing. */
export interface PriorToolResult {
  tool: string;
  /** The call's arguments as the daemon displays them (redacted). */
  args_summary: string;
  ok: boolean;
  /** The first part of the tool's output (masked); "" for a failed call. */
  output_head: string;
}

/** At most this many rows ride an escalation (the newest are kept). */
export const PRIOR_TOOL_RESULTS_MAX = 12;
/** At most this many characters across every row (the newest are kept). */
export const PRIOR_TOOL_RESULTS_CHARS = 12_000;
/** A row's `args_summary` is cut here. */
export const PRIOR_ARGS_SUMMARY_MAX = 200;
/** A row's `output_head` is cut here. */
export const PRIOR_OUTPUT_HEAD_MAX = 1_500;
/** A tool name longer than this is not a tool name. */
const PRIOR_TOOL_NAME_MAX = 120;

/** The steps of a turn from its tool cards, in order (v1.323.0). */
export function stepsFromTools(cards: ToolCard[]): TurnStep[] {
  const steps = cards.map((c): TurnStep => {
    // v1.329.0: the step's safe target, taken from the call's arguments here
    // on the stream lane (the only place they exist) — appended LAST.
    const target = stepTarget(c.name, c.args);
    // v1.349.0: what the call did — the daemon's MASKED detail only, never
    // the card's raw `output` or `args` (those stay on this screen).
    const detail = cleanStepDetail(c.detail);
    return {
      name: c.name,
      ok: typeof c.ok === "boolean" ? c.ok : null,
      ms:
        typeof c.startedAt === "number" && typeof c.endedAt === "number"
          ? Math.max(0, c.endedAt - c.startedAt)
          : null,
      ...(target ? { target } : {}),
      ...(detail ? { detail } : {}),
    };
  });
  // The message's budget: details on the first STEP_DETAILS_MAX steps and
  // within STEP_DETAILS_CHARS; a step past it keeps its row.
  return capStepDetails(steps);
}

/** What one chat turn resolves to. `reply` is authoritative (from the `done`
 *  frame) and falls back to the accumulated token text if the stream dropped. */
export interface ChatStreamResult {
  reply: string;
  /** v1.378.0 review: the reply is a declined nudge's sentence (the done
   *  frame's `refused`) — the page offers no Regenerate under it. */
  refused?: boolean;
  tools_used?: string[];
  /** Armed tools the engine refused this turn. Decoded from the frame since
   *  v1.148.0 but DROPPED here until v1.165.0 — the page could never show a
   *  denial, which is how a silently-blocked tool stays invisible. */
  deniedTools?: string[];
  /** v1.282.0: the preference sentences this turn kept (remember_preference). */
  remembered?: string[];
  /** v1.305.0: the one suggestion this turn carries (absent when none). */
  suggestion?: ChatSuggestion;
  /** v1.499.0: the one client question this turn carries (absent when none). */
  clientQuestion?: ChatClientQuestion;
  /** 17-b: the morning line this turn carries (absent when none). */
  reviewLine?: ReviewLine;
  /** 03-b: the suggestion line this turn carries (absent when none). */
  workNotice?: ChatWorkNotice;
  /** Next leaps 19-c: the repeat line this turn carries (absent when none). */
  repeatLine?: ChatRepeatLine;
  /** Next leaps 15-a: what the reply was given from memory (absent when none). */
  used?: MemoryUsedItem[];
  /** ... and how many more than `used` names (absent when none). */
  usedMore?: number;
  /** The intelligence plan, release 5: what Iron Jarvis checked on the files
   *  this reply made (absent when it made none). */
  checked?: CheckedMark;
  /** 5b: the second model's double-check offer, or the one started (absent
   *  when none). */
  doubleCheck?: DoubleCheckMark;
  /** Structured Office deliverable audit (`done_frame.office_audit`). */
  officeAudit?: OfficeAuditMark;
  /** Calm UI redesign S3/S4: the turn's settings cards (absent when none). */
  configCards?: ConfigCard[];
  /** v1.298.0: trust posture of the turn — see the done-frame fields. */
  trust?: string;
  trustReason?: string;
  trustNote?: string;
  /** Server-side route disclosure (v1.165.0) — see the done-frame field. */
  route?: {
        requested?: string;
        provider: string;
        model?: string;
        reason?: string;
        /** v1.228.0: on a failover, the provider that failed + why. */
        from?: string;
        why?: string;
      };
  /** Server-derived doors into the surfaces this turn touched (v1.199.0). */
  doors?: { href: string; label: string }[];
  /** The envelope's adaptation disclosure (v1.202.0) — see the done-frame
   *  field. Absent/null = nothing bent. */
  adapted?: { model?: string; changes: string[] } | null;
  /** Token usage for the turn (was decoded and dropped, like denied_tools).
   *  v1.300.0: cache reads/creation + `cost_usd` (list-price equivalent). */
  usage?: TurnUsage;
  provider?: string;
  model?: string;
  /** ABSOLUTE paths of documents this turn created/edited (preview panel). */
  documents?: string[];
  /** The turn asked to be re-run as a full agent session, and why. The caller
   *  does that automatically — the user is never asked to pick a mode. */
  escalate?: boolean;
  escalateReason?: string;
  /** Validated roster target the turn chose for the hand-off (v1.139.0) —
   *  null/absent keeps the caller's default agent. */
  escalateAgent?: string | null;
  /** The turn proposed a reusable workflow — render it as a draft card. */
  workflowDraft?: WorkflowDraft | null;
  /** The turn RAN a saved workflow (v1.170.0) — render the live run chip. */
  workflowRun?: { run_id: string; name: string } | null;
  /** How much of the model's context window this turn used (v1.146.0). */
  context?: ContextUsage | null;
  /** v1.278.0: the steer notes this turn READ, in order — each rode the
   *  `round` frame it joined. The caller folds them into the saved
   *  conversation as the user's own messages, because the model saw them as
   *  such and the next turn resends the whole history. A note the turn never
   *  reached is not here. */
  steered?: string[];
  /** v1.287.0: the steer notes this turn accepted and never READ — it
   *  finished first. The caller hands them back to the user; they are not
   *  part of the conversation (the model never saw them). */
  unreadSteers?: string[];
  /** v1.324.0: the app resources this turn read (the done frame's receipt);
   *  absent when no done frame arrived or the daemon sent none. */
  resources?: ResourceReceipt[];
  /** v1.327.0: the project folder's instruction files this turn followed
   *  (the done frame's `folder_rules`); absent when none were. */
  folderRules?: string[];
  /** v1.327.0: the saved chats this message pointed to (the done frame's
   *  `thread_refs`); absent when there were none. */
  threadRefs?: ThreadRefReceipt[];
  /** v1.355.0 (G55): older messages left out to fit the model (the done
   *  frame's `refit`); absent when nothing was left out. */
  refit?: TurnRefit;
  /** v1.355.0 (G64): the cards the user allowed this turn (the done frame's
   *  `approved`); absent when there were none. */
  approved?: ApprovedCall[];
  /** v1.344.0: what the chat lane already ran in a turn that ESCALATES (the
   *  done frame's `prior_tool_results`); absent when there were none. The
   *  page passes it to the session the turn re-runs as, so the agent does
   *  not redo the reads the chat already made. */
  priorToolResults?: PriorToolResult[];
  /** v1.406.0: the brain profile's receipt (the done frame's `brain`);
   *  absent when no profile applied. */
  brain?: BrainReceipt;
  /** v1.323.0: the turn's reasoning text ("" when the model sent none). */
  thinking: string;
  /** v1.323.0: how long the model thought, in ms — first thinking frame to
   *  first token (or to the end when no token came); null when no thinking
   *  arrived. For "Thought for N s". */
  thinkingMs: number | null;
  /** v1.323.0: the answer stopped because it ran out of output tokens
   *  (the done frame's flag; false when absent or when no done arrived). */
  truncated: boolean;
  /** v1.323.0: client-clock timing of the turn. */
  timing: TurnTiming;
  /** v1.323.0: the turn's tool steps, in order, with durations. */
  steps: TurnStep[];
}

/** The v1.323.0 fields every result carries, done frame or not. */
type TurnExtras = "thinking" | "thinkingMs" | "truncated" | "timing" | "steps";

/** What one turn cost against the answering model's window (v1.146.0). The
 *  daemon computes it — the client only renders it, so the number the user
 *  sees is the number the planner actually budgeted against. */
export interface ContextUsage {
  window: number;
  used: number;
  headroom: number;
  dropped: number;
  tools_trimmed: number;
  clipped: boolean;
  recap: boolean;
  suggest_larger: boolean;
  /* --- compaction (v1.153.0) ------------------------------------------- */
  /** How full the window is against RAW demand — what the conversation would
   *  need with nothing dropped. Can exceed 100; `used` cannot, because a
   *  planned transcript always fits by construction. */
  percent?: number;
  /** "ok" | "suggest" (offer the user the choice) | "auto" (already acted). */
  level?: "ok" | "suggest" | "auto";
  /** The thresholds in force, as percentages, so the UI never hardcodes them. */
  suggest_at?: number;
  auto_at?: number;
  /** A verified summary is standing in for the older messages. */
  compacted?: boolean;
  /** How many leading messages that summary replaces. */
  covers?: number;
  /** Lines the ledger/transcript check removed from the model's draft. */
  stripped?: number;
  /** "manual" (the user chose) | "auto" (the ceiling). */
  trigger?: string;
  /** Compaction is switched off. The fill level above is still real — the
   *  setting governs the remedy, not the reporting. */
  disabled?: boolean;
  /** v1.374.0 (daemon) / v1.377.0 (read here): false when nothing knows this
   *  model's window and `window` is the app's own safe size — the gauge then
   *  never calls it the model's limit (lib/contextWords). Absent = known. */
  window_known?: boolean;
}

// -------------------------------------------------------------- frame decoding

/** What a PREPARING turn is doing (v1.312.0): the daemon's `phase` frame. */
export type PrepStep = "recalling" | "reading_files" | "summarizing" | "choosing_tools";

const PREP_STEPS: readonly PrepStep[] = [
  "recalling",
  "reading_files",
  "summarizing",
  "choosing_tools",
];

function isPrepStep(v: unknown): v is PrepStep {
  return typeof v === "string" && (PREP_STEPS as readonly string[]).includes(v);
}

function str(v: unknown): string {
  return v === undefined || v === null ? "" : String(v);
}

/** Next leaps 20-b: an approval frame's `use_extension` ({id, name}: the
 *  extension the card asks to use in this chat), or undefined. The id is a
 *  saved extension's name (letters, digits, `_`, `-`); the name is one line. */
function useExtensionOf(raw: unknown): { id: string; name: string } | undefined {
  if (!raw || typeof raw !== "object") return undefined;
  const r = raw as { id?: unknown; name?: unknown };
  const id = typeof r.id === "string" ? r.id.trim() : "";
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(id)) return undefined;
  const name = typeof r.name === "string" && r.name.trim() ? r.name.trim().slice(0, 80) : id;
  return { id, name };
}

/** The `prior_tool_results` field's normal form (v1.344.0): rows with a
 *  tool name, `ok` only when it is a real `true`, the two strings cut to the
 *  contract's caps, unknown keys dropped; at most PRIOR_TOOL_RESULTS_MAX
 *  rows and PRIOR_TOOL_RESULTS_CHARS characters, the NEWEST kept (the daemon
 *  sends oldest first). Anything that is not a list reads as none. */
export function decodePriorToolResults(raw: unknown): PriorToolResult[] {
  if (!Array.isArray(raw)) return [];
  const rows: PriorToolResult[] = [];
  for (const r of raw) {
    if (!r || typeof r !== "object" || Array.isArray(r)) continue;
    const x = r as Record<string, unknown>;
    const tool = typeof x.tool === "string" ? x.tool.trim() : "";
    if (!tool || tool.length > PRIOR_TOOL_NAME_MAX) continue;
    const args = typeof x.args_summary === "string" ? x.args_summary : "";
    const head = typeof x.output_head === "string" ? x.output_head : "";
    rows.push({
      tool,
      args_summary: args.slice(0, PRIOR_ARGS_SUMMARY_MAX),
      ok: x.ok === true,
      output_head: head.slice(0, PRIOR_OUTPUT_HEAD_MAX),
    });
  }
  // Newest kept: walk from the end until a cap is hit.
  const out: PriorToolResult[] = [];
  let chars = 0;
  for (let i = rows.length - 1; i >= 0; i--) {
    const row = rows[i];
    const size = row.tool.length + row.args_summary.length + row.output_head.length;
    if (out.length >= PRIOR_TOOL_RESULTS_MAX || chars + size > PRIOR_TOOL_RESULTS_CHARS) break;
    out.unshift(row);
    chars += size;
  }
  return out;
}

/** v1.417.0 (C2.4): `{check: "finish"}` for a frame of the finish check's
 *  own round, else nothing (the exact string only). */
function finishTag(data: Record<string, unknown>): { check?: "finish" } {
  return data.check === "finish" ? { check: "finish" } : {};
}

/**
 * Map an SSE event name + its already-parsed JSON payload to a typed SSEEvent
 * (or null for an unknown event name). Shared by the fetch-reader path
 * (`streamSSE`) and the EventSource path (`useRunStream`) so both normalise
 * frames identically.
 */
export function sseEventFrom(
  event: string,
  data: Record<string, unknown>,
): SSEEvent | null {
  switch (event) {
    case "token":
      return { type: "token", text: str(data.text), ...finishTag(data) };
    case "thinking":
      // v1.323.0: reasoning deltas, display-only. Text only — a junk payload
      // is an empty delta, never "[object Object]" in the disclosure.
      return { type: "thinking", text: typeof data.text === "string" ? data.text : "", ...finishTag(data) };
    case "reset": {
      // v1.422.0 (Wave 2, B1): a coding reply's round tried again after a
      // passing provider failure takes back only ITS OWN words — `drop`
      // characters off the end; the earlier rounds' words stay.
      const drop = data.drop;
      return {
        type: "reset",
        ...finishTag(data),
        ...(typeof drop === "number" && Number.isInteger(drop) && drop > 0 ? { drop } : {}),
      };
    }
    case "resume": {
      // v1.384.0 review: a WHOLE replay of a running turn says when it
      // started (ms), so a reload counts "Working for" from there.
      const at = data.started_at;
      return {
        type: "resume",
        resumed: data.resumed === true,
        running: data.running === true,
        ...(typeof at === "number" && Number.isFinite(at) && at > 0 ? { startedAt: at } : {}),
      };
    }
    case "caught_up":
      return { type: "caught_up", id: str(data.id) };
    case "tool_call": {
      const ev: Extract<SSEEvent, { type: "tool_call" }> = {
        type: "tool_call",
        id: str(data.id),
        name: str(data.name),
        status: data.status === "finished" ? "finished" : "started",
      };
      if (data.ok !== undefined) ev.ok = Boolean(data.ok);
      if (data.args !== undefined && data.args !== null)
        ev.args = data.args as Record<string, unknown>;
      if (data.output !== undefined) ev.output = str(data.output);
      // v1.349.0: a FINISHED call's detail, whitelisted to its two strings,
      // masked again and cut again (lib/stepDetail) — it is saved with the
      // chat, so the frame is read as untrusted input.
      if (ev.status === "finished") {
        const detail = cleanStepDetail(data.detail);
        if (detail) ev.detail = detail;
        // Next leaps 13-b: the rows a work_history step found, read as
        // untrusted input (whitelisted, app addresses only).
        if (ev.name === WORK_HISTORY_TOOL && data.data && typeof data.data === "object") {
          const rows = decodeWorkRows((data.data as { rows?: unknown }).rows);
          if (rows.length) ev.workRows = rows;
        }
        // Next leaps 16-a: this file_search step carried the search-by-meaning
        // offer (its own result said so, once ever): the reply draws the card.
        if (
          ev.name === "file_search" &&
          data.data &&
          typeof data.data === "object" &&
          (data.data as { meaning_offer?: unknown }).meaning_offer === true
        ) {
          ev.meaningOffer = true;
        }
      }
      if (data.check === "finish") ev.check = "finish";
      return ev;
    }
    case "approval": {
      const ev: Extract<SSEEvent, { type: "approval" }> = {
        type: "approval",
        id: str(data.id),
        call_id: str(data.call_id),
        tool: str(data.tool),
      };
      if (data.args !== undefined && data.args !== null)
        ev.args = data.args as Record<string, unknown>;
      if (typeof data.timeout_s === "number") ev.timeout_s = data.timeout_s;
      // v1.247.0 — whitelisted like every field here, or it silently vanishes.
      if (typeof data.count === "number" && data.count > 1) ev.count = data.count;
      if (Array.isArray(data.examples))
        ev.examples = data.examples.filter(
          (e): e is Record<string, unknown> => !!e && typeof e === "object",
        );
      // v1.299.0 fields, decoded since v1.323.0: run() always read
      // `ev.can_always`, but the whitelist dropped it, so "Always allow" was
      // never offered on the streaming lane. A real `true` and a non-empty
      // hash only.
      if (data.can_always === true) ev.can_always = true;
      if (typeof data.args_hash === "string" && data.args_hash) ev.args_hash = data.args_hash;
      // v1.332.0: whitelisted too, a real `true` only, or a local-only card
      // would quietly offer the wider answers again.
      if (data.once_only === true) ev.once_only = true;
      // v1.375.0: the reasons the daemon names ("git"; v1.376.0 review:
      // "page"; v1.381.0: "command"), whitelisted (lib/onceReason).
      const onceReason = onceReasonOf(data.once_reason);
      if (onceReason) ev.once_reason = onceReason;
      // v1.346.0: the spend words, whitelisted like every field here — a
      // non-empty string only, or the card would quietly say nothing about
      // money on a call that costs some.
      if (typeof data.cost_note === "string" && data.cost_note.trim())
        ev.cost_note = data.cost_note;
      // v1.352.0 (G25): the undo verdict, a real boolean only — anything
      // else reads as "not said", and the card then says nothing about undo.
      if (typeof data.reversible === "boolean") ev.reversible = data.reversible;
      // v1.417.0 (C1.7): the reason line and who asks, whitelisted: a
      // non-empty string (cut), and only the two known askers.
      if (typeof data.why === "string" && data.why.trim()) ev.why = data.why.trim().slice(0, 400);
      if (data.asker === "model" || data.asker === "iron_jarvis") ev.asker = data.asker;
      // v1.433.0 (A16): sent since v1.299.0 and dropped here until now, so the
      // card never said the tool was new in its app. A real `true` only.
      if (data.quarantined === true) ev.quarantined = true;
      // Next leaps 20-b: the extension this card asks to use in this chat, a
      // saved extension's name only (whitelisted like every field here).
      const useExt = useExtensionOf(data.use_extension);
      if (useExt) ev.use_extension = useExt;
      // Next leaps 23-c: the council's start card (lib/council's own decoder:
      // a card it cannot read is left out, and the words still say it).
      const startCard = data.start_card ? decodeCouncilPlan(data.start_card) : null;
      if (startCard) ev.start_card = startCard;
      // 25-c: a merge card rides the same field (`kind: "merge"`); each
      // decoder reads only its own kind.
      const mergeCard = data.start_card ? decodeMergeAsk(data.start_card) : null;
      if (mergeCard) ev.merge_card = mergeCard;
      // H-16: a real `true` only (the names themselves never ride a frame).
      if (data.names_on_pc === true) ev.names_on_pc = true;
      return ev;
    }
    case "approval_resolved": {
      const d = str(data.decision);
      return {
        type: "approval_resolved",
        id: str(data.id),
        call_id: str(data.call_id),
        tool: str(data.tool),
        decision:
          d === "once" || d === "conversation" || d === "deny" || d === "tab" ? d : "timeout",
      };
    }
    case "meta":
      return { type: "meta", provider: str(data.provider), model: str(data.model) };
    case "round": {
      const ev: Extract<SSEEvent, { type: "round" }> = {
        type: "round",
        round: Number(data.round) || 0,
      };
      // v1.278.0: the steer note this round READ (absent when none was).
      if (typeof data.steer === "string" && data.steer) ev.steer = data.steer;
      if (data.check === "finish") ev.check = "finish";
      return ev;
    }
    case "phase":
      // v1.312.0: whitelisted — an unknown or missing stage is no frame at
      // all, exactly as an older client treats the whole event.
      return isPrepStep(data.phase) ? { type: "phase", phase: data.phase } : null;
    case "provider_wait": {
      // Next leaps 42-a: the daemon's words, never made up here.
      const w = decodeProviderWait(data);
      if (w === null) return null;
      return { type: "provider_wait", words: w === "trying" ? null : w.words };
    }
    case "done": {
      const ev: Extract<SSEEvent, { type: "done" }> = {
        type: "done",
        reply: str(data.reply),
      };
      if (typeof data.provider === "string") ev.provider = data.provider;
      if (typeof data.model === "string") ev.model = data.model;
      if (
        data.route &&
        typeof data.route === "object" &&
        typeof (data.route as { provider?: unknown }).provider === "string"
      )
        ev.route = data.route as Extract<SSEEvent, { type: "done" }>["route"];
      if (Array.isArray(data.tools_used)) ev.tools_used = data.tools_used as string[];
      if (Array.isArray(data.denied_tools))
        ev.denied_tools = data.denied_tools as string[];
      // Remembered (v1.282.0): the preference sentences this turn kept.
      if (Array.isArray(data.remembered))
        ev.remembered = (data.remembered as unknown[]).filter(
          (x): x is string => typeof x === "string" && x.length > 0,
        );
      // Suggestion (v1.305.0): whitelisted like remembered — only a valid
      // {id, text, …} survives; null and junk leave the key absent.
      {
        const sug = decodeSuggestion(data.suggestion);
        if (sug) ev.suggestion = sug;
      }
      // The client question (v1.499.0): whitelisted the same way — only a
      // {id: client_<12 hex>, name, …} survives.
      {
        const cq = decodeClientQuestion(data.client_question);
        if (cq) ev.client_question = cq;
      }
      // The morning line (17-b): whitelisted the same way.
      {
        const rl = decodeReviewLine(data.review_line);
        if (rl) ev.review_line = rl;
      }
      // The suggestion line (03-b): whitelisted the same way.
      {
        const wn = decodeWorkNotice(data.work_notice);
        if (wn) ev.work_notice = wn;
      }
      // The repeat line (next leaps 19-c): whitelisted the same way.
      {
        const rl = decodeRepeatLine(data.repeat_line);
        if (rl) ev.repeat_line = rl;
      }
      // From memory (next leaps 15-a): whitelisted — only valid items survive.
      {
        const used = decodeMemoryUsed(data.used);
        if (used.length) ev.used = used;
        const more = decodeUsedMore(data.used_more);
        if (used.length && more) ev.used_more = more;
      }
      // What Iron Jarvis checked (the intelligence plan, release 5):
      // whitelisted; a frame without it, or a malformed one, leaves no key.
      {
        const checked = decodeChecked(data.checked);
        const officeAudit = decodeOfficeAudit(data.office_audit);
        if (officeAudit) ev.office_audit = officeAudit;
        if (checked) ev.checked = checked;
        else if (officeAudit) ev.checked = officeAuditToCheckedMark(officeAudit);
        // 5b: only beside a line (whitelisted, lib/doubleCheck).
        const doubleCheck = ev.checked ? decodeDoubleCheck(data.double_check) : null;
        if (doubleCheck) ev.double_check = doubleCheck;
      }
      // Settings cards (redesign S3/S4): whitelisted — a card with no
      // change_id / request_id dies here, and a secret card never has a value.
      {
        const cards = decodeConfigCards(data.config_cards);
        if (cards.length) ev.config_cards = cards;
      }
      // Trust (v1.298.0): the posture, its reason and its note — strings
      // only, each absent when the daemon sent none (whitelist, like
      // remembered: an un-listed field dies here silently).
      if (typeof data.trust === "string" && data.trust) ev.trust = data.trust;
      if (typeof data.trust_reason === "string" && data.trust_reason)
        ev.trust_reason = data.trust_reason;
      if (typeof data.trust_note === "string" && data.trust_note)
        ev.trust_note = data.trust_note;
      // Doors (v1.199.0): pass through verbatim — this decoder WHITELISTS
      // fields, so an un-listed field silently vanishes from exactly the lane
      // users watch (the denied_tools lesson, learned twice already).
      if (Array.isArray(data.doors))
        ev.doors = data.doors as { href: string; label: string }[];
      // Adapted (v1.202.0): the envelope's disclosure — same whitelist
      // hazard as doors. The daemon sends null on the common (unbent) path;
      // only the bent shape (an object with a changes array) survives the
      // decode, so downstream treats absent and null identically.
      if (
        data.adapted &&
        typeof data.adapted === "object" &&
        Array.isArray((data.adapted as { changes?: unknown }).changes)
      )
        ev.adapted = data.adapted as { model?: string; changes: string[] };
      if (Array.isArray(data.documents)) ev.documents = data.documents as string[];
      if (typeof data.escalate === "boolean") ev.escalate = data.escalate;
      if (typeof data.escalate_reason === "string")
        ev.escalate_reason = data.escalate_reason;
      if (typeof data.escalate_agent === "string")
        ev.escalate_agent = data.escalate_agent; // null ≡ absent ≡ default

      if (data.workflow_draft && typeof data.workflow_draft === "object")
        ev.workflow_draft = data.workflow_draft as WorkflowDraft;
      if (
        data.workflow_run &&
        typeof data.workflow_run === "object" &&
        typeof (data.workflow_run as { run_id?: unknown }).run_id === "string"
      )
        ev.workflow_run = data.workflow_run as { run_id: string; name: string };
      // Usage (v1.300.0): WHITELISTED to the five known keys, finite
      // non-negative numbers only — a junk value must never reach the
      // receipt as "NaN%" or a fabricated cost.
      const usage = turnUsageFrom(data.usage);
      if (usage) ev.usage = usage;
      if (data.context && typeof data.context === "object")
        ev.context = data.context as ContextUsage;
      // v1.287.0: whitelisted like every field here, or the notes vanish
      // again — the very failure this key exists to end.
      if (Array.isArray(data.unread_steers)) {
        const unread = (data.unread_steers as unknown[]).filter(
          (x): x is string => typeof x === "string" && x.trim().length > 0,
        );
        if (unread.length) ev.unread_steers = unread;
      }
      // v1.323.0: whitelisted — only a real boolean true says "cut short".
      if (data.truncated === true) ev.truncated = true;
      // v1.378.0 review: whitelisted the same way — a declined nudge's reply.
      if (data.refused === true) ev.refused = true;
      // v1.324.0: the attached app resources' receipt — whitelisted per row
      // (lib/mcpInteract); kept even when empty, so "none" is a fact.
      if (Array.isArray(data.resources)) ev.resources = decodeResourceReceipts(data.resources);
      // v1.327.0: what the turn read besides the conversation — whitelisted
      // (lib/turnReads), or the receipt never hears of it (the denied_tools
      // lesson). Empty lists leave the key absent: "none" says nothing.
      {
        const rules = decodeFolderRules(data.folder_rules);
        if (rules.length) ev.folder_rules = rules;
        const refs = decodeThreadRefs(data.thread_refs);
        if (refs.length) ev.thread_refs = refs;
      }
      // v1.355.0 (G55, G64): what happened around the answer — whitelisted
      // like every field here (the denied_tools lesson). Null and [] leave
      // the keys absent: "nothing left out" and "nothing asked" say nothing.
      {
        const refit = decodeRefit(data.refit);
        if (refit) ev.refit = refit;
        const approved = decodeApproved(data.approved);
        if (approved.length) ev.approved = approved;
      }
      // v1.344.0: what the chat already ran, for the session it escalates
      // into — whitelisted per row like every field here; an empty list
      // leaves the key absent.
      {
        const prior = decodePriorToolResults(data.prior_tool_results);
        if (prior.length) ev.prior_tool_results = prior;
      }
      // v1.406.0: the brain profile's receipt — whitelisted (lib/brainProfiles),
      // or the receipt never hears of a note saved to the user's memory base.
      {
        const brain = decodeBrainReceipt(data.brain);
        if (brain) ev.brain = brain;
      }
      // v1.417.0 (C2.4): the finish check's record, an object only.
      if (data.finish && typeof data.finish === "object" && !Array.isArray(data.finish))
        ev.finish = data.finish as Record<string, unknown>;
      return ev;
    }
    case "error": {
      const ev: Extract<SSEEvent, { type: "error" }> = {
        type: "error",
        detail: str(data.detail) || "stream error",
      };
      if (typeof data.status === "number") ev.status = data.status;
      // v1.332.0: a "local only" refusal names what it did not send to.
      if (str(data.code)) ev.code = str(data.code);
      if (str(data.provider)) ev.provider = str(data.provider);
      if (str(data.model)) ev.model = str(data.model);
      // v1.354.0 (G28): the plain words (lib/failureLine reads them).
      if (str(data.title)) ev.title = str(data.title);
      if (str(data.fix)) ev.fix = str(data.fix);
      if (str(data.technical)) ev.technical = str(data.technical);
      // v1.355.0 (G29): the press that fixes it, beside the words.
      if (str(data.fix_kind)) ev.fix_kind = str(data.fix_kind);
      if (str(data.fix_provider)) ev.fix_provider = str(data.fix_provider);
      // v1.499.3: whitelisted exactly like the done frame's copy.
      if (Array.isArray(data.unread_steers)) {
        const unread = (data.unread_steers as unknown[]).filter(
          (x): x is string => typeof x === "string" && x.trim().length > 0,
        );
        if (unread.length) ev.unread_steers = unread;
      }
      // v1.510.0 (L4): what the failed turn kept, whitelisted.
      if (str(data.kept_note)) ev.kept_note = str(data.kept_note);
      for (const key of ["tools_used", "documents"] as const) {
        if (Array.isArray(data[key])) {
          const list = (data[key] as unknown[]).filter(
            (x): x is string => typeof x === "string" && x.trim().length > 0,
          );
          if (list.length) ev[key] = list;
        }
      }
      return ev;
    }
    // v1.324.0: apps that talk back. Each decoder WHITELISTS (lib/mcpInteract)
    // and a frame without its id is no frame at all.
    case "mcp_elicitation": {
      const ask = decodeElicitation(data);
      return ask ? { type: "mcp_elicitation", ask } : null;
    }
    case "mcp_sampling": {
      const ask = decodeSampling(data);
      return ask ? { type: "mcp_sampling", ask } : null;
    }
    case "mcp_progress": {
      const fr = decodeProgress(data);
      return fr
        ? {
            type: "mcp_progress",
            call_id: fr.callId,
            pack: fr.pack,
            progress: fr.progress,
            total: fr.total,
            message: fr.message,
          }
        : null;
    }
    case "mcp_resolved": {
      const fr = decodeResolved(data);
      return fr ? { type: "mcp_resolved", ...fr } : null;
    }
    default:
      return null;
  }
}

/** JSON-parse an SSE `data` payload and map it to a typed event. Returns null on
 *  an unknown event name or malformed JSON. */
export function decodeSSE(event: string, rawData: string): SSEEvent | null {
  let data: Record<string, unknown>;
  try {
    data = JSON.parse(rawData) as Record<string, unknown>;
  } catch {
    return null;
  }
  return sseEventFrom(event, data);
}

/** ONE raw SSE frame (the text between blank-line separators): its `event:`
 *  name + joined `data:` lines; null for a `:`-comment (keepalive).
 *  v1.384.0: its `id:` too — a tagged follow's RESUME POSITION. */
function rawFrame(raw: string): { event: string; data: string; id?: string } | null {
  let event = "message";
  let id: string | undefined;
  const dataLines: string[] = [];
  for (const lineRaw of raw.split("\n")) {
    const line = lineRaw.endsWith("\r") ? lineRaw.slice(0, -1) : lineRaw;
    if (!line || line.startsWith(":")) continue; // blank or keepalive comment
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
    else if (line.startsWith("id:")) id = line.slice(3).trim();
  }
  if (dataLines.length === 0) return null;
  return id === undefined ? { event, data: dataLines.join("\n") } : { event, data: dataLines.join("\n"), id };
}

/** v1.369.0: hand every frame, decoded or not, to the caller's tap (Build's
 *  IJ harness reads the frames this file does not know: `ask_user`, an
 *  `mcp_resolved` for one, `account_limit`). Junk JSON is no frame. A tap
 *  that throws never breaks the stream. */
function tapFrame(frame: { event: string; data: string; id?: string }, onFrame?: StreamWatch["onFrame"]): void {
  if (!onFrame) return;
  let data: unknown;
  try {
    data = JSON.parse(frame.data);
  } catch {
    return;
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) return;
  try {
    onFrame(frame.event, data as Record<string, unknown>, frame.id);
  } catch {
    /* the caller's problem, never the turn's */
  }
}

function isAbort(e: unknown): boolean {
  return e instanceof Error && e.name === "AbortError";
}

// ------------------------------------------------------------------- streamSSE

/** A stream that delivers NO bytes — not even the daemon's keepalive comment,
 *  sent after 10 s of silence since v1.246.0 — for this long is dead. */
export const STREAM_STALL_MS = 60_000;

/** The daemon prepares a turn (reads the attachments, arms the tools) BEFORE
 *  it answers the request, so no bytes flow then. Past this, the preparation
 *  is stuck rather than slow (v1.246.0).
 *
 *  v1.312.0: a current daemon opens the response at once and prepares INSIDE
 *  it, heartbeat and `phase` frames included — so from the first byte the
 *  60 s stall rule governs preparation, and this bound only ever fires on an
 *  OLDER daemon that still answers after preparing. It stays long on purpose:
 *  lowering it to the stall value would cut off that daemon's slow-but-alive
 *  OCR of a big scan, which sends nothing at all until it is done. */
export const STREAM_PREP_MS = 10 * 60_000;

export function stallDetail(ms: number): string {
  return (
    `Nothing came back from Iron Jarvis for ${Math.round(ms / 1000)} s, so this ` +
    "turn was stopped. Anything it already finished is kept — press Retry to " +
    "run it again."
  );
}

export function prepDetail(ms: number): string {
  return (
    `Iron Jarvis spent over ${Math.max(1, Math.round(ms / 60_000))} minutes ` +
    "preparing this turn without starting it, so it was stopped. Press Retry, " +
    "or attach fewer or smaller files."
  );
}

/** The watchdog's limits and the progress hook for one stream (v1.246.0). */
export interface StreamWatch {
  stallMs?: number;
  prepMs?: number;
  /** The daemon finished preparing: the response has begun. */
  onOpen?: () => void;
  /** v1.369.0: every frame's name and parsed data, before it is decoded —
   *  the frames this file does not decode reach a caller only here.
   *  v1.798.0: optional 3rd `id` arg carries the raw SSE `id:` line when present. */
  onFrame?: (event: string, data: Record<string, unknown>, id?: string) => void;
  /** v1.384.0: a tagged frame's RESUME POSITION, called once the frame has
   *  been handed on and processed (its tap AND its decoded event). */
  onPosition?: (id: string) => void;
  /** v1.798.0: raw SSE `id:` line captured for each frame (e.g. Build › Code
   *  incremental `?after=` rejoin cursor), without affecting chat callers. */
  onEventId?: (id: string) => void;
  /** Readiness 12B (G05): the chat page following, by the id it named itself
   *  with — sent as the `X-IJ-Viewer` header (lib/chatAway), so the request's
   *  address stays exactly what it was. Absent: no header. */
  viewer?: string;
  /** Third plan CS3: the silence watchdog fired (no bytes for `stallMs`).
   *  Called once, before the stall's `error` frame — the frame itself is
   *  unchanged, so a caller that does not ask reads exactly what it did. */
  onStall?: () => void;
}

/**
 * POST `body` to an SSE endpoint and yield each decoded frame. The token rides
 * in an Authorization header (fetch, unlike EventSource, can set one). Aborts
 * are swallowed (the generator simply ends); a non-2xx response or a network
 * failure yields a single `error` event with the parsed detail.
 *
 * NEVER HANGS SILENTLY (v1.246.0). The user's report: chat "gets hung up from
 * time to time". Nothing here had a limit — a turn whose daemon stopped
 * answering spun forever. Two watchdogs end it with words instead: no bytes
 * at all for `stallMs` once the response has begun (the daemon's heartbeat
 * makes silence meaningful), and no response at all within `prepMs`. Both
 * abort OUR controller, which is linked to the caller's but is not it.
 */
export async function* streamSSE(
  path: string,
  body: unknown,
  signal?: AbortSignal,
  watch: StreamWatch = {},
): AsyncGenerator<SSEEvent> {
  const token = ijToken();
  const stallMs = watch.stallMs ?? STREAM_STALL_MS;
  const prepMs = watch.prepMs ?? STREAM_PREP_MS;
  const inner = new AbortController();
  const relay = () => inner.abort();
  if (signal?.aborted) inner.abort();
  else signal?.addEventListener("abort", relay, { once: true });
  let prepExpired = false;
  const prepTimer = setTimeout(() => {
    prepExpired = true;
    inner.abort();
  }, prepMs);
  let stalled = false;
  let stallTimer: ReturnType<typeof setTimeout> | undefined;
  try {
    let res: Response;
    try {
      // v1.336.0: no body = a GET (rejoining a turn the daemon is running).
      res = await fetch(`${API_BASE}${path}`, {
        method: body === undefined ? "GET" : "POST",
        headers: {
          ...(body === undefined ? {} : { "Content-Type": "application/json" }),
          Accept: "text/event-stream",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(watch.viewer ? { [VIEWER_HEADER]: watch.viewer } : {}),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
        // Readiness 12B review: no `cache: "no-store"` here (the v1.230.0 rule
        // lib/api.ts already follows) — it made Chromium skip its CORS
        // preflight cache, so EVERY turn sent an OPTIONS before its stream
        // (measured in Edge: two turns, two preflights; now one). Freshness is
        // the daemon's: every response, a stream's too, says no-store
        // (daemon/auth.NoStoreMiddleware), so nothing is kept on disk.
        signal: inner.signal,
      });
    } catch (e) {
      if (prepExpired) {
        yield { type: "error", detail: prepDetail(prepMs), status: 0 };
        return;
      }
      if (isAbort(e)) return;
      // A genuine transport failure (daemon unreachable) — flagged `offline` so the
      // caller can distinguish it from an in-band provider `error` frame (which also
      // carries status 0 but is NOT an offline condition).
      yield { type: "error", detail: OFFLINE_WORDS, status: 0, offline: true };
      return;
    } finally {
      clearTimeout(prepTimer);
    }

    if (!res.ok) {
      let detail = `${res.status} ${res.statusText}`;
      let hadDetail = false;
      let parsed:
        | {
            detail?: unknown;
            code?: unknown;
            provider?: unknown;
            model?: unknown;
            title?: unknown;
            fix?: unknown;
            technical?: unknown;
            fix_kind?: unknown;
            fix_provider?: unknown;
          }
        | undefined;
      let refusal: {
        code?: string;
        provider?: string;
        model?: string;
        title?: string;
        fix?: string;
        technical?: string;
        fix_kind?: string;
        fix_provider?: string;
      } = {};
      try {
        parsed = (await res.json()) as NonNullable<typeof parsed>;
        // v1.226.0: a list-shaped pydantic 422 flattens to "field: msg" (C4).
        if (parsed?.detail) {
          detail = flattenDetail(parsed.detail);
          hadDetail = true;
        }
        // v1.332.0: a 409 "local only" refusal names what it did not send to.
        if (str(parsed?.code)) {
          refusal = { code: str(parsed.code), provider: str(parsed.provider), model: str(parsed.model) };
        }
        // v1.354.0 (G28): a failed answer's plain words, when the body has them.
        if (str(parsed?.title)) {
          refusal = {
            ...refusal,
            title: str(parsed.title),
            fix: str(parsed.fix),
            technical: str(parsed.technical),
            // v1.355.0 (G29): the press that fixes it, when there is one.
            ...(str(parsed.fix_kind) ? { fix_kind: str(parsed.fix_kind) } : {}),
            ...(str(parsed.fix_provider) ? { fix_provider: str(parsed.fix_provider) } : {}),
          };
        }
      } catch {
        /* body wasn't JSON — keep the status line */
      }
      if (onPhoneDoor()) {
        const signOut = optionalPhoneSignedOut();
        if (signOut && signOut(res.status, parsed)) {
          return;
        }
        if (refusal.code === "phone_refused" && !hadDetail) {
          detail = optionalPhoneRefusedWords();
        }
      }
      yield { type: "error", detail, status: res.status, ...refusal };
      return;
    }

    const reader = res.body?.getReader();
    if (!reader) {
      yield { type: "error", detail: "no response body", status: res.status };
      return;
    }
    watch.onOpen?.();
    const armStall = () => {
      if (stallTimer !== undefined) clearTimeout(stallTimer);
      stallTimer = setTimeout(() => {
        stalled = true;
        watch.onStall?.();
        inner.abort();
        reader.cancel().catch(() => {
          /* already closed */
        });
      }, stallMs);
    };
    armStall();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      for (;;) {
        let chunk: ReadableStreamReadResult<Uint8Array>;
        try {
          chunk = await reader.read();
        } catch (e) {
          if (stalled) {
            yield { type: "error", detail: stallDetail(stallMs), status: 0 };
            return;
          }
          // v1.226.0: the daemon dying MID-TURN surfaces HERE, as a rejected
          // read() ("Failed to fetch" / "network error"), not in the pre-fetch
          // catch above. Flag it offline the same way so the page shows the
          // OfflineHint instead of raw transport text. Scoped to the transport
          // call only: a parser fault on a bad frame (below) is NOT offline.
          if (!isAbort(e)) {
            yield { type: "error", detail: OFFLINE_WORDS, status: 0, offline: true };
          }
          return;
        }
        const { value, done } = chunk;
        if (done) {
          if (stalled) {
            yield { type: "error", detail: stallDetail(stallMs), status: 0 };
            return;
          }
          break;
        }
        // ANY bytes — a keepalive comment included — prove the daemon is alive.
        armStall();
        buffer += decoder.decode(value, { stream: true });
        let sep: number;
        // Frames are separated by a blank line.
        while ((sep = buffer.indexOf("\n\n")) !== -1) {
          const raw = buffer.slice(0, sep);
          buffer = buffer.slice(sep + 2);
          const frame = rawFrame(raw);
          if (!frame) continue;
          tapFrame(frame, watch.onFrame);
          const ev = decodeSSE(frame.event, frame.data);
          if (ev) yield ev;
          // v1.384.0: AFTER the consumer processed it (the generator resumes
          // only once the loop body that read `ev` is done).
          if (frame.id !== undefined) {
            if (watch.onEventId) {
              try {
                watch.onEventId(frame.id);
              } catch {
                /* the caller's problem, never the turn's */
              }
            }
            watch.onPosition?.(frame.id);
          }
        }
      }
    } catch (e) {
      if (!isAbort(e)) {
        yield { type: "error", detail: e instanceof Error ? e.message : String(e) };
      }
    } finally {
      try {
        await reader.cancel();
      } catch {
        /* already closed */
      }
    }
  } finally {
    clearTimeout(prepTimer);
    if (stallTimer !== undefined) clearTimeout(stallTimer);
    signal?.removeEventListener("abort", relay);
  }
}

// ------------------------------------------------------------ tool-card upsert

/** Merge a `tool_call` frame into the live card list (keyed by id). A `started`
 *  frame adds a `running` card; a `finished` frame flips it to `done` while
 *  preserving the args the started frame carried if the finished one omitted
 *  them.
 *
 *  v1.323.0: stamps the CLIENT clock — `startedAt` on a started frame (kept
 *  through the merge; a repeated started frame never moves it), `endedAt` on
 *  a finished one — so the receipt can say how long each step took. `now` is
 *  a parameter so a caller applying one frame to two lists stamps both alike. */
export function upsertTool(
  prev: ToolCard[],
  ev: Extract<SSEEvent, { type: "tool_call" }>,
  now: number = Date.now(),
): ToolCard[] {
  const finished = ev.status === "finished";
  const patch: ToolCard = {
    id: ev.id,
    name: ev.name,
    status: finished ? "done" : "running",
  };
  if (ev.ok !== undefined) patch.ok = ev.ok;
  if (ev.args !== undefined) patch.args = ev.args;
  if (ev.output !== undefined) patch.output = ev.output;
  if (ev.detail !== undefined) patch.detail = ev.detail;
  if (ev.workRows !== undefined) patch.workRows = ev.workRows;
  if (ev.meaningOffer !== undefined) patch.meaningOffer = ev.meaningOffer;
  if (finished) patch.endedAt = now;
  else patch.startedAt = now;
  const idx = prev.findIndex((t) => t.id === patch.id);
  if (idx === -1) return [...prev, patch];
  const next = prev.slice();
  const merged = { ...next[idx], ...patch };
  if (next[idx].startedAt !== undefined) merged.startedAt = next[idx].startedAt;
  next[idx] = merged;
  return next;
}

// ---------------------------------------------------------------- useChatStream

/**
 * The error `run()` throws on a failed streaming turn. Extends {@link ApiError}
 * with two facts the caller needs to decide whether a non-streaming retry is
 * SAFE:
 *   - `committed` — the stream already produced a token or ran a tool, i.e. the
 *     server did real work for this turn. Re-POSTing would re-execute it (double
 *     tool side effects), so the caller MUST NOT silently fall back.
 *   - `offline` — a genuine transport failure (daemon unreachable), as opposed
 *     to an honest in-band provider `error` frame (both surface status 0).
 */
export class StreamError extends ApiError {
  readonly committed: boolean;
  readonly offline: boolean;
  /** Text streamed before the failure (empty if none) — so the caller can keep
   *  what the user already watched appear rather than dropping it on error. */
  readonly partial: string;
  /** v1.332.0: "local_only" when a local-only chat refused a cloud model, and
   *  the provider / model it did not send to ("" otherwise). */
  readonly code: string;
  readonly provider: string;
  readonly model: string;
  /** v1.354.0 (G28): the daemon's plain headline, what to do, and its masked
   *  technical text ("" when the failure carried none) — lib/failureLine. */
  readonly title: string;
  readonly fix: string;
  readonly technical: string;
  /** v1.355.0 (G29): the ONE press that fixes it ("sign_in" | "key" | "")
   *  and the provider it is for ("" when none) — lib/failureActions. */
  readonly fixKind: string;
  readonly fixProvider: string;
  /** v1.499.3: steer notes the failed turn never read ([] when none) — the
   *  caller puts them back in the box, as it does after a finished turn. */
  readonly unreadSteers: string[];
  /** v1.510.0 (L4): what the turn already did before it failed — the
   *  daemon's sentence ("" when no step ran), the steps that ran, the files
   *  they made or changed (absolute) and the step cards as the reply's
   *  steps, so the page keeps them on the failed reply. */
  readonly keptNote: string;
  readonly toolsUsed: string[];
  readonly documents: string[];
  readonly steps: TurnStep[];
  /** Third plan CS3: the page heard NOTHING from Iron Jarvis for the silence
   *  limit and stopped listening. The daemon's turn may well still be
   *  running (it is the daemon's, not the connection's), so this is never a
   *  stop: the caller asks the daemon before it says anything. */
  readonly stalled: boolean;
  constructor(
    message: string,
    status: number,
    committed: boolean,
    offline: boolean,
    partial = "",
    refusal: {
      code?: string;
      provider?: string;
      model?: string;
      title?: string;
      fix?: string;
      technical?: string;
      fix_kind?: string;
      fix_provider?: string;
      unread_steers?: string[];
      kept_note?: string;
      tools_used?: string[];
      documents?: string[];
      steps?: TurnStep[];
      stalled?: boolean;
    } = {},
  ) {
    super(message, status);
    this.name = "StreamError";
    this.committed = committed;
    this.offline = offline;
    this.partial = partial;
    this.code = refusal.code ?? "";
    this.provider = refusal.provider ?? "";
    this.model = refusal.model ?? "";
    this.title = refusal.title ?? "";
    this.fix = refusal.fix ?? "";
    this.technical = refusal.technical ?? "";
    this.fixKind = refusal.fix_kind ?? "";
    this.fixProvider = refusal.fix_provider ?? "";
    this.unreadSteers = [...(refusal.unread_steers ?? [])];
    this.keptNote = refusal.kept_note ?? "";
    this.toolsUsed = [...(refusal.tools_used ?? [])];
    this.documents = [...(refusal.documents ?? [])];
    this.steps = [...(refusal.steps ?? [])];
    this.stalled = refusal.stalled === true;
  }
}

/** A mid-turn approval request the turn is currently PAUSED on (v1.187.0). */
export interface PendingApproval {
  id: string;
  callId: string;
  tool: string;
  args?: Record<string, unknown>;
  /** Seconds the daemon waits for the answer; 0 = until answered (v1.247.0). */
  timeoutS?: number;
  /** A batched ask (v1.247.0): calls covered, and up to three examples. */
  count?: number;
  examples?: Record<string, unknown>[];
  /** v1.299.0: "Always allow exactly this" is offered only when true. */
  canAlways?: boolean;
  argsHash?: string;
  /** v1.332.0: a "local only" chat's card; "Allow once" and "Deny" only. */
  onceOnly?: boolean;
  /** v1.375.0: why it asks every time — "git" (a commit or push on a Build
   *  session's own branch); v1.376.0 review: "page" (a click in the agent's
   *  browser that reads as deleting, sending or paying); v1.381.0:
   *  "command" (a shell step a project's or a plugin's slash command asked
   *  for); absent = a local-only chat's card. */
  onceReason?: OnceReason;
  /** v1.346.0: what the call would spend, in the daemon's words; present
   *  only when the tool quoted a price (media generation). */
  costNote?: string;
  /** v1.352.0 (G25): can the action be undone (the daemon's verdict)?
   *  Absent when it did not say (a read-only tool, the plan ask, an older
   *  daemon): the card then says nothing about undo. */
  reversible?: boolean;
  /** v1.417.0 (C1.7): why it asks, in the daemon's one sentence; the card's
   *  one explanatory line. Absent = an older daemon (today's card). */
  why?: string;
  /** v1.417.0 (C1.7): who asks; "iron_jarvis" = Iron Jarvis's own check. */
  asker?: "model" | "iron_jarvis";
  /** v1.433.0 (A16): the tool is new (or changed) in its app since the user
   *  added the app; the card says so. Absent = not said (an older daemon,
   *  a listing row). */
  quarantined?: boolean;
  /** Next leaps 20-b: the extension this card asks to use in this chat (it is
   *  not on for it); "Allow for this chat" turns it on, as the Tools menu ›
   *  Connections does. Absent on every other card. */
  useExtension?: { id: string; name: string };
  /** Next leaps 23-c: a card shown IN FULL (the council's start card:
   *  every seat, where it runs and what it costs). Absent on every other
   *  card. */
  startCard?: CouncilPlan;
  /** 25-c: chat's merge card shown IN FULL (the merge preview). Absent on
   *  every other card. */
  mergeCard?: MergeAsk;
  /** H-16: this card names a coding session's changes on this PC's own
   *  screen; when they are no longer kept, the card says so. Absent on
   *  every other card. */
  namesOnPc?: boolean;
}

/**
 * The live reply, readable without re-rendering the caller (v1.250.0, S-03).
 *
 * Every streamed token used to `setText` in the hook, which re-renders
 * WHOEVER CALLED IT — on the chat page that is a 7,750-line component, so a
 * long answer redrew the whole conversation once per word. The text now lands
 * in a ref, is published at most once per animation frame, and reaches the one
 * component that shows it through this store.
 */
export interface TextStore {
  /** The reply so far — always current, even between frames. */
  get(): string;
  /** Called after each flush; returns an unsubscribe. */
  subscribe(cb: () => void): () => void;
}

/** v1.417.0: a value readable without re-rendering the caller (the twin of
 *  {@link TextStore} for a value that is not text). */
export interface ValueStore<T> {
  get(): T;
  subscribe(cb: () => void): () => void;
}

/** v1.417.0 (C2.4): the finish check's own round, as it runs — kept OUT of
 *  the live reply (its "N. met:" checklist is bookkeeping the saved reply
 *  drops) and shown as one quiet line instead. */
export interface LiveFinish {
  /** The check's round has started (a frame carried `check: "finish"`). */
  running: boolean;
  /** The check's own test run: running, then passed or failed; null = none. */
  test: "running" | "passed" | "failed" | null;
  /** The `done` frame's record (raw), once it arrived. */
  record: Record<string, unknown> | null;
}

export interface UseChatStreamOptions {
  /** Keep the live text in React state (default true). Pass false when the
   *  text is rendered by a child through `textStore`, so the caller does not
   *  re-render per frame. */
  textInState?: boolean;
  /** v1.417.0 (C2.1): keep "when the turn last moved" in React state (default
   *  true). Pass false when nothing on the caller reads `lastEventAt` — every
   *  frame (each token) would otherwise re-render the caller; the value is
   *  still readable through `lastEventStore`. */
  clockInState?: boolean;
  /** v1.384.0: a running reply's state kept while the user was elsewhere
   *  (lib/turnCache) — drawn on the FIRST render (streaming, its text, steps,
   *  card), so a return shows where the user was before anything is read.
   *  Read once, at mount. */
  seed?: StreamSeed | null;
}

/** v1.384.0: a running reply's folded state — what `run` has drawn so far —
 *  so the page can keep it while the user is elsewhere and carry on from it
 *  (`RunOptions.resume`). Plain data: nothing in it is live. */
export interface StreamSeed {
  text: string;
  thinking: string;
  tools: ToolCard[];
  approval: PendingApproval | null;
  mcpAsks: McpAsk[];
  phase: TurnPhase | null;
  prepStep: PrepStep | null;
  startedAt: number | null;
  committed: boolean;
  steered: string[];
  askIds: string[];
  thinkingMs: number | null;
  firstTokenAt: number | null;
  truncated: boolean;
  provider?: string;
  model?: string;
  /** v1.417.0: the finish check's round, as far as it got. */
  finish?: LiveFinish | null;
}

/** The live text of `stream`, subscribed at the component that SHOWS it.
 *  Falls back to `stream.text` for a stream that has no store (the chat
 *  tests mock this hook with a plain object). */
export function useLiveText(stream: Pick<UseChatStream, "text" | "textStore">): string {
  const store = stream.textStore;
  const subscribe = useCallback(
    (cb: () => void) => (store ? store.subscribe(cb) : () => {}),
    [store],
  );
  const live = useSyncExternalStore(
    subscribe,
    () => (store ? store.get() : ""),
    () => "",
  );
  return store ? live : stream.text;
}

/** v1.323.0: lives in its own module (see lib/liveThinking.ts). */
export { useLiveThinking } from "./liveThinking";

export interface UseChatStream {
  /** True while a turn is in flight. */
  streaming: boolean;
  /** Accumulated assistant text so far this turn. Empty when the caller asked
   *  for `textInState: false` — read `textStore` (or `useLiveText`) instead. */
  text: string;
  /** The live reply, readable without re-rendering this hook's caller. */
  textStore?: TextStore;
  /** v1.323.0: the turn's reasoning so far, in state only when the caller
   *  keeps text in state (else "" — read `thinkingStore` / `useLiveThinking`).
   *  Optional so a hand-built test double need not carry it. */
  thinking?: string;
  /** v1.323.0: the live reasoning, published with the live text. */
  thinkingStore?: TextStore;
  /** Live tool cards for this turn, keyed by call id. */
  tools: ToolCard[];
  /** The approval the turn is paused on, or null. The page renders the card;
   *  answering goes through POST /chat/approvals/{id} — this hook only holds
   *  the state, so the decision has exactly one write path. */
  approval: PendingApproval | null;
  /** v1.324.0: what installed apps asked during this turn — open questions
   *  (no `outcome`) and the ones that ended, with how they ended, so the card
   *  can say so. Cleared when the next turn starts; asks still open when the
   *  turn ends become "stopped". Optional so a hand-built test double need
   *  not carry it. Answering goes through lib/mcpInteract's fetchers. */
  mcpAsks?: McpAsk[];
  /** Where the running turn is (v1.246.0): `preparing` until the daemon has
   *  read the attachments and begun the response, then `working`; null when
   *  no turn is running. */
  phase: TurnPhase | null;
  /** The running turn's request carried attachments — so `preparing` can
   *  honestly say it is reading them. */
  withFiles: boolean;
  /** v1.312.0: the preparation stage the daemon last announced (a `phase`
   *  frame), or null — none announced, or the model has started (a round,
   *  token, tool call or approval ends preparation). Optional so a caller's
   *  hand-built stream (a test double) need not carry it. */
  prepStep?: PrepStep | null;
  /** Next leaps 42-a: the running turn waits on the model's computer (a
   *  paired computer's own work goes first): its words, or null. Optional
   *  so a hand-built test double need not carry it. */
  waitWords?: string | null;
  /** When the running turn started (ms epoch), or null. */
  startedAt: number | null;
  /** When the running turn last produced a real frame (ms epoch), or null.
   *  Keepalives do not count: they prove the daemon is alive, not that the
   *  turn moved. */
  lastEventAt: number | null;
  /** v1.417.0 (C2.1): `lastEventAt`, readable without re-rendering this
   *  hook's caller (the only place it lives for `clockInState: false`).
   *  Optional so a hand-built test double need not carry it. */
  lastEventStore?: ValueStore<number | null>;
  /** v1.417.0 (C2.4): the finish check's round of the running turn (null
   *  when none ran). Optional so a hand-built test double need not carry it. */
  finishStore?: ValueStore<LiveFinish | null>;
  /** Drive one chat turn. Accumulates tokens into `text`, upserts tool frames
   *  into `tools`, and resolves with the authoritative reply. Throws an
   *  ApiError on an `error` frame (matching the non-streaming POST /chat path). */
  run: (
    body: unknown,
    onToken?: (delta: string, full: string) => void,
    /** v1.311.0 (W3-1): a `reset` frame discarded the text so far; the
     *  tokens after it replace it (`full` restarts from them). A consumer
     *  that tracks an offset into the text (the TTS feed) rewinds here. */
    onReset?: () => void,
    /** v1.336.0: REJOIN the daemon-owned turn with this id instead of
     *  starting one (`GET /chat/turns/{id}/stream`): what it has sent so far,
     *  then the rest, read exactly like a new turn's frames. `body` is then
     *  unused. */
    opts?: RunOptions,
  ) => Promise<ChatStreamResult>;
  /** Abort the in-flight turn (resolves `run` with whatever streamed so far). */
  abort: () => void;
  /** v1.384.0: the running reply's folded state as `run` holds it now (null
   *  when no turn has run). Optional so a hand-built test double need not
   *  carry it. */
  seedOf?: () => StreamSeed | null;
}

/** How `run` reaches its turn. */
export interface RunOptions {
  /** v1.336.0: REJOIN the daemon-owned turn with this id (see `run`). */
  rejoin?: string;
  /** v1.369.0: POST the body HERE instead of `/chat/stream` — a Build
   *  session's turn (`/build/sessions/{id}/turn`) streams the same frames. */
  path?: string;
  /** v1.369.0: every frame's name and data, before decoding (StreamWatch). */
  onFrame?: (event: string, data: Record<string, unknown>) => void;
  /** v1.384.0: ask for a TAGGED rejoin (`?ids=1`): every frame carries its
   *  resume position (`onPosition`), the stored part between `resume` and
   *  `caught_up`. (A Build turn's POST asks with `ids: true` in its body.) */
  ids?: boolean;
  /** v1.384.0: CARRY ON from a kept state: the rejoin asks only for what came
   *  after `after` (`?after=<i>:<c>`), and `run` starts from `seed` instead
   *  of empty. A daemon that answers with the whole turn (`resume` with
   *  `resumed: false`, or no `resume` at all) is folded from scratch. */
  resume?: { after: string; seed: StreamSeed };
  /** v1.384.0: a frame's resume position, once it was processed. */
  onPosition?: (id: string) => void;
  /** Readiness 12B (G05): the chat page following, by the id it named itself
   *  with (the `X-IJ-Viewer` header; lib/chatAway). It tells the daemon when
   *  it leaves the screen, so a turn parked on the user is listed where the
   *  user is. Absent: the request is byte-for-byte what it was. */
  viewer?: string;
}

/**
 * Drive a single streaming chat turn against `POST /chat/stream`. One turn at a
 * time: a new `run` (or `abort`) tears down any prior AbortController.
 */
/** See {@link UseChatStream.phase}. */
export type TurnPhase = "preparing" | "working";

function carriesFiles(body: unknown): boolean {
  const atts = (body as { attachments?: unknown } | null)?.attachments;
  return Array.isArray(atts) && atts.length > 0;
}

export function useChatStream(opts: UseChatStreamOptions = {}): UseChatStream {
  // v1.250.0 (S-03): a caller that renders the live text in a CHILD passes
  // `textInState: false` — the growing reply then reaches that child through
  // `textStore` and the caller itself never re-renders per token. Everyone
  // else keeps `text` as state, exactly as before.
  const textInState = opts.textInState ?? true;
  // v1.417.0 (C2.1): the same for "when the turn last moved".
  const clockInState = opts.clockInState ?? true;
  // v1.384.0: a kept reply is drawn on the FIRST render (read once, at mount).
  const seedRef = useRef<StreamSeed | null | undefined>(undefined);
  if (seedRef.current === undefined) seedRef.current = opts.seed ?? null;
  const seed0 = seedRef.current;
  const [streaming, setStreaming] = useState(!!seed0);
  const [text, setText] = useState(textInState && seed0 ? seed0.text : "");
  // The live text and its subscribers. The ref is the truth (a handler reads
  // it synchronously); state/notifications are flushed at most once a frame.
  const textRef = useRef(seed0?.text ?? "");
  const listenersRef = useRef<Set<() => void>>(new Set());
  const frameRef = useRef<number | null>(null);
  const frameKindRef = useRef<"raf" | "timeout" | null>(null);
  const storeRef = useRef<TextStore | null>(null);
  if (storeRef.current === null) {
    storeRef.current = {
      get: () => textRef.current,
      subscribe: (cb: () => void) => {
        listenersRef.current.add(cb);
        return () => listenersRef.current.delete(cb);
      },
    };
  }
  // v1.323.0: the reasoning text rides the SAME mechanism — its own ref and
  // listeners, published by the same once-a-frame flush.
  const [thinking, setThinking] = useState(textInState && seed0 ? seed0.thinking : "");
  const thinkingRef = useRef(seed0?.thinking ?? "");
  const thinkingListenersRef = useRef<Set<() => void>>(new Set());
  const thinkingStoreRef = useRef<TextStore | null>(null);
  if (thinkingStoreRef.current === null) {
    thinkingStoreRef.current = {
      get: () => thinkingRef.current,
      subscribe: (cb: () => void) => {
        thinkingListenersRef.current.add(cb);
        return () => thinkingListenersRef.current.delete(cb);
      },
    };
  }
  const cancelFrame = useCallback(() => {
    if (frameRef.current === null) return;
    const id = frameRef.current;
    const kind = frameKindRef.current;
    frameRef.current = null;
    frameKindRef.current = null;
    if (kind === "timeout") clearTimeout(id as unknown as ReturnType<typeof setTimeout>);
    else if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(id);
    else clearTimeout(id as unknown as ReturnType<typeof setTimeout>);
  }, []);
  const notifyThinking = useCallback(() => {
    if (textInState) setThinking(thinkingRef.current);
    for (const cb of [...thinkingListenersRef.current]) cb();
  }, [textInState]);
  const flushText = useCallback(() => {
    cancelFrame();
    if (textInState) setText(textRef.current);
    for (const cb of [...listenersRef.current]) cb();
    notifyThinking();
  }, [cancelFrame, textInState, notifyThinking]);
  const scheduleText = useCallback(() => {
    if (frameRef.current !== null) return; // a flush is already queued
    if (typeof requestAnimationFrame === "function") {
      frameKindRef.current = "raf";
      frameRef.current = requestAnimationFrame(() => {
        frameRef.current = null;
        frameKindRef.current = null;
        if (textInState) setText(textRef.current);
        for (const cb of [...listenersRef.current]) cb();
        notifyThinking();
      });
    } else {
      frameKindRef.current = "timeout";
      frameRef.current = setTimeout(() => {
        frameRef.current = null;
        frameKindRef.current = null;
        if (textInState) setText(textRef.current);
        for (const cb of [...listenersRef.current]) cb();
        notifyThinking();
      }, 16) as unknown as number;
    }
  }, [textInState, notifyThinking]);
  const [tools, setTools] = useState<ToolCard[]>(seed0?.tools ?? []);
  const [approval, setApproval] = useState<PendingApproval | null>(seed0?.approval ?? null);
  const [mcpAsks, setMcpAsks] = useState<McpAsk[]>(seed0?.mcpAsks ?? []);
  const [phase, setPhase] = useState<TurnPhase | null>(seed0 ? (seed0.phase ?? "working") : null);
  const [withFiles, setWithFiles] = useState(false);
  const [prepStep, setPrepStep] = useState<PrepStep | null>(seed0?.prepStep ?? null);
  // Next leaps 42-a: the words of a wait the model's computer announced.
  const [waitWords, setWaitWords] = useState<string | null>(null);
  const [startedAt, setStartedAt] = useState<number | null>(seed0?.startedAt ?? null);
  const [lastEventAt, setLastEventAt] = useState<number | null>(
    seed0 && clockInState ? Date.now() : null,
  );
  // v1.417.0 (C2.1): the clock's truth and its readers — a caller that keeps
  // it out of state is never re-rendered by a token.
  // FE-P0-1: throttle store notifications to >= 500 ms with a trailing flush
  // so QuietNote / leaf subscribers don't re-render on every SSE token while
  // lastEventRef.current stays synchronously exact for `.get()`.
  const LAST_EVENT_THROTTLE_MS = 500;
  const lastEventRef = useRef<number | null>(seed0 ? Date.now() : null);
  const lastEventListenersRef = useRef<Set<() => void>>(new Set());
  const lastEventNotifiedRef = useRef<number>(0);
  const lastEventTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastEventStoreRef = useRef<ValueStore<number | null> | null>(null);
  if (lastEventStoreRef.current === null) {
    lastEventStoreRef.current = {
      get: () => lastEventRef.current,
      subscribe: (cb: () => void) => {
        lastEventListenersRef.current.add(cb);
        return () => lastEventListenersRef.current.delete(cb);
      },
    };
  }
  const clearLastEventTimer = useCallback(() => {
    if (lastEventTimerRef.current !== null) {
      clearTimeout(lastEventTimerRef.current);
      lastEventTimerRef.current = null;
    }
  }, []);
  const notifyLastEvent = useCallback((at: number | null) => {
    lastEventNotifiedRef.current = at ?? 0;
    for (const cb of [...lastEventListenersRef.current]) cb();
  }, []);
  const noteEvent = useCallback(
    (at: number | null) => {
      lastEventRef.current = at;
      if (clockInState) setLastEventAt(at);
      if (at === null) {
        clearLastEventTimer();
        notifyLastEvent(null);
        return;
      }
      if (lastEventListenersRef.current.size === 0) return;
      const prev = lastEventNotifiedRef.current;
      const elapsed = prev > 0 ? at - prev : LAST_EVENT_THROTTLE_MS;
      if (prev === 0 || elapsed < 0 || elapsed >= LAST_EVENT_THROTTLE_MS) {
        clearLastEventTimer();
        notifyLastEvent(at);
        return;
      }
      if (lastEventTimerRef.current === null) {
        lastEventTimerRef.current = setTimeout(() => {
          lastEventTimerRef.current = null;
          notifyLastEvent(lastEventRef.current);
        }, Math.min(LAST_EVENT_THROTTLE_MS, Math.max(1, LAST_EVENT_THROTTLE_MS - elapsed)));
      }
    },
    [clockInState, clearLastEventTimer, notifyLastEvent],
  );
  // FE-P2-2: cancel any queued animation frame or trailing throttle timer on unmount.
  useEffect(
    () => () => {
      cancelFrame();
      clearLastEventTimer();
    },
    [cancelFrame, clearLastEventTimer],
  );
  // v1.417.0 (C2.4): the finish check's round, as its own small store.
  const finishRef = useRef<LiveFinish | null>(seed0?.finish ?? null);
  const finishListenersRef = useRef<Set<() => void>>(new Set());
  const finishStoreRef = useRef<ValueStore<LiveFinish | null> | null>(null);
  if (finishStoreRef.current === null) {
    finishStoreRef.current = {
      get: () => finishRef.current,
      subscribe: (cb: () => void) => {
        finishListenersRef.current.add(cb);
        return () => finishListenersRef.current.delete(cb);
      },
    };
  }
  const publishFinish = useCallback((next: LiveFinish | null) => {
    if (finishRef.current === next) return;
    finishRef.current = next;
    for (const cb of [...finishListenersRef.current]) cb();
  }, []);
  const abortRef = useRef<AbortController | null>(null);
  // Monotonic turn sequence so a superseded turn's async teardown never
  // corrupts a newer live (or already-finished) replacement turn.
  const runSeqRef = useRef(0);
  // v1.384.0 / FE-P2-2: the running reply's folded state, built lazily on
  // demand in `seedOf()` instead of cloning arrays on every SSE frame.
  const liveRef = useRef<StreamSeed | null>(seed0);
  const liveSnapshotRef = useRef<(() => StreamSeed) | null>(null);

  const abort = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    // A card left up after its stream died would collect a click the daemon
    // can only 404 — the pending entry is popped when the wait ends.
    setApproval(null);
  }, []);

  const seedOf = useCallback(
    () => (liveSnapshotRef.current ? liveSnapshotRef.current() : liveRef.current),
    [],
  );

  const run = useCallback(
    async (
      body: unknown,
      onToken?: (delta: string, full: string) => void,
      onReset?: () => void,
      runOpts: RunOptions = {},
    ): Promise<ChatStreamResult> => {
      abortRef.current?.abort(); // tear down any prior turn
      const seq = ++runSeqRef.current;
      const controller = new AbortController();
      abortRef.current = controller;
      // v1.384.0: CARRY ON from a kept state — nothing is cleared, the
      // folds below start from it, and the rejoin asks only for the rest.
      const from = runOpts.resume?.seed ?? null;
      setStreaming(true);
      // `let`: a rejoin's whole replay moves it to the turn's real start.
      let t0 = from?.startedAt ?? Date.now();
      if (!from) {
        setText("");
        textRef.current = "";
        // v1.323.0: the reasoning resets per turn. A store reader that showed
        // the LAST turn's thinking hears the reset now, not at the first flush.
        if (thinkingRef.current) {
          thinkingRef.current = "";
          notifyThinking();
        }
        setTools([]);
        setApproval(null);
        setMcpAsks([]);
        setPhase("preparing");
        setWithFiles(carriesFiles(body));
        setPrepStep(null);
        setWaitWords(null);
        setStartedAt(t0);
        noteEvent(t0);
        publishFinish(null);
      }
      // Third plan CS3: did the silence watchdog end this stream?
      let stalledOut = false;
      const watch: StreamWatch = {
        onStall: () => {
          stalledOut = true;
        },
        onOpen: () => {
          if (abortRef.current !== controller) return;
          // A kept state already says where the turn is; a frame moves it.
          if (from) return;
          setPhase("working");
          noteEvent(Date.now());
        },
        ...(runOpts.onFrame
          ? {
              onFrame: (event: string, data: Record<string, unknown>) => {
                if (abortRef.current === controller) runOpts.onFrame?.(event, data);
              },
            }
          : {}),
        ...(runOpts.onPosition
          ? {
              onPosition: (id: string) => {
                if (abortRef.current === controller) runOpts.onPosition?.(id);
              },
            }
          : {}),
        // Readiness 12B (G05): who follows — a header, the address unchanged.
        ...(runOpts.viewer?.trim() ? { viewer: runOpts.viewer.trim() } : {}),
      };

      let acc = from?.text ?? "";
      let done: Omit<ChatStreamResult, TurnExtras> | null = null;
      let provider: string | undefined = from?.provider;
      let model: string | undefined = from?.model;
      // Did the server do real work for this turn (streamed a token or ran a
      // tool)? If so, a non-streaming re-POST on failure would re-execute it.
      let committed = from?.committed ?? false;
      const steered: string[] = [...(from?.steered ?? [])];
      // v1.323.0: this turn's reasoning, timing and tool cards (a local copy
      // of the cards — the state list belongs to the screen; the result needs
      // them in order the moment the loop ends).
      let thought = from?.thinking ?? "";
      // Thinking time = the sum of each run of thinking frames, from its
      // first delta to the next frame of any other kind (or the end) — so a
      // second round's thinking after the first round's words still counts.
      let thinkingSince: number | null = null;
      let thinkingMs: number | null = from?.thinkingMs ?? null;
      let firstTokenAt: number | null = from?.firstTokenAt ?? null;
      let truncated = from?.truncated ?? false;
      let cards: ToolCard[] = from?.tools ?? [];
      // v1.384.0: the card and the app asks as this run folds them (the
      // screen's state is set FROM these, so a replay can draw them once).
      let pending: PendingApproval | null = from?.approval ?? null;
      let asks: McpAsk[] = from?.mcpAsks ?? [];
      let prep: PrepStep | null = from?.prepStep ?? null;
      let waitingNow = false;
      // v1.417.0 (C2.4): the finish check's round as this run folds it.
      let fin: LiveFinish | null = from?.finish ?? null;
      // v1.324.0: the ids of the app asks THIS turn raised — the settle at the
      // end stops only these, so a newer turn's open question is never eaten.
      const askIds = new Set<string>(from?.askIds ?? []);
      // v1.384.0: inside a tagged follow's STORED part (`resume` ..
      // `caught_up`) nothing is drawn frame by frame: the folds below run,
      // and `caught_up` (or the end) draws the result in ONE pass. A stream
      // with no `resume` frame (an untagged follow, an older daemon) draws
      // every frame as it comes, exactly as before.
      let replaying = false;
      let first = true;
      const buildSnapshot = (): StreamSeed => ({
        text: acc,
        thinking: thought,
        tools: cards,
        approval: pending,
        mcpAsks: asks,
        phase: "working",
        prepStep: prep,
        startedAt: t0,
        committed,
        steered: [...steered],
        askIds: [...askIds],
        thinkingMs,
        firstTokenAt,
        truncated,
        ...(provider ? { provider } : {}),
        ...(model ? { model } : {}),
        finish: fin,
      });
      liveSnapshotRef.current = buildSnapshot;
      const drawAll = () => {
        textRef.current = acc;
        thinkingRef.current = thought;
        setTools(cards);
        setApproval(pending);
        setMcpAsks(asks);
        setPrepStep(prep);
        setPhase("working");
        noteEvent(Date.now());
        publishFinish(fin);
        flushText();
      };
      const restart = () => {
        // The daemon answered with the WHOLE turn: fold it from nothing.
        acc = "";
        thought = "";
        cards = [];
        pending = null;
        asks = [];
        prep = null;
        committed = false;
        steered.length = 0;
        askIds.clear();
        thinkingMs = null;
        firstTokenAt = null;
        truncated = false;
        fin = null;
      };

      const query = runOpts.rejoin
        ? runOpts.resume?.after
          ? `?after=${encodeURIComponent(runOpts.resume.after)}`
          : runOpts.ids
            ? "?ids=1"
            : ""
        : "";
      // Readiness 12B (G05): the turn this page follows, under its viewer id
      // (lib/chatAway) — its name, so the page can say it left the screen.
      const viewer = (runOpts.viewer ?? "").trim();
      const followed = viewer
        ? (runOpts.rejoin ??
            String(((body ?? {}) as { turn_id?: unknown }).turn_id ?? "").trim())
        : "";
      if (followed) noteFollowing(followed, viewer);
      try {
        for await (const ev of streamSSE(
          runOpts.rejoin
            ? `/chat/turns/${encodeURIComponent(runOpts.rejoin)}/stream${query}`
            : (runOpts.path ?? "/chat/stream"),
          runOpts.rejoin ? undefined : body,
          controller.signal,
          watch,
        )) {
          if (runSeqRef.current !== seq || abortRef.current !== controller) break;
          if (first) {
            first = false;
            // A kept state carried on ONLY when the daemon says it resumed;
            // an answer with no `resume` frame (an older daemon) is the whole
            // turn, drawn as it comes, from nothing.
            if (from && ev.type !== "resume") {
              restart();
              drawAll();
            }
          }
          if (ev.type === "resume") {
            replaying = true;
            if (!ev.resumed) restart();
            // v1.384.0 review: a REJOIN's whole replay (a reload) counts from
            // the turn's real start, never from now — the daemon says when
            // it was (never ahead of this clock: it may be another
            // machine's). A POST keeps its own clock: it started it.
            if (!ev.resumed && runOpts.rejoin && ev.startedAt !== undefined) {
              t0 = Math.min(ev.startedAt, Date.now());
              setStartedAt(t0);
            }
            continue;
          }
          if (ev.type === "caught_up") {
            replaying = false;
            drawAll();
            continue;
          }
          // A real frame moved the turn (keepalives never reach here).
          if (!replaying && ev.type !== "done" && ev.type !== "error") noteEvent(Date.now());
          if (ev.type !== "thinking" && thinkingSince !== null) {
            thinkingMs = (thinkingMs ?? 0) + Math.max(0, Date.now() - thinkingSince);
            thinkingSince = null;
          }
          // v1.312.0: anything but a stage name means preparation is over —
          // the bubble's stage words must not outlive it. (A `meta` frame is
          // routing, not progress; it leaves the words alone.)
          if (ev.type !== "phase" && ev.type !== "meta" && ev.type !== "approval_resolved" && prep !== null) {
            prep = null;
            if (!replaying) setPrepStep(null);
          }
          // Next leaps 42-a: the model's own frames end a wait's words.
          if (ev.type !== "provider_wait" && ev.type !== "meta" && ev.type !== "phase" && waitingNow) {
            waitingNow = false;
            if (!replaying) setWaitWords(null);
          }
          // v1.417.0 (C2.4): the FINISH CHECK's own round — its words (the
          // "N. met:" checklist the saved reply drops), thinking and test run
          // are bookkeeping: they never reach the live reply or its rows. The
          // round is folded into its own store, shown as one quiet line.
          if (
            (ev.type === "token" || ev.type === "thinking" || ev.type === "reset" ||
              ev.type === "round" || ev.type === "tool_call") &&
            ev.check === "finish"
          ) {
            if (ev.type !== "reset") committed = true;
            const was: LiveFinish = fin ?? { running: false, test: null, record: null };
            const test: LiveFinish["test"] =
              ev.type === "tool_call"
                ? ev.status === "started"
                  ? "running"
                  : ev.ok === false
                    ? "failed"
                    : "passed"
                : was.test;
            if (!was.running || test !== was.test) fin = { ...was, running: true, test };
            if (!replaying) publishFinish(fin);
            if (ev.type === "round" && ev.steer) steered.push(ev.steer);
            continue;
          }
          switch (ev.type) {
            case "token":
              committed = true;
              if (firstTokenAt === null) firstTokenAt = Date.now();
              acc += ev.text;
              // v1.250.0 (S-03): the ref is the truth; the screen catches up
              // once a frame. `onToken` still sees EVERY token (the TTS feed
              // splits on whole words and must not miss one).
              if (!replaying) {
                textRef.current = acc;
                scheduleText();
              }
              onToken?.(ev.text, acc);
              break;
            case "reset":
              // v1.311.0 (W3-1): the daemon is about to stream a REPLACEMENT
              // (the language rewrite). Without this the rewrite was glued
              // onto the wrong-language text until `done` overwrote it. Clear
              // the accumulator too — a Stop, a dropped stream or an error
              // falls back to `acc`, and must see only the replacement. The
              // empty bubble rides the same once-a-frame publish as a token.
              // NOT `committed`: a reset is not work; the tokens around it are.
              // v1.422.0 (B1): a `drop` takes back only that many characters
              // (a retried round's own words), never the earlier rounds'.
              // v1.422.0 review: `drop` is the daemon's count (code points,
              // Python's len) — never UTF-16 units (an emoji is two).
              acc = ev.drop ? dropCodePoints(acc, ev.drop) : "";
              if (!replaying) {
                textRef.current = acc;
                scheduleText();
              }
              onReset?.();
              break;
            case "thinking":
              // v1.323.0: display-only reasoning. NOT `committed` (no side
              // effects — a re-POST after thinking alone replays nothing) and
              // never part of `acc`/the reply. Same once-a-frame publish.
              if (!ev.text) break;
              if (thinkingSince === null) thinkingSince = Date.now();
              thought += ev.text;
              if (!replaying) {
                thinkingRef.current = thought;
                scheduleText();
              }
              break;
            case "tool_call": {
              committed = true;
              // One clock reading for both lists, so the screen's card and
              // the result's step agree to the millisecond.
              const now = Date.now();
              cards = upsertTool(cards, ev, now);
              if (!replaying) setTools(cards);
              break;
            }
            case "approval":
              // The turn is PAUSED server-side; render the card. Counts as
              // committed work — the model has already chosen this call, so a
              // silent re-POST would replay the turn.
              committed = true;
              pending = {
                id: ev.id,
                callId: ev.call_id,
                tool: ev.tool,
                args: ev.args,
                timeoutS: ev.timeout_s,
                count: ev.count,
                examples: ev.examples,
                canAlways: ev.can_always === true,
                argsHash: ev.args_hash,
                ...(ev.once_only === true ? { onceOnly: true } : {}),
                ...(onceReasonOf(ev.once_reason) ? { onceReason: onceReasonOf(ev.once_reason) } : {}),
                ...(ev.cost_note ? { costNote: ev.cost_note } : {}),
                ...(typeof ev.reversible === "boolean" ? { reversible: ev.reversible } : {}),
                ...(ev.why ? { why: ev.why } : {}),
                ...(ev.asker ? { asker: ev.asker } : {}),
                ...(ev.quarantined === true ? { quarantined: true } : {}),
                ...(ev.use_extension ? { useExtension: ev.use_extension } : {}),
                ...(ev.start_card ? { startCard: ev.start_card } : {}),
                ...(ev.merge_card ? { mergeCard: ev.merge_card } : {}),
                ...(ev.names_on_pc === true ? { namesOnPc: true } : {}),
              };
              if (!replaying) setApproval(pending);
              break;
            case "approval_resolved":
              // Clear only the card this frame answers — a stale resolution
              // must not eat a NEWER question.
              if (pending && pending.id === ev.id) pending = null;
              if (!replaying) setApproval((prev) => (prev && prev.id === ev.id ? null : prev));
              break;
            case "mcp_elicitation":
            case "mcp_sampling": {
              // v1.324.0: an app asks the user (or to use the model) from
              // inside a running tool call — the turn waits on it. Work was
              // already chosen, so committed, like an approval.
              committed = true;
              const ask = ev.ask;
              askIds.add(ask.id);
              asks = upsertAsk(asks, ask);
              if (!replaying) setMcpAsks(asks);
              break;
            }
            case "mcp_resolved": {
              // Only the ask this frame names; a stale id changes nothing.
              const fr: McpResolvedFrame = { id: ev.id, kind: ev.kind, outcome: ev.outcome };
              asks = resolveAsk(asks, fr);
              if (!replaying) setMcpAsks(asks);
              break;
            }
            case "mcp_progress": {
              // Folded onto the tool card with this call id — on the screen's
              // list and the result's copy alike; no card, no invented one.
              const fr = {
                callId: ev.call_id,
                pack: ev.pack,
                progress: ev.progress,
                total: ev.total,
                message: ev.message,
              };
              cards = foldToolProgress(cards, fr);
              if (!replaying) setTools(cards);
              break;
            }
            case "meta":
              provider = ev.provider;
              model = ev.model;
              break;
            case "round":
              if (ev.steer) steered.push(ev.steer);
              break;
            case "phase":
              // v1.312.0: the preparation stage the bubble names. Not work
              // (nothing is billed before the model starts), so not
              // `committed`: a turn that failed here may still fall back.
              prep = ev.phase;
              if (!replaying) setPrepStep(ev.phase);
              break;
            case "provider_wait":
              // Next leaps 42-a: "desk is busy with its own work. This
              // message waits for a free slot there." until it is asked.
              waitingNow = ev.words !== null;
              if (!replaying) setWaitWords(ev.words);
              break;
            case "done":
              truncated = ev.truncated === true;
              // v1.417.0 (C2.4): the finish check's record ends its round.
              if (ev.finish || fin) {
                fin = {
                  running: false,
                  test: fin?.test ?? null,
                  record: ev.finish ?? fin?.record ?? null,
                };
                if (!replaying) publishFinish(fin);
              }
              done = {
                reply: ev.reply || acc,
                tools_used: ev.tools_used,
                deniedTools: ev.denied_tools,
                remembered: ev.remembered,
                ...(ev.suggestion ? { suggestion: ev.suggestion } : {}),
                ...(ev.client_question ? { clientQuestion: ev.client_question } : {}),
                ...(ev.review_line ? { reviewLine: ev.review_line } : {}),
                ...(ev.work_notice ? { workNotice: ev.work_notice } : {}),
                ...(ev.repeat_line ? { repeatLine: ev.repeat_line } : {}),
                ...(ev.used?.length ? { used: ev.used } : {}),
                ...(ev.used?.length && ev.used_more ? { usedMore: ev.used_more } : {}),
                ...(ev.checked ? { checked: ev.checked } : {}),
                ...(ev.double_check ? { doubleCheck: ev.double_check } : {}),
                ...(ev.office_audit ? { officeAudit: ev.office_audit } : {}),
                ...(ev.config_cards?.length ? { configCards: ev.config_cards } : {}),
                trust: ev.trust,
                trustReason: ev.trust_reason,
                trustNote: ev.trust_note,
                doors: ev.doors,
                adapted: ev.adapted,
                route: ev.route,
                usage: ev.usage,
                provider: ev.provider ?? provider,
                model: ev.model ?? model,
                documents: ev.documents,
                escalate: ev.escalate,
                escalateReason: ev.escalate_reason,
                escalateAgent: ev.escalate_agent,
                workflowDraft: ev.workflow_draft,
                workflowRun: ev.workflow_run,
                context: ev.context,
                ...(steered.length ? { steered: [...steered] } : {}),
                ...(ev.unread_steers?.length
                  ? { unreadSteers: [...ev.unread_steers] }
                  : {}),
                ...(ev.resources ? { resources: ev.resources } : {}),
                ...(ev.folder_rules?.length ? { folderRules: ev.folder_rules } : {}),
                ...(ev.thread_refs?.length ? { threadRefs: ev.thread_refs } : {}),
                ...(ev.refit ? { refit: ev.refit } : {}),
                ...(ev.approved?.length ? { approved: ev.approved } : {}),
                ...(ev.prior_tool_results?.length
                  ? { priorToolResults: ev.prior_tool_results }
                  : {}),
                ...(ev.refused ? { refused: true } : {}),
                ...(ev.brain ? { brain: ev.brain } : {}),
              };
              break;
            case "error":
              // Honest failure — surface it exactly like a failed POST /chat,
              // carrying whether the turn already committed server-side work (so
              // the caller never silently re-runs it) and whether it was offline.
              throw new StreamError(
                ev.detail,
                ev.status ?? 0,
                committed,
                ev.offline ?? false,
                acc,
                {
                  code: ev.code,
                  provider: ev.provider,
                  model: ev.model,
                  title: ev.title,
                  fix: ev.fix,
                  technical: ev.technical,
                  fix_kind: ev.fix_kind,
                  fix_provider: ev.fix_provider,
                  unread_steers: ev.unread_steers,
                  // v1.510.0 (L4): what the turn kept, and its step cards.
                  kept_note: ev.kept_note,
                  tools_used: ev.tools_used,
                  documents: ev.documents,
                  ...(ev.kept_note ? { steps: stepsFromTools(cards) } : {}),
                  ...(stalledOut ? { stalled: true } : {}),
                },
              );
            default:
              break; // round / unknown — nothing to accumulate
          }
        }
      } finally {
        // Readiness 12B (G05): this page no longer follows the turn.
        if (followed) noteNotFollowing(followed, viewer);
        // A NEWER turn owns the live stream state — a superseded turn's async
        // teardown must never overwrite or blank it.
        const superseded =
          runSeqRef.current !== seq ||
          (abortRef.current !== null && abortRef.current !== controller);
        if (abortRef.current === controller) abortRef.current = null;
        if (!superseded) {
          // A replay that ended before its `caught_up` (a finished turn's
          // whole record) is drawn now, in one pass.
          if (replaying) {
            textRef.current = acc;
            thinkingRef.current = thought;
            setTools(cards);
            setMcpAsks(asks);
            publishFinish(fin);
          }
          // The last words land EXACTLY, not one frame late: flush synchronously
          // and drop any queued frame (v1.250.0, S-03).
          flushText();
          liveRef.current = buildSnapshot();
          if (liveSnapshotRef.current === buildSnapshot) liveSnapshotRef.current = null;
          setStreaming(false);
          // A turn that ends however it ends leaves no live question behind.
          setApproval(null);
          // v1.324.0: nor an app's open question — it is shown as "stopped"
          // (kept on screen so the user can see what happened to it).
          if (askIds.size) setMcpAsks((prev) => settleAsks(prev, askIds));
          setPhase(null);
          setPrepStep(null);
          setWaitWords(null);
          setStartedAt(null);
          noteEvent(null);
        }
      }

      // done.reply is authoritative; fall back to the accumulated text if the
      // stream dropped (or was aborted) before a `done` frame arrived.
      const endedAt = Date.now();
      if (thinkingSince !== null)
        thinkingMs = (thinkingMs ?? 0) + Math.max(0, endedAt - thinkingSince);
      const extras: Pick<ChatStreamResult, TurnExtras> = {
        thinking: thought,
        thinkingMs: thought ? thinkingMs : null,
        truncated,
        timing: { startedAt: t0, firstTokenAt, endedAt },
        steps: stepsFromTools(cards),
      };
      return done ? { ...done, ...extras } : { reply: acc, provider, model, ...extras };
    },
    [],
  );

  return {
    streaming,
    text,
    textStore: storeRef.current,
    thinking,
    thinkingStore: thinkingStoreRef.current,
    tools,
    approval,
    mcpAsks,
    phase,
    withFiles,
    prepStep,
    waitWords,
    startedAt,
    lastEventAt,
    lastEventStore: lastEventStoreRef.current,
    finishStore: finishStoreRef.current,
    run,
    abort,
    seedOf,
  };
}
