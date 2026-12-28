"use client";

import { RehearseFirstLine } from "@/components/RehearseFirstLine";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Target,
  Inbox,
  Plus,
  ShieldAlert,
  ShieldCheck,
  Power,
  Coins,
  Hash,
  Sun,
  CircleCheck,
  Sparkles,
  Send,
  Flag,
  Play,
  Pause,
  RotateCcw,
  ChevronRight,
  FlaskConical,
} from "lucide-react";
import { RehearsalReport, decodeRehearsal, type RehearsalView } from "@/components/RehearsalReport";
import { api, get, post, put, ApiError } from "@/lib/api";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import { OFFER_DISMISS_PREFIX, offerKey as goalOfferKey } from "@/lib/goalOffers";
import { askStopOf, doorNav, noticeDoor, proposalSourceWords, type AskStop } from "@/lib/improvements";
import { AskStopLine } from "@/components/improvements/AskStopLine";
import { useApi, usePolledApi } from "@/lib/useApi";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import {
  Card,
  Stat,
  Badge,
  OfflineHint,
  Empty,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  LoaderInline,
  ConfirmButton,
  Button,
  statusTone,
  Field,
} from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { GrantRow, StandingGrants } from "@/components/StandingGrants";
import { HandsOffCard } from "@/components/autonomy/HandsOffCard";
import type { GrantOffer, StandingGrant } from "@/lib/types";
import { timeAgo } from "@/lib/format";
import { Markdown } from "@/components/Markdown";
import { PageGrid } from "@/components/PageGrid";
import { LoadFailedLine } from "@/components/LoadFailedLine";
// v1.355.0 (G65): the five-minute sentence every unattended-work form shows.
import { UnattendedAskNote } from "@/components/UnattendedAskNote";
import { ReportsTo } from "@/components/ReportsTo";
// Leap 08-b: a goal's list, kept from one try to the next.
import { GoalListLine } from "@/components/GoalListLine";
import { GoalWakeLine } from "@/components/GoalWakeLine";
// v1.446.0 (review item 23): the app-wide Emergency stop store — this page
// feeds it from its own read and its button's answer.
import { askedOf, noteEmergencyStop, otherComputerStops } from "@/components/EmergencyStopStrip";
import {
  useLiveGoals,
  spentVsBudget,
  scheduleWords,
  tripReason,
  verifierWords,
  goalDollars,
  whoWorksOnIt,
  checkerCost,
  budgetPause,
  goalListWords,
  type GoalRecord,
  type GoalState,
  type GoalAskStats,
} from "@/components/GoalsStrip";
import { GoalBudgetAdd } from "@/components/GoalBudgetAdd";
import { GoalMarkDone } from "@/components/GoalMarkDone";
import { JarvisBrowserUse } from "@/components/browser/JarvisBrowserUse";

/* -------------------------------------------------------------------------- */
/*  Local types (mirror the daemon's motivation endpoints)                     */
/* -------------------------------------------------------------------------- */

interface AutonomyStatus {
  enabled: boolean;
  level: string;
  dry_run: boolean;
  kill_switch: boolean;
  tick_seconds: number;
  max_actions_per_day: number;
  max_tokens_per_day: number;
  used_actions_24h: number;
  used_tokens_24h: number;
  active_goals: number;
  pending_proposals: number;
  /** H-33: what each paired computer holding coding work this computer
   *  sent said to Emergency stop's stop (the daemon's own words). */
  other_computers?: unknown;
}

interface Goal {
  id: string;
  text: string;
  source: string;
  category: string;
  priority: number;
  autonomy_level: string;
  status: string;
  action_budget: number;
  spend_budget: number;
  actions_taken: number;
  tokens_spent: number;
  last_acted_at: string | null;
  created_at: string;
}

interface Proposal {
  id: string;
  goal_id: string | null;
  title: string;
  rationale: string;
  action: Record<string, unknown>;
  risk: string;
  source: string;
  status: string;
  session_id: string | null;
  tokens: number;
  created_at: string;
}

interface Briefing {
  text: string;
  active_goals: number;
  recent_actions: number;
  pending_proposals: number;
  /** POST only: per-channel send results ({channel: {ok, detail}}), null on GET. */
  pushed: unknown;
}

/** v1.314.0: destination names as a person reads them — the same words as
 *  the Notifications page (its destLabel is page-local, so this mirrors it).
 *  "mock" is the built-in test log: it records the message in the app and
 *  delivers nothing. */
const TEST_LOG = "mock";
const TEST_LOG_LABEL = "Test log (in-app only)";
function destDisplay(name: string): string {
  if (name === TEST_LOG) return TEST_LOG_LABEL;
  if (name === "this-pc") return "This PC";
  return name;
}

/** Shape of `pushed` when the POST actually fanned out to comm channels. */
type BriefingPushResults = Record<string, { ok?: boolean; detail?: string }>;

/* -------------------------------------------------------------------------- */
/*  Dials / option sets                                                        */
/* -------------------------------------------------------------------------- */

const AUTONOMY_LEVELS = ["suggest", "act_low", "act_all"] as const;
const GOAL_STATUSES = ["active", "paused", "done", "abandoned"] as const;
const PRIORITIES = [1, 2, 3, 4, 5] as const;

/** v1.314.0: priority in words. The scale is 1 = low … 5 = high
 *  (motivation/models.py; the engine orders priority DESC), so 4–5 read
 *  "high", 3 "normal", 1–2 "low". The number stays in the option value and
 *  in a title — only the words a user reads change. */
function priorityWord(p: number): "high" | "normal" | "low" {
  return p >= 4 ? "high" : p === 3 ? "normal" : "low";
}
const PRIORITY_OPTION: Record<number, string> = {
  5: "P5 · highest",
  4: "P4 · high",
  3: "P3 · normal",
  2: "P2 · low",
  1: "P1 · lowest",
};

const LEVEL_LABEL: Record<string, string> = {
  suggest: "Suggest only",
  act_low: "Act (low-risk)",
  act_all: "Act (all)",
};

function count(v: number | null | undefined): string {
  const n = typeof v === "number" && !Number.isNaN(v) ? v : 0;
  return n.toLocaleString();
}

/** The flash after Emergency stop is engaged (v1.351.0, G13): what no longer
 *  starts, and how many runs it stopped (the daemon's count). H-33: on THIS
 *  computer; the paired computers holding coding work it sent are asked to
 *  stop it (`asked`, the computers the daemon's lines say were asked), and
 *  the notice below says what each one answered. Review 4 of H-33: a
 *  computer none of whose work was asked about is never counted as asked,
 *  and when some work was not asked about (`someLeft`) the flash says so,
 *  never "the coding work". Pure. */
function killEngagedWords(stopped: number | null | undefined, asked = 0, someLeft = false): string {
  const n = typeof stopped === "number" && Number.isFinite(stopped) && stopped > 0 ? Math.floor(stopped) : 0;
  const base = "Emergency stop is on — schedules, goals, rules, phone tasks and autonomy will not start on this computer.";
  const here = n > 0 ? `${base} Stopped ${n} running ${n === 1 ? "task" : "tasks"}.` : base;
  const who = asked === 1 ? "1 other computer" : `${asked} other computers`;
  const them = asked === 1 ? "it" : "them";
  if (!someLeft) {
    if (asked <= 0) return here;
    return `${here} Asked ${who} to stop the coding work this computer sent ${them}: see below.`;
  }
  const askedWords = asked > 0 ? ` Asked ${who} to stop coding work this computer sent ${them}.` : "";
  return `${here}${askedWords} Some coding work this computer sent to your other computers was not asked about, so it may still be running: see below.`;
}

/** The flash after Emergency stop is turned off (v1.446.0). */
const EMERGENCY_STOP_OFF_WORDS = "Emergency stop is off — schedules, goals and rules start on their own again.";

function errText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

/** What a deleted goal-from-chat took with it (v1.439.0). The daemon answers
 *  `{deleted, revoked_grants?}`; the count is its own, never guessed. */
function goalDeletedWords(name: string, revoked: number, listed = 0): string {
  // Leap 08-b: its list went with it (set aside for the Undo); the count is
  // the daemon's own (`list_items`), said only when it had one.
  const list = listed > 0 ? ` with its list (${listed} item${listed === 1 ? "" : "s"})` : "";
  if (revoked <= 0) return `"${name}" deleted${list}.`;
  return `"${name}" deleted${list}, and ${revoked} action${revoked === 1 ? "" : "s"} it could take without asking ${revoked === 1 ? "was" : "were"} revoked.`;
}

/* -------------------------------------------------------------------------- */
/*  Page                                                                       */
/* -------------------------------------------------------------------------- */

export default function AutonomyPage() {
  const status = usePolledApi<AutonomyStatus>("/autonomy", 10000);
  // LEGACY motivation intent goals (v1.208.0 route reconciliation): the new
  // contract goals took /goals, and these relocated verbatim to
  // /autonomy/goals — this card renders its own records again instead of
  // degrading against the new shape.
  const goals = useApi<{ goals: Goal[] }>("/autonomy/goals");
  const proposals = useApi<{ proposals: Proposal[] }>("/proposals?status=pending");
  const briefing = useApi<Briefing>("/autonomy/briefing");

  const offline = status.error?.status === 0;
  const s = status.data;

  // Shared action feedback (kill switch, approve/reject, goal dials).
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionOk, setActionOk] = useState<string | null>(null);
  /** Raw record behind a note (e.g. destination names) — kept in its title. */
  const [actionDetail, setActionDetail] = useState<string | null>(null);
  // Next leaps 03-d: a Reject that is the third No in a row to one kind of
  // suggestion noticed in your work asks "Stop suggesting this kind?" once.
  const [ask, setAsk] = useState<AskStop | null>(null);
  const [killBusy, setKillBusy] = useState(false);
  const [enableBusy, setEnableBusy] = useState(false);
  const [tickBusy, setTickBusy] = useState(false);
  const [briefBusy, setBriefBusy] = useState(false);
  const killBusyRef = useRef(false);
  const enableBusyRef = useRef(false);
  const tickBusyRef = useRef(false);
  const briefBusyRef = useRef(false);

  function flash(ok: string | null, error: string | null = null, detail: string | null = null) {
    setActionOk(ok);
    setActionError(error);
    setActionDetail(detail);
  }

  async function toggleEnabled(enabled: boolean) {
    if (enableBusyRef.current) return;
    enableBusyRef.current = true;
    setEnableBusy(true);
    flash(null);
    try {
      await put("/settings", { values: { autonomy_enabled: enabled } });
      flash(
        enabled
          ? // v1.314.0: the loop re-arms LIVE on this settings write
            // (routes/settings.py → _live_rearm["autonomy"]), so the old
            // "on the next daemon restart" was false as well as jargon.
            'Autonomy is on. It checks in on its own from now on — press "Check now" to have it think once right away.'
          : "Autonomy is off.",
      );
      status.reload();
    } catch (err) {
      flash(null, errText(err));
    } finally {
      enableBusyRef.current = false;
      setEnableBusy(false);
    }
  }

  async function runTick() {
    if (tickBusyRef.current) return;
    tickBusyRef.current = true;
    setTickBusy(true);
    flash(null);
    try {
      const r = await post<{ ran: boolean; reason?: string; proposal_id?: string; deduped?: boolean }>(
        "/autonomy/tick",
      );
      flash(
        r.ran
          ? // The backend sets proposal_id even on a dedupe/backlog-full tick, so
            // only claim a NEW proposal when it wasn't deduped.
            r.proposal_id && !r.deduped
            ? "Checked — a new suggestion is waiting for you below."
            : "Checked — nothing new to suggest right now."
          : `Nothing was checked (${r.reason ?? "unknown reason"}).`,
      );
      status.reload();
      proposals.reload();
    } catch (err) {
      flash(null, errText(err));
    } finally {
      tickBusyRef.current = false;
      setTickBusy(false);
    }
  }

  async function pushBriefing() {
    if (briefBusyRef.current) return;
    briefBusyRef.current = true;
    setBriefBusy(true);
    flash(null);
    try {
      // POST /autonomy/briefing re-summarises AND pushes to the configured
      // comm channel(s); `pushed` carries the per-channel send results.
      const r = await post<Briefing>("/autonomy/briefing");
      const pushed =
        r.pushed && typeof r.pushed === "object"
          ? (r.pushed as BriefingPushResults)
          : null;
      const entries = pushed ? Object.entries(pushed) : [];
      const failed = entries.filter(([, v]) => !v?.ok);
      if (entries.length === 0) {
        flash(
          null,
          "Briefing was summarised, but no destination is set up — nothing was sent. Add one (Slack, Telegram, Discord…) on the Notifications page first.",
        );
      } else if (failed.length === 0) {
        // v1.314.0 (review fix): Notifier._targets falls back to EVERY
        // channel, which includes the built-in test log ("mock") — a
        // destination that delivers nothing. So a person reads friendly
        // names, the raw names stay in the note's title (a record of where
        // it went), and a send that reached ONLY the test log says so
        // instead of implying a delivery.
        const real = entries.filter(([name]) => name !== TEST_LOG);
        const toTestLog = real.length < entries.length;
        flash(
          real.length === 0
            ? `Briefing written to the ${TEST_LOG_LABEL} — nothing left this app. To get it on your phone or in a chat, add a destination on the Notifications page.`
            : `Briefing sent to ${real.map(([name]) => destDisplay(name)).join(", ")}${
                toTestLog ? ` (and copied to the ${TEST_LOG_LABEL})` : ""
              }.`,
          null,
          `Destinations: ${entries.map(([name]) => name).join(", ")}`,
        );
      } else {
        const okCount = entries.length - failed.length;
        flash(
          null,
          `Briefing push failed on ${failed
            .map(([name, v]) => `${destDisplay(name)} (${v?.detail || "unknown error"})`)
            .join(", ")}${okCount ? ` — ${okCount} other destination${okCount === 1 ? "" : "s"} succeeded` : ""}.`,
          `Destinations: ${entries.map(([name]) => name).join(", ")}`,
        );
      }
      briefing.reload(); // the POST re-summarised — keep the card in sync
    } catch (err) {
      flash(null, errText(err));
    } finally {
      briefBusyRef.current = false;
      setBriefBusy(false);
    }
  }

  async function toggleKill(enabled: boolean) {
    if (killBusyRef.current) return;
    killBusyRef.current = true;
    setKillBusy(true);
    flash(null);
    try {
      const r = await post<{ kill_switch?: boolean; stopped?: number; other_computers?: unknown }>(
        "/autonomy/kill",
        { enabled },
      );
      // v1.351.0 (readiness audit G13): the switch really stops self-started
      // work now — say what it stopped, in the daemon's own count.
      // H-33 review 4: only the computers asked are counted as asked.
      const { asked, someLeft } = askedOf(otherComputerStops(r?.other_computers));
      flash(enabled ? killEngagedWords(r?.stopped, asked, someLeft) : EMERGENCY_STOP_OFF_WORDS);
      // v1.446.0 (review item 23): the app-wide strip follows the press at once.
      noteEmergencyStop(typeof r?.kill_switch === "boolean" ? r.kill_switch : enabled, r?.other_computers);
      status.reload();
    } catch (err) {
      flash(null, errText(err));
    } finally {
      killBusyRef.current = false;
      setKillBusy(false);
    }
  }

  const [proposalBusy, setProposalBusy] = useState<Set<string>>(() => new Set());
  const proposalBusyRef = useRef<Set<string>>(new Set());
  const [simpleGoalBusy, setSimpleGoalBusy] = useState<Set<string>>(() => new Set());
  const simpleGoalBusyRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function patchGoal(id: string, body: Record<string, unknown>) {
    if (simpleGoalBusyRef.current.has(id)) return;
    simpleGoalBusyRef.current.add(id);
    setSimpleGoalBusy(new Set(simpleGoalBusyRef.current));
    flash(null);
    try {
      await api(`/autonomy/goals/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      if (!mountedRef.current) return;
      goals.reload();
      status.reload();
    } catch (err) {
      if (mountedRef.current) flash(null, errText(err));
    } finally {
      simpleGoalBusyRef.current.delete(id);
      if (mountedRef.current) setSimpleGoalBusy(new Set(simpleGoalBusyRef.current));
    }
  }

  async function approve(p: Proposal) {
    if (proposalBusyRef.current.has(p.id)) return;
    proposalBusyRef.current.add(p.id);
    setProposalBusy(new Set(proposalBusyRef.current));
    flash(null);
    try {
      const answer = await post<unknown>(`/proposals/${encodeURIComponent(p.id)}/approve`);
      if (!mountedRef.current) return;
      flash(`Approved "${p.title}".`);
      proposals.reload();
      status.reload();
      // Next leaps 03-a: a suggestion from your record whose Yes starts
      // nothing opens a new chat in its folder.
      const door = noticeDoor(answer);
      if (door) doorNav.go(door);
    } catch (err) {
      if (mountedRef.current) flash(null, errText(err));
    } finally {
      proposalBusyRef.current.delete(p.id);
      if (mountedRef.current) setProposalBusy(new Set(proposalBusyRef.current));
    }
  }

  async function reject(p: Proposal) {
    if (proposalBusyRef.current.has(p.id)) return;
    proposalBusyRef.current.add(p.id);
    setProposalBusy(new Set(proposalBusyRef.current));
    flash(null);
    try {
      const answer = await post<unknown>(`/proposals/${encodeURIComponent(p.id)}/reject`);
      if (!mountedRef.current) return;
      flash(`Rejected "${p.title}".`);
      // Asked once per run of Nos: another answer never takes it away unseen.
      const asked = askStopOf(answer);
      if (asked) setAsk(asked);
      proposals.reload();
      status.reload();
    } catch (err) {
      if (mountedRef.current) flash(null, errText(err));
    } finally {
      proposalBusyRef.current.delete(p.id);
      if (mountedRef.current) setProposalBusy(new Set(proposalBusyRef.current));
    }
  }

  const killed = !!s?.kill_switch;
  // v1.446.0 (review item 23): the page's own 10 s read also keeps the
  // app-wide strip's store true (no second poll).
  const knownKill = typeof s?.kill_switch === "boolean" ? s.kill_switch : null;
  // H-33: what each paired computer said to the stop Emergency stop sent it.
  const others = otherComputerStops(s?.other_computers);
  const othersKey = JSON.stringify(others);
  useEffect(() => {
    if (knownKill !== null) noteEmergencyStop(knownKill, JSON.parse(othersKey));
  }, [knownKill, othersKey]);
  /** v1.316.0: the Kill switch rests neutral only when autonomy is off AND
   *  nothing is pending — the moment either changes it is red again. */
  const killQuiet = !s?.enabled && !(s?.pending_proposals ?? 0);
  const goalList = goals.data?.goals ?? [];
  // Exact goal texts already on the books — lets starter recipes render as
  // "Added ✓" across visits so clicks stay idempotent. (`?? ""` kept from the
  // v1.208.0 transition: a contract-shaped record — `name`/`contract_text`,
  // no `text` — must degrade, never crash this card, even if one is ever
  // misrouted onto /autonomy/goals.)
  const goalTexts = new Set(goalList.map((g) => (g.text ?? "").trim()));
  const pending = (proposals.data?.proposals ?? []).filter(
    (p) => p.status === "pending",
  );

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Autonomy"
          subtitle="Goals Jarvis works toward on its own, and the switch that stops it all."
          actions={
            <div className="flex flex-wrap items-center gap-2">
              {/* Master enable (off by default) — writes autonomy_enabled via /settings. */}
              <Button
                variant={s?.enabled ? "soft" : "secondary"}
                aria-pressed={!!s?.enabled}
                onClick={() => toggleEnabled(!s?.enabled)}
                disabled={enableBusy || !s}
                title={s?.enabled ? "Disable autonomy" : "Enable autonomy (off by default)"}
              >
                {enableBusy ? (
                  <LoaderInline label="Saving…" />
                ) : (
                  <>
                    <Power size={15} /> {s?.enabled ? "Autonomy on" : "Enable autonomy"}
                  </>
                )}
              </Button>
              {/* Deliberate once right now (works even before the background
                  loop arms). v1.314.0: "Check now" (was "Run a tick") — an
                  honest verb: it may also conclude there is nothing to do. */}
              <Button
                variant="soft"
                onClick={runTick}
                disabled={tickBusy || !s}
                title="Think once right now: look at your goals and suggest a next step if one is worth it"
              >
                {tickBusy ? <LoaderInline label="Thinking…" /> : <><Activity size={15} /> Check now</>}
              </Button>
              <Button
                // v1.450.0 (Wave D, item 37): the shared Button. Engaged it
                // is a plain press; while autonomy is off and nothing waits
                // it rests neutral and turns red on hover (v1.316.0); else
                // it is the danger press.
                variant={killed || killQuiet ? "secondary" : "danger"}
                onClick={() => toggleKill(!killed)}
                disabled={killBusy || !s}
                className={
                  killed
                    ? ""
                    : killQuiet
                      ? "hover:border-tone-danger/40 hover:text-tone-danger"
                      : "border-tone-danger/40 text-tone-danger"
                }
                title={
                  killed
                    ? "Turn Emergency stop off: schedules, goals and rules start on their own again"
                    : "Stop everything that starts on its own: schedules, goals, rules, phone tasks and autonomy"
                }
              >
                {/* v1.446.0 (review item 23): ONE name, "Emergency stop" —
                    the words every refusal, Settings and the strip use. */}
                {killBusy ? (
                  <LoaderInline label={killed ? "Turning off…" : "Stopping…"} />
                ) : killed ? (
                  <>
                    <ShieldCheck size={15} /> Turn off Emergency stop
                  </>
                ) : (
                  <>
                    <ShieldAlert size={15} /> Emergency stop
                  </>
                )}
              </Button>
            </div>
          }
        />
      </Reveal>

      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}
      {status.error && !offline && (
        <Reveal>
          <LoadFailedLine
            thing="Autonomy"
            error={status.error}
            onRetry={status.reload}
            testId="autonomy-status-failed"
          />
        </Reveal>
      )}

      {/* Kill-switch banner: loud, unmissable when engaged. */}
      {killed && (
        <Reveal>
          <div className="flex items-start gap-3 rounded-2xl border border-rose-500/30 bg-rose-500/[0.08] px-4 py-3.5">
            <ShieldAlert size={18} className="mt-0.5 shrink-0 text-rose-300" />
            <div className="text-sm text-rose-100/90">
              <div className="font-semibold text-rose-200">
                Emergency stop is on — nothing starts on its own.
              </div>
              <div className="mt-1 text-rose-100/60" data-testid="kill-switch-scope">
                Schedules, goals, rules, phone tasks and autonomy will not start on
                this computer, and what they had running here was stopped. Chat and
                work you start still run. Turn it off above to resume.
              </div>
              {others.length > 0 && (
                // H-33: coding work this computer sent to your other
                // computers, one line each, in the daemon's words (asking,
                // stopped, or that it may still be running there and how to
                // stop it there). Never "stopped" without that computer's answer.
                <div className="mt-2 text-rose-100/70" data-testid="kill-switch-others">
                  <div className="font-medium text-rose-200/90">
                    Coding work this computer sent to your other computers:
                  </div>
                  <ul className="mt-1 space-y-1">
                    {others.map((o, i) => (
                      <li key={`${o.computer}-${i}`} data-testid="kill-switch-other" data-state={o.state}
                        className="break-words">
                        {o.words}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </div>
        </Reveal>
      )}

      {(actionOk || actionError) && (
        <Reveal>
          <div title={actionDetail ?? undefined}>
            {actionOk ? (
              <SuccessNote>{actionOk}</SuccessNote>
            ) : (
              <ErrorNote>{actionError}</ErrorNote>
            )}
          </div>
        </Reveal>
      )}

      {/* Status tiles — v1.316.0 (UX wave 4): FIRST, so whether autonomy is
          on is the first thing the page says (it used to be the third block,
          under Goals and Standing grants). */}
      <Reveal>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Stat
            label="Autonomy"
            value={s ? (s.enabled ? "Enabled" : "Disabled") : "—"}
            sub={
              s
                ? `${LEVEL_LABEL[s.level] ?? s.level}${s.dry_run ? " · test run" : ""}`
                : "loading…"
            }
            icon={<Activity size={16} />}
            accent={!!s?.enabled}
          />
          <Stat
            label="Actions (24h)"
            value={s ? `${count(s.used_actions_24h)} / ${count(s.max_actions_per_day)}` : "—"}
            sub="Self-initiated action limit"
            icon={<Hash size={16} />}
          />
          <Stat
            label="Tokens (24h)"
            value={s ? `${count(s.used_tokens_24h)} / ${count(s.max_tokens_per_day)}` : "—"}
            sub="Self-initiated token limit"
            icon={<Coins size={16} />}
          />
          <Stat
            label="Pending"
            value={s ? count(s.pending_proposals) : "—"}
            sub={`${s ? count(s.active_goals) : "—"} active goal${s?.active_goals === 1 ? "" : "s"}`}
            icon={<Inbox size={16} />}
            accent={!!s && s.pending_proposals > 0}
          />
        </div>
      </Reveal>

      {/* v1.402.0 (the autonomy metrics): how hands-off Jarvis is — the
          three numbers in plain words. Renders nothing on an older daemon. */}
      <Reveal>
        <HandsOffCard />
      </Reveal>

      {/* v1.316.0 (UX wave 4): what waits on you sits right under the on/off
          state — Proposals beside the morning briefing (PageGrid, 2 columns at
          lg; one column on a phone). */}
      <PageGrid cols={2}>
        {/* Suggestions queue */}
        <Reveal>
          <Card
            title={`Suggestions${pending.length ? ` · ${pending.length}` : ""}`}
            icon={<Inbox size={15} />}
            right={
              <Link
                href="/improvements"
                data-testid="autonomy-improvements-link"
                className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 py-1 text-xs font-medium text-zinc-300 transition-colors hover:border-white/20 hover:text-zinc-100"
              >
                <span>Improvements</span>
                {pending.length > 0 && (
                  <span
                    data-testid="autonomy-improvements-count"
                    className="rounded-full bg-accent/20 px-1.5 py-0.5 text-[10px] font-semibold text-accent-soft"
                  >
                    {pending.length}
                  </span>
                )}
              </Link>
            }
          >
            {/* 03-d: the question shows where its Reject was pressed, and
                takes the focus (components/improvements/AskStopLine). */}
            {ask ? (
              <div className="mb-2.5" data-testid="autonomy-ask-stop-spot">
                <AskStopLine key={ask.kind} ask={ask} onDone={(words) => flash(words)} onKeep={() => setAsk(null)} />
              </div>
            ) : null}
            {proposals.loading && !proposals.data ? (
              <SkeletonRows rows={3} />
            ) : proposals.error && proposals.error.status !== 0 ? (
              <LoadFailedLine
                thing="Suggestions"
                error={proposals.error}
                onRetry={proposals.reload}
                testId="autonomy-proposals-failed"
              />
            ) : pending.length === 0 ? (
              <Empty icon={<CircleCheck size={24} />}>
                Nothing awaiting your call. Suggestions Iron Jarvis wants to act on
                will queue here for approval (they also wait in Improvements).
              </Empty>
            ) : (
              <div className="space-y-2.5">
                {pending.map((p) => (
                  <div
                    key={p.id}
                    className="rounded-xl border border-white/[0.06] bg-white/[0.015] px-4 py-3"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium text-zinc-100">{p.title}</span>
                          <Badge value={p.risk} tone={statusTone(p.risk)} />
                          {proposalSourceWords(p.source) && (
                            <span className="text-[11px] text-zinc-600">
                              {proposalSourceWords(p.source)}
                            </span>
                          )}
                        </div>
                        {p.rationale && (
                          <p className="mt-1.5 line-clamp-3 text-sm text-zinc-400">
                            {p.rationale}
                          </p>
                        )}
                        <div className="mt-1.5 text-[11px] text-zinc-600">
                          {timeAgo(p.created_at)}
                          {p.tokens ? ` · ~${count(p.tokens)} tokens` : ""}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        <Button
                          variant="soft"
                          size="sm"
                          disabled={proposalBusy.has(p.id)}
                          onClick={() => approve(p)}
                          title="Approve and run this suggestion"
                        >
                          <CircleCheck size={13} /> Approve
                        </Button>
                        <ConfirmButton
                          disabled={proposalBusy.has(p.id)}
                          onConfirm={() => reject(p)}
                          label="Reject"
                          title={`Reject "${p.title}"`}
                        />
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </Reveal>

        {/* Morning briefing */}
        <Reveal>
          <Card
            title="Morning briefing"
            icon={<Sun size={15} />}
            right={
              <Button
                variant="soft"
                size="sm"
                onClick={pushBriefing}
                disabled={briefBusy}
                title="Summarise now and send it to your notification destinations"
              >
                {briefBusy ? (
                  <LoaderInline label="Sending…" />
                ) : (
                  <>
                    <Send size={13} /> Send briefing
                  </>
                )}
              </Button>
            }
          >
            {briefing.loading && !briefing.data ? (
              <SkeletonRows rows={3} />
            ) : briefing.error && briefing.error.status !== 0 ? (
              <LoadFailedLine
                thing="The briefing"
                error={briefing.error}
                onRetry={briefing.reload}
                testId="autonomy-briefing-failed"
              />
            ) : briefing.data ? (
              // v1.314.0: the briefing is a note, so it reads like one — the ONE
              // markdown renderer (components/Markdown.tsx), not a monospace
              // <pre>. The backend text is unchanged (test_motivation.py).
              <div className="text-sm leading-relaxed text-zinc-300">
                <Markdown content={briefing.data.text} />
              </div>
            ) : (
              <Empty icon={<Sun size={24} />}>No briefing available yet.</Empty>
            )}
          </Card>
        </Reveal>
      </PageGrid>

      {/* Phase 4B (v1.793.0): ONE calm unified Goals section backing both
          contract/chat goals (/goals) and check-in goals (/autonomy/goals),
          followed immediately by New goal and Starter goals. */}
      <Reveal>
        <GoalsSection
          simpleGoals={goalList}
          simpleLoading={goals.loading && !goals.data}
          simpleError={goals.error}
          onReloadSimple={goals.reload}
          onPatchSimple={patchGoal}
          simpleBusyIds={simpleGoalBusy}
        />
      </Reveal>

      {/* New goal */}
      <Reveal>
        <NewGoalCard
          onCreated={() => {
            goals.reload();
            status.reload();
          }}
          onError={(m) => flash(null, m)}
        />
      </Reveal>

      {/* Starter goals — one-click, suggest-only seeds for a fresh install */}
      <Reveal>
        <StarterGoalsCard
          existingTexts={goalTexts}
          onCreated={() => {
            goals.reload();
            status.reload();
          }}
          onError={(m) => flash(null, m)}
        />
      </Reveal>

      {/* Standing grants (v1.299.0) — every "Always allow exactly this",
          revocable, with a direct link to Settings › Standing grants. */}
      <Reveal>
        <div className="space-y-2">
          <StandingGrants />
          <div className="flex justify-end">
            <Link
              href="/settings?section=permissions-grants"
              data-testid="autonomy-grants-settings-link"
              className="text-xs text-zinc-400 transition-colors hover:text-accent-soft hover:underline"
            >
              Manage all standing grants in Settings › Standing grants →
            </Link>
          </div>
        </div>
      </Reveal>
    </PageShell>
  );
}

/* -------------------------------------------------------------------------- */
/*  Goals (v1.208.0) — contract goals with budgets, breakers and controls      */
/* -------------------------------------------------------------------------- */

/** State chip: active=accent, satisfied=emerald, tripped/failed=rose,
 *  paused/stopped=zinc. Semantic, not branded — same scale the app uses
 *  everywhere else. */
const GOAL_STATE_CHIP: Record<GoalState, string> = {
  active: "border-accent/30 bg-accent/[0.1] text-accent-soft",
  satisfied: "border-emerald-500/30 bg-emerald-500/[0.1] text-emerald-300",
  tripped: "border-rose-500/30 bg-rose-500/[0.1] text-rose-300",
  failed: "border-rose-500/30 bg-rose-500/[0.1] text-rose-300",
  paused: "border-white/10 bg-white/[0.04] text-zinc-400",
  stopped: "border-white/10 bg-white/[0.04] text-zinc-400",
};

function GoalStateChip({ state }: { state: GoalState }) {
  const cls = GOAL_STATE_CHIP[state] ?? GOAL_STATE_CHIP.paused;
  return (
    <span
      data-goal-state={state}
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-medium capitalize ${cls}`}
    >
      {state}
    </span>
  );
}

/** Contract texts longer than this are clipped to two lines with a toggle. */
const CONTRACT_CLIP_AT = 180;

/* --------------------------- Last 24h digest ------------------------------ */

/** One goal's day, per GET /goals/digest (v1.209.0, server-composed).
 *
 * CROSS-SUITE RULE: this is the SERVER's shape, pinned in
 * tests/test_goal_digest_v1209.py (`compose_digest`): results are per-session
 * OBJECTS, asks_held is a LIST of held asks, state_changes are worded
 * transitions — never flat strings or bare counts. The dashboard suite and
 * the digest suite must pin THE SAME contract. */
interface DigestResult {
  session_id?: string;
  files?: string[] | null;
  summary?: string | null;
}

interface DigestAskHeld {
  approval_id?: string;
  tool?: string;
  decision?: string;
  at?: string;
}

interface DigestStateChange {
  to?: string;
  reason?: string | null;
  at?: string;
}

interface DigestGoal {
  id: string;
  name: string;
  ran?: number;
  /** `words` (v1.300.0) is the server's own line: "$1.50 spent", or
   *  "≈$0.42 at list price (Claude subscription)" for subscription work. */
  spent?: { tokens?: number; dollars?: number; wallclock_s?: number; words?: string } | null;
  results?: DigestResult[] | null;
  asks_held?: DigestAskHeld[] | null;
  state_changes?: DigestStateChange[] | null;
}

/** "tripped — 3 failures in 30 minutes", or just "satisfied" when the server
 *  recorded no reason (it sends `reason: ""` on clean transitions). */
function stateChangeWords(c: DigestStateChange): string {
  const to = c.to || "changed";
  const reason = (c.reason ?? "").trim();
  return reason ? `${to} — ${reason}` : to;
}

/**
 * "Last 24h" — the deterministic digest of what the goals actually did,
 * collapsed by default at the top of the Goals section. Server-composed
 * (GET /goals/digest?hours=24); this renders it and adds nothing.
 */
function GoalsDigest() {
  const digest = useApi<{ digest: { goals: DigestGoal[]; since?: string } }>(
    "/goals/digest?hours=24",
  );
  const [open, setOpen] = useState(false);
  const rows = digest.data?.digest?.goals ?? [];

  return (
    <div className="mb-4 rounded-xl border border-white/[0.06] bg-white/[0.015]">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="group flex w-full items-center gap-2 px-4 py-2.5 text-left"
      >
        <ChevronRight
          size={14}
          className={`shrink-0 text-zinc-500 transition-transform duration-300 group-hover:text-accent-soft ${
            open ? "rotate-90" : ""
          }`}
        />
        <span className="text-[12.5px] font-semibold tracking-wide text-zinc-300">
          Last 24h
        </span>
        <span className="ml-auto text-[11px] text-zinc-600">
          what your goals did while you were away
        </span>
      </button>
      {open && (
        <div className="border-t hairline px-4 py-3">
          {digest.loading && !digest.data ? (
            <SkeletonRows rows={2} />
          ) : digest.error && digest.error.status !== 0 ? (
            <LoadFailedLine
              thing="The last 24 hours"
              error={digest.error}
              onRetry={digest.reload}
              testId="autonomy-digest-failed"
            />
          ) : rows.length === 0 ? (
            <p className="text-sm text-zinc-500">Nothing ran in the last 24 hours.</p>
          ) : (
            <div className="space-y-2">
              {rows.map((row) => (
                <div
                  key={row.id}
                  data-testid={`digest-${row.id}`}
                  className="rounded-lg border border-white/[0.05] bg-white/[0.02] px-3 py-2 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
                    <span className="font-medium text-zinc-200">{row.name}</span>
                    <span className="text-zinc-500">ran {row.ran ?? 0}×</span>
                    <span className="text-zinc-500">
                      {typeof row.spent?.words === "string" && row.spent.words
                        ? row.spent.words
                        : `${goalDollars(row.spent?.dollars)} spent`}
                    </span>
                    {Array.isArray(row.asks_held) && row.asks_held.length > 0 && (
                      // Not just a count: WHICH tools waited and how each ask
                      // ended — "2 asks held: shell (timeout), web_fetch (deny)".
                      <span className="text-amber-300/80">
                        {row.asks_held.length} ask
                        {row.asks_held.length === 1 ? "" : "s"} held:{" "}
                        {row.asks_held
                          .map((a) => `${a.tool || "unknown"} (${a.decision || "held"})`)
                          .join(", ")}
                      </span>
                    )}
                    {Array.isArray(row.state_changes) && row.state_changes.length > 0 && (
                      <span className="text-zinc-500">
                        {row.state_changes.map(stateChangeWords).join(", ")}
                      </span>
                    )}
                  </div>
                  {Array.isArray(row.results) && row.results.length > 0 && (
                    <ul className="mt-1 space-y-0.5 text-zinc-400">
                      {row.results.map((r, i) => (
                        // One line per session: the recorded summary (clipped)
                        // plus the ledger's file harvest as a count.
                        <li key={r.session_id ?? i} className="truncate">
                          {r.summary || "(no summary recorded)"}
                          {Array.isArray(r.files) && r.files.length > 0
                            ? ` · ${r.files.length} file${r.files.length === 1 ? "" : "s"}`
                            : ""}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/* --------------------------- grant offers --------------------------------- */

// "Not now" survives revisits via localStorage, keyed per goal+tool. Since
// v1.495.0 the key lives in lib/goalOffers (the Improvements page reads it).

type GoalVerb = "run" | "pause" | "resume" | "stop" | "reopen";

/** What a verb POST may answer: `{goal}` from the lifecycle verbs, or the
 *  engine's run result — where an honest refusal is a RESULT at 200
 *  (`{ok:false, refused:true, reason}`), never an HTTP error. */
type GoalVerbResult = {
  goal?: unknown;
  ok?: boolean;
  refused?: boolean;
  reason?: string;
};

/** A grant offer as this section renders it: a per-tool name from
 *  `grant_offers` (v1.209.0, `args_hash` "") or an EXACT row from
 *  `grant_offers_exact` (v1.299.0). The two never mix on the wire. */
type Offer = { tool: string; args_hash: string; label?: string; approved?: number };

function offersOf(g: GoalRecord): Offer[] {
  const bare = (g.grant_offers ?? [])
    .filter((t): t is string => typeof t === "string" && !!t)
    .map((tool) => ({ tool, args_hash: "" }));
  const exact = (g.grant_offers_exact ?? [])
    .filter((o): o is GrantOffer => !!o && typeof o === "object" && typeof o.tool === "string" && !!o.args_hash)
    .map((o) => ({ tool: o.tool, args_hash: o.args_hash, label: o.label, approved: o.approved }));
  return [...bare, ...exact];
}

/** The dismiss/busy key — the hash keeps two exact offers for one tool apart. */
function offerKey(goalId: string, offer: Offer): string {
  return goalOfferKey(goalId, offer.tool, offer.args_hash);
}

type GoalKindFilter = "all" | "autonomous" | "checkin";

function GoalsSection({
  simpleGoals,
  simpleLoading,
  simpleError,
  onReloadSimple,
  onPatchSimple,
  simpleBusyIds,
}: {
  simpleGoals: Goal[];
  simpleLoading: boolean;
  simpleError: ApiError | null;
  onReloadSimple: () => void;
  onPatchSimple: (id: string, patch: { status?: string; autonomy_level?: string }) => Promise<void>;
  simpleBusyIds?: Set<string>;
}) {
  const goals = useLiveGoals();
  const daemonEpoch = useDaemonEpoch();
  const [filter, setFilter] = useState<GoalKindFilter>("all");
  const busyRef = useRef(false);
  const [busy, setBusy] = useState<string | null>(null);
  // Leap 06-b: each goal's rehearsal report on screen (one try that spends
  // nothing of its budget and changes nothing), by goal id. A report still
  // running, or finished and not kept, comes back after a reload.
  const [rehearsals, setRehearsals] = useState<Record<string, RehearsalView>>({});
  useEffect(() => {
    let live = true;
    get<{ rehearsals?: unknown[] }>("/rehearsals?kind=goal")
      .then((r) => {
        if (!live) return;
        const back: Record<string, RehearsalView> = {};
        for (const raw of r.rehearsals ?? []) {
          const v = decodeRehearsal(raw);
          if (v && v.subject.id && !back[v.subject.id]) back[v.subject.id] = v;
        }
        setRehearsals((cur) => ({ ...back, ...cur }));
      })
      .catch(() => {
        /* an older daemon, or none open: nothing to show again */
      });
    return () => {
      live = false;
    };
  }, [daemonEpoch]);
  const [ok, setOk] = useState<string | null>(null);
  const [warn, setWarn] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [askOpen, setAskOpen] = useState<Record<string, boolean>>({});
  // Session-dismissed grant offers, hydrated from localStorage after the list
  // lands (the CollapsibleCard idiom — never read storage during render).
  const [dismissed, setDismissed] = useState<Record<string, boolean>>({});
  // Per-goal ask receipts, fetched LAZILY from GET /goals/{id}: the list
  // route deliberately omits ask_stats (the offer is the list's rendering of
  // the counts), so the table and the "all N asks" wording come from the
  // detail — requested once per goal, when an offer renders or the Ask
  // history expand opens. `undefined` = not loaded (or still loading).
  const [askStats, setAskStats] = useState<
    Record<string, Record<string, GoalAskStats>>
  >({});
  const detailRequestedRef = useRef<Set<string>>(new Set());
  const list = goals.data?.goals ?? [];

  const loadAskStats = useCallback(async (goalId: string) => {
    if (detailRequestedRef.current.has(goalId)) return; // exactly one GET
    detailRequestedRef.current.add(goalId);
    try {
      const r = await get<{ goal: GoalRecord }>(
        `/goals/${encodeURIComponent(goalId)}`,
      );
      setAskStats((prev) => ({ ...prev, [goalId]: r.goal?.ask_stats ?? {} }));
    } catch {
      // Fallback wording ("every ask") stands; allow a later retry.
      detailRequestedRef.current.delete(goalId);
    }
  }, []);

  // An offer row needs the real N for its receipts wording — prefetch the
  // detail for every goal the server made an offer on.
  useEffect(() => {
    for (const g of goals.data?.goals ?? []) {
      if (offersOf(g).length > 0) void loadAskStats(g.id);
    }
  }, [goals.data, loadAskStats]);

  useEffect(() => {
    const map: Record<string, boolean> = {};
    for (const g of goals.data?.goals ?? []) {
      for (const offer of offersOf(g)) {
        const key = offerKey(g.id, offer);
        try {
          if (localStorage.getItem(`${OFFER_DISMISS_PREFIX}${key}`) === "1") {
            map[key] = true;
          }
        } catch {
          /* localStorage unavailable — offers simply reappear */
        }
      }
    }
    setDismissed((prev) => ({ ...map, ...prev }));
  }, [goals.data]);

  function dismissOffer(goalId: string, offer: Offer) {
    const key = offerKey(goalId, offer);
    try {
      localStorage.setItem(`${OFFER_DISMISS_PREFIX}${key}`, "1");
    } catch {
      /* ignore */
    }
    setDismissed((prev) => ({ ...prev, [key]: true }));
  }

  /** Allow = the ONE user-consented write; the server computed the offer,
   *  the user says yes here, nothing is ever granted automatically.
   *  v1.299.0: an EXACT offer goes as `add_exact: [{tool, args_hash, label}]`
   *  — the hash the daemon computed, never widened to the tool's name — and
   *  a per-tool offer keeps today's `add: [tool]`. */
  async function allowGrant(g: GoalRecord, offer: Offer) {
    if (busyRef.current) return;
    busyRef.current = true;
    const tool = offer.tool;
    setBusy(`${g.id}:grant:${offerKey(g.id, offer)}`);
    setOk(null);
    setWarn(null);
    setError(null);
    try {
      const body = offer.args_hash
        ? {
            add_exact: [
              { tool, args_hash: offer.args_hash, ...(offer.label ? { label: offer.label } : {}) },
            ],
          }
        : { add: [tool] };
      await api(`/goals/${encodeURIComponent(g.id)}/grants`, {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      setOk(
        offer.args_hash
          ? `"${tool}" with exactly those arguments is now always allowed on "${g.name}".`
          : `"${tool}" is now always allowed on "${g.name}".`,
      );
      goals.reload();
    } catch (err) {
      setError(errText(err));
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  }

  /** Revoke one of a goal's standing grants — the same POST the Autonomy
   *  card uses; the goal list re-reads (grant.revoked also refreshes it). */
  async function revokeGrant(g: GoalRecord, grant: StandingGrant) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(`${g.id}:revoke:${grant.id}`);
    setOk(null);
    setWarn(null);
    setError(null);
    try {
      await post(`/grants/${encodeURIComponent(grant.id)}/revoke`);
      setOk(`Revoked "${grant.tool}" on "${g.name}" — it asks again from the next call.`);
      goals.reload();
    } catch (err) {
      setError(errText(err));
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  }

  /** Leap 06-b: rehearse one try of the goal; its report shows on its card. */
  async function rehearse(g: GoalRecord) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(`${g.id}:rehearse`);
    setOk(null);
    setWarn(null);
    setError(null);
    try {
      const view = decodeRehearsal(await post<unknown>("/rehearsals", { kind: "goal", id: g.id }));
      if (view) setRehearsals((cur) => ({ ...cur, [g.id]: view }));
    } catch (err) {
      setError(errText(err));
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  }

  async function act(g: GoalRecord, verb: GoalVerb, said: string) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(`${g.id}:${verb}`);
    setOk(null);
    setWarn(null);
    setError(null);
    try {
      const res = await post<GoalVerbResult>(
        `/goals/${encodeURIComponent(g.id)}/${verb}`,
      );
      if (res && res.ok === false) {
        // A 200 with ok:false is the engine saying a truthful NO (refused/
        // unknown). Its reason renders VERBATIM as a warning — a green
        // "running now" over a refusal would be a lie.
        setWarn(`"${g.name}": ${res.reason || "refused, no reason given"}`);
      } else {
        setOk(said);
      }
      goals.reload();
    } catch (err) {
      setError(errText(err));
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  }

  /** v1.439.0: DELETE /goals/{id} — the route chat's goal_delete shares
   *  (`goals/engine.delete_goal`). The answer names what was revoked; a
   *  refusal shows the daemon's own words. */
  async function removeGoal(g: GoalRecord) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(`${g.id}:delete`);
    setOk(null);
    setWarn(null);
    setError(null);
    try {
      const res = await api<{ deleted?: string; revoked_grants?: string[]; list_items?: number }>(
        `/goals/${encodeURIComponent(g.id)}`,
        { method: "DELETE" },
      );
      setOk(goalDeletedWords(g.name, res?.revoked_grants?.length ?? 0, Number(res?.list_items ?? 0) || 0));
      goals.reload();
    } catch (err) {
      setError(errText(err));
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  }

  const totalCount = list.length + simpleGoals.length;
  const showAutonomous = filter === "all" || filter === "autonomous";
  const showCheckin = filter === "all" || filter === "checkin";
  const anyLoading = (goals.loading && !goals.data) || simpleLoading;

  return (
    <Card
      title={`Goals${totalCount ? ` · ${totalCount}` : ""}`}
      icon={<Flag size={15} />}
      right={
        <div
          role="tablist"
          aria-label="Filter goals"
          data-testid="goals-kind-filter"
          className="inline-flex items-center rounded-lg border border-white/[0.08] bg-white/[0.03] p-0.5 text-xs"
        >
          {(
            [
              ["all", "All"],
              ["autonomous", "Autonomous"],
              ["checkin", "Check-in"],
            ] as const
          ).map(([key, label]) => (
            <Button
              key={key}
              variant={filter === key ? "soft" : "secondary"}
              size="sm"
              role="tab"
              id={`goals-filter-tab-${key}`}
              aria-selected={filter === key}
              aria-controls={`goals-filter-panel-${key}`}
              tabIndex={filter === key ? 0 : -1}
              data-testid={`goals-filter-${key}`}
              onClick={() => setFilter(key)}
              onKeyDown={(e) =>
                onTabListKeyDown(e, ["all", "autonomous", "checkin"] as const, filter, setFilter)
              }
              className={`!min-h-0 !rounded-md !border-0 !px-2 !py-0.5 text-xs ${
                filter === key
                  ? ""
                  : "!bg-transparent text-zinc-400 hover:text-zinc-200"
              }`}
            >
              {label}
            </Button>
          ))}
        </div>
      }
    >
      <div
        id={`goals-filter-panel-${filter}`}
        role="tabpanel"
        aria-labelledby={`goals-filter-tab-${filter}`}
        data-testid="autonomy-unified-goals"
        className="space-y-3"
      >
        <GoalsDigest />
        {(ok || warn || error) && (
          <div>
            {ok ? (
              <SuccessNote>{ok}</SuccessNote>
            ) : warn ? (
              <div
                data-testid="goal-refusal"
                className="rounded-xl border border-amber-500/30 bg-amber-500/[0.08] px-3.5 py-2.5 text-sm text-amber-200"
              >
                {warn}
              </div>
            ) : (
              <ErrorNote>{error}</ErrorNote>
            )}
          </div>
        )}
        {goals.error && goals.error.status !== 0 && (
          <LoadFailedLine
            thing="Goals from Chat"
            error={goals.error}
            onRetry={goals.reload}
            testId="autonomy-chat-goals-failed"
          />
        )}
        {simpleError && simpleError.status !== 0 && (
          <LoadFailedLine
            thing="Simple goals"
            error={simpleError}
            onRetry={onReloadSimple}
            testId="autonomy-goals-failed"
          />
        )}
        {anyLoading && totalCount === 0 ? (
          <SkeletonRows rows={3} />
        ) : (
          <div className="space-y-2.5">
            {showAutonomous &&
              list.map((g) => {
            const contract = g.contract_text ?? "";
            const long = contract.length > CONTRACT_CLIP_AT;
            const open = !!expanded[g.id];
            const reason = tripReason(g);
            const isBusy = (verb: GoalVerb) => busy === `${g.id}:${verb}`;
            // ONLY the server's offers, minus this session's "Not now"s.
            // Never derived from ask_stats client-side: the server already
            // excluded deny-floor tools and existing grants, and a second
            // copy of that rule here is how one of them rots.
            const offers = offersOf(g).filter((o) => !dismissed[offerKey(g.id, o)]);
            const standing = (g.standing_grants ?? []).filter(
              (s) => s && typeof s.id === "string" && !s.revoked_at,
            );
            // Receipts live on the DETAIL route only; undefined means the
            // lazy GET /goals/{id} has not answered (yet).
            const stats = askStats[g.id];
            const asksShown = !!askOpen[g.id];
            return (
              <div
                key={g.id}
                data-testid={`goal-card-${g.id}`}
                className="rounded-xl border border-white/[0.06] bg-white/[0.015] px-4 py-3"
              >
                <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-zinc-100">{g.name}</span>
                      <GoalStateChip state={g.state} />
                      {/* Leap 08-a (review, G8): the checker sentence below says
                          who decides it is done; the old chip stays only where
                          it is the one saying it (an older daemon with no
                          sentence) or the loud judge-only label (G2). */}
                      {verifierWords(g.verifier) && (!g.checker_words || !!g.verifier?.judged_note) && (
                        <span
                          data-testid={`verifier-${g.id}`}
                          className="text-[11px] text-zinc-600"
                        >
                          {verifierWords(g.verifier)}
                        </span>
                      )}
                    </div>
                    {/* Leap 06-c: made in chat, it waits to be kept. */}
                    <RehearseFirstLine kind="goal" id={g.id} raw={g.rehearse} onChanged={goals.reload} />
                    {contract && (
                      <p
                        className={`mt-1.5 whitespace-pre-wrap text-sm text-zinc-400 ${
                          open ? "" : "line-clamp-2"
                        }`}
                      >
                        {contract}
                      </p>
                    )}
                    {long && (
                      <button
                        type="button"
                        aria-expanded={open}
                        onClick={() =>
                          setExpanded((prev) => ({ ...prev, [g.id]: !open }))
                        }
                        className="mt-1 text-[11px] font-medium text-accent-soft transition-colors hover:text-accent"
                      >
                        {open ? "Show less" : "Show the full contract"}
                      </button>
                    )}
                    <div className="mt-1.5 text-[11px] text-zinc-600">
                      {spentVsBudget(g)} · {scheduleWords(g.schedule)} ·{" "}
                      {g.last_run_at ? `last ran ${timeAgo(g.last_run_at)}` : "never run"}
                    </div>
                    {/* Leap 08-a: who works on it, what done means, who decides
                        it is done, and the checker's part of the spend (it is
                        counted against the budget). Each wraps at 390 px. */}
                    <dl
                      data-testid={`goal-lines-${g.id}`}
                      className="mt-1.5 space-y-0.5 break-words text-[11px] text-zinc-500"
                    >
                      <div>
                        <dt className="inline text-zinc-600">Who works on it: </dt>
                        <dd className="inline">{whoWorksOnIt(g)}</dd>
                      </div>
                      {g.done_when ? (
                        <div>
                          <dt className="inline text-zinc-600">Done when: </dt>
                          <dd className="inline">{g.done_when}</dd>
                        </div>
                      ) : null}
                      {g.checker_words ? <div data-testid={`goal-checker-${g.id}`}>{g.checker_words}</div> : null}
                      {checkerCost(g) ? <div data-testid={`goal-checker-cost-${g.id}`}>{checkerCost(g)}</div> : null}
                      {/* Leap 08-b: its list, kept from one try to the next. */}
                      <GoalListLine goal={g} />
                      {/* Leap 08-c: what wakes it, and when it tells you. */}
                      <GoalWakeLine goalId={g.id} wake={g.wake} reports={!!g.reports_to} onChanged={goals.reload} />
                    </dl>
                    {budgetPause(g) ? (
                      <GoalBudgetAdd goal={g} onChanged={goals.reload} />
                    ) : null}
                    {/* Idea 39 (39-a): set up in a chat, each try reports there. */}
                    <ReportsTo kind="goal" id={g.id} to={g.reports_to} onChanged={goals.reload} />
                    {/* Next leaps 07-c: its tries use the Jarvis browser with
                        nobody there; Turn off, with Undo. */}
                    <JarvisBrowserUse kind="goal" id={g.id} browser={g.browser} onChanged={goals.reload} />
                    {g.state === "tripped" && (
                      // The breaker reason VERBATIM — approving a resume you
                      // cannot read is not a decision.
                      <div className="mt-2 rounded-lg border border-rose-500/30 bg-rose-500/[0.08] px-3 py-2 text-xs text-rose-200">
                        <span className="font-semibold">Breaker tripped:</span>{" "}
                        <span data-testid={`trip-reason-${g.id}`}>
                          {reason || "no reason recorded"}
                        </span>
                        <span className="text-rose-200/60"> — Resume clears it.</span>
                      </div>
                    )}
                    {/* The server attaches judged_note exactly when the judge
                        was the only gate (kind "judged", or "adversarial"
                        with zero checks) on a satisfied goal — render it
                        whenever it is present, kind-agnostic. */}
                    {g.state === "satisfied" && g.verifier?.judged_note && (
                        // A model's judgement is shown AS a judgement — the
                        // note verbatim, labelled for what it is.
                        <div className="mt-2 rounded-lg border border-emerald-500/25 bg-emerald-500/[0.06] px-3 py-2 text-xs text-emerald-200/90">
                          <span className="font-semibold">Judge&apos;s note:</span>{" "}
                          <span data-testid={`judged-note-${g.id}`}>
                            {g.verifier.judged_note}
                          </span>
                          <span className="text-emerald-200/50">
                            {" "}
                            — a model&apos;s judgement, not a deterministic check.
                          </span>
                        </div>
                      )}
                    {offers.map((offer) => {
                      const tool = offer.tool;
                      const exact = !!offer.args_hash;
                      // Real N: an exact offer carries its own receipts; a
                      // per-tool one reads the detail's — "every ask" only
                      // while the detail is loading or failed.
                      const approved = offer.approved ?? stats?.[tool]?.approved;
                      return (
                        // The receipts wording is the point: the offer names
                        // what already happened, and NOTHING is granted
                        // without the click. An EXACT offer (v1.299.0) names
                        // the arguments too and grants only those.
                        <div
                          key={offerKey(g.id, offer)}
                          data-testid={
                            exact
                              ? `grant-offer-${g.id}-${tool}-${offer.args_hash.slice(0, 8)}`
                              : `grant-offer-${g.id}-${tool}`
                          }
                          data-exact={exact ? "1" : undefined}
                          className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-accent/20 bg-accent/[0.05] px-3 py-2 text-xs text-zinc-300"
                        >
                          <span>
                            You approved{" "}
                            {approved != null ? `all ${approved} asks` : "every ask"} for{" "}
                            <span className="font-mono text-zinc-100">{tool}</span>
                            {exact ? (
                              <>
                                {" "}
                                with exactly{" "}
                                <span className="font-mono text-zinc-100">
                                  {offer.label || "these arguments"}
                                </span>{" "}
                                on this goal — always allow exactly this here?
                              </>
                            ) : (
                              <> on this goal — always allow it here?</>
                            )}
                          </span>
                          <span className="flex shrink-0 items-center gap-1.5">
                            <Button
                              variant="soft"
                              size="sm"
                              disabled={busy !== null}
                              onClick={() => allowGrant(g, offer)}
                              title={
                                exact
                                  ? `Grant "${tool}" with exactly these arguments on "${g.name}" for 30 days`
                                  : `Grant "${tool}" on "${g.name}" from now on`
                              }
                            >
                              {busy === `${g.id}:grant:${offerKey(g.id, offer)}` ? (
                                <LoaderInline label="Allowing…" />
                              ) : exact ? (
                                "Allow exactly this"
                              ) : (
                                "Allow"
                              )}
                            </Button>
                            <Button
                              size="sm"
                              onClick={() => dismissOffer(g.id, offer)}
                              title="Keep asking each time (hides this offer here)"
                            >
                              Not now
                            </Button>
                          </span>
                        </div>
                      );
                    })}
                    {standing.length > 0 && (
                      // v1.299.0: what this goal may already do without
                      // asking — each row revocable here, two presses.
                      <ul
                        data-testid={`goal-grants-${g.id}`}
                        className="mt-2 space-y-1.5"
                        aria-label={`Standing grants on ${g.name}`}
                      >
                        {standing.map((sg) => (
                          <GrantRow
                            key={sg.id}
                            grant={sg}
                            showScope={false}
                            busy={busy === `${g.id}:revoke:${sg.id}`}
                            onRevoke={(row) => revokeGrant(g, row)}
                          />
                        ))}
                      </ul>
                    )}
                    <div className="mt-2">
                      <button
                        type="button"
                        aria-expanded={asksShown}
                        onClick={() => {
                          const opening = !asksShown;
                          setAskOpen((prev) => ({ ...prev, [g.id]: opening }));
                          if (opening) void loadAskStats(g.id);
                        }}
                        className="text-[11px] font-medium text-zinc-500 transition-colors hover:text-zinc-300"
                      >
                        {asksShown ? "Hide ask history" : "Ask history"}
                      </button>
                      {asksShown &&
                        (stats === undefined ? (
                          <div className="mt-1.5 text-[11px] text-zinc-600">
                            loading receipts…
                          </div>
                        ) : Object.keys(stats).length === 0 ? (
                          <div className="mt-1.5 text-[11px] text-zinc-600">
                            No asks on this goal yet.
                          </div>
                        ) : (
                          <div className="mt-1.5 overflow-x-auto">
                            <table
                              data-testid={`ask-history-${g.id}`}
                              className="text-left text-[11px] text-zinc-400"
                            >
                              <thead>
                                <tr className="text-zinc-600">
                                  <th className="pr-4 font-medium">tool</th>
                                  <th className="pr-4 font-medium">asked</th>
                                  <th className="pr-4 font-medium">approved</th>
                                  <th className="pr-4 font-medium">denied</th>
                                  <th className="font-medium">timed out</th>
                                </tr>
                              </thead>
                              <tbody>
                                {Object.keys(stats).map((t) => (
                                  <tr key={t}>
                                    <td className="pr-4 font-mono text-zinc-300">{t}</td>
                                    <td className="pr-4 tabular-nums">{stats[t]?.asked ?? 0}</td>
                                    <td className="pr-4 tabular-nums">{stats[t]?.approved ?? 0}</td>
                                    <td className="pr-4 tabular-nums">{stats[t]?.denied ?? 0}</td>
                                    <td className="tabular-nums">{stats[t]?.timed_out ?? 0}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        ))}
                    </div>
                  </div>
                  {/* Controls per state, mirroring the store's transition
                      table so no button is a dead 409: run_iteration refuses
                      every non-active state, and satisfied/failed/stopped are
                      terminal except through the explicit /reopen door. */}
                  <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                    {/* Leap 08-a (review): a goal only you can finish has a
                        real Mark done (with its Undo); one Jarvis checks
                        never shows it. */}
                    <GoalMarkDone goal={g} onChanged={goals.reload} />
                    {g.state === "active" && (
                      <Button
                        variant="soft"
                        size="sm"
                        disabled={busy !== null}
                        onClick={() => act(g, "run", `"${g.name}" is running now.`)}
                        title={`Run "${g.name}" now, ahead of its schedule`}
                      >
                        {isBusy("run") ? (
                          <LoaderInline label="Starting…" />
                        ) : (
                          <>
                            <Play size={13} /> Run now
                          </>
                        )}
                      </Button>
                    )}
                    {/* Leap 06-b: one try as a rehearsal (nothing changed,
                        nothing of its budget spent). A paused goal too: a
                        goal that is not live yet is what it is for. */}
                    {(g.state === "active" || g.state === "paused") && (
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={busy !== null}
                        onClick={() => void rehearse(g)}
                        data-testid={`goal-rehearse-${g.id}`}
                        title={`Rehearse a try of "${g.name}": see what it would do, with nothing changed`}
                      >
                        {busy === `${g.id}:rehearse` ? (
                          <LoaderInline label="Starting…" />
                        ) : (
                          <>
                            <FlaskConical size={13} /> Rehearse
                          </>
                        )}
                      </Button>
                    )}
                    {(g.state === "satisfied" || g.state === "failed" || g.state === "stopped") && (
                      <Button
                        variant="soft"
                        size="sm"
                        disabled={busy !== null}
                        onClick={() =>
                          act(g, "reopen", `"${g.name}" reopened — it is active again.`)
                        }
                        title={`Reopen "${g.name}" — back to active, then Run now works`}
                      >
                        {isBusy("reopen") ? (
                          <LoaderInline label="Reopening…" />
                        ) : (
                          <>
                            <RotateCcw size={13} /> Reopen
                          </>
                        )}
                      </Button>
                    )}
                    {g.state === "active" && (
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={busy !== null}
                        onClick={() => act(g, "pause", `"${g.name}" paused.`)}
                        title={`Pause "${g.name}" — no iterations until you resume`}
                      >
                        {isBusy("pause") ? (
                          <LoaderInline label="Pausing…" />
                        ) : (
                          <>
                            <Pause size={13} /> Pause
                          </>
                        )}
                      </Button>
                    )}
                    {/* Leap 08-a (review, G4): a goal paused AT ITS BUDGET has
                        one answer, Add budget (above); Resume without more
                        budget would only pause it again at its next try. */}
                    {(g.state === "tripped" || (g.state === "paused" && !budgetPause(g))) && (
                      <Button
                        variant="soft"
                        size="sm"
                        disabled={busy !== null}
                        onClick={() => act(g, "resume", `"${g.name}" resumed.`)}
                        title={
                          g.state === "tripped"
                            ? `Clear the breaker and resume "${g.name}"`
                            : `Resume "${g.name}"`
                        }
                      >
                        {isBusy("resume") ? (
                          <LoaderInline label="Resuming…" />
                        ) : (
                          <>
                            <Play size={13} /> Resume
                          </>
                        )}
                      </Button>
                    )}
                    {/* Stop only where the transition table allows it —
                        active/paused/tripped. On the terminal states it would
                        be a guaranteed 409, and a button that always errors
                        is worse than no button. */}
                    {(g.state === "active" || g.state === "paused" || g.state === "tripped") && (
                      <ConfirmButton
                        onConfirm={() => act(g, "stop", `"${g.name}" stopped.`)}
                        label="Stop"
                        title={`Stop "${g.name}" for good`}
                      />
                    )}
                    {/* v1.439.0 (chat-first Wave 6): DELETE /goals/{id} had
                        no door on any screen — only chat's goal_delete. Two
                        presses, calm, in every state: the row, its schedule
                        and its standing grants go (the engine's own rule). */}
                    <span data-testid={`goal-delete-${g.id}`}>
                      <ConfirmButton
                        variant="calm"
                        onConfirm={() => removeGoal(g)}
                        label="Delete"
                        confirmLabel="Delete it?"
                        title={`Delete "${g.name}" — its schedule${goalListWords(g) ? ", its list" : ""} and the actions it may take without asking go too`}
                      />
                    </span>
                  </div>
                </div>
                {rehearsals[g.id] && (
                  <div className="mt-3 min-w-0">
                    <RehearsalReport
                      key={rehearsals[g.id].id}
                      id={rehearsals[g.id].id}
                      initial={rehearsals[g.id]}
                      onChange={(v) => setRehearsals((cur) => ({ ...cur, [g.id]: v }))}
                      onKept={() => goals.reload()}
                      onClose={() =>
                        setRehearsals((cur) => {
                          const next = { ...cur };
                          delete next[g.id];
                          return next;
                        })
                      }
                    />
                  </div>
                )}
              </div>
            );
          })}
            {showCheckin &&
              simpleGoals.map((g) => (
                <div
                  key={`simple-${g.id}`}
                  data-testid={`simple-goal-${g.id}`}
                  className="rounded-xl border border-white/[0.06] bg-white/[0.015] px-4 py-3"
                >
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge value={g.status} tone={statusTone(g.status)} />
                        <span className="inline-flex items-center gap-1 text-[11px] uppercase tracking-wide text-zinc-500">
                          <Target size={11} aria-hidden /> Check-in
                        </span>
                        <span className="text-[11px] uppercase tracking-wide text-zinc-600">
                          {g.category} ·{" "}
                          <span title={`P${g.priority}`}>{priorityWord(g.priority)} priority</span>
                        </span>
                      </div>
                      <p className="mt-1.5 text-sm text-zinc-200">{g.text}</p>
                      <div className="mt-1.5 text-[11px] text-zinc-600">
                        {count(g.actions_taken)}/{count(g.action_budget)} actions ·{" "}
                        {count(g.tokens_spent)}/{count(g.spend_budget)} tokens
                        {g.last_acted_at ? ` · acted ${timeAgo(g.last_acted_at)}` : ""}
                      </div>
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                      <select
                        value={g.autonomy_level}
                        disabled={simpleBusyIds?.has(g.id)}
                        onChange={(e) =>
                          void onPatchSimple(g.id, { autonomy_level: e.target.value })
                        }
                        title="Per-goal autonomy dial"
                        className="field !w-auto !py-1 text-xs disabled:opacity-50"
                      >
                        {AUTONOMY_LEVELS.map((lvl) => (
                          <option key={lvl} value={lvl}>
                            {LEVEL_LABEL[lvl]}
                          </option>
                        ))}
                      </select>
                      <select
                        value={g.status}
                        disabled={simpleBusyIds?.has(g.id)}
                        onChange={(e) => void onPatchSimple(g.id, { status: e.target.value })}
                        title="Goal status"
                        className="field !w-auto !py-1 text-xs disabled:opacity-50"
                      >
                        {GOAL_STATUSES.map((st) => (
                          <option key={st} value={st}>
                            {st}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                </div>
              ))}
            {showAutonomous && list.length === 0 && !(goals.error && goals.error.status !== 0) && (
              <p className="text-sm text-zinc-500">
                Goals are born in Chat — ask for something recurring and it takes a seat here,
                budget and all. Or write a check-in goal in New goal below.
              </p>
            )}
            {filter === "checkin" && simpleGoals.length === 0 && !(simpleError && simpleError.status !== 0) && (
              <p className="text-sm text-zinc-500">
                No check-in goals yet. Write one in New goal or pick a starter below.
              </p>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

/* -------------------------------------------------------------------------- */
/*  New-goal form (kept local so the page stays readable)                       */
/* -------------------------------------------------------------------------- */

function NewGoalCard({
  onCreated,
  onError,
}: {
  onCreated: () => void;
  onError: (msg: string) => void;
}) {
  const [text, setText] = useState("");
  const [category, setCategory] = useState("general");
  const [priority, setPriority] = useState(3);
  const [level, setLevel] = useState<string>("suggest");
  const busyRef = useRef(false);
  const [busy, setBusy] = useState(false);
  const [ok, setOk] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busyRef.current || !text.trim()) return;
    busyRef.current = true;
    setBusy(true);
    setOk(null);
    try {
      await post("/autonomy/goals", {
        text: text.trim(),
        category: category.trim() || "general",
        priority,
        autonomy_level: level,
        source: "user",
      });
      setOk(`Goal added.`);
      setText("");
      setCategory("general");
      setPriority(3);
      setLevel("suggest");
      onCreated();
    } catch (err) {
      onError(errText(err));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  return (
    <Card title="New goal" icon={<Plus size={15} />}>
      <form onSubmit={submit} className="space-y-3.5">
        {/* v1.316.0 (UX wave 4): every label is tied to its field through
            <Field> (useId → htmlFor/id), so a click on the words focuses the
            field and a screen reader names it. The selects keep their own
            aria-labels ("Priority", "Autonomy dial") — tests and assistive
            tech already know them by those names. */}
        <Field
          label={
            <span className="inline-flex items-center gap-1.5">
              <Sparkles size={12} /> What should I keep working toward?
            </span>
          }
        >
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Keep my inbox under 20 unread and draft replies to anything urgent…"
            rows={3}
            className="field resize-y"
          />
        </Field>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          <Field label="Category">
            <input
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              placeholder="general"
              className="field"
            />
          </Field>
          <Field label="Priority">
            <select
              aria-label="Priority"
              value={priority}
              onChange={(e) => setPriority(Number(e.target.value))}
              className="field"
            >
              {[...PRIORITIES].reverse().map((p) => (
                <option key={p} value={p}>
                  {PRIORITY_OPTION[p]}
                </option>
              ))}
            </select>
          </Field>
          <Field label="How much freedom">
            <select
              aria-label="Autonomy dial"
              value={level}
              onChange={(e) => setLevel(e.target.value)}
              className="field"
            >
              {AUTONOMY_LEVELS.map((lvl) => (
                <option key={lvl} value={lvl}>
                  {LEVEL_LABEL[lvl]}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Button
          type="submit"
          variant="primary"
          disabled={busy || !text.trim()}
          className="w-full"
        >
          {busy ? (
            <LoaderInline label="Adding…" />
          ) : (
            <>
              <Plus size={14} /> Add goal
            </>
          )}
        </Button>
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-zinc-500">
          <UnattendedAskNote />
          <Link href="/chat" className="text-accent-soft hover:underline">
            Start a budgeted goal in Chat →
          </Link>
        </div>
        {ok && <SuccessNote>{ok}</SuccessNote>}
      </form>
    </Card>
  );
}

/* -------------------------------------------------------------------------- */
/*  Starter goals (one-click, honest, suggest-only recipes for a fresh vault)  */
/* -------------------------------------------------------------------------- */

const STARTER_GOALS = [
  {
    id: "morning-briefing",
    title: "Morning briefing",
    description:
      "A short daily digest: new events, pending reviews, and the one thing worth your attention.",
    text: "Each deliberation tick in the morning, prepare a short briefing: new events, pending reviews and suggestions since yesterday, and the one thing most worth my attention today.",
    category: "briefing",
    priority: 3,
  },
  {
    id: "watch-project",
    title: "Watch the active project",
    description:
      "When the active project's files change meaningfully, proposes a summary plus follow-ups.",
    text: "Keep an eye on the active project: when its files change meaningfully, propose a short summary of what changed and any follow-ups worth doing.",
    category: "project",
    priority: 3,
  },
  {
    id: "usage-recap",
    title: "Weekly usage recap",
    description:
      "A rough-weekly recap of token spend and big sessions, with one concrete cost-saving idea.",
    text: "Roughly weekly, compile a usage recap: token spend by provider and the largest sessions, and propose one concrete cost-saving change.",
    category: "ops",
    priority: 2,
  },
] as const;

function StarterGoalsCard({
  existingTexts,
  onCreated,
  onError,
}: {
  /** Trimmed texts of goals already on the books (for idempotent recipes). */
  existingTexts: Set<string>;
  onCreated: () => void;
  onError: (msg: string) => void;
}) {
  const busyRef = useRef(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [added, setAdded] = useState<Record<string, boolean>>({});

  async function add(recipe: (typeof STARTER_GOALS)[number]) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusyId(recipe.id);
    try {
      await post("/autonomy/goals", {
        text: recipe.text,
        category: recipe.category,
        priority: recipe.priority,
        autonomy_level: "suggest",
        source: "user",
      });
      setAdded((prev) => ({ ...prev, [recipe.id]: true }));
      onCreated();
    } catch (err) {
      onError(errText(err));
    } finally {
      busyRef.current = false;
      setBusyId(null);
    }
  }

  return (
    <Card title="Starter goals" icon={<Sparkles size={15} />}>
      <p className="text-sm text-zinc-400">
        Not sure where to start? Add one with a click. A starter only lets Iron
        Jarvis suggest things when it checks in — nothing runs without your
        approval, and it does not check in at all until you turn Autonomy on
        above.
      </p>
      <div className="mt-3.5 grid gap-2.5 sm:grid-cols-3">
        {STARTER_GOALS.map((r) => {
          const isAdded = !!added[r.id] || existingTexts.has(r.text);
          const isBusy = busyId === r.id;
          return (
            <div
              key={r.id}
              className="flex flex-col rounded-xl border border-white/[0.06] bg-white/[0.015] px-4 py-3"
            >
              <div className="text-sm font-medium text-zinc-100">{r.title}</div>
              <p className="mt-1 flex-1 text-sm text-zinc-400">{r.description}</p>
              <div className="mt-2.5 flex items-center justify-between gap-2">
                <span className="text-[11px] uppercase tracking-wide text-zinc-600">
                  {/* STARTER_GOALS[].text stays verbatim — it is how an
                      already-added starter is recognised. */}
                  {r.category} ·{" "}
                  <span title={`P${r.priority}`}>{priorityWord(r.priority)} priority</span> ·
                  suggest only
                </span>
                <Button
                  variant="soft"
                  size="sm"
                  onClick={() => add(r)}
                  disabled={isAdded || busyId !== null}
                  title={
                    isAdded
                      ? "Already in your simple goals"
                      : `Add "${r.title}" as a suggest-only goal`
                  }
                  className="shrink-0"
                >
                  {isBusy ? (
                    <LoaderInline label="Adding…" />
                  ) : isAdded ? (
                    <>
                      <CircleCheck size={13} /> Added ✓
                    </>
                  ) : (
                    <>
                      <Plus size={13} /> Add
                    </>
                  )}
                </Button>
              </div>
            </div>
          );
        })}
      </div>
    </Card>
  );
}
