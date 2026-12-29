"use client";

/**
 * The TURN RECEIPT — a quiet one-line strip under an assistant reply that makes
 * the reply ACCOUNTABLE: who actually answered, whether that is what was asked
 * for, which tools ran, which armed tools the engine refused, and which files
 * this turn created.
 *
 * WHY IT EXISTS: a mock provider once answered a real chat with a fabricated
 * "Done. Wrote RESULT.md" and NOTHING in the UI disclosed it — the "answered
 * by X" chip suppressed itself on the default route. This strip renders SERVER
 * truth (the daemon's `route` object + the tool ledger), never client
 * inference, and the dishonesty cases are deliberately NOT hidden behind the
 * expand:
 *   - mock answered        → strongest wording, amber, always visible
 *   - failover / mismatch  → "answered by <model> (… was not available)",
 *                            amber, always visible (v1.329.0: the MODEL, as
 *                            a normal row names it; the provider is in the
 *                            title and the expanded detail)
 *   - denied tools         → "N blocked" count in the collapsed line
 *   - envelope adapted     → quiet zinc line, always visible, NEVER amber
 *     (v1.202.0 — the user's own measured local model being fitted is
 *     user-configured-hardware honesty, the prompted-tools/auto-tier quiet
 *     class, not a substitution warning)
 * A turn with literally nothing to say (no route, no tools, no denials, no
 * files) renders NOTHING — zero-noise on trivial turns is a feature, not an
 * omission.
 *
 * Since v1.326.0 (calm chat W1-5) the chat page draws it `inline`: the END of
 * the reply's quiet action row, reading "answered by <model> · 1 file", with
 * the same warnings in the same tones; the page keeps that row on screen
 * whenever `receiptWantsAttention` says a warning is on it.
 *
 * WIRE CONTRACT (routes/chat.py "route" object, v1.165.0): `requested` is ""
 * — not undefined — on chat's default path, so the mismatch check must treat
 * empty as "didn't ask". The reason vocabulary is "explicit" | "default" |
 * "failover" | "prompted-tools" | "auto-tier" | "local-oracle" | "mock".
 * "prompted-tools" means the CHOSEN adapter kept the request via the fenced
 * scaffold — same provider served, so it stays quiet; a capability REROUTE is
 * labelled "failover" by the router itself and therefore warns here.
 * Since v1.228.0 a failover also carries `from` (the provider that failed)
 * and `why` (the router's derived word: "http 500" | "timeout" |
 * "unreachable" | "interrupted" | "transient error" | "error"), so the chip
 * can say "answered by Claude Code — fleet-rtx6000ada returned HTTP 500"
 * instead of a bare "failover" that never names the user's own endpoint.
 * Since v1.314.0 every provider a user READS goes through providerDisplay
 * ("claude-cli" → "Claude Code"); a custom endpoint id has no friendly name
 * and passes through unchanged. The raw ids stay a record: a title on the
 * collapsed line and the warning chip, and a quiet "(claude-cli)" in the
 * expanded detail.
 */

import { memo, useEffect, useId, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Ban,
  BookOpen,
  ChevronDown,
  ChevronRight,
  FileText,
  Gauge,
  Library,
  Loader2,
  MapPin,
  MessagesSquare,
  Route as RouteIcon,
  Scissors,
  ScrollText,
  ShieldAlert,
  ShieldCheck,
  Timer,
  Undo2,
  Wrench,
} from "lucide-react";
import { LIST_PRICE_TITLE, type TurnUsage } from "@/lib/types";
import {
  HEADING as MEMORY_HEADING,
  itemKey as memoryItemKey,
  itemWords as memoryItemWords,
  notListedWords as memoryNotListedWords,
  type MemoryUsedItem,
} from "@/lib/memoryUsed";
import { providerDisplay } from "@/lib/onboarding";
import { friendlyModelName } from "@/lib/friendlyModelName";
import { answeredModelName } from "@/lib/answeredModel";
import { stepPhrase } from "@/lib/stepWords";
import { cleanTarget } from "@/lib/workTarget";
import type { StepDetail } from "@/lib/stepDetail";
import { SENT_WITH_OK } from "@/lib/localOnly";
import { DEMO_ANSWER } from "@/lib/demoWords";
import { secondsText } from "@/lib/durationWords";
import {
  folderRulesLine,
  refWarningCount,
  threadRefLines,
  type ThreadRefReceipt,
} from "@/lib/turnReads";
import {
  approvedLine,
  autoApprovedLine,
  autoApprovedRow,
  decodeAutoApproved,
  cutOffLine,
  cutOffTitle,
  decodeApproved,
  refitLine,
  refitTitle,
  type ApprovedCall,
  type TurnRefit,
} from "@/lib/turnRecovery";
import {
  decodeBrainReceipt,
  receiptBrainDetail,
  receiptBrainLine,
  type BrainReceipt,
} from "@/lib/brainProfiles";

/** The capability envelope's adaptation disclosure (v1.202.0): the daemon
 *  bent this turn to fit a measured-weak model — e.g. narrowed the auto-tool
 *  menu ("tool_cap:4"). QUIET by design: this is user-configured-hardware
 *  honesty (the user's own local model, measured on their own machine), not a
 *  substitution or a failure — it belongs with the prompted-tools/auto-tier
 *  quiet class in the tone rules above, never amber. */
export interface TurnAdapted {
  model?: string;
  changes?: string[];
}

/** One "context.blocked" notice folded into the receipt (v1.298.0): the
 *  daemon kept `count` passages flagged as injection out of the context,
 *  from `source` (a tool or channel). */
export interface TurnBlocked {
  source?: string;
  count?: number;
}

/** The blocked rows worth saying: a positive count, with its source (or
 *  "context" when the daemon named none). Crosses a JSON boundary, so the
 *  shape is checked at runtime — a row with no count says nothing. */
export function blockedRows(
  blocked: TurnBlocked[] | null | undefined,
): { source: string; count: number }[] {
  if (!Array.isArray(blocked)) return [];
  const out: { source: string; count: number }[] = [];
  for (const b of blocked) {
    if (!b || typeof b !== "object") continue;
    const n =
      typeof b.count === "number" && Number.isFinite(b.count) && b.count > 0
        ? Math.floor(b.count)
        : 0;
    if (n === 0) continue;
    const source = typeof b.source === "string" ? b.source.trim() : "";
    out.push({ source: source || "context", count: n });
  }
  return out;
}

/**
 * ONE renderer per wire token (the draftFromFence lesson: two renderers of
 * the same source drift, and a mismatch between the receipt and the progress
 * line would read as two different stories about the same turn). This is THE
 * translation from the daemon's `adapted.changes` vocabulary to words — the
 * receipt uses it below, and chat's step narration imports the SAME function.
 * An UNKNOWN token renders verbatim: a new adaptation kind the daemon learns
 * should read oddly here, not silently vanish (the PHASE_LABEL rule).
 */
export function wordChange(token: string): string {
  const t = token.trim();
  const cap = /^tool_cap:(\d+)$/.exec(t);
  // v1.232.0 (audit U8): "3 tools max" read as a limit the user set; the cap
  // is the envelope fitting the user's own measured local model.
  if (cap) return `capped at ${cap[1]} tools for this local model`;
  if (t === "decomposed") return "running step-by-step";
  if (t === "step_retry") return "retried a failed step"; // v1.203.0 (C3)
  return t;
}

/**
 * Human wording for the quiet adapted line, or null when there is nothing to
 * disclose. Token wording is delegated to {@link wordChange} — never inline a
 * second copy of that mapping here.
 */
export function adaptedLabel(
  adapted: TurnAdapted | null | undefined,
): string | null {
  if (!adapted) return null;
  const changes = (adapted.changes ?? []).filter(
    (c) => typeof c === "string" && c.trim().length > 0,
  );
  if (changes.length === 0) return null;
  const worded = changes.map(wordChange);
  const who =
    typeof adapted.model === "string" && adapted.model.trim()
      ? ` to ${friendlyModelName(adapted.model.trim())}`
      : "";
  return `adapted${who}: ${worded.join(", ")}`;
}

/** Server truth about who served the turn (daemon's routing decision). */
export interface TurnRoute {
  /** What the user/client asked for, when they asked at all. */
  requested?: string;
  /** The provider that actually produced the answer. */
  provider: string;
  model?: string;
  /** Router's own word for why: "default" | "explicit" | "failover" | … */
  reason?: string;
  /** v1.228.0: on a failover, the provider that FAILED ("" otherwise). */
  from?: string;
  /** v1.228.0: on a failover, the router's derived reason for that failure. */
  why?: string;
  /** v1.263.0: the reasoning level the router actually applied on the wire
   *  ("low" | "medium" | "high"); "" or absent when none was asked for or the
   *  serving model offers none — the receipt never names a level that did
   *  not reach the model. */
  reasoning?: string;
  /** v1.330.0: the name the user gave the endpoint that answered (a fleet
   *  node's label, "Spark proxy (L4)"); "" or absent when it has none. The
   *  raw id stays in `provider`. */
  label?: string;
  /** v1.330.0: true when the daemon served this turn with NO tools because
   *  the picked model has not shown it can use them (nothing was armed or
   *  offered). Daemon truth, never inferred here. */
  text_only?: boolean;
  /** v1.332.0: the chat was "local only" for this turn (daemon truth). */
  local_only?: boolean;
  /** v1.332.0: the user allowed this ONE message to leave this PC (the
   *  ask-first card's "Send once"); the receipt says "sent with your OK". */
  allowed_once?: boolean;
  /** v1.351.0 (G14), read since v1.352.0 (G21): whether the model that
   *  ANSWERED runs on the user's own network, this PC included (daemon
   *  truth: `egress.stays_on_this_network`, the predicate the local-only
   *  lock reads). Absent on every reply from before v1.351.0. */
  on_this_network?: boolean;
  /** v1.369.0 (IJ harness): the subscription ACCOUNT a Build session's turn
   *  ran on (Iron-Proxy's name for it, never an e-mail), and the daemon's
   *  note when the call was sent again without earlier thinking. v1.424.0
   *  (D6): a plain chat's turn on the account the user chose carries it too
   *  (`chat_turn.account_pinned_frames`); absent on a chat reply that ran on
   *  no chosen account. */
  account?: {
    id?: string;
    name?: string;
    note?: string;
  } | null;
  /** v1.387.0 (the reply budget): a reply this turn was cut off at the
   *  model's OUTPUT limit before a tool call was complete — how many, and
   *  whether the turn went on past it (daemon truth, LAST on the route, only
   *  when it happened; decoded by `lib/turnRecovery.decodeCutOff`). */
  cut_off?: { times?: number; recovered?: boolean } | null;
  /** v1.406.0 part 2: the calls Accept edits / Auto let through with no card
   *  (LAST on the route, only when it happened; decoded by
   *  `lib/turnRecovery.decodeAutoApproved`). */
  auto_approved?: { count?: number; calls?: { tool?: string; rule?: string; why?: string }[] } | null;
}

/** v1.369.0: a Build session reply's account, as the receipt says it ("on
 *  the Work account"), or null when the route names none. */
export function accountWords(rt: Pick<TurnRoute, "account"> | null | undefined): { text: string; note: string } | null {
  const a = rt?.account;
  const name = a && typeof a.name === "string" ? a.name.trim() : "";
  if (!name) return null;
  return { text: `on the ${name} account`, note: a && typeof a.note === "string" ? a.note.trim() : "" };
}

/**
 * v1.352.0 (G21): WHERE a reply ran, in the receipt's words, or null when
 * the route does not say (a reply from before v1.351.0 shows nothing new):
 *
 *  - a fleet endpoint the user named: `on: "on DGX Spark"` ("answered by
 *    GLM 4.6 on DGX Spark"), plus `tail: "cloud"` if that endpoint is NOT on
 *    their network;
 *  - else `tail: "local"` (this PC or a machine on the user's network: the
 *    flag cannot tell the two apart, so never "this PC" on a guess, the
 *    G14 rule) or `tail: "cloud"` ("answered by Opus 5.5 · cloud").
 *
 * The demo model says nothing here: its own amber line already says no
 * real model ran.
 */
export interface ReplyWhere {
  on: string | null;
  tail: "local" | "cloud" | "your network" | null;
  title: string;
}

export const WHERE_LOCAL_TITLE =
  "Ran on your own hardware: this PC or a machine on your network. Nothing left your network.";

/** Next leaps 42-a: a model a PAIRED computer shares (the daemon's reserved
 *  `fleet-peer-<10 hex>` provider id, `fleet/registry.PEER_NODE_RX`). */
export function isPeerProvider(provider: string | null | undefined): boolean {
  return /^fleet-peer-[0-9a-f]{10}$/.test((provider ?? "").trim());
}

/** Next leaps 42-a: the receipt's title for a reply a paired computer ran. */
export function wherePeerTitle(computer: string): string {
  return `Ran on ${computer}, a paired computer on your network. Nothing left your network.`;
}

export function replyWhere(rt: TurnRoute | null | undefined): ReplyWhere | null {
  if (!rt || typeof rt.on_this_network !== "boolean" || rt.provider === "mock") return null;
  const label = typeof rt.label === "string" ? rt.label.replace(/\s+/g, " ").trim() : "";
  const local = rt.on_this_network;
  const cloudTitle = `Ran in the cloud: this message left your network for ${
    providerDisplay(rt.provider) || "the AI service"
  }.`;
  if (local && label && isPeerProvider(rt.provider)) {
    // "answered by qwen3-coder on desk · your network" (VOCABULARY.md).
    const computer = label.split(" · ")[0];
    return { on: `on ${computer}`, tail: "your network", title: wherePeerTitle(computer) };
  }
  return {
    on: label ? `on ${label}` : null,
    tail: local ? (label ? null : "local") : "cloud",
    title: local ? WHERE_LOCAL_TITLE : cloudTitle,
  };
}

/** v1.330.0: the "no tools" part's words on hover, and the expanded line. */
export const NO_TOOLS_TITLE =
  "This model has not shown it can use tools, so this reply was text only. Pick a model with tools to let Jarvis act.";

/** v1.330.0: the endpoint that answered, in the user's words: its label when
 *  the daemon sent one, else the provider's plain name. */
function servedName(rt: TurnRoute): string {
  const label = typeof rt.label === "string" ? rt.label.trim() : "";
  return label || providerDisplay(rt.provider);
}

/** v1.357.0 review (G76): what a demo turn ran on, as a record for support
 *  ("mock · mock-1 (mock)"). It rides the route line's title only: on the
 *  line itself the demo model has one name (lib/demoWords). */
function demoRecord(rt: TurnRoute): string {
  return `${rt.provider}${rt.model ? ` · ${rt.model}` : ""}${rt.reason ? ` (${rt.reason})` : ""}`;
}

/** One tool step with its duration (v1.323.0) — `useChatStream`'s TurnStep.
 *  `ok` null = never said; `ms` null = a start or an end was not seen. */
export interface ReceiptStep {
  name: string;
  ok: boolean | null;
  ms: number | null;
  /** v1.329.0: what the step was done to, in a few safe words (WorkLine's
   *  rows). Absent on steps saved before then. */
  target?: string;
  /** v1.349.0: what the step did, its masked input and output (lib/
   *  stepDetail), for WorkLine's rows to open. The expanded receipt below
   *  does NOT read it: `stepRows` keeps name/ok/ms/target only, so the
   *  receipt's step lines stay exactly as they were. */
  detail?: StepDetail;
}

/** Client-clock timing of the turn (v1.323.0) — `useChatStream`'s TurnTiming. */
export interface ReceiptTiming {
  startedAt: number;
  firstTokenAt: number | null;
  endedAt: number;
  /** v1.390.0 review: a coding reply's own length on the daemon's precise
   *  clock (its Timeline's axis); the stamps above stay wall-clock epochs.
   *  Absent on a chat reply and on every line written before the Timeline. */
  ms?: number;
}

/** A duration in words: "0.3 s", "12 s", "2 min 5 s". v1.449.0: the ONE
 *  clock vocabulary lives in lib/durationWords (so a lib file can say it);
 *  re-exported here for every surface that reads it off the receipt. */
export { secondsText };

/**
 * The expanded receipt's speed line (v1.323.0): "First word after 1.2 s ·
 * 42 tokens/s". The rate is OUTPUT TOKENS over the time from the first word
 * to the end — only when the token count is known and a first word came;
 * never a guessed words/s. Null when there is nothing honest to say.
 */
export function speedLine(
  timing: ReceiptTiming | null | undefined,
  outputTokens?: number | null,
): string | null {
  if (!timing) return null;
  const { startedAt, firstTokenAt, endedAt } = timing;
  if (typeof startedAt !== "number" || !Number.isFinite(startedAt)) return null;
  const bits: string[] = [];
  if (typeof firstTokenAt === "number" && Number.isFinite(firstTokenAt)) {
    const first = secondsText(firstTokenAt - startedAt);
    if (first) bits.push(`First word after ${first}`);
    const span = (endedAt - firstTokenAt) / 1000;
    const out = fin(outputTokens);
    if (out != null && out > 0 && Number.isFinite(span) && span > 0) {
      const rate = out / span;
      bits.push(`${rate >= 10 ? Math.round(rate) : rate.toFixed(1)} tokens/s`);
    }
  }
  return bits.length ? bits.join(" · ") : null;
}

/** The steps worth a chip: a non-blank name; ok/ms kept only when real. */
function stepRows(steps: ReceiptStep[] | null | undefined): ReceiptStep[] {
  if (!Array.isArray(steps)) return [];
  const out: ReceiptStep[] = [];
  for (const st of steps) {
    if (!st || typeof st !== "object") continue;
    if (typeof st.name !== "string" || !st.name.trim()) continue;
    // v1.329.0 (G2): the step's safe target rides along (made safe AGAIN:
    // a saved thread may be older or hand-edited), so the detail can say
    // "Read harbor.xlsx" in the work line's own words.
    const target = cleanTarget((st as { target?: unknown }).target);
    out.push({
      name: st.name,
      ok: typeof st.ok === "boolean" ? st.ok : null,
      ms: fin(st.ms),
      ...(target ? { target } : {}),
    });
  }
  return out;
}

export interface TurnReceiptProps {
  /** May be absent on messages persisted before the route object existed. */
  route?: TurnRoute | null;
  /** The envelope bent this turn (v1.202.0) — absent/null renders nothing. */
  adapted?: TurnAdapted | null;
  /** Tools that actually executed this turn. */
  toolsUsed?: string[];
  /** Armed tools the engine refused to run. */
  deniedTools?: string[];
  /** v1.282.0: the preference sentences this turn kept — said on the line,
   *  in the user's own words, so a capture is never a silent write. */
  remembered?: string[];
  /** ABSOLUTE paths of files this turn created or edited. */
  documents?: string[];
  /** v1.298.0: the turn's trust posture from the done frame — "low" when the
   *  turn ran under low trust (it could not change memory, settings, agents
   *  or skills). OPTIONAL on the wire; absent renders nothing. */
  trust?: string | null;
  /** v1.298.0: the daemon's reason for low trust, said on the quiet line. */
  trustReason?: string | null;
  /** v1.298.0: the daemon's one-line note ("low trust: 4 tools kept away"),
   *  shown beside the reason when present. */
  trustNote?: string | null;
  /** v1.298.0: suspicious passages the daemon kept OUT of the context this
   *  turn, per source. Absent/empty renders nothing. */
  blocked?: TurnBlocked[] | null;
  /** Token accounting for the turn. v1.300.0: with cache reads it adds
   *  "cached N%" to the collapsed line, and with `cost_usd` (the LIST-PRICE
   *  EQUIVALENT of a subscription turn) "~$x.xx list". Absent → nothing. */
  usage?: TurnUsage | null;
  /** 0..1 context pressure, when known. */
  contextPct?: number | null;
  /** Wired by the coordinator to the DocPreview rail. Receives the FULL path. */
  onOpenDocument?: (path: string) => void;
  /**
   * v1.168.0 — "Undo this write" under the receipt's file chip. The caller
   * joins the undo journal to each document's absolute path and returns the
   * match, or null/undefined when there is none — an UNMATCHED file shows no
   * undo at all (never a guess). A matched not-undoable row renders disabled
   * with the honest reason as its title. Requires `onUndo` too.
   */
  undoFor?: (path: string) => ReceiptUndoState | null | undefined;
  /** v1.323.0: the turn's tool steps in order, with durations. The expanded
   *  rows say them in the work line's words ("Read harbor.xlsx · 0.3 s",
   *  v1.329.0) and mark a failed one. Absent: one row per tool name. Never a
   *  reason to render on its own. */
  steps?: ReceiptStep[] | null;
  /** v1.323.0: client-clock timing — the expanded view's speed line. Never
   *  a reason to render on its own (a trivial turn stays silent). */
  timing?: ReceiptTiming | null;
  /** v1.323.0: output tokens of the turn, for the speed line's tokens/s
   *  (falls back to `usage.output_tokens`). */
  outputTokens?: number | null;
  /**
   * Performs the undo (the caller owns the explicit confirm + POST + refresh).
   * A rejection is shown inline under the file row — a failed undo must never
   * look like it happened.
   */
  onUndo?: (actionId: string, path: string) => void | Promise<void>;
  /**
   * Calm chat W1-5 (v1.326.0): the chat page draws the receipt INSIDE the
   * reply's quiet action row. The collapsed line then reads "answered by
   * <model> · 2 files · 1 tool" as a ghost control (chevron at the end) and
   * the full receipt opens on its own line under the row (the caller's row
   * must `flex-wrap`). Every warning keeps its tone on the line. Other
   * surfaces (Build pane, missions) keep the stand-alone line.
   */
  inline?: boolean;
  /** v1.326.0: the model's name for the "answered by" words, chosen by the
   *  caller (v1.329.0: the catalog's label, else the name the composer's chip
   *  uses, lib/answeredModel). The raw id stays in the line's title.
   *  Absent: the provider's name. */
  modelName?: string | null;
  /** Calm chat W2-3 (v1.327.0): the project folder's instruction files this
   *  turn followed (["AGENTS.md", "CLAUDE.md"]) — a quiet line in the
   *  expanded receipt. Absent on older messages: nothing is said. */
  folderRules?: string[] | null;
  /** v1.327.0: the saved chats this message pointed to with "@", read or
   *  left out — quiet lines in the expanded receipt; a left-out one that
   *  warns is amber, and a small amber count rides the collapsed line. */
  threadRefs?: ThreadRefReceipt[] | null;
  /** Next leaps 15-a: what the reply was given from memory (lib/memoryUsed)
   *  — "From memory" lines in the expanded details, every item. The quiet
   *  "From memory: N" line and its pop-up are the caller's (MemoryUsed).
   *  Never a reason to render on its own. */
  memoryUsed?: MemoryUsedItem[] | null;
  /** ... and how many more it was given than `memoryUsed` names (past the
   *  daemon's cap of 24): "and 4 more not listed here". */
  memoryMore?: number;
  /** v1.355.0 (G55): the model refused the chat as too long and older
   *  messages were left out to retry — said on the collapsed line in the
   *  quiet class ("Left out 12 older messages to fit this model"), like an
   *  adapted turn: a recovery, not a warning, and never silent. */
  refit?: TurnRefit | null;
  /** v1.355.0 (G64): the cards the user allowed this turn — listed in the
   *  expanded receipt ("You approved: save a file (once)"). */
  approved?: ApprovedCall[] | null;
  /** v1.406.0: what the brain profile did this turn — a note saved to the
   *  primary memory base (accent) or one that could not be saved yet (warn)
   *  rides the collapsed line; the search, the guide and every note are in
   *  the expanded receipt. Absent/null (no profile) says nothing. */
  brain?: BrainReceipt | null;
}

/**
 * Calm chat W1-5 (v1.326.0): does the collapsed line carry something that
 * must be SEEN without a hover or a click — a mock answer, a failover or a
 * mismatch, blocked tools, a low-trust turn, a kept preference, an adapted
 * turn or context kept out? The chat page keeps the reply's action row on
 * screen when this is true, because that row now holds the receipt and an
 * older reply's row otherwise shows only on hover.
 */
export function receiptWantsAttention(
  p: Pick<
    TurnReceiptProps,
    "route" | "adapted" | "deniedTools" | "remembered" | "trust" | "blocked" | "threadRefs" | "refit" | "brain"
  >,
): boolean {
  return (
    routeWarning(p.route) !== null ||
    // v1.355.0 (G55): older messages were left out of this answer — kept on
    // screen like an adapted turn, never behind a hover.
    refitLine(p.refit) !== null ||
    names(p.deniedTools ?? []).length > 0 ||
    names(p.remembered ?? []).length > 0 ||
    p.trust === "low" ||
    adaptedLabel(p.adapted) !== null ||
    blockedRows(p.blocked).length > 0 ||
    // v1.327.0: an earlier chat the user pointed to was left out — the
    // answer was written without it, so that is never behind a hover.
    refWarningCount(p.threadRefs) > 0 ||
    // v1.406.0: a write to the user's memory base (or one that did not land)
    // is never behind a hover.
    receiptBrainLine(decodeBrainReceipt(p.brain)) !== null
  );
}

/** The journal row matched to one of this turn's documents. */
export interface ReceiptUndoState {
  actionId: string;
  undoable: boolean;
  /** Honest reason a matched row cannot be undone ("already undone"…). */
  reason?: string;
  kind?: string;
}

/** v1.420.0 (fix plan C5.2): the undo button's title when it cannot undo. The
 *  journal's own reason for a row it cannot reverse reads "this action has no
 *  safe inverse" (the daemon's and the pages' word, which another lane owns);
 *  a person reads "This change can't be undone." Any other reason ("already
 *  undone") is shown as it comes. */
export function cannotUndoTitle(reason: string | null | undefined): string {
  if (reason && /no safe inverse|non-reversible|can't be undone/i.test(reason)) return "This change can't be undone.";
  return `Can't undo: ${reason || "not undoable"}`;
}

/**
 * Last path segment — handles BOTH separators, because the daemon reports
 * Windows paths with backslashes while workspace-relative ones use slashes.
 * Falls back to the raw string rather than fabricating a name.
 */
export function docBasename(path: string): string {
  const parts = path.split(/[/\\]/).filter((p) => p.length > 0);
  return parts.length > 0 ? parts[parts.length - 1] : path;
}

/**
 * The honesty check: the amber wording the collapsed line must carry, or null
 * when the turn was served as asked. Mock outranks everything — "no real model
 * ran" is the strongest claim and the exact fabrication case this component
 * exists for; it must win even when the router ALSO reports a failover.
 * A failover names who was asked for when that is known (`requested` is ""
 * on the default route — the router had nobody specific to fail over FROM
 * that the user would recognise). "default"/"explicit"/"prompted-tools"/
 * "auto-tier"/"local-oracle" with the requested provider serving is the
 * quiet path.
 */
/**
 * Plain words for the router's `why` token (v1.228.0). The router speaks in
 * short derived tokens so the event ledger and the notifier stay greppable;
 * the receipt is where a person reads it. Unknown tokens pass through
 * verbatim — never silently dropped, since the token IS the disclosure.
 */
export function wordWhy(why: string | null | undefined): string {
  const w = (why ?? "").trim();
  if (!w) return "";
  const http = /^http\s+(\d{3})$/i.exec(w);
  if (http) return `returned HTTP ${http[1]}`;
  switch (w) {
    case "unreachable":
      return "was unreachable";
    case "timeout":
      return "didn't respond in time";
    case "interrupted":
      return "dropped the connection";
    case "transient error":
      return "hit a transient error";
    case "error":
      return "returned an error";
    default:
      return w;
  }
}

export function routeWarning(
  route: TurnRoute | null | undefined,
  modelName?: string | null,
): string | null {
  if (!route) return null;
  // v1.329.0 (G2): plain short sentences, no dash asides. The reason a
  // substitute answered rides in brackets after the name.
  // v1.357.0 (G76): the ONE demo name (lib/demoWords).
  if (route.provider === "mock") return DEMO_ANSWER;
  // v1.329.0 (W6 H1): ONE way to name who answered. A substitute is named
  // by its MODEL, as a normal row is ("answered by Sonnet 4.6"): the
  // caller's name (lib/answeredModel, the catalog's label), else the name
  // the route's model id spells. The provider stays in the chip's title and
  // the expanded detail. No model on the route: the provider's name
  // (v1.314.0: plain words; the ids stay in titles).
  const who = answeredName(route, modelName);
  if (route.reason === "failover") {
    // v1.228.0: name the provider that FAILED and why, when the router said.
    // This is what makes the DEFAULT route accountable — `requested` is ""
    // there by contract, so `from` is the only way to name the user's own
    // endpoint that was skipped.
    const from = (route.from ?? "").trim();
    if (from && from !== route.provider) {
      const why = wordWhy(route.why);
      return why
        ? `answered by ${who} (${providerDisplay(from)} ${why})`
        : `answered by ${who} (${providerDisplay(from)} was not available)`;
    }
    return route.requested && route.requested !== route.provider
      ? `answered by ${who} (${providerDisplay(route.requested)} was not available)`
      : `answered by ${who} (as a fallback)`;
  }
  if (route.requested && route.requested !== route.provider) {
    return `answered by ${who} (you asked for ${providerDisplay(route.requested)})`;
  }
  return null;
}

/** Who answered, in the words the receipt uses everywhere (v1.329.0, W6 H1):
 *  the caller's model name, else the route model's own name
 *  (lib/answeredModel with no catalog = friendlyModelName), else the
 *  provider's plain name. */
function answeredName(route: TurnRoute, modelName?: string | null): string {
  return (
    (modelName ?? "").trim() ||
    answeredModelName(route, []) ||
    providerDisplay(route.provider)
  );
}

/** v1.314.0: the raw route ids behind the plain words — a record, kept in a
 *  title: "claude-cli · claude-fable-5 (failover from codex-cli)".
 *  v1.330.0: an endpoint with a label leads with it, the raw id kept last:
 *  "Spark proxy (L4) · glm · fleet-sparkl4". */
function rawRoute(rt: TurnRoute): string {
  const label = typeof rt.label === "string" ? rt.label.trim() : "";
  const bits = (label ? [label, rt.model, rt.provider] : [rt.provider, rt.model])
    .filter(Boolean)
    .join(" · ");
  const from = (rt.from ?? "").trim();
  if (from && from !== rt.provider) return `${bits} (failover from ${from})`;
  if (rt.requested && rt.requested !== rt.provider) return `${bits} (asked for ${rt.requested})`;
  return bits;
}

/**
 * The quiet usage words for the collapsed line (v1.300.0), or nulls when the
 * turn carried nothing worth saying. Cache share = cache reads ÷ the turn's
 * TOTAL prompt, rounded, never over 100, said only when something WAS read
 * from cache. Two conventions reach here: the claude-cli adapter reports
 * `input_tokens` as the total (cache included); the raw Anthropic API
 * reports only the UNcached part. So `input_tokens` is the total when it
 * already covers cache read + creation, else the parts are summed.
 * COST, only from `cost_usd` (never inferred): a SUBSCRIPTION turn
 * (`list_price_equivalent: true`) says "~$x list" — "list" and the
 * subscription title belong to it alone; a metered turn says "~$x"; a turn
 * that cost nothing and is not a subscription turn (mock, local: 0.0) says
 * nothing at all. A cost that would round to $0.00 says "<$0.01".
 */
export function usageWords(usage: TurnUsage | null | undefined): {
  cache: string | null;
  cost: string | null;
  list: boolean;
} {
  const read = fin(usage?.cache_read_input_tokens);
  const input = fin(usage?.input_tokens);
  const cost = fin(usage?.cost_usd);
  const made = fin(usage?.cache_creation_input_tokens) ?? 0;
  let cache: string | null = null;
  if (read != null && read > 0) {
    const inp = input ?? 0;
    const total = inp >= read + made ? inp : inp + read + made;
    cache = `cached ${Math.min(100, Math.round((read / total) * 100))}%`;
  }
  const list = usage?.list_price_equivalent === true;
  let costText: string | null = null;
  if (cost != null && (list || cost > 0)) {
    const amount = cost > 0 && cost < 0.005 ? "<$0.01" : `~$${cost.toFixed(2)}`;
    costText = list ? `${amount} list` : amount;
  }
  return { cache, cost: costText, list };
}

function count(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

/** A finite, non-negative number or null — the server sometimes persists
 *  gaps; "context NaN%" or "-3 in" is worse than saying nothing. */
function fin(n: number | null | undefined): number | null {
  return typeof n === "number" && Number.isFinite(n) && n >= 0 ? n : null;
}

/** Runtime-string, non-blank — server arrays can carry empty entries and the
 *  props cross a JSON boundary, so the types alone are not a guarantee. */
function names(xs: string[]): string[] {
  return xs.filter((x) => typeof x === "string" && x.trim().length > 0);
}

/** One step of the expanded receipt, said the way the work line says it
 *  (v1.329.0, G2). `timed` = it came from the stored steps (so it carries
 *  `data-ok`, a duration and a failure); a names-only fallback row has none. */
function ReceiptStepRow({ step, timed }: { step: ReceiptStep; timed: boolean }) {
  const p = stepPhrase(step.name, step.target ?? null);
  const dur = secondsText(step.ms);
  const failed = step.ok === false;
  const title = [p.subject ? `${p.words} ${p.subject} (${step.name})` : `${p.words} (${step.name})`, dur, failed ? "failed" : null]
    .filter(Boolean)
    .join(" · ");
  return (
    <div
      data-testid={timed ? "turn-step" : "turn-tool"}
      data-ok={timed ? (step.ok === null ? "unknown" : String(step.ok)) : undefined}
      title={title}
      className={`min-w-0 truncate text-[12px] leading-5 ${failed ? "text-tone-danger" : "text-zinc-400"}`}
    >
      {p.words}
      {p.subject && (
        <>
          {" "}
          <span className={failed ? undefined : "text-zinc-300"}>{p.subject}</span>
        </>
      )}
      {p.hint && (
        <>
          <span aria-hidden="true" className="text-zinc-600"> · </span>
          <span className="text-zinc-500">{p.hint}</span>
        </>
      )}
      {dur && <span className={failed ? undefined : "text-zinc-500"}> · {dur}</span>}
      {failed && <span> · failed</span>}
    </div>
  );
}

function TurnReceiptImpl({
  route,
  adapted,
  toolsUsed = [],
  deniedTools = [],
  remembered = [],
  documents = [],
  trust,
  trustReason,
  trustNote,
  blocked,
  usage,
  contextPct,
  onOpenDocument,
  undoFor,
  onUndo,
  steps,
  timing,
  outputTokens,
  inline = false,
  modelName,
  folderRules,
  threadRefs,
  refit,
  approved,
  brain,
  memoryUsed,
  memoryMore = 0,
}: TurnReceiptProps) {
  const [open, setOpen] = useState(false);
  const [undoingPath, setUndoingPath] = useState<string | null>(null);
  const [undoErr, setUndoErr] = useState<string | null>(null);
  const undoingRef = useRef<string | null>(null);
  const mountedRef = useRef(true);
  const panelId = useId();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      undoingRef.current = null;
    };
  }, []);

  /** Run the caller's undo; surface a rejection inline instead of swallowing
   *  it — a failed undo must never look like it happened. */
  async function runUndo(actionId: string, path: string) {
    if (!onUndo || undoingRef.current || undoingPath) return;
    undoingRef.current = path;
    setUndoingPath(path);
    setUndoErr(null);
    try {
      await onUndo(actionId, path);
    } catch (e) {
      if (!mountedRef.current) return;
      setUndoErr(e instanceof Error ? e.message : String(e));
    } finally {
      undoingRef.current = null;
      if (mountedRef.current) setUndoingPath(null);
    }
  }

  const tools = names(toolsUsed);
  const denied = names(deniedTools);
  // Dedupe: a file both created and edited this turn is ONE file — "2 files"
  // for one path would be the kind of small lie this strip exists to end.
  const docs = Array.from(new Set(names(documents)));

  const warning = routeWarning(route, modelName);
  // A route object with no provider and nothing to warn about (degenerate
  // persisted shapes) carries no accountability fact — treat it as absent.
  const rt = route && (route.provider || warning) ? route : null;
  // The envelope's adaptation note (v1.202.0) — quiet zinc, NEVER amber:
  // this is the user's own configured hardware being fitted, not a
  // substitution (the mock/failover class) — see the tone rules up top.
  const adaptedText = adaptedLabel(adapted);

  // Zero-noise guard: nothing to account for, render nothing at all. A route
  // carrying a WARNING always renders — the warning is the whole point; an
  // adaptation note alone also renders (a bent turn must never be silent).
  const kept = names(remembered);
  // v1.298.0: the trust posture and the context the daemon kept out. Both
  // OPTIONAL on the wire this wave — absent fields add nothing to the line.
  const lowTrust = trust === "low";
  const blockedOut = blockedRows(blocked);
  // v1.300.0: the turn's cache share and list-price cost — quiet, optional.
  const used = usageWords(usage);
  // v1.327.0: what the turn read besides the conversation — the project's
  // instruction files and the earlier chats it was pointed to. Decoded here
  // because a reopened chat hands back whatever the disk held.
  const rulesText = folderRulesLine(folderRules);
  const refLines = threadRefLines(threadRefs);
  const refWarnings = refLines.notes.filter((n) => n.warn).length;
  // v1.355.0 (G55, G64): what happened around the answer — older messages
  // left out to fit, and the cards the user allowed. Decoded here because a
  // reopened chat hands back whatever the disk held.
  const refitText = refitLine(refit);
  // Review fix: the "why" follows what happened — a retry that left no
  // message out must not say the oldest messages were left out.
  const refitWhy = refitTitle(refit) ?? undefined;
  // v1.387.0 (review): a reply cut off at the output limit — said where the
  // user reads the reply, like a refit (decoded: a reopened chat hands back
  // whatever the disk held).
  const cutText = cutOffLine(rt?.cut_off);
  const cutWhy = cutOffTitle(rt?.cut_off) ?? undefined;
  const approvedRows = decodeApproved(approved);
  // v1.406.0: the brain profile's part — decoded here because a reopened
  // chat hands back whatever the disk held.
  const brainReceipt = decodeBrainReceipt(brain);
  const brainLine = receiptBrainLine(brainReceipt);
  const brainDetail = receiptBrainDetail(brainReceipt);
  // v1.406.0 part 2: what the posture let through, said where the reply is.
  const autoText = autoApprovedLine(rt?.auto_approved);
  const autoRows = decodeAutoApproved(rt?.auto_approved)?.calls ?? [];
  if (
    !used.cache &&
    !used.cost &&
    !rt &&
    !tools.length &&
    !denied.length &&
    !docs.length &&
    !adaptedText &&
    !kept.length &&
    !lowTrust &&
    !blockedOut.length &&
    !rulesText &&
    !refLines.read &&
    !refLines.notes.length &&
    !refitText &&
    !approvedRows.length &&
    !brainLine &&
    !brainDetail.length
  ) {
    return null;
  }

  const mismatch = !!rt?.requested && rt.requested !== rt.provider;
  // v1.357.0 review (G76): the demo model answered. Its expanded route line
  // says "Demo model (scripted)" alone; the raw record moves to the title.
  const demoRoute = rt?.provider === "mock";
  const inTok = fin(usage?.input_tokens);
  const outTok = fin(usage?.output_tokens);
  const ctx = fin(contextPct);
  // v1.323.0: the expanded view's step durations and speed line. Neither
  // reaches the zero-noise guard above — timing alone is not a receipt.
  const stepChips = stepRows(steps);
  const speed = speedLine(timing, fin(outputTokens) ?? outTok);

  // The collapsed line, assembled as parts joined by "·". The warning chip is
  // its own styled element so it reads as a WARNING, not just another word.
  const parts: ReactNode[] = [];
  // v1.352.0 (G21): where the reply ran. In the reply's row a named endpoint
  // joins the "answered by" words ("answered by GLM 4.6 on DGX Spark"); the
  // local / cloud word is its own quiet part ("answered by Opus 5.5 ·
  // cloud"). Elsewhere (the Build pane) the endpoint's name already IS who
  // answered, so only the local / cloud word is added.
  const where = replyWhere(rt);
  // v1.360.0 (lane 10B): who answered, in the receipt's words. When that IS
  // the place (the "fleet" alias named by the machine: "answered by DGX
  // Spark"), the place is not said twice; the local / cloud word stays.
  const who = rt ? answeredName(rt, modelName) : "";
  const placeLabel = typeof rt?.label === "string" ? rt.label.replace(/\s+/g, " ").trim() : "";
  // Decided once, for the amber line as much as the plain one (v1.361.0: a
  // substitute named by its machine read "answered by Spark B (you asked for
  // Claude Code) · on Spark B").
  const namedByPlace = !!(where?.on && placeLabel && who === placeLabel);
  const whereOnInline = !!(rt && !warning && inline && where?.on && !namedByPlace);
  const whereTail: "local" | "cloud" | "your network" | null =
    where?.tail ??
    (namedByPlace && (warning || inline) ? (rt?.on_this_network ? "local" : "cloud") : null);
  if (rt) {
    parts.push(
      warning ? (
        <span
          key="who"
          data-testid="turn-route-warning"
          // v1.329.0 (W6 H1): the words name the model; the provider that
          // served it stays here, in plain words, beside the raw ids.
          title={
            rt.provider === "mock"
              ? rawRoute(rt)
              : `Served by ${servedName(rt)}. ${rawRoute(rt)}`
          }
          className="inline-flex min-w-0 items-center gap-1 rounded-full border border-tone-warn/25 bg-tone-warn/[0.06] px-1.5 py-px font-medium text-tone-warn"
        >
          <AlertTriangle size={10} className="shrink-0" />
          {warning}
        </span>
      ) : inline ? (
        // v1.326.0: in the reply's action row the line names the MODEL that
        // answered ("answered by Opus 5.5"); the raw ids stay in the title.
        <span key="who" data-testid="turn-answered-by" title={rawRoute(rt)}>
          answered by{" "}
          <span className="text-zinc-400">
            {who}
          </span>
          {whereOnInline ? (
            <span data-testid="turn-where-on" title={where?.title}>
              {" "}
              {where?.on}
            </span>
          ) : null}
        </span>
      ) : (
        <span key="who" className="text-zinc-400" title={rawRoute(rt)}>
          {servedName(rt)}
        </span>
      ),
    );
  }
  if (where && warning && where.on && !namedByPlace) {
    // A substitute that answered from a named endpoint: say which, after the
    // amber words (they already name the model and why). When the amber words
    // already name the machine, it is not said twice: the local / cloud word
    // takes its place (`whereTail`).
    parts.push(
      <span key="where-on" data-testid="turn-where-on" title={where.title} className="text-zinc-500">
        {where.on}
      </span>,
    );
  }
  if (where && whereTail) {
    parts.push(
      <span key="where" data-testid="turn-where" title={where.title} className="text-zinc-500">
        {whereTail}
      </span>,
    );
  }
  const account = accountWords(rt);
  if (account) {
    // v1.369.0: a Build session's turn names the account it ran on, quiet,
    // beside who answered; the daemon's note (thinking left out) on hover.
    parts.push(
      <span key="account" data-testid="turn-account" className="text-zinc-500">
        {account.text}
      </span>,
    );
    if (account.note) {
      parts.push(
        <span key="account-note" data-testid="turn-account-note" title={account.note} className="text-zinc-500">
          earlier thinking left out
        </span>,
      );
    }
  }
  if (rt?.allowed_once === true) {
    // v1.332.0: a local-only chat sent this one message off this PC because
    // the user said yes for it. Quiet, beside who answered: their choice,
    // honoured, never a warning.
    parts.push(
      <span key="allowed-once" data-testid="turn-allowed-once" className="text-zinc-500">
        {SENT_WITH_OK}
      </span>,
    );
  }
  if (rt?.text_only === true) {
    // v1.330.0: the daemon served this turn with no tools (the picked model
    // has not shown it can use them). Quiet, beside who answered; the reason
    // is on hover and, for a phone, in the expanded receipt.
    parts.push(
      <span key="no-tools" data-testid="turn-no-tools" title={NO_TOOLS_TITLE} className="text-zinc-500">
        no tools
      </span>,
    );
  }
  if (adaptedText) {
    // Visible WITHOUT expanding (an invisible adaptation is a silent
    // degrade), but in the QUIET class — plain zinc, no icon, no chip.
    parts.push(
      <span key="adapted" className="text-zinc-500">
        {adaptedText}
      </span>,
    );
  }
  if (autoText) {
    // v1.406.0 part 2: quiet like a refit; what and why is in the expanded
    // receipt (`turn-auto-approved-row`).
    parts.push(
      <span key="auto-approved" data-testid="turn-auto-approved" className="text-zinc-500">
        {autoText}
      </span>,
    );
  }
  if (cutText) {
    // v1.387.0 (review): the same quiet class as a refit — Iron Jarvis ran
    // nothing from a reply the model could not finish and asked it to carry
    // on. Why is on hover and in the expanded receipt (a phone has no hover).
    parts.push(
      <span key="cut-off" data-testid="turn-cut-off" title={cutWhy} className="text-zinc-500">
        {cutText}
      </span>,
    );
  }
  if (refitText) {
    // v1.355.0 (G55): the same quiet class as an adapted turn — Iron Jarvis
    // recovered on the user's behalf (left the oldest messages out, or with
    // `dropped: 0` only shortened this reply's earlier step results). Said
    // where the user reads the reply; why (`refitTitle`, the words for what
    // actually happened) is on hover and in the expanded receipt (a phone
    // has no hover).
    parts.push(
      <span key="refit" data-testid="turn-refit" title={refitWhy} className="text-zinc-500">
        {refitText}
      </span>,
    );
  }
  if (rt?.reasoning) {
    // v1.263.0: the level that reached the model, in the quiet class — a
    // choice the user made, honoured; never a warning.
    parts.push(
      <span key="reasoning" data-testid="turn-reasoning" className="text-zinc-500">
        reasoning {rt.reasoning}
      </span>,
    );
  }
  if (tools.length > 0) {
    parts.push(<span key="tools">{count(tools.length, "tool")}</span>);
  }
  if (denied.length > 0) {
    // A silent denial invisible until expand would repeat the original bug —
    // the count is on the line, in warning colour.
    parts.push(
      <span key="denied" className="inline-flex items-center gap-1 text-tone-warn">
        <Ban size={10} className="shrink-0" />
        {denied.length} blocked
      </span>,
    );
  }
  if (docs.length > 0) {
    parts.push(<span key="docs">{count(docs.length, "file")}</span>);
  }
  if (refWarnings > 0) {
    // v1.327.0: the only part of "what the turn read" on the collapsed line
    // — an earlier chat the user pointed to was left out, so the answer was
    // written without it. A small count; the reason is in the detail.
    parts.push(
      <span key="refs-left-out" data-testid="turn-refs-left-out" className="text-tone-warn">
        {count(refWarnings, "chat")} left out
      </span>,
    );
  }
  if (kept.length > 0) {
    // v1.282.0: VISIBLE WITHOUT EXPANDING, in the accent — this is the app
    // learning something about the user, and it says so where they stand.
    parts.push(
      <span key="remembered" data-testid="turn-remembered" className="text-accent-soft">
        Remembered: {kept.join("; ")}
      </span>,
    );
  }
  if (brainLine) {
    // v1.406.0: VISIBLE WITHOUT EXPANDING — a note saved to the user's memory
    // base in the accent (like "Remembered: …"), one that did not save in the
    // warn tone, before anything else is said about it.
    parts.push(
      <span
        key="brain"
        data-testid="turn-brain"
        data-tone={brainLine.tone}
        title={brainLine.title}
        className={brainLine.tone === "warn" ? "text-tone-warn" : "text-accent-soft"}
      >
        {brainLine.text}
      </span>,
    );
  }
  if (lowTrust) {
    // v1.298.0: a turn that ran under low trust says so on the line — amber,
    // because it is a restriction the user did not choose; the reason is the
    // daemon's own words when it gave them.
    const why = (trustReason ?? "").trim();
    // The note often opens with the same two words ("low trust: 4 tools
    // kept away") — said once, not twice.
    const note = (trustNote ?? "").trim().replace(/^low trust:?\s*/i, "");
    const head = why ? `low trust: ${why}` : "low trust";
    parts.push(
      <span
        key="trust"
        data-testid="turn-trust"
        className="inline-flex items-center gap-1 text-tone-warn"
      >
        <ShieldAlert size={10} className="shrink-0" />
        {note ? `${head}. ${note.charAt(0).toUpperCase()}${note.slice(1)}` : head}
      </span>,
    );
  }
  if (used.cache || used.cost) {
    // v1.300.0: one quiet zinc part. A subscription turn's cost is a
    // LIST-PRICE EQUIVALENT (the subscription paid for it), so it carries
    // "list" and says so in full on hover; a metered cost is just money.
    parts.push(
      <span key="usage" data-testid="turn-usage" className="text-zinc-500">
        {used.cache}
        {used.cache && used.cost ? " · " : null}
        {used.cost && (
          <span
            data-testid="turn-usage-cost"
            title={used.list ? LIST_PRICE_TITLE : undefined}
          >
            {used.cost}
          </span>
        )}
      </span>,
    );
  }
  for (const b of blockedOut) {
    // v1.298.0: passages the daemon kept out of the context. Quiet zinc with
    // a check — the system did its job; this is disclosure, not a warning.
    parts.push(
      <span
        key={`blocked-${b.source}`}
        data-testid="turn-context-blocked"
        className="inline-flex items-center gap-1 text-zinc-500"
      >
        <ShieldCheck size={10} className="shrink-0" />
        {b.count} blocked from {b.source}
      </span>,
    );
  }

  const joined = parts.map((p, i) => (
    <span key={i} className="inline-flex min-w-0 items-center gap-1.5">
      {i > 0 && <span aria-hidden="true">·</span>}
      {p}
    </span>
  ));

  // The full receipt — ONE body for both shapes. The stand-alone line opens
  // it in a soft panel; inside the chat's action row (v1.326.0) it opens on
  // its own line under the row, behind a hairline instead of a box.
  const panel = open ? (
        <div
          id={panelId}
          data-testid="turn-receipt-detail"
          className={
            inline
              ? "ml-1.5 mt-1 max-w-[560px] basis-full space-y-2 border-l border-white/[0.08] py-1 pl-3 text-[11px] text-zinc-500"
              : "mt-1.5 max-w-[560px] space-y-2 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2.5"
          }
        >
          {rt && (
            <div className="flex items-start gap-2">
              <RouteIcon size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div className="min-w-0 text-[12px] leading-relaxed">
                {/* v1.357.0 review (G76): the demo model's line says its ONE
                    name and nothing else; its raw record ("mock · mock-1
                    (mock)", the provider id the canon retired) rides this
                    title, the rule the mission card's demo line follows. */}
                <span
                  className={warning ? "text-tone-warn" : "text-zinc-300"}
                  title={demoRoute ? demoRecord(rt) : undefined}
                >
                  {servedName(rt)}
                </span>
                {/* v1.314.0: the raw id, quietly — a record for support.
                    v1.330.0: an endpoint's label leads, its id follows. */}
                {!demoRoute && servedName(rt) !== rt.provider && (
                  <span className="text-zinc-600"> ({rt.provider})</span>
                )}
                {rt.model && !demoRoute && (
                  <span className="text-zinc-500"> · {rt.model}</span>
                )}
                {mismatch && (
                  <span className="text-tone-warn/90" title={rt.requested}>
                    {" "}
                    · you asked for {providerDisplay(rt.requested)}
                  </span>
                )}
                {rt.reason === "failover" && rt.from && rt.from !== rt.provider && (
                  <span className="text-tone-warn/90" title={rt.from}>
                    {" "}
                    · {providerDisplay(rt.from)} {wordWhy(rt.why) || "failed"}
                  </span>
                )}
                {rt.reason === "auto-tier" ? (
                  // v1.169.0: auto-tier stays QUIET (it is the user's own
                  // configured automation, not a substitution — v1.165.0), but
                  // the judgment behind it must be REACHABLE: the reason links
                  // to the Connections page, where each local model's report
                  // card shows the quality stats the tiering keys off. The
                  // link lives in the expanded panel only — the collapsed line
                  // is inside the toggle button, where a nested anchor would
                  // be illegal DOM.
                  <span className="text-zinc-500">
                    {" "}
                    (
                    <Link
                      href="/connections"
                      title="Auto picked this model from its difficulty tiers and your local models' measured quality. Each model's report card on Connections shows it."
                      className="underline decoration-zinc-700 underline-offset-2 transition-colors hover:text-zinc-300"
                    >
                      auto-tier
                    </Link>
                    )
                  </span>
                ) : (
                  rt.reason && !demoRoute && (
                    <span className="text-zinc-500"> ({rt.reason})</span>
                  )
                )}
              </div>
            </div>
          )}

          {/* v1.352.0 (G21): where it ran, in words a phone can read too
              (the collapsed line's title never shows without a pointer). */}
          {where && (
            <div className="flex items-start gap-2">
              <MapPin size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div data-testid="turn-where-detail" className="min-w-0 text-[12px] leading-relaxed text-zinc-400">
                {where.title}
              </div>
            </div>
          )}

          {/* v1.327.0: what the answer drew on besides the conversation —
              the project's own instruction files, and the earlier chats the
              message pointed to. Quiet plain lines; a chat left out for a
              reason the user should see is amber. */}
          {rulesText && (
            <div className="flex items-start gap-2">
              <ScrollText size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div data-testid="turn-folder-rules" className="min-w-0 text-[12px] leading-relaxed text-zinc-400">
                {rulesText}
              </div>
            </div>
          )}
          {/* Next leaps 15-a: what the reply was given from memory, every
              item, in the pop-up's own words ("From memory", never "I used"). */}
          {(memoryUsed ?? []).length > 0 && (
            <div className="flex items-start gap-2">
              <BookOpen size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div data-testid="turn-memory-used" className="min-w-0 space-y-0.5 text-[12px] leading-relaxed text-zinc-400">
                <div className="text-zinc-300">{MEMORY_HEADING}</div>
                {(memoryUsed ?? []).map((it) => (
                  <div key={memoryItemKey(it)} data-testid="turn-memory-used-item" className="break-words">
                    {memoryItemWords(it)}
                  </div>
                ))}
                {/* What it was given past the cap: counted, never dropped silently. */}
                {memoryMore > 0 && (
                  <div data-testid="turn-memory-used-more" className="text-zinc-500">
                    {memoryNotListedWords(memoryMore)}
                  </div>
                )}
              </div>
            </div>
          )}
          {/* v1.406.0: the brain profile — searched first, the guide, every
              note saved or not — in words a phone can read. */}
          {brainDetail.length > 0 && (
            <div className="flex items-start gap-2">
              <Library size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div className="min-w-0 space-y-0.5 text-[12px] leading-relaxed">
                {brainDetail.map((d) => (
                  <div
                    key={d.key}
                    data-testid="turn-brain-detail"
                    data-warn={d.warn ? "true" : "false"}
                    className={`break-words ${d.warn ? "text-tone-warn" : "text-zinc-400"}`}
                  >
                    {d.text}
                  </div>
                ))}
              </div>
            </div>
          )}
          {(refLines.read || refLines.notes.length > 0) && (
            <div className="flex items-start gap-2">
              <MessagesSquare size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div className="min-w-0 space-y-0.5 text-[12px] leading-relaxed">
                {refLines.read && (
                  <div data-testid="turn-thread-refs" className="break-words text-zinc-400">
                    {refLines.read}
                  </div>
                )}
                {refLines.notes.map((n) => (
                  <div
                    key={n.key}
                    data-testid="turn-thread-ref-note"
                    data-warn={n.warn ? "true" : "false"}
                    className={`break-words ${n.warn ? "text-tone-warn" : "text-zinc-500"}`}
                  >
                    {n.text}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* v1.329.0 (G2): the steps in the WORK LINE's own words ("Read
              harbor.xlsx · 0.4 s", lib/stepWords), never a second
              vocabulary of monospace tool ids. The id stays on the row's
              hover, and as a quiet hint where the words do not name it. */}
          {rt?.text_only === true && (
            // v1.330.0: the "no tools" part in words a phone can read (a
            // title never shows without a pointer).
            <div className="flex items-start gap-2">
              <Wrench size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div data-testid="turn-no-tools-detail" className="min-w-0 text-[12px] leading-relaxed text-zinc-400">
                {NO_TOOLS_TITLE}
              </div>
            </div>
          )}
          {/* v1.355.0 (G55): why the reply was refitted (older messages left
              out, or only earlier step results shortened), in words a phone
              can read (the collapsed part's title needs a pointer). */}
          {refitText && (
            <div className="flex items-start gap-2">
              <Scissors size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div data-testid="turn-refit-detail" className="min-w-0 text-[12px] leading-relaxed text-zinc-400">
                {refitWhy}
              </div>
            </div>
          )}
          {/* v1.387.0 (review): why a reply was cut off at the output limit,
              in words a phone can read (the collapsed part's title needs a
              pointer). */}
          {cutText && (
            <div className="flex items-start gap-2">
              <Scissors size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div data-testid="turn-cut-off-detail" className="min-w-0 text-[12px] leading-relaxed text-zinc-400">
                {cutWhy}
              </div>
            </div>
          )}
          {(stepChips.length > 0 || tools.length > 0) && (
            <div className="flex items-start gap-2">
              <Wrench size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                {(stepChips.length > 0
                  ? stepChips
                  : tools.map((t): ReceiptStep => ({ name: t, ok: null, ms: null }))
                ).map((st, i) => (
                  <ReceiptStepRow key={`${st.name}-${i}`} step={st} timed={stepChips.length > 0} />
                ))}
              </div>
            </div>
          )}

          {/* v1.355.0 (G64): the cards the user allowed this turn, in the
              card's own words, one quiet line each; the tool's id is on
              hover. A refusal is never listed here (it is "blocked"). */}
          {approvedRows.length > 0 && (
            <div className="flex items-start gap-2">
              <ShieldCheck size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                {approvedRows.map((a, i) => (
                  <div
                    key={`${a.tool}-${i}`}
                    data-testid="turn-approved"
                    title={a.tool}
                    className="min-w-0 break-words text-[12px] leading-5 text-zinc-400"
                  >
                    {approvedLine(a)}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* v1.406.0 part 2: the calls Accept edits / Auto let through,
              each with the rule (or the quick check) that passed it. */}
          {autoRows.length > 0 && (
            <div className="flex items-start gap-2">
              <ShieldCheck size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                {autoRows.map((a, i) => (
                  <div
                    key={`${a.tool}-${i}`}
                    data-testid="turn-auto-approved-row"
                    data-rule={a.rule}
                    title={a.tool}
                    className="min-w-0 break-words text-[12px] leading-5 text-zinc-400"
                  >
                    {autoApprovedRow(a)}
                  </div>
                ))}
              </div>
            </div>
          )}

          {denied.length > 0 && (
            <div className="flex items-start gap-2">
              <Ban size={12} className="mt-0.5 shrink-0 text-tone-warn" />
              <div className="flex min-w-0 flex-wrap gap-x-1.5 gap-y-1">
                {denied.map((t, i) => (
                  <code
                    key={`${t}-${i}`}
                    title={t}
                    className="max-w-full truncate rounded border border-tone-warn/25 bg-tone-warn/[0.06] px-1.5 py-0.5 font-mono text-[11px] text-tone-warn"
                  >
                    blocked: {t}
                  </code>
                ))}
              </div>
            </div>
          )}

          {docs.length > 0 && (
            <div className="flex items-start gap-2">
              <FileText size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div className="min-w-0 flex-1">
                {/* v1.329.0 (W6 H1): each file is a plain row in the
                    normal font, a quiet link like the steps above it,
                    never a monospace chip. Same press: it opens the file. */}
                <div className="flex min-w-0 flex-col gap-0.5">
                  {docs.map((path) => {
                    // Undo renders ONLY for a chip the caller matched to a
                    // journal row by path (v1.168.0) — never a guess.
                    const undoState =
                      undoFor && onUndo ? (undoFor(path) ?? null) : null;
                    return (
                      <span
                        key={path}
                        className="flex min-w-0 items-center gap-1"
                      >
                        <button
                          type="button"
                          data-testid="turn-doc"
                          title={path}
                          onClick={() => onOpenDocument?.(path)}
                          className="min-w-0 truncate rounded-[6px] text-left text-[12px] leading-5 text-zinc-300 underline-offset-2 transition-colors hover:text-accent-soft hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
                        >
                          {docBasename(path)}
                        </button>
                        {undoState && (
                          <button
                            type="button"
                            onClick={() =>
                              void runUndo(undoState.actionId, path)
                            }
                            disabled={
                              !undoState.undoable || undoingPath !== null
                            }
                            aria-label={`Undo the write to ${docBasename(path)}`}
                            title={
                              undoState.undoable
                                ? `Undo this write and put back ${docBasename(path)}`
                                : cannotUndoTitle(undoState.reason)
                            }
                            className="inline-flex shrink-0 items-center gap-1 rounded px-1 py-0.5 text-[11px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-tone-warn disabled:opacity-40"
                          >
                            {undoingPath === path ? (
                              <Loader2 size={10} className="animate-spin" />
                            ) : (
                              <Undo2 size={10} />
                            )}
                            undo
                          </button>
                        )}
                      </span>
                    );
                  })}
                </div>
                {undoErr && (
                  <p role="alert" className="mt-1 text-[11px] text-tone-danger">
                    {undoErr}
                  </p>
                )}
              </div>
            </div>
          )}

          {(inTok != null || outTok != null || ctx != null) && (
            <div className="flex items-start gap-2">
              <Gauge size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div className="min-w-0 text-[12px] text-zinc-500">
                {[
                  inTok != null ? `${inTok.toLocaleString()} in` : null,
                  outTok != null ? `${outTok.toLocaleString()} out` : null,
                  ctx != null ? `context ${Math.round(ctx * 100)}%` : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </div>
            </div>
          )}

          {speed && (
            <div className="flex items-start gap-2">
              <Timer size={12} className="mt-0.5 shrink-0 text-zinc-500" />
              <div data-testid="turn-speed" className="min-w-0 text-[12px] text-zinc-500">
                {speed}
              </div>
            </div>
          )}
        </div>
  ) : null;

  if (inline) {
    // Two flex items of the caller's row: the ghost toggle, then (when open)
    // the detail on a line of its own (`basis-full`).
    return (
      <>
        <button
          type="button"
          data-testid="turn-receipt"
          aria-expanded={open}
          aria-controls={open ? panelId : undefined}
          onClick={() => setOpen((v) => !v)}
          title={open ? "Hide the receipt" : "Show the receipt: who answered, tools, files"}
          className="inline-flex min-h-7 min-w-0 max-w-full flex-wrap items-center gap-x-1.5 gap-y-0.5 rounded-md px-1.5 text-left text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
        >
          {joined}
          <ChevronDown
            size={12}
            aria-hidden="true"
            className={`shrink-0 transition-transform motion-reduce:transition-none ${open ? "rotate-180" : ""}`}
          />
        </button>
        {panel}
      </>
    );
  }

  return (
    <div className="mt-1 text-[11px] text-zinc-500">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen((v) => !v)}
        className="group inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-1 text-left transition-colors hover:text-zinc-300"
      >
        {open ? (
          <ChevronDown size={10} className="shrink-0" />
        ) : (
          <ChevronRight size={10} className="shrink-0" />
        )}
        {joined}
      </button>
      {panel}
    </div>
  );
}

/** v1.417.0 (C2.1): memoised — a coding session's transcript row and the chat
 *  page redraw it only when its own props change. */
export const TurnReceipt = memo(TurnReceiptImpl);
