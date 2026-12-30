"use client";

// THE CENTRE (v1.307.0): the user's request at the top, the deliverable under
// it — the one thing the screen is for. While the team works the panel shows
// what is being written RIGHT NOW (the coordinator's final answer as it
// streams, else the teammate writing most recently, labelled as a draft);
// once the mission ends it shows the coordinator's finished answer.
//
// Report | Markdown | Preview: the same text rendered, the same text raw (copy
// it anywhere), and the FILES the team made — read off the ledger, previewed
// with the app's one document viewer.
//
// v1.309.0 (UX/speed wave 1) — the screen stops being a dead end and says
// what it knows:
// * WHAT'S NEXT. A finished / stopped / failed mission offers Ask for changes
//   (a continuation carrying the user's words), Run it again (a stopped or
//   failed one), Retry the N failed items (ONE server step — the reset and the
//   continuation can never half-apply), and an interrupted one offers
//   Continue; once continued it links forward instead. Each opens the NEW
//   mission. None of them picks a model; a FAILED mission's Run it again
//   starts fresh on the CURRENT default (`runAgainRequest`), so changing the
//   default on Connections is a way out instead of the same dead provider.
//   "Open the full run" reaches the coordinator's own session page.
// * WHO DID THE WORK. A quiet receipt names the provider and model, worded by
//   what happened (only a completed mission was "answered"), amber with a way
//   to Connections when it was the mock, plus the daemon's own route note
//   when a failover touched the mission (the TurnReceipt rule).
// * EVERY ASK IS ANSWERABLE HERE. A teammate's ask gets the same card as the
//   coordinator's, named for the teammate.
// * THE LIVE TEXT COSTS WHAT CHANGED. Settled markdown is memoised and only
//   the growing tail is re-parsed (the chat stream's split, lib/streamSplit),
//   and the live text is read from the mission's store HERE, so a token flush
//   re-renders this panel and nothing else on the screen.
//
// v1.352.0 (product-readiness G23/G24) — the chat's words:
// * The receipt names the model and the endpoint the user set up ("Answered
//   by fleet on DGX Spark", lib/ranOnWords over the model menu's catalog),
//   the raw stamp kept in its title.
// * An ask reads like the chat card ("Jarvis wants to save a file", the tool
//   id in the title) and offers the card's answers (lib/approvalWords): Allow
//   once, Allow for this run, Deny — never "Decline" or "for this task".

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { FileText, RotateCcw, Square } from "lucide-react";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import { ApiError, post } from "@/lib/api";
import { Markdown, MemoMarkdown, CopyIconButton } from "@/components/Markdown";
import { MediaGroup } from "@/components/MediaLightbox";
import { DocPreview } from "@/components/chat/DocPreview";
import { GoalTryDoorsNote } from "@/components/sessions/GoalTryDoorsNote";
// v1.350.0 re-review: a plan ask is answered here too (see ApprovalCard).
import { readSessionPlan } from "@/components/chat/PlanChecklist";
import { stepGoalText, type PlanView } from "@/lib/planChecklist";
import { PLAN_TOOL } from "@/lib/toolWords";
import { ApprovalCard, type ApprovalAsk } from "@/components/chat/ApprovalCard";
import { ranOnWords, type RanOnRow } from "@/lib/ranOnWords";

// v1.420.0 (C6.7): local or cloud, by the chat receipt's own rule.
import { onThisNetworkOf, type WhereRow } from "@/lib/runWhere";
import { replyWhere } from "@/lib/receiptWords";
import type { TurnRoute } from "@/components/chat/TurnReceipt";
import { useModels } from "@/lib/useModels";
import {
  MISSION_TERMINAL,
  baseName,
  missionHeadline,
  missionHeadlineWarn,
  missionActions,
  missionTook,
  missionPath,
  type MissionView,
  type WaitingOn,
} from "@/lib/mission";
import { settledSplit } from "@/lib/streamSplit";
import { useMissionLive, type MissionLive, type MissionLiveStore } from "@/lib/useMission";
import { receiptLine, receiptVerbFor } from "./receipt";
import { mockLine } from "./AgentCards";
import { askWhyOf, MISSION_REDIRECT_KEPT } from "@/lib/askWhy";

export type OutputTab = "report" | "markdown" | "preview";

export interface Deliverable {
  text: string;
  /** final = the finished answer; live = the coordinator writing it now;
   *  draft = a teammate's text in progress; none = nothing yet. */
  source: "final" | "live" | "draft" | "none";
  who: string;
}

/** What the centre shows — pure, so the rule is pinned without a DOM. */
export function deliverableFor(view: MissionView | null, live: MissionLive): Deliverable {
  const finished = view !== null && MISSION_TERMINAL.has(view.session.status);
  if (finished && view.deliverable.text.trim()) {
    return { text: view.deliverable.text, source: "final", who: view.coordinator.name };
  }
  if (live.coordinator.trim()) {
    return { text: live.coordinator, source: "live", who: view?.coordinator.name ?? "Jarvis" };
  }
  const latest = live.latest ? live.members[live.latest] : undefined;
  if (!finished && latest && latest.text.trim()) {
    return { text: latest.text, source: "draft", who: latest.name };
  }
  return { text: "", source: "none", who: "" };
}

/** The ask a run is parked on, as the mission view carries it. `cost_note`
 *  (v1.356.0, G79, on `WaitingOn` itself) is what a PRICED call would spend,
 *  in the service's own words ("Generate 1 image on Pixio for 12 credits
 *  (your price)") — the sentence the chat card's cost line shows; absent for
 *  an unpriced ask. */
type MissionAsk = WaitingOn;

/** The cost sentence to show on the card, or "" — only a non-empty string
 *  counts (an older daemon sends no key; anything else is not words). */
export function askCostLine(waiting: MissionAsk): string {
  const note = waiting.cost_note;
  return typeof note === "string" ? note.trim() : "";
}

/** v1.449.0 (plan 0h.5 item 17): the ask the mission view carries, in the
 *  shape the chat's card takes (lib/useChatStream PendingApproval). A plan
 *  ask carries the daemon's copy of that session's plan as its `steps`, so
 *  the card draws the plan the chat card draws; its cost line is never shown
 *  (a plan is not a priced action). */
export function missionAskApproval(waiting: MissionAsk, plan: PlanView | null): ApprovalAsk {
  const planAsk = waiting.tool === PLAN_TOOL;
  const goals = planAsk && plan ? plan.steps.map((s) => stepGoalText(s)) : null;
  const cost = planAsk ? "" : askCostLine(waiting);
  return {
    id: waiting.approval_id,
    callId: "",
    tool: waiting.tool,
    args: goals && goals.length > 0 ? { steps: goals } : undefined,
    reversible: waiting.reversible,
    ...(cost ? { costNote: cost } : {}),
    // v1.455.0 (Wave F, item 13): with the daemon's `why` the card is the
    // short one, with "No, tell it what to do instead".
    ...askWhyOf(waiting),
  };
}

/** The mission screen's card for an ask: THE chat card (components/chat/
 *  ApprovalCard — its words, its preview, its undo and cost lines, its
 *  buttons; v1.449.0, plan 0h.5 item 17), named for the coordinator or the
 *  teammate parked on it, with "Allow for this run" as the wider answer.
 *  The mission screen used to draw a card of its own, a second copy of
 *  those words that drifted from the chat's (v1.350.0's plan rule never
 *  reached it). v1.309.0: also drawn for each TEAMMATE parked on an ask —
 *  the daemon files a teammate's ask under the teammate's own session, and
 *  the answer route takes the approval id alone. */
function MissionApproval({
  waiting,
  who,
  session,
  onAnswered,
  onRedirect,
}: {
  waiting: MissionAsk;
  who: string;
  /** The session parked on the ask (the coordinator's or the teammate's):
   *  whose plan a plan ask reads (the daemon's copy, every step waiting
   *  while the ask is out; a 404 leaves the words and the two answers). */
  session: string | null;
  onAnswered: () => void;
  /** v1.455.0 (Wave F, item 13): the words of "No, tell it what to do
   *  instead", after the card's Deny landed. */
  onRedirect?: (words: string) => void;
}) {
  const planAsk = waiting.tool === PLAN_TOOL;
  const daemonEpoch = useDaemonEpoch();
  const [loadedPlan, setLoadedPlan] = useState<{ session: string; plan: PlanView | null } | null>(null);
  useEffect(() => {
    if (!planAsk || !session) {
      setLoadedPlan(null);
      return;
    }
    let alive = true;
    setLoadedPlan((prev) => (prev && prev.session === session ? prev : null));
    void readSessionPlan(session).then((p) => {
      if (alive) setLoadedPlan({ session, plan: p });
    });
    return () => {
      alive = false;
    };
  }, [planAsk, session, daemonEpoch]);
  const plan = planAsk && session && loadedPlan?.session === session ? loadedPlan.plan : null;
  const approval = useMemo(() => missionAskApproval(waiting, plan), [waiting, plan]);
  return (
    <div data-testid="mission-approval" className="mt-3">
      <ApprovalCard
        key={approval.id}
        approval={approval}
        scope="run"
        who={who}
        onAnswered={() => onAnswered()}
        onRedirect={onRedirect}
      />
    </div>
  );
}


/** The streaming caret: an `::after` on the wrapper's last block, so it sits
 *  inline with the running text. Kept as one string so the lock-step pin can
 *  compare it with chat's. */
const STREAMING_CARET_CLASS =
  "[&>*:last-child]:after:ml-0.5 [&>*:last-child]:after:inline-block [&>*:last-child]:after:h-[0.95em] [&>*:last-child]:after:w-[2px] [&>*:last-child]:after:translate-y-[1px] [&>*:last-child]:after:animate-caret [&>*:last-child]:after:rounded-full [&>*:last-child]:after:bg-accent-soft [&>*:last-child]:after:align-baseline [&>*:last-child]:after:content-['']";

/** Markdown that is still being written. Everything before the last blank
 *  line outside a code fence is settled and goes through MemoMarkdown (parsed
 *  once); only the tail is re-parsed per flush.
 *
 *  A LOCK-STEP PAIR with chat's `StreamingText` (app/chat/page.tsx), which
 *  lives in the chat page module and so cannot be imported from here: the
 *  same split, the same two renderers, the same caret classes.
 *  `__tests__/mission-live-markdown-lockstep-v1309.test.ts` fails when either
 *  side changes alone. Lifting StreamingText into components/chat/ (the
 *  finding's plan) is a later wave's job — chat/page.tsx is not this track's
 *  file. */
function LiveMarkdown({ content, caret }: { content: string; caret: boolean }) {
  // v1.348.0: one picture group for both parts (no element of its own), so
  // the lightbox's arrows walk the whole report — same as StreamingText.
  const cut = settledSplit(content);
  return (
    <div className={caret ? STREAMING_CARET_CLASS : undefined}>
      <MediaGroup>
        {cut > 0 && <MemoMarkdown content={content.slice(0, cut)} />}
        <Markdown content={cut > 0 ? content.slice(cut) : content} />
      </MediaGroup>
    </div>
  );
}

/** What a mission's Continue sends when the mission has no words of its own
 *  to send (an older daemon's view with neither objective nor task). */
export const CONTINUE_MESSAGE =
  "Iron Jarvis stopped before this objective was finished. Pick up where the team left off and finish it.";

/** The message an interrupted mission's Continue posts: the user's OWN
 *  objective (v1.309.0 review). The daemon stores a mission continuation's
 *  message as the new mission's display objective (orchestrator
 *  `options["objective"]`, sessions `_stamp_continuation`), so a fixed
 *  instruction here became "Your objective" and the Recent-list title of
 *  the resumed mission — words the user never typed. The model is not left
 *  without the instruction: the daemon wraps the message in its own recap
 *  ("[Continuing an earlier session. Original task: … Prior result: … The
 *  earlier workspace files are available …]"). */
export function continueMessage(view: MissionView): string {
  return (view.session.objective || view.session.task || "").trim() || CONTINUE_MESSAGE;
}

/** What "Run it again" posts (v1.309.0 review, mission-dead-end-when-model-down).
 *
 *  `/sessions/{id}/rerun` CLONES the run's stamped provider/model
 *  (orchestrator `rerun_session`: `provider=prev.provider`), and the stamp is
 *  the default AT CREATE. So after a mission failed because its model was
 *  down, the screen's own advice ("choose another default on Connections")
 *  followed by Run it again hit the same dead provider — the only way out was
 *  New task and typing the objective again. A FAILED mission therefore
 *  starts fresh through the door the composer uses, `POST /missions
 *  {objective, project_id}`, which takes the CURRENT default. That is not an
 *  auto-switch: the request names no model, exactly like Start (the
 *  never-auto-switch rule — the default is the user's own choice).
 *
 *  Two cases keep the rerun:
 *  * a STOPPED mission — the user stopped it, nothing was wrong with its
 *    model, and the rerun keeps every input the run had;
 *  * a failed CONTINUATION (its display objective differs from the task the
 *    model read): the user's follow-up words alone ("make it shorter") are not
 *    the job — the task carries the recap of the earlier work, and only the
 *    rerun keeps that recap and the workspace it names. */
export function runAgainRequest(view: MissionView): { path: string; body: Record<string, unknown> } {
  const s = view.session;
  const objective = (s.objective || "").trim();
  const continuation = Boolean(objective) && objective !== (s.task || "").trim();
  if (s.status === "failed" && objective && !continuation) {
    return { path: "/missions", body: { objective, ...(s.project_id ? { project_id: s.project_id } : {}) } };
  }
  return { path: `/sessions/${encodeURIComponent(s.id)}/rerun?wait=false`, body: {} };
}

/** A session row from continue / rerun / retry-failed → its id + project. */
function openedRow(row: unknown): { id: string; project: string } | null {
  if (!row || typeof row !== "object") return null;
  const o = row as Record<string, unknown>;
  const id = typeof o.id === "string" ? o.id : "";
  if (!id) return null;
  return { id, project: typeof o.project_id === "string" ? o.project_id : "" };
}

/** A refused retry, in the user's words (v1.310.0). The route has three 409
 *  sentences and they mean different things — "still running" and "a
 *  follow-up is already running" are WAIT, "nothing failed" is DONE — so the
 *  old one canned line ("Nothing is marked failed any more") told a user
 *  whose follow-up was still working that their failures had vanished. The
 *  daemon's own sentence is shown, capitalised and ended like a sentence;
 *  only the nothing-failed / no-list cases keep words of our own, and a
 *  reply that is not a plain sentence (a bare status line, JSON) never
 *  reaches the screen. */
function retryRefusal(message: string): string {
  const said = message.trim();
  if (/nothing failed/i.test(said)) return "Nothing is marked failed any more. The list may have changed.";
  if (/no worklist/i.test(said)) return "This objective kept no list of items, so there is nothing to retry.";
  if (!said || /^\d{3}\b|[{}\[\]]|\bdetail\b/i.test(said)) {
    return "Iron Jarvis could not retry this right now. Try again in a moment.";
  }
  return plainSentences(said);
}

/** The daemon's own refusal as plain sentences (v1.329.0): its 409 words join
 *  two clauses with a dash ("… is still running — wait for it to finish …");
 *  the calm copy rule has no dash asides, so each dash becomes a full stop and
 *  every sentence starts with a capital and ends with a stop. The words
 *  themselves are the daemon's, unchanged. */
export function plainSentences(said: string): string {
  return said
    .split(/\s+[\u2014\u2013]\s+/)
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => {
      const sentence = part[0].toUpperCase() + part.slice(1);
      return /[.!?]$/.test(sentence) ? sentence : `${sentence}.`;
    })
    .join(" ");
}

function actionError(e: unknown, what: string): string {
  if (e instanceof ApiError && e.status === 409) {
    return what === "retry" ? retryRefusal(e.message) : "This objective is already being worked on.";
  }
  if (e instanceof ApiError && (e.status === 404 || e.status === 405)) {
    return what === "retry"
      ? "This version of Iron Jarvis can't retry failed items yet. Restart Iron Jarvis to update it."
      : "This objective no longer exists.";
  }
  return e instanceof Error && e.message ? e.message : "Could not start it.";
}

/** The receipt's verb, by what the mission's status says actually happened
 *  (v1.309.0 review). `session.provider/model` is the provider the
 *  orchestrator STAMPED at create (`provider or default_provider`), not proof
 *  that anything answered — so a mission refused because its default model
 *  was down read "Could not finish" with "Answered by fleet-custom" under it.
 *  Only a COMPLETED mission was answered; a running one is working on it; a
 *  failed one tried it; a stopped (or restart-interrupted) one ran on it. */
function receiptVerb(view: MissionView): string {
  const status = view.session.status;
  // v1.310.0: the rule lives in ./receipt (shared with every teammate card);
  // any non-terminal session status — active, queued — is still at it.
  if (!MISSION_TERMINAL.has(status)) return "Working on";
  return receiptVerbFor(status, view.session.interrupted);
}

/** Who did the work: the model on the endpoint, quiet ("Answered by fleet on
 *  DGX Spark", v1.352.0 G23 — the raw stamp in the title); amber when the
 *  mock answered (nothing real ran), with the daemon's route note when a
 *  failover touched the mission. Renders nothing when the daemon said
 *  nothing. */
function MissionReceipt({
  view,
  catalog,
}: {
  view: MissionView;
  catalog: readonly (RanOnRow & WhereRow)[] | undefined;
}) {
  const { provider, model, route_note: note } = view.session;
  if (!provider && !model && !note) return null;
  const mock = provider === "mock";
  const pair = [provider, model].filter((x, i, all) => x && all.indexOf(x) === i).join(" · ");
  const words = ranOnWords(provider, model, catalog);
  const answered = view.session.status === "completed";
  // v1.420.0 (C6.7): "· local" / "· cloud" — TurnReceipt's replyWhere rule
  // on the model's own `on_this_network` (lib/runWhere); nothing said when
  // the catalog does not know the pair. The place is already in the words.
  // The review: the pair is the one the session was STAMPED with (a failover
  // never rewrites it), so when the route note says another model stood in,
  // where the stamped model lives says nothing true about where the work
  // went — say nothing.
  const onNet = mock || note ? null : onThisNetworkOf(provider, model, catalog);
  const where =
    onNet === null ? null : replyWhere({ provider, model, on_this_network: onNet } as TurnRoute);
  // v1.449.0 (plan 0h.5 item 17): how long and how much, like every other
  // receipt — the coordinator's start to its end (only once it ENDED; a
  // mission still at work has no length yet) in the app's duration words,
  // and the actions taken: the coordinator's steps plus every teammate's.
  const took = missionTook(view);
  const actions = missionActions(view);
  return (
    <div
      data-testid="mission-receipt"
      data-mock={mock ? "true" : undefined}
      className={`border-t hairline px-5 py-2 text-[12px] ${mock ? "text-tone-warn" : "text-zinc-500"}`}
    >
      {mock ? (
        <span>
          {/* v1.329.0: the chat receipt's words, plain sentences. */}
          {mockLine(answered)}{" "}
          <Link href="/connections" className="underline hover:opacity-80">
            Connect a model on Connections
          </Link>
        </span>
      ) : pair ? (
        <span title={pair}>
          {receiptLine(receiptVerb(view), words.text || pair)}
          {where?.tail && (
            <span data-testid="mission-receipt-where" title={where.title}>
              {" "}
              · {where.tail}
            </span>
          )}
          {took && (
            <span data-testid="mission-receipt-took"> · {took}</span>
          )}
          {actions > 0 && (
            <span data-testid="mission-receipt-actions">
              {" "}
              · {actions} action{actions === 1 ? "" : "s"}
            </span>
          )}
        </span>
      ) : null}
      {note && <div className={`${pair || mock ? "mt-0.5 " : ""}text-tone-warn`}>{note}</div>}
    </div>
  );
}

export function MissionOutput({
  view,
  liveStore,
  objective,
  onChanged,
  onOpen,
}: {
  view: MissionView | null;
  /** The mission's live text — read HERE, so a flush re-renders this panel only. */
  liveStore: MissionLiveStore;
  /** The request, shown before the first view arrives. */
  objective: string;
  onChanged: () => void;
  /** Open another mission (a continuation, a re-run) — inside its project. */
  onOpen: (id: string, projectId: string) => void;
}) {
  const live = useMissionLive(liveStore);
  // v1.352.0 (G23): the model menu's catalog (one shared, cached read per
  // window), so the receipt names the endpoint the user set up.
  const { models } = useModels();
  const [tab, setTab] = useState<OutputTab>("report");
  const [picked, setPicked] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [stopNote, setStopNote] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);
  const [actNote, setActNote] = useState<string | null>(null);
  const [followup, setFollowup] = useState("");
  const [redirectNote, setRedirectNote] = useState<string | null>(null);
  const stoppingRef = useRef(false);
  const actingRef = useRef(false);
  const mountedRef = useRef(true);
  const out = deliverableFor(view, live);
  const docs = view?.deliverable.documents ?? [];
  const running = view !== null && !MISSION_TERMINAL.has(view.session.status);
  const terminal = view !== null && MISSION_TERMINAL.has(view.session.status);
  const sid = view?.session.id ?? "";
  const activeSidRef = useRef(sid);
  const sidGenRef = useRef(0);
  if (activeSidRef.current !== sid) {
    activeSidRef.current = sid;
    sidGenRef.current += 1;
  }
  const prevSidRef = useRef(sid);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      sidGenRef.current += 1;
    };
  }, []);
  const project = view?.session.project_id ?? "";
  const continuedAs = view?.session.continued_as ?? null;
  const failedItems = view?.deliverable.worklist?.failed ?? 0;
  // Leap 08-d: one try of a goal given to the team. Continue, Run it again,
  // Retry and Ask for changes would start work outside the goal's budget and
  // list, so its screen says where the goal's own doors are instead.
  const goalTry = Boolean(view?.session.goal_id);
  // v1.351.0 (G09): a finish that fell short reads in the warn token.
  const headWarn = view !== null && missionHeadlineWarn(view);

  useEffect(() => {
    if (prevSidRef.current === sid) return;
    prevSidRef.current = sid;
    stoppingRef.current = false;
    actingRef.current = false;
    setTab("report");
    setPicked(null);
    setStopping(false);
    setStopNote(null);
    setActing(null);
    setActNote(null);
    setFollowup("");
    setRedirectNote(null);
  }, [sid]);

  // Keep a preview selection only while that file is still in the list.
  useEffect(() => {
    if (picked && !docs.includes(picked)) setPicked(null);
  }, [docs, picked]);

  const stop = async () => {
    if (!sid || stoppingRef.current || stopping) return;
    const startedSid = sid;
    const startedGen = sidGenRef.current;
    stoppingRef.current = true;
    setStopping(true);
    setStopNote(null);
    try {
      await post(`/sessions/${encodeURIComponent(startedSid)}/cancel`, {});
      if (!mountedRef.current || sidGenRef.current !== startedGen || activeSidRef.current !== startedSid) return;
      onChanged();
    } catch (e) {
      if (!mountedRef.current || sidGenRef.current !== startedGen || activeSidRef.current !== startedSid) return;
      setStopNote(e instanceof Error ? e.message : "Could not stop it.");
    } finally {
      if (sidGenRef.current === startedGen && activeSidRef.current === startedSid) {
        stoppingRef.current = false;
        if (mountedRef.current) setStopping(false);
      }
    }
  };

  // One press → one request → the NEW mission opens. `busy` is the button's
  // own name so the right one says "Starting…".
  const act = async (name: string, path: string, body: Record<string, unknown>) => {
    if (!sid || actingRef.current || acting) return;
    const startedSid = sid;
    const startedGen = sidGenRef.current;
    actingRef.current = true;
    setActing(name);
    setActNote(null);
    try {
      const row = openedRow(await post<unknown>(path, body));
      if (!mountedRef.current || sidGenRef.current !== startedGen || activeSidRef.current !== startedSid) return;
      if (row) {
        if (name === "followup") setFollowup("");
        onOpen(row.id, row.project || project);
      } else {
        setActNote("Iron Jarvis did not say which objective it started.");
        onChanged();
      }
    } catch (e) {
      if (!mountedRef.current || sidGenRef.current !== startedGen || activeSidRef.current !== startedSid) return;
      setActNote(actionError(e, name));
    } finally {
      if (sidGenRef.current === startedGen && activeSidRef.current === startedSid) {
        actingRef.current = false;
        if (mountedRef.current) setActing(null);
      }
    }
  };
  const enc = encodeURIComponent(sid);
  const askForChanges = () => {
    const text = followup.trim();
    if (text) void act("followup", `/sessions/${enc}/continue`, { message: text, wait: false });
  };
  // v1.455.0 (Wave F, item 13): "No, tell it what to do instead". The card
  // declined the step; a running objective takes no note mid-run, so the
  // words wait in the Ask for changes box, which opens once it has finished.
  const redirectSid = sid;
  const redirectGen = sidGenRef.current;
  const redirectAsk = (words: string) => {
    if (!mountedRef.current || sidGenRef.current !== redirectGen || activeSidRef.current !== redirectSid) return;
    const note = words.trim();
    if (!note) return;
    setFollowup(note);
    setRedirectNote(MISSION_REDIRECT_KEPT);
  };

  const waiting = view?.coordinator.waiting_on ?? null;
  const memberAsks = (view?.members ?? []).filter((m) => m.waiting_on);
  const tabs: { key: OutputTab; label: string }[] = [
    { key: "report", label: "Report" },
    { key: "markdown", label: "Markdown" },
    { key: "preview", label: docs.length ? `Preview (${docs.length})` : "Preview" },
  ];

  return (
    <section data-testid="mission-output" className="card-surface flex min-h-[28rem] flex-col p-0">
      <header className="border-b hairline px-5 py-4">
        <div className="text-[12px] text-zinc-500">Your objective</div>
        <div className="mt-1 flex items-start justify-between gap-4">
          <p data-testid="mission-objective" className="whitespace-pre-wrap text-[15px] font-medium text-zinc-100">
            {view?.session.objective || view?.session.task || objective}
          </p>
          {terminal && !goalTry && (
            <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
              {continuedAs ? (
                <a
                  data-testid="mission-continued-as"
                  href={missionPath(continuedAs, project)}
                  onClick={(e) => {
                    // An in-page move: the page's route is its own state, so
                    // a full navigation would only reload the same screen.
                    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
                    e.preventDefault();
                    onOpen(continuedAs, project);
                  }}
                  className="text-[12px] text-accent hover:underline"
                >
                  Continued in → open
                </a>
              ) : view?.session.interrupted ? (
                <button
                  type="button"
                  data-testid="mission-continue"
                  disabled={acting !== null}
                  onClick={() =>
                    view &&
                    void act("continue", `/sessions/${enc}/continue`, {
                      message: continueMessage(view),
                      wait: false,
                    })
                  }
                  className="btn-accent px-3 py-1 text-xs"
                >
                  <RotateCcw size={12} /> {acting === "continue" ? "Starting…" : "Continue"}
                </button>
              ) : view?.session.status === "failed" || view?.session.status === "cancelled" ? (
                <button
                  type="button"
                  data-testid="mission-rerun"
                  disabled={acting !== null}
                  title={
                    view && runAgainRequest(view).path === "/missions"
                      ? "Starts this objective fresh on your current default model"
                      : "Runs it again with the same model and settings"
                  }
                  onClick={() => {
                    if (!view) return;
                    const again = runAgainRequest(view);
                    void act("rerun", again.path, again.body);
                  }}
                  className="btn-ghost px-3 py-1 text-xs"
                >
                  <RotateCcw size={12} /> {acting === "rerun" ? "Starting…" : "Run it again"}
                </button>
              ) : null}
              {!continuedAs && failedItems > 0 && (
                <button
                  type="button"
                  data-testid="mission-retry-failed"
                  disabled={acting !== null}
                  onClick={() => void act("retry", `/missions/${enc}/retry-failed`, {})}
                  className="btn-ghost px-3 py-1 text-xs"
                >
                  {acting === "retry"
                    ? "Starting…"
                    : `Retry the ${failedItems} failed item${failedItems === 1 ? "" : "s"}`}
                </button>
              )}
            </div>
          )}
          {running && (
            <button
              type="button"
              data-testid="mission-stop"
              disabled={stopping}
              onClick={() => void stop()}
              className="btn-ghost shrink-0 px-3 py-1 text-xs"
            >
              <Square size={12} /> Stop
            </button>
          )}
        </div>
        {/* Leap 08-d: on its own line under the objective, so it wraps at
            any width and never squeezes the objective's words. */}
        {terminal && goalTry && <GoalTryDoorsNote className="mt-1.5" />}
        <div className="mt-1.5 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
          {/* v1.351.0 (G09): a finish that fell short (part of it failed,
              or something needs you) reads in the warn token, matching the
              bell's warning mark; every other headline stays grey. */}
          <div
            data-testid="mission-headline"
            data-tone={headWarn ? "warn" : "plain"}
            className={`text-[12px] ${headWarn ? "text-tone-warn" : "text-zinc-400"}`}
          >
            {view ? missionHeadline(view) : "Starting…"}
            {running && (live.coordinatorPhase || live.coordinatorNarration)
              ? ` · ${live.coordinatorPhase || live.coordinatorNarration}`
              : ""}
          </div>
          {/* v1.309.0 review (mission-dead-end-no-followup): the coordinator's
              own session page holds the full transcript and its export — the
              cards link each teammate's run, and this is Jarvis's. */}
          {sid && (
            <Link
              data-testid="mission-open-run"
              href={`/sessions/${enc}`}
              className="shrink-0 text-[12px] text-zinc-500 hover:text-zinc-300 hover:underline"
            >
              Open the full run
            </Link>
          )}
        </div>
        {stopNote && <div role="alert" className="mt-1 text-[12px] text-tone-danger">{stopNote}</div>}
        {actNote && (
          <div role="alert" data-testid="mission-action-note" className="mt-1 text-[12px] text-tone-danger">
            {actNote}
          </div>
        )}
        {waiting && (
          <MissionApproval
            key={waiting.approval_id}
            waiting={waiting}
            who={view?.coordinator.name ?? "Jarvis"}
            session={sid || null}
            onAnswered={onChanged}
            onRedirect={redirectAsk}
          />
        )}
        {memberAsks.map((m) => (
          <MissionApproval
            key={m.waiting_on!.approval_id}
            waiting={m.waiting_on!}
            who={m.name}
            session={m.session_id}
            onAnswered={onChanged}
            onRedirect={redirectAsk}
          />
        ))}
        {redirectNote && (
          <div data-testid="mission-redirect-note" role="status" className="mt-1 text-[12px] text-zinc-400">
            {redirectNote}
          </div>
        )}
      </header>

      <div role="tablist" aria-label="Output views" className="flex items-center gap-1 border-b hairline px-4 pt-2">
        {tabs.map((t) => {
          const active = tab === t.key;
          return (
            <button
              key={t.key}
              type="button"
              role="tab"
              id={`mission-output-tab-${t.key}`}
              data-testid={`mission-tab-${t.key}`}
              aria-selected={active}
              aria-controls={`mission-output-panel-${t.key}`}
              tabIndex={active ? 0 : -1}
              onClick={() => setTab(t.key)}
              onKeyDown={(e) =>
                onTabListKeyDown(
                  e,
                  tabs.map((item) => item.key),
                  tab,
                  setTab,
                )
              }
              className={`-mb-px rounded-t-lg border-b-2 px-3 py-1.5 text-[13px] transition-colors ${
                active
                  ? "border-accent font-semibold text-zinc-100"
                  : "border-transparent text-zinc-400 hover:text-zinc-200"
              }`}
            >
              {t.label}
            </button>
          );
        })}
        <div className="ml-auto pb-1">
          {out.text && tab !== "preview" && <CopyIconButton text={out.text} title="Copy the result" />}
        </div>
      </div>

      <div
        id={`mission-output-panel-${tab}`}
        role="tabpanel"
        aria-labelledby={`mission-output-tab-${tab}`}
        className="min-h-0 flex-1 overflow-y-auto px-5 py-4"
      >
        {out.source === "draft" && (
          <div data-testid="mission-draft-note" className="mb-2 text-[12px] text-zinc-500">
            Draft in progress. {out.who} is writing.
          </div>
        )}
        {tab === "report" &&
          (out.text ? (
            <div data-testid="mission-report" data-source={out.source} className="text-[14px] leading-relaxed text-zinc-200">
              {out.source === "final" ? (
                <MemoMarkdown content={out.text} />
              ) : (
                <LiveMarkdown content={out.text} caret={running} />
              )}
            </div>
          ) : (
            <EmptyOutput loading={view === null} running={running} failed={view?.session.status === "failed"} />
          ))}
        {tab === "markdown" &&
          (out.text ? (
            <pre
              data-testid="mission-markdown"
              className="whitespace-pre-wrap break-words font-mono text-[12px] leading-relaxed text-zinc-300"
            >
              {out.text}
            </pre>
          ) : (
            <EmptyOutput loading={view === null} running={running} failed={view?.session.status === "failed"} />
          ))}
        {tab === "preview" &&
          (docs.length === 0 ? (
            <p data-testid="mission-preview-empty" className="text-[13px] text-zinc-500">
              {running
                ? "Files the team creates appear here as they are written."
                : "The team did not create any files. The result is in Report."}
            </p>
          ) : (
            <div data-testid="mission-preview" className="space-y-3">
              <div className="flex flex-wrap gap-1.5">
                {docs.map((f) => (
                  <button
                    key={f}
                    type="button"
                    title={f}
                    onClick={() => setPicked(f)}
                    className={`inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[12px] ${
                      picked === f ? "bg-accent/20 text-accent" : "bg-white/5 text-zinc-300 hover:bg-white/10"
                    }`}
                  >
                    <FileText size={12} /> {baseName(f)}
                  </button>
                ))}
              </div>
              {picked ? (
                <div className="h-[32rem]">
                  <DocPreview path={picked} onClose={() => setPicked(null)} compareCandidates={docs} />
                </div>
              ) : (
                <p className="text-[12px] text-zinc-500">Pick a file to preview it.</p>
              )}
            </div>
          ))}
      </div>

      {view && <MissionReceipt view={view} catalog={models} />}

      {terminal && !continuedAs && !goalTry && (
        <div data-testid="mission-followup" className="flex items-end gap-2 border-t hairline px-4 py-3">
          <textarea
            data-testid="mission-followup-input"
            value={followup}
            onChange={(e) => setFollowup(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                e.preventDefault();
                askForChanges();
              }
            }}
            rows={1}
            placeholder="Ask for changes, for example make it shorter or add a summary table"
            aria-label="Ask for changes"
            className="field min-h-[2.25rem] flex-1 resize-y text-[13px]"
          />
          <button
            type="button"
            data-testid="mission-followup-send"
            disabled={acting !== null || !followup.trim()}
            onClick={askForChanges}
            className="btn-accent shrink-0 px-3 py-1.5 text-xs"
          >
            {acting === "followup" ? "Starting…" : "Ask for changes"}
          </button>
        </div>
      )}
    </section>
  );
}

function EmptyOutput({ loading, running, failed }: { loading?: boolean; running: boolean; failed: boolean }) {
  return (
    <div data-testid="mission-output-empty" className="flex h-full min-h-[14rem] items-center justify-center">
      <p className="max-w-sm text-center text-[13px] text-zinc-500">
        {loading
          ? "Loading the objective…"
          : running
            ? "Your result appears here as the team writes it. Watch the work underneath."
            : failed
              ? "The team could not finish this objective. The activity below says where it stopped."
              : "No result was written."}
      </p>
    </div>
  );
}
