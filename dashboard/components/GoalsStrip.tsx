"use client";

/**
 * GoalsStrip (v1.208.0) — the "forgotten goal" killer on the Overview.
 *
 * A goal the user cannot see is a trust withdrawal even when nothing goes
 * wrong, so the Overview carries one compact row: a pill per goal that still
 * needs attention (active, tripped, failed), each linking to the Autonomy
 * page where the full contract and controls live. Tripped/failed goals wear
 * the warn tone and SORT FIRST — bad news leads.
 *
 * When there is nothing live to show the strip renders literally NOTHING —
 * no husk, no "no goals yet" filler on the busiest page in the app. Paused,
 * satisfied and stopped goals are also omitted here on purpose: they are at
 * rest by the user's own hand or by success, not forgotten.
 *
 * This file is also the one home of the v1.208.0 goal wire contract
 * (GET /goals, POST /goals/{id}/run|pause|resume|stop) and its wording
 * helpers; the Autonomy page's Goals section imports them from here so the
 * two surfaces can never drift on what "$0.41 of $2.00" means.
 */

import type { GoalWake } from "@/lib/goalWake";
import { useEffect, useRef } from "react";
import type { GrantOffer, StandingGrant } from "@/lib/types";
import Link from "next/link";
import { useApi, type ApiState } from "@/lib/useApi";
import { useEvents } from "@/lib/useEvents";
import { timeAgo } from "@/lib/format";

/* -------------------------------------------------------------------------- */
/*  The goal contract (v1.208.0)                                              */
/* -------------------------------------------------------------------------- */

export type GoalState =
  | "active"
  | "paused"
  | "satisfied"
  | "failed"
  | "stopped"
  | "tripped";

/**
 * CROSS-SUITE RULE: these keys are the BACKEND's, verbatim — `goal_view`
 * serves `budget`/`spent` straight from the record, and the routes suite
 * (tests/test_goals_routes_v1208.py, `TOKENS_BUDGET = {"max_tokens": …}`,
 * goals/models.py `BUDGET_BOUNDS`) pins them. The dashboard suite and the
 * routes suite must pin THE SAME contract; inventing a key here renders
 * "no budget set" beside real spend on every budgeted goal.
 */
export interface GoalBudget {
  unlimited?: boolean;
  max_dollars?: number | null;
  max_tokens?: number | null;
  max_wallclock_s?: number | null;
}

/** Accumulated counters (`spent_json`); `iterations` counts but never gates.
 *  Leap 08-a: `checker_*` is the part of the spend the checker made (the
 *  second model that tries to prove the goal is not done) — already INSIDE
 *  `tokens`/`dollars`, counted against the budget. */
export interface GoalSpent {
  tokens?: number;
  dollars?: number;
  wallclock_s?: number;
  iterations?: number;
  checker_tokens?: number;
  checker_dollars?: number;
  checker_calls?: number;
}

/** Per-tool ask receipts (v1.209.0 `ask_stats`): what the goal asked for and
 *  how the user answered. Receipts, not policy — the SERVER computes offers. */
export interface GoalAskStats {
  asked?: number;
  approved?: number;
  denied?: number;
  timed_out?: number;
}

export interface GoalVerifier {
  kind?: string;
  checks?: unknown[];
  /** Only on "judged" verifiers: the judge's own sentence on satisfaction. */
  judged_note?: string | null;
}

export interface GoalRecord {
  id: string;
  /** Next leaps 07-c: "jarvis" when its tries use the Jarvis browser. */
  browser?: string;
  /** Leap 06-c: what it waits for, and "Changed since rehearsal". */
  rehearse?: unknown;
  name: string;
  contract_text: string;
  state: GoalState;
  schedule?: string | null;
  budget?: GoalBudget | null;
  spent?: GoalSpent | null;
  last_run_at?: string | null;
  project_id?: string | null;
  verifier?: GoalVerifier | null;
  /** The breaker reason when state === "tripped" (shown VERBATIM). */
  trip_reason?: string | null;
  /** Idea 39 (39-a): the chat its tries report to (null = none). */
  reports_to?: { thread_id: string; title: string } | null;
  /** Leap 08-a: who works on it — one of your agents by name ("" = Iron
   *  Jarvis), what "done" means in your words, and who decides it is done,
   *  in words ("Only you can mark this done.", or the checks and the second
   *  model with its cost). */
  agent_name?: string | null;
  done_when?: string | null;
  checker_words?: string | null;
  /** Leap 08-a: set only while the goal is paused AT ITS BUDGET: "Budget
   *  reached: $5.00 of $5.00. Add more?" (a pause by your own hand is null). */
  paused_reason?: string | null;
  /** Leap 08-a: made in Local only work, so every try runs Local only. */
  local_only?: boolean | null;
  /** Leap 08-a (review): only you can finish it and it is still running or
   *  paused, so its card offers Mark done (`POST /goals/{id}/done`). */
  can_mark_done?: boolean | null;
  breaker?: { reason?: string | null } | null;
  /** v1.209.0: per-tool ask receipts, keyed by tool name. DETAIL ROUTE ONLY:
   *  the list route deliberately omits this (routes/goals.py `_payload` —
   *  the counts back the offer, the offer is what lists render); surfaces
   *  needing the table GET /goals/{id} lazily. */
  ask_stats?: Record<string, GoalAskStats> | null;
  /** v1.209.0: SERVER-computed grant offers (≥3 asks, all approved, never
   *  deny-floor tools, never already-granted). The UI renders ONLY these —
   *  it must never derive an offer from ask_stats on its own. */
  grant_offers?: string[] | null;
  /** v1.299.0: EXACT offers — the three approved asks shared one argument
   *  set. Granted via `add_exact`, never widened to the tool. */
  grant_offers_exact?: GrantOffer[] | null;
  /** v1.299.0: the goal's live standing grants (GET /goals/{id} and the list). */
  standing_grants?: StandingGrant[] | null;
  /** Leap 08-b: its list, kept from one try to the next. The counts ride
   *  every goal (GET /goals); the items by kind ride the detail only
   *  (GET /goals/{id}), read when the card's list is opened. */
  worklist?: GoalList | null;
  /** Leap 08-c: what wakes it, how often it woke and ran, a quiet try's
   *  line, and when it tells you, all in the daemon's words. */
  wake?: GoalWake | null;
}

/** Leap 08-b: one item of a goal's list (the daemon's `item_view`). */
export interface GoalListItem {
  id: string;
  key: string;
  label?: string;
  status: string;
  note?: string;
  result_key?: string;
  updated_at?: string;
}

/** Leap 08-b: a goal's list — counted from its rows, never from prose. */
export interface GoalList {
  summary?: {
    total?: number;
    done?: number;
    doing?: number;
    pending?: number;
    failed?: number;
  } | null;
  words?: string;
  items?: {
    doing?: GoalListItem[];
    pending?: GoalListItem[];
    failed?: GoalListItem[];
    done?: GoalListItem[];
  } | null;
}

function listCount(v: number | null | undefined): number {
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.floor(v) : 0;
}

/**
 * Leap 08-b: a goal's list in words, from its COUNTS: "3 done, 1 doing,
 * 4 still to do" (", 1 failed" when one could not be done) — the same words
 * chat's goal_list says. null when the list is empty (nothing to show yet).
 */
export function goalListWords(g: Pick<GoalRecord, "worklist">): string | null {
  const s = g.worklist?.summary ?? null;
  const total = listCount(s?.total);
  if (!s || total <= 0) return null;
  const parts = [`${listCount(s.done)} done`];
  if (listCount(s.doing)) parts.push(`${listCount(s.doing)} doing`);
  parts.push(`${listCount(s.pending)} still to do`);
  if (listCount(s.failed)) parts.push(`${listCount(s.failed)} failed`);
  return parts.join(", ");
}

/* -------------------------------------------------------------------------- */
/*  Wording helpers (shared with the Autonomy page's Goals section)           */
/* -------------------------------------------------------------------------- */

export function goalDollars(v: number | null | undefined): string {
  const n = typeof v === "number" && Number.isFinite(v) ? v : 0;
  return `$${n.toFixed(2)}`;
}

/** Wallclock seconds in hours: 7560 → "2.1h", 14400 → "4h". */
export function goalHours(seconds: number | null | undefined): string {
  const s = typeof seconds === "number" && Number.isFinite(seconds) ? seconds : 0;
  const h = s / 3600;
  const rounded = h >= 10 ? Math.round(h) : Math.round(h * 10) / 10;
  return `${rounded}h`;
}

/** Compact token counts for the strip: 1200 → "1.2k", 1000000 → "1M". */
export function goalTokensCompact(v: number | null | undefined): string {
  const n = typeof v === "number" && Number.isFinite(v) ? v : 0;
  const scale = (x: number) => (x >= 10 ? Math.round(x) : Math.round(x * 10) / 10);
  if (n >= 1e6) return `${scale(n / 1e6)}M`;
  if (n >= 1e3) return `${scale(n / 1e3)}k`;
  return `${n}`;
}

/**
 * The verifier kind in words — the honesty scale matters: a deterministic
 * check, an adversarial one, a model's judgement, and "you decide" are four
 * different amounts of certainty and must never read alike.
 */
export function verifierWords(v?: GoalVerifier | null): string | null {
  const kind = v?.kind;
  if (!kind) return null;
  switch (kind) {
    case "checks":
      return "verified by checks";
    case "adversarial":
      // The server attaches judged_note exactly when the judge was the ONLY
      // gate (goal_view: kind "judged", or "adversarial" with zero checks,
      // on a satisfied goal). An adversarial run with no deterministic
      // checks must not read as if the ledger anchored anything.
      return v?.judged_note
        ? "adversarially verified — judge-only (no deterministic checks)"
        : "adversarially verified";
    case "judged":
      return "model-judged — no deterministic checks";
    case "manual":
      return "manual — you decide";
    default:
      // An unknown kind is shown raw, never guessed into a nicer sentence.
      return `verified by ${kind}`;
  }
}

/** Leap 08-a: who works on a goal, in the card's words. */
export const GOAL_DEFAULT_WORKER = "Iron Jarvis";

/** Leap 08-d: who works on a goal given to the team (its `agent_name` is
 *  "team"): each try is one objective of the whole team. */
export const GOAL_TEAM_WORKER = "The team";

export function whoWorksOnIt(g: Pick<GoalRecord, "agent_name">): string {
  const n = typeof g.agent_name === "string" ? g.agent_name.trim() : "";
  if (n.toLowerCase() === "team" || n.toLowerCase() === "the team") return GOAL_TEAM_WORKER;
  return n || GOAL_DEFAULT_WORKER;
}

/** Leap 08-a: the part of a goal's spend its checker made, counted against
 *  its budget ("Checker: $0.03 of the $0.41 used, 4 checks"), or null when
 *  it made none. */
export function checkerCost(g: Pick<GoalRecord, "spent">): string | null {
  const sp = g.spent ?? {};
  const calls = typeof sp.checker_calls === "number" ? sp.checker_calls : 0;
  if (calls <= 0) return null;
  const n = `${calls} ${calls === 1 ? "check" : "checks"}`;
  const dollars = typeof sp.checker_dollars === "number" ? sp.checker_dollars : 0;
  if (dollars > 0) return `Checker: ${goalDollars(dollars)} of the ${goalDollars(sp.dollars)} used, ${n}`;
  const tokens = typeof sp.checker_tokens === "number" ? sp.checker_tokens : 0;
  return `Checker: ${goalTokensCompact(tokens)} of the ${goalTokensCompact(sp.tokens)} tokens used, ${n}`;
}

/** Leap 08-a: the paused-at-budget sentence, or null (never for a goal the
 *  user paused by hand: the daemon sends it only for a budget pause). */
export function budgetPause(g: Pick<GoalRecord, "state" | "paused_reason">): string | null {
  const r = g.paused_reason;
  return g.state === "paused" && typeof r === "string" && r.trim() ? r.trim() : null;
}

/** The breaker reason of a tripped goal, or null. Never paraphrased. */
export function tripReason(g: GoalRecord): string | null {
  const r = g.trip_reason ?? g.breaker?.reason ?? null;
  return typeof r === "string" && r.trim() ? r : null;
}

/**
 * Spent vs budget, rendered honestly (v1.300.0: "used", not "spent" —
 * a goal on the Claude subscription counts list-price VALUE, not money paid): a dollar cap reads "$0.41 of $2.00",
 * an unlimited budget SAYS it is unlimited and whose choice that was, and a
 * goal with no budget at all does not pretend to have one.
 */
export function spentVsBudget(g: GoalRecord): string {
  const sp = g.spent ?? {};
  const b = g.budget ?? null;
  if (b?.unlimited) {
    return `${goalDollars(sp.dollars)} used · unlimited — by your choice`;
  }
  // Every SET bound renders as its own fraction (the store allows any mix of
  // the three; an absent bound gates nothing and is not shown).
  const parts: string[] = [];
  if (b && b.max_dollars != null) {
    parts.push(`${goalDollars(sp.dollars)} of ${goalDollars(b.max_dollars)}`);
  }
  if (b && b.max_tokens != null) {
    parts.push(`${(sp.tokens ?? 0).toLocaleString()} of ${b.max_tokens.toLocaleString()} tokens`);
  }
  if (b && b.max_wallclock_s != null) {
    parts.push(`${goalHours(sp.wallclock_s)} of ${goalHours(b.max_wallclock_s)}`);
  }
  if (parts.length) return parts.join(" · ");
  // The store refuses budgetless creation, so this is only ever a degenerate
  // or hand-edited row — say what we know, claim nothing.
  return `${goalDollars(sp.dollars)} used — no budget set`;
}

/** The strip's mini-fraction: "$0.41/$2.00", or "$0.41/∞" for unlimited.
 *  One bound only (a pill is not a ledger): dollars, else tokens, else hours. */
export function spentMini(g: GoalRecord): string {
  const sp = g.spent ?? {};
  const b = g.budget ?? null;
  if (b?.unlimited) return `${goalDollars(sp.dollars)}/∞`;
  if (b && b.max_dollars != null) {
    return `${goalDollars(sp.dollars)}/${goalDollars(b.max_dollars)}`;
  }
  if (b && b.max_tokens != null) {
    return `${goalTokensCompact(sp.tokens)}/${goalTokensCompact(b.max_tokens)} tok`;
  }
  if (b && b.max_wallclock_s != null) {
    return `${goalHours(sp.wallclock_s)}/${goalHours(b.max_wallclock_s)}`;
  }
  return `${goalDollars(sp.dollars)} used`;
}

const DAY_NAMES = [
  "Sundays",
  "Mondays",
  "Tuesdays",
  "Wednesdays",
  "Thursdays",
  "Fridays",
  "Saturdays",
];

/**
 * A schedule in words. Handles the common 5-field cron shapes; anything it
 * cannot honestly translate is shown raw (quoted) rather than guessed at,
 * and a schedule the backend already wrote in words passes through as-is.
 */
export function scheduleWords(schedule?: string | null): string {
  const s = (schedule ?? "").trim();
  if (!s) return "runs when asked";
  const parts = s.split(/\s+/);
  if (parts.length !== 5) return s; // already words ("every 30 minutes")
  const [min, hour, dom, mon, dow] = parts;
  const pad = (v: string) => v.padStart(2, "0");
  if (min === "*" && hour === "*") return "every minute";
  const minStep = min.match(/^\*\/(\d+)$/);
  if (minStep && hour === "*") return `every ${minStep[1]} minutes`;
  const hourStep = hour.match(/^\*\/(\d+)$/);
  if (/^\d+$/.test(min) && hourStep) return `every ${hourStep[1]} hours`;
  if (/^\d+$/.test(min) && hour === "*") return `hourly at :${pad(min)}`;
  if (/^\d+$/.test(min) && /^\d+$/.test(hour) && dom === "*" && mon === "*") {
    const at = `${pad(hour)}:${pad(min)}`;
    if (dow === "*") return `daily at ${at}`;
    const d = Number(dow);
    if (Number.isInteger(d) && d >= 0 && d <= 7) return `${DAY_NAMES[d % 7]} at ${at}`;
  }
  return `on cron "${s}"`;
}

/* -------------------------------------------------------------------------- */
/*  Live fetch: GET /goals, refetched when a goal.* event lands               */
/* -------------------------------------------------------------------------- */

/** The /events types `useLiveGoals` reads (v1.311.0): every goal.* frame. */
export const GOALS_EVENT_TYPES: readonly string[] = ["goal.*"];

/**
 * GET /goals kept fresh by the live stream: any goal.* frame
 * (iteration_started / iteration_completed / satisfied / tripped / …) marks
 * the list stale and reloads it. The seen-boundary is an event id so a
 * re-render never re-processes old frames into refetch loops (the RoundTable
 * idiom).
 */
export function useLiveGoals(): ApiState<{ goals: GoalRecord[] }> {
  const goals = useApi<{ goals: GoalRecord[] }>("/goals");
  // v1.311.0 (wave 3): only goal.* frames reach this window — the strip sits
  // on the Overview, and every other frame re-rendered it for nothing.
  const { events } = useEvents(40, { types: GOALS_EVENT_TYPES });
  const seenRef = useRef<string | null>(null);
  const pendingReloadRef = useRef(false);
  const reload = goals.reload;
  useEffect(() => {
    const newest = events[0];
    if (!newest?.id) return;
    const boundary = seenRef.current;
    seenRef.current = newest.id;
    let stale = false;
    for (const e of events) {
      if (e.id === boundary) break; // frames already processed
      if (typeof e.type === "string" && e.type.startsWith("goal.")) stale = true;
    }
    if (stale) {
      if (typeof document !== "undefined" && document.hidden) {
        pendingReloadRef.current = true;
      } else {
        pendingReloadRef.current = false;
        reload();
      }
    }
  }, [events, reload]);
  useEffect(() => {
    if (typeof document === "undefined") return;
    const onVis = () => {
      if (!document.hidden && pendingReloadRef.current) {
        pendingReloadRef.current = false;
        reload();
      }
    };
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, [reload]);
  return goals;
}

/* -------------------------------------------------------------------------- */
/*  The strip                                                                 */
/* -------------------------------------------------------------------------- */

/** Sort rank: bad news leads. Stable sort keeps server order within groups. */
function rank(g: GoalRecord): number {
  return g.state === "tripped" || g.state === "failed" || budgetPause(g) !== null ? 0 : 1;
}

export function GoalsStrip() {
  const goals = useLiveGoals();
  const list = goals.data?.goals ?? [];
  // Only what still needs eyes: active work, and anything broken. While the
  // list is loading or unreachable we also show nothing — absence makes no
  // claim, unlike an empty-state sentence rendered off a guess.
  // Leap 08-a: a goal that paused AT ITS BUDGET needs eyes too (it paused
  // itself, not by your hand): it shows with its reason until budget is
  // added or it is stopped.
  const shown = [...list]
    .filter(
      (g) =>
        g.state === "active" || g.state === "tripped" || g.state === "failed" || budgetPause(g) !== null,
    )
    .sort((a, b) => rank(a) - rank(b));
  if (shown.length === 0) return null;

  return (
    <div data-testid="goals-strip" className="flex flex-wrap items-center gap-2">
      <span className="text-[10px] font-medium uppercase tracking-[0.14em] text-zinc-500">
        Goals
      </span>
      {shown.map((g) => {
        const paused = budgetPause(g);
        const warn = g.state === "tripped" || g.state === "failed" || paused !== null;
        const pill = warn
          ? "border-rose-500/30 bg-rose-500/[0.07] text-rose-200 hover:bg-rose-500/[0.12]"
          : "border-accent/25 bg-accent/[0.06] text-zinc-200 hover:bg-accent/[0.1]";
        const dot = warn ? "bg-rose-400" : "bg-accent";
        // Leap 08-b: the goal's list rides the pill's title, its counts only
        // (the Autonomy card lists the items).
        const listed = goalListWords(g);
        return (
          <Link
            key={g.id}
            href="/autonomy"
            data-goal-pill
            data-state={g.state}
            data-tone={warn ? "warn" : "ok"}
            title={`${g.name} — ${paused ?? g.state} · ${spentVsBudget(g)}${listed ? ` · Its list: ${listed}` : ""} · open Autonomy`}
            className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs transition-colors ${pill}`}
          >
            <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dot}`} />
            <span className="max-w-[11rem] truncate font-medium">{g.name}</span>
            <span className="tabular-nums text-[10px] opacity-80">{spentMini(g)}</span>
            <span className="text-[10px] opacity-60">
              {paused ? "Budget reached" : g.last_run_at ? timeAgo(g.last_run_at) : "never ran"}
            </span>
          </Link>
        );
      })}
    </div>
  );
}
