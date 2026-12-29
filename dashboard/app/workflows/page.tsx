"use client";

import dynamic from "next/dynamic";
import { Fragment, useEffect, useId, useRef, useState } from "react";
import { History, Send, Sparkles, Loader2, ChevronRight, ArrowUp } from "lucide-react";
import { useApi } from "@/lib/useApi";
import { useEvents } from "@/lib/useEvents";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { post, ApiError } from "@/lib/api";
import { couldnt, couldntLoad, couldntWhileNoAnswer, failureOf, serverSentence } from "@/lib/loadFailed";
import { plainText, summaryLine } from "@/lib/plainText";
import type { WorkflowRun, WorkflowStep } from "@/lib/types";
import { ReportsTo } from "@/components/ReportsTo";
import { appOriginLabel } from "@/lib/appTasks";
import {
  STARTERS,
  isLiveRun,
  runBadgeTone,
  starterKindSummary,
  starterLoadDetail,
  stepKindHint,
  type StarterWorkflow,
} from "@/components/workflow/starters";
import { Badge, Empty, SkeletonRows } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { statusWords } from "@/lib/statusWords";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
const WorkflowCanvas = dynamic(() => import("@/components/workflow/WorkflowCanvas"), {
  ssr: false,
  loading: () => <SkeletonRows rows={4} />,
});
import { SavedWorkflows } from "@/components/workflow/SavedWorkflows";
import { BlockRunDetail } from "@/components/workflow/BlockRunDetail";
import { blockStatus, isBlockKind } from "@/components/workflow/blocks";
import { WAIT_POLL_MS, WAITING_UNTIL, waitingUntilLine } from "@/components/workflow/wait";
import {
  CalmSection,
  WF_CHIP,
  WF_GHOST,
  WF_GHOST_ON,
  WF_GHOST_ON_SM,
  WF_GHOST_SM,
} from "@/components/workflow/calm";
import { COMPOSER_CARD_EDGE } from "@/lib/composerChips";
import { timeAgo } from "@/lib/format";
// v1.355.0 (G65): the five-minute sentence every unattended-work form shows.
import { UnattendedAskNote } from "@/components/UnattendedAskNote";

export default function WorkflowsPage() {
  // Handoff from a terminal pane's "→ Workflow" button: it stashes the generated
  // workflow in sessionStorage and navigates here; load it into the canvas once
  // WorkflowCanvas has mounted its `ij:load-workflow` listener.
  useEffect(() => {
    let raw: string | null = null;
    try {
      raw = sessionStorage.getItem("ij_pending_workflow");
    } catch {
      return;
    }
    if (!raw) return;
    let def: unknown;
    try {
      def = JSON.parse(raw);
    } catch {
      // Malformed payload — clear it so it doesn't linger across visits.
      try {
        sessionStorage.removeItem("ij_pending_workflow");
      } catch {
        /* ignore */
      }
      return;
    }
    // Remove only when we actually dispatch: a StrictMode mount → cleanup →
    // remount cycle cancels this timeout, and the item must survive for the
    // second mount to consume.
    const t = setTimeout(() => {
      try {
        sessionStorage.removeItem("ij_pending_workflow");
      } catch {
        /* ignore */
      }
      window.dispatchEvent(new CustomEvent("ij:load-workflow", { detail: def }));
      window.scrollTo({ top: 0, behavior: "smooth" });
    }, 80);
    return () => clearTimeout(t);
  }, []);

  // v1.316.0 (UX wave 4): the builder's conversation lives HERE, so the quick
  // box above the canvas and the "Build with chat" card below are two doors
  // into ONE send (one POST /workflows/generate, one thread) — never a second
  // generator path.
  const builder = useWorkflowBuilder();

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Workflows"
          subtitle="Wire agents into a visual, multi-step workflow, then run it. Describe one below, or send a terminal session here with its → Workflow button."
        />
      </Reveal>
      {/* v1.316.0 (UX wave 4): the easy path before the power editor — with
          no saved workflows yet, describe one in words or pick a starter
          right here; the canvas below is unchanged. */}
      <QuickStart builder={builder} />
      <Reveal>
        <WorkflowCanvas />
        {/* v1.355.0 (G65): a workflow's agent steps run unattended (even a
            Run you press: nobody is asked in a chat), so an ask waits 5
            minutes, then that step is skipped. Said under the editor where
            a workflow is made and saved. */}
        <UnattendedAskNote className="mt-2 px-1" />
      </Reveal>
      {/* v1.222.0: the saved workflows, visible — with Load and Delete on
          every row. Delete used to exist only as a hover icon inside the
          canvas's Load ▾ dropdown, which the user could not find. */}
      <Reveal>
        <SavedWorkflows />
      </Reveal>
      <Reveal>
        <StarterTemplates />
      </Reveal>
      <Reveal>
        <div id="build-with-chat" className="scroll-mt-4">
          <WorkflowBuilderChat builder={builder} />
        </div>
      </Reveal>
      <Reveal>
        <RunHistory />
      </Reveal>
    </PageShell>
  );
}

/* -------------------------------------------------------------------------- */
/*  Quick start (v1.316.0): describe it, or pick a starter — above the editor  */
/* -------------------------------------------------------------------------- */

/** The easy path, shown ABOVE the canvas while the user has no saved
 *  workflows (UX wave 4: the viewport-tall editor used to hide both easy paths
 *  below the fold). Two doors, no new machinery:
 *   - "Describe a workflow" sends through the page's ONE builder (`builder.
 *     send` — the same POST, the same thread "Build with chat" shows);
 *   - a starter button fires the same `ij:load-workflow` event the Templates
 *     card fires, and saves nothing — the user presses Save.
 *  The describe door is NOT save-free: POST /workflows/generate saves the
 *  workflow it builds (daemon `_build_workflow` → `store.save`) before it
 *  replies, so this box never says "nothing is saved" about it — the
 *  daemon's own reply ("Built X … Loaded into the editor") is the line.
 *  Shown on the same rule the Templates card uses to expand itself: only once
 *  /workflows has ANSWERED with none (loading/offline = unknown = hidden). It
 *  reads the list once per visit, so it never vanishes mid-task when the
 *  first workflow is saved. */
function QuickStart({ builder }: { builder: WorkflowBuilder }) {
  const { data, error, loading } = useApi<{ workflows: unknown[] }>("/workflows");
  const saved = data?.workflows;
  const none = !loading && !error && Array.isArray(saved) && saved.length === 0;
  const [text, setText] = useState("");
  // Index in the builder thread where this box's last message landed, so the
  // reply shown here is the one to THIS box's request.
  const [sentAt, setSentAt] = useState<number | null>(null);
  const [loaded, setLoaded] = useState<string | null>(null);
  const inputId = useId();

  if (!none) return null;

  const answer =
    sentAt !== null && builder.messages[sentAt + 1]?.role === "assistant"
      ? builder.messages[sentAt + 1]
      : null;
  // The builder's reply is markdown ("Built **name** …"); this one line reads
  // it as plain words (the card below keeps the full reply).
  const reply = answer ? plainText(answer.content) : null;

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const msg = text.trim();
    if (!msg || builder.busy) return;
    setSentAt(builder.messages.length);
    setLoaded(null);
    setText("");
    void builder.send(msg);
  }

  function loadStarter(s: StarterWorkflow) {
    window.dispatchEvent(new CustomEvent("ij:load-workflow", { detail: starterLoadDetail(s) }));
    setLoaded(s.title);
    setSentAt(null);
  }

  function showChat() {
    document.getElementById("build-with-chat")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  const ready = !builder.busy && !!text.trim();

  return (
    <Reveal>
      {/* v1.329.0 (calm chat wave 9, K3): the page's ONE card, drawn like the
          chat composer: a borderless box inside a hairline-edged card, and
          Build it quiet until there is something to build. The label is tied
          to the box by useId (the v1.316.0 rule), in sentence case. */}
      <section data-testid="workflow-describe" className="space-y-2">
        <form
          onSubmit={submit}
          data-testid="workflow-describe-card"
          className={`rounded-[20px] bg-ink-800 ${COMPOSER_CARD_EDGE}`}
        >
          <label
            htmlFor={inputId}
            className="flex items-center gap-1.5 px-4 pt-3 text-[12px] font-medium text-zinc-400"
          >
            <Sparkles size={12} aria-hidden /> Describe a workflow
          </label>
          <div className="flex items-center gap-2 pb-2 pl-2 pr-2">
            <input
              id={inputId}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="e.g. research a topic, draft a summary, then review it"
              className="min-w-0 flex-1 bg-transparent px-2 py-2 text-[14px] text-zinc-100 caret-accent outline-none placeholder:text-zinc-500 disabled:opacity-60"
              disabled={builder.busy}
            />
            <button
              type="submit"
              data-testid="workflow-describe-build"
              disabled={!ready}
              className={`inline-flex h-[34px] shrink-0 items-center gap-1.5 rounded-full px-3.5 text-[13px] ${
                ready ? "btn-accent" : "cursor-not-allowed bg-white/[0.06] text-zinc-500"
              }`}
            >
              {builder.busy ? <Loader2 size={14} className="animate-spin" /> : <ArrowUp size={15} />}
              Build it
            </button>
          </div>
        </form>
        {(builder.busy && sentAt !== null) || reply ? (
          <p className="px-2 text-[12px] text-zinc-400" aria-live="polite">
            {builder.busy && sentAt !== null ? (
              "Building the workflow…"
            ) : (
              <>
                {reply}{" "}
                <button
                  type="button"
                  onClick={showChat}
                  className="text-accent-soft underline-offset-2 hover:underline"
                >
                  Refine it in Build with chat
                </button>
              </>
            )}
          </p>
        ) : null}
        <div className="flex flex-wrap items-center gap-1 px-1">
          <span className="px-1 text-[12px] text-zinc-500">Or start from a template:</span>
          {STARTERS.map((s) => (
            <button
              key={s.name}
              type="button"
              onClick={() => loadStarter(s)}
              title={s.blurb}
              className={WF_CHIP}
            >
              {s.title}
            </button>
          ))}
        </div>
        {loaded && (
          <p className="px-2 text-[12px] text-zinc-500" aria-live="polite">
            Loaded “{loaded}” into the editor below. Press Save to keep it.
          </p>
        )}
      </section>
    </Reveal>
  );
}

/* -------------------------------------------------------------------------- */
/*  Build-with-chat: describe a workflow, an agent builds it into the editor   */
/* -------------------------------------------------------------------------- */

type WfStep = { name: string; agent: string; task: string; tool: string | null };
type ChatMsg = { role: "user" | "assistant"; content: string };

const EXAMPLES = [
  "Research a topic, draft a summary, then review it",
  "Pull my open tasks, prioritize them, and write a plan for today",
  "Read a folder of docs, extract the key points, and save a brief",
];

/** v1.316.0: the builder chat's state, lifted to the page so the quick box
 *  above the canvas sends through the SAME `send` (and lands in the same
 *  thread) as the card's own box. Behaviour is the pre-v1.316.0 component's,
 *  moved verbatim. */
type WorkflowBuilder = {
  messages: ChatMsg[];
  busy: boolean;
  send: (text: string) => Promise<void>;
};

function useWorkflowBuilder(): WorkflowBuilder {
  const [messages, setMessages] = useState<ChatMsg[]>([]);
  const [busy, setBusy] = useState(false);
  const builderBusyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      builderBusyRef.current = false;
    };
  }, []);
  // The workflow currently loaded in the editor (name + steps). Sent back on a
  // follow-up so /workflows/generate REFINES it instead of minting a new one.
  const currentRef = useRef<{ name: string; steps: WfStep[] } | null>(null);
  // Track what the canvas has loaded (via Load, terminal handoff, or a prior
  // generate) so refinements carry the current workflow as context.
  useEffect(() => {
    const onChanged = (e: Event) => {
      const d = (e as CustomEvent).detail as
        | { name?: string; steps?: WfStep[] }
        | undefined;
      if (d?.name)
        currentRef.current = {
          name: d.name,
          steps: Array.isArray(d.steps) ? d.steps : [],
        };
    };
    window.addEventListener("ij:workflow-changed", onChanged);
    return () => window.removeEventListener("ij:workflow-changed", onChanged);
  }, []);

  async function send(text: string) {
    const msg = text.trim();
    if (!msg || builderBusyRef.current || busy) return;
    builderBusyRef.current = true;
    setMessages((m) => [...m, { role: "user", content: msg }]);
    setBusy(true);
    try {
      const cur = currentRef.current;
      const res = await post<{ name: string; description: string; steps: WfStep[]; reply: string }>(
        "/workflows/generate",
        // On a follow-up, hand the daemon the loaded workflow so it refines it.
        cur
          ? { description: msg, current: cur.steps, name: cur.name }
          : { description: msg },
      );
      if (!mountedRef.current) return;
      currentRef.current = { name: res.name, steps: res.steps };
      // Load the generated steps into the editor above (WorkflowCanvas listens
      // for this event and rebuilds its graph — the same code path as "Load").
      window.dispatchEvent(
        new CustomEvent("ij:load-workflow", {
          detail: {
            name: res.name,
            description: res.description,
            steps_json: JSON.stringify(res.steps),
          },
        }),
      );
      setMessages((m) => [...m, { role: "assistant", content: res.reply }]);
    } catch (err) {
      if (!mountedRef.current) return;
      let reply = "Something went wrong building that workflow.";
      if (err instanceof ApiError) {
        if (err.status === 422)
          reply = "I couldn't turn that into a workflow. Try describing the steps more concretely.";
        else if (err.status === 0) reply = couldntWhileNoAnswer("build that workflow");
        else reply = err.message;
      }
      setMessages((m) => [...m, { role: "assistant", content: reply }]);
    } finally {
      builderBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return { messages, busy, send };
}

function WorkflowBuilderChat({ builder }: { builder: WorkflowBuilder }) {
  const { messages, busy } = builder;
  const [input, setInput] = useState("");
  const threadRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    threadRef.current?.scrollTo?.({ top: threadRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, busy]);

  function send(text: string) {
    if (!text.trim() || busy) return;
    setInput("");
    void builder.send(text);
  }

  const ready = !busy && !!input.trim();

  // v1.329.0 (calm chat wave 9, K3): a plain section like the rest of the
  // page. The thread reads like the chat: replies are bare prose, your own
  // message is the tinted bubble, and the examples are quiet chips.
  return (
    <CalmSection title="Build with chat">
      <p className="mb-3 px-1 text-[12px] text-zinc-500">
        Describe a process and the agent builds the steps into the editor above. For example,{" "}
        <span className="text-zinc-400">“research a topic, draft a summary, then review it.”</span>
      </p>

      <div ref={threadRef} className="mb-3 max-h-72 space-y-3 overflow-y-auto px-1">
        {messages.length === 0 && !busy ? (
          <div className="space-y-1.5">
            <div className="text-[12px] text-zinc-500">Try one of these:</div>
            <div className="-ml-1 flex flex-wrap gap-1">
              {EXAMPLES.map((ex) => (
                <button key={ex} type="button" onClick={() => send(ex)} className={WF_CHIP}>
                  {ex}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((m, i) => (
            <div key={i} className={`flex ${m.role === "user" ? "justify-end" : ""}`}>
              <div
                className={`whitespace-pre-wrap text-[13px] leading-relaxed ${
                  m.role === "user"
                    ? "max-w-[80%] rounded-2xl bg-accent/[0.1] px-3 py-2 text-zinc-100"
                    : "max-w-full text-zinc-300"
                }`}
              >
                {m.content}
              </div>
            </div>
          ))
        )}
        {busy && (
          <div className="flex items-center gap-2 text-[12px] text-zinc-500">
            <Loader2 size={13} className="animate-spin" /> Building the workflow…
          </div>
        )}
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
        className="flex items-end gap-2"
      >
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send(input);
            }
          }}
          rows={2}
          placeholder="Describe the workflow you want… (Enter to send, Shift+Enter for a new line)"
          className="field flex-1 resize-y text-[13px]"
          disabled={busy}
        />
        <button
          type="submit"
          disabled={!ready}
          className={ready ? WF_GHOST_ON : WF_GHOST}
        >
          {busy ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
          Build
        </button>
      </form>
    </CalmSection>
  );
}

/* -------------------------------------------------------------------------- */
/*  Starter templates: five real workflows, one click to load onto the canvas  */
/* -------------------------------------------------------------------------- */

function StarterTemplates() {
  // Whether the user has ANY saved workflows decides prominence: none → the
  // catalog is the empty state (expanded cards); some → a collapsed Templates
  // section they can open. Loading or offline means saved defs are UNKNOWN —
  // auto-expanding there would assert "you have nothing yet" on a guess, so
  // unknown stays collapsed (the toggle still works).
  const { data, error, loading } = useApi<{ workflows: unknown[] }>("/workflows");
  const saved = data?.workflows;
  const hasSaved = Array.isArray(saved) && saved.length > 0;
  const [userToggle, setUserToggle] = useState<boolean | null>(null);
  const expanded = userToggle ?? (!loading && !error && !hasSaved);
  // Which starter was last loaded — feedback that the click did something,
  // and where it went (the canvas above, NOT the saved list).
  const [loadedName, setLoadedName] = useState<string | null>(null);

  function loadStarter(s: StarterWorkflow) {
    // Same event (and detail shape) as the terminal "→ Workflow" handoff: the
    // canvas rebuilds its graph from `steps`. Deliberately NOT auto-saved —
    // the user reviews/edits and presses Save themselves (suggest-don't-act).
    window.dispatchEvent(
      new CustomEvent("ij:load-workflow", { detail: starterLoadDetail(s) }),
    );
    setLoadedName(s.name);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  // v1.329.0 (calm chat wave 9, K3): a plain section; each template is a row
  // over a hairline (title, what it does, a quiet Load), not a boxed tile.
  return (
    <CalmSection
      title="Templates"
      right={
        <button type="button" onClick={() => setUserToggle(!expanded)} className={WF_GHOST_SM}>
          {expanded ? "Hide" : `Show ${STARTERS.length}`}
        </button>
      }
    >
      {!expanded ? (
        <p className="px-1 text-[12px] text-zinc-500">
          {STARTERS.length} starter workflows: client intake, month-end close,
          weekly digest and more. Load one onto the canvas and make it yours.
        </p>
      ) : (
        <>
          {!hasSaved && !loading && !error && (
            <p className="mb-2 px-1 text-[12px] text-zinc-500">
              No saved workflows yet. Start from one of these. Loading a
              template only fills the editor above, and nothing is saved until
              you press Save.
            </p>
          )}
          <ul data-testid="workflow-templates" className="divide-y divide-white/[0.06]">
            {STARTERS.map((s) => (
              <li
                key={s.name}
                className="flex flex-col gap-2 px-1 py-2.5 sm:flex-row sm:items-start sm:gap-4"
              >
                <div className="min-w-0 flex-1">
                  <div className="text-[13px] font-medium text-zinc-100">{s.title}</div>
                  <div className="mt-0.5 text-[11px] text-zinc-500">{starterKindSummary(s)}</div>
                  <p className="mt-1 text-[12px] leading-relaxed text-zinc-400">{s.blurb}</p>
                </div>
                <div className="flex shrink-0 items-center gap-2 sm:flex-col sm:items-end">
                  <button
                    type="button"
                    onClick={() => loadStarter(s)}
                    className={`${WF_GHOST_SM} -ml-2 sm:ml-0`}
                  >
                    Load into editor
                  </button>
                  {loadedName === s.name && (
                    <span className="text-[11px] text-zinc-500">
                      Loaded above. Press Save to keep it.
                    </span>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </CalmSection>
  );
}

/* -------------------------------------------------------------------------- */
/*  Run history                                                                */
/* -------------------------------------------------------------------------- */

type StepOut = {
  session_id?: string | null;
  status?: string;
  summary?: string;
  tool?: string | null;
};

/** The ordered step definitions the run was created with — the ONE shared
 *  step shape (v1.170.0); this file used to keep its own two-field copy.
 *  isLiveRun / runBadgeTone / stepKindHint live in workflow/starters.ts (a
 *  page file may export nothing beyond its default). */
function parseStepDefs(r: WorkflowRun): Partial<WorkflowStep>[] {
  try {
    const p = JSON.parse(String((r as { steps_json?: string }).steps_json ?? "[]"));
    return Array.isArray(p) ? p : [];
  } catch {
    return [];
  }
}

/** The per-step outputs the engine wrote as it ran (stepName → result). */
function parseStepOuts(r: WorkflowRun): Record<string, StepOut> {
  try {
    const p = JSON.parse(String((r as { outputs_json?: string }).outputs_json ?? "{}"));
    return p && typeof p === "object" && !Array.isArray(p) ? p : {};
  } catch {
    return {};
  }
}

/** v1.455.0 (Wave F, item 16): the FIRST failed step of a run, in plan
 *  order — its name and the first line of what it said — so a failed row
 *  says why without being opened. Null when no step failed. */
function firstFailedStep(r: WorkflowRun): { name: string; words: string } | null {
  const defs = parseStepDefs(r);
  const outs = parseStepOuts(r);
  for (let i = 0; i < defs.length; i++) {
    const nm = defs[i].name?.trim() || `step-${i + 1}`;
    const o = outs[nm];
    if (o?.status === "failed") {
      const first = String(o.summary ?? "")
        .split("\n")
        .map((s) => s.trim())
        .find(Boolean);
      const line = summaryLine(first ?? "").trim().slice(0, 240);
      return { name: nm, words: line };
    }
  }
  return null;
}

/** v1.455.0 (Wave F, item 16): the inputs a run was started with (each one
 *  is a pre-seeded output of kind "input"), so Run again starts it the same
 *  way. */
function runInputs(r: WorkflowRun): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(parseStepOuts(r))) {
    const rec = v as StepOut & { kind?: unknown };
    if (rec && rec.kind === "input" && typeof rec.summary === "string") out[k] = rec.summary;
  }
  return out;
}

/** v1.455.0: a run that ended short of the job — failed, or a step failed. */
const FAILED_RUN = new Set(["failed", "completed_with_failures"]);

/** A waiting run's parked question (v1.121.0). */
function parseWaiting(r: WorkflowRun): { question?: string } | null {
  try {
    const w = JSON.parse(String((r as { waiting_json?: string }).waiting_json || ""));
    return w && typeof w === "object" ? (w as { question?: string }) : null;
  } catch {
    return null;
  }
}

/** Run-level honesty notes (v1.225.0, `notes_json`): what the engine decided
 *  silently before — chiefly "the pinned project's folder is missing, steps
 *  ran in a scratch workspace". Absent on an older daemon → []. */
function parseNotes(r: WorkflowRun): string[] {
  try {
    const n = JSON.parse(String((r as { notes_json?: string }).notes_json ?? "[]"));
    return Array.isArray(n) ? n.map(String).filter(Boolean) : [];
  } catch {
    return [];
  }
}

/** Count the sessions a run spawned — from `session_ids_json`, falling back to
 *  the per-step outputs (each completed step carries its session id). */
function sessionCount(r: WorkflowRun): number {
  try {
    const arr = JSON.parse(String(r.session_ids_json ?? "[]"));
    if (Array.isArray(arr) && arr.length) return arr.length;
  } catch {
    /* fall through */
  }
  return Object.values(parseStepOuts(r)).filter((o) => o?.session_id).length;
}

/** Best-available timestamp (the daemon record uses `started_at`). */
function runTimestamp(r: WorkflowRun): string | null {
  const raw = (r.started_at ?? r.finished_at ?? r.created_at) as
    | string
    | null
    | undefined;
  return raw ?? null;
}

// 09-c: "workflow.waiting_until" — a run parked on a Wait until shows at once.
const FINISH_EVENTS = { types: ["workflow.completed", "workflow.waiting", "workflow.waiting_until"] };

function RunHistory() {
  // Newest-first, capped server-side.
  const { data, error, loading, reload } = useApi<{ runs: WorkflowRun[] }>(
    "/workflows/runs?limit=50",
  );
  const [expanded, setExpanded] = useState<string | null>(null);
  // The human gate (v1.121.0): per-run answer drafts for parked (waiting) runs.
  const [answerDraft, setAnswerDraft] = useState<Record<string, string>>({});
  const [answeringId, setAnsweringId] = useState<string | null>(null);
  const [answerErr, setAnswerErr] = useState<string | null>(null);
  // Resume-from-interrupted (v1.170.0, contract 4).
  const [resumingRunId, setResumingRunId] = useState<string | null>(null);
  const resumeRef = useRef(false);
  const [resumeErr, setResumeErr] = useState<{ id: string; message: string } | null>(
    null,
  );
  // v1.449.0 (plan 0h.5 item 12): Stop on every live row — the canvas's own
  // `cancelRun` (POST /workflows/runs/{id}/cancel), the same plain word.
  const [stoppingRunId, setStoppingRunId] = useState<string | null>(null);
  const stopRef = useRef(false);
  const [stopErr, setStopErr] = useState<{ id: string; message: string } | null>(null);
  // v1.455.0 (Wave F, item 16): "Run again" on a failed row — the saved
  // workflow by name (POST /workflows/run, the canvas's own Run), with the
  // inputs this run was started with.
  const [rerunningId, setRerunningId] = useState<string | null>(null);
  const rerunRef = useRef(false);
  const [rerunNote, setRerunNote] = useState<{ id: string; message: string; ok: boolean } | null>(null);
  const answeringRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      resumeRef.current = false;
      stopRef.current = false;
      rerunRef.current = false;
      answeringRef.current = false;
    };
  }, []);

  async function resumeRun(runId: string) {
    if (resumeRef.current || resumingRunId) return;
    resumeRef.current = true;
    setResumingRunId(runId);
    setResumeErr(null);
    try {
      await post(`/workflows/runs/${encodeURIComponent(runId)}/resume`, {});
      if (!mountedRef.current) return;
      reload();
    } catch (e) {
      if (!mountedRef.current) return;
      // 409 = the run is no longer interrupted (finished, or already resumed
      // elsewhere) — the server's message says which; show it, don't guess.
      setResumeErr({
        id: runId,
        message: e instanceof ApiError ? e.message : String(e),
      });
      // The 409 is proof our local record is STALE ("interrupted" is terminal,
      // so no poll would ever correct it) — refetch so the row agrees with the
      // error message beside it instead of keeping a clickable Resume button.
      reload();
    } finally {
      resumeRef.current = false;
      if (mountedRef.current) setResumingRunId(null);
    }
  }

  async function stopRun(runId: string) {
    if (stopRef.current || stoppingRunId) return;
    stopRef.current = true;
    setStoppingRunId(runId);
    setStopErr(null);
    try {
      await post(`/workflows/runs/${encodeURIComponent(runId)}/cancel`, {});
      if (!mountedRef.current) return;
      // The row follows: a waiting run is "cancelled" at once, a running one
      // reads "Stopping" until the engine ends it between steps (the live
      // poll lands the final state).
      reload();
    } catch (e) {
      if (!mountedRef.current) return;
      // 409 = the run already ended ("run already completed"): the server's
      // words, and a refetch so the row agrees with them instead of keeping
      // a Stop that can do nothing.
      setStopErr({ id: runId, message: e instanceof ApiError ? e.message : String(e) });
      reload();
    } finally {
      stopRef.current = false;
      if (mountedRef.current) setStoppingRunId(null);
    }
  }

  async function runAgain(r: WorkflowRun) {
    const runId = String(r.id ?? "");
    if (rerunRef.current || rerunningId || !r.workflow_name) return;
    rerunRef.current = true;
    setRerunningId(runId);
    setRerunNote(null);
    try {
      const inputs = runInputs(r);
      await post("/workflows/run", {
        name: r.workflow_name,
        ...(Object.keys(inputs).length ? { inputs } : {}),
      });
      if (!mountedRef.current) return;
      setRerunNote({ id: runId, message: "Started again. The new run is at the top.", ok: true });
      reload();
    } catch (e) {
      if (!mountedRef.current) return;
      const f = failureOf(e);
      setRerunNote({
        id: runId,
        message: serverSentence(f) ? f.message ?? "" : couldnt("run it again", f),
        ok: false,
      });
    } finally {
      rerunRef.current = false;
      if (mountedRef.current) setRerunningId(null);
    }
  }

  async function submitAnswer(runId: string) {
    const text = (answerDraft[runId] ?? "").trim();
    if (!text || answeringRef.current || answeringId) return;
    answeringRef.current = true;
    setAnsweringId(runId);
    setAnswerErr(null);
    try {
      await post(`/workflows/runs/${encodeURIComponent(runId)}/answer`, {
        answer: text,
      });
      if (!mountedRef.current) return;
      setAnswerDraft((d) => ({ ...d, [runId]: "" }));
      reload();
    } catch (e) {
      if (!mountedRef.current) return;
      setAnswerErr(e instanceof ApiError ? e.message : String(e));
    } finally {
      answeringRef.current = false;
      if (mountedRef.current) setAnsweringId(null);
    }
  }

  // Refetch the moment a workflow finishes (the engine emits workflow.completed).
  // v1.333.0: only these two types reach this window.
  const { events } = useEvents(50, FINISH_EVENTS);
  const lastCompleted = events.find(
    (e) =>
      e.type === "workflow.completed" ||
      e.type === "workflow.waiting" ||
      e.type === "workflow.waiting_until",
  );
  useEffect(() => {
    if (lastCompleted) reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastCompleted?.id]);

  const offline = error && error.status === 0;
  const runs = data?.runs ?? [];

  // While any run is live (running / waiting / resuming — the shared
  // WORKFLOW_RUN_TERMINAL set decides), keep the table fresh: a resumed run's
  // progress emits no workflow.completed until the END, so events alone leave
  // the history stale for the whole run.
  // 09-c: a run that WAITS until something (for up to 30 days) is not work
  // in hand: with only such runs live, the table is read once a minute.
  const hasLive = runs.some((r) => isLiveRun(r) && r.status !== WAITING_UNTIL);
  const hasWaitOnly = !hasLive && runs.some((r) => r.status === WAITING_UNTIL);
  // v1.250.0 (S-09): only while the window is visible — a minimised dashboard
  // refetched the run table every 5 s for as long as anything was live.
  useVisibleInterval(reload, hasLive ? 5000 : WAIT_POLL_MS, hasLive || hasWaitOnly);

  // Newest first (records carry a started_at timestamp).
  const ordered = [...runs].sort((a, b) => {
    const ta = new Date(runTimestamp(a) ?? 0).getTime();
    const tb = new Date(runTimestamp(b) ?? 0).getTime();
    return tb - ta;
  });

  // v1.329.0 (calm chat wave 9, K3): a plain section with sentence-case
  // column names; the notes and the waiting ask are tone lines, not boxes.
  return (
    <CalmSection title={`Run history${runs.length ? ` · ${runs.length}` : ""}`}>
      {loading && !data ? (
        <SkeletonRows rows={4} />
      ) : error && !data ? (
        <div className="flex flex-wrap items-center gap-2 py-2">
          <LoadFailedLine thing="Run history" error={error} onRetry={reload} className="text-sm text-zinc-500" />
          {offline && (
            <button
              type="button"
              onClick={reload}
              className="rounded text-sm text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
            >
              Try again
            </button>
          )}
        </div>
      ) : ordered.length === 0 ? (
        <Empty icon={<History size={22} />}>
          No workflow runs yet. Run a workflow above to see it here.
        </Empty>
      ) : (
        <div className="-mx-1 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b hairline text-[12px] text-zinc-500">
                <th className="px-2 py-2.5 font-medium" />
                <th className="px-2 py-2.5 font-medium">Workflow</th>
                <th className="px-2 py-2.5 font-medium">Status</th>
                <th className="px-2 py-2.5 font-medium">Sessions</th>
                <th className="px-2 py-2.5 font-medium">When</th>
              </tr>
            </thead>
            <tbody>
              {ordered.map((r, i) => {
                const ts = runTimestamp(r);
                const n = sessionCount(r);
                const key = String(r.id ?? `${r.workflow_name}-${i}`);
                const defs = parseStepDefs(r);
                const outs = parseStepOuts(r);
                const isOpen = expanded === key;
                const canExpand = defs.length > 0;
                return (
                  <Fragment key={key}>
                    <tr
                      onClick={() =>
                        canExpand && setExpanded(isOpen ? null : key)
                      }
                      className={`border-b border-white/[0.06] last:border-0 hover:bg-white/[0.03] ${
                        canExpand ? "cursor-pointer" : ""
                      }`}
                    >
                      <td className="px-2 py-2.5 text-zinc-500">
                        {canExpand && (
                          <button
                            type="button"
                            aria-expanded={isOpen}
                            aria-label={`${isOpen ? "Hide" : "Show"} step outputs for ${r.workflow_name || "workflow run"}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              setExpanded(isOpen ? null : key);
                            }}
                            className="inline-flex items-center rounded p-0.5 text-zinc-500 hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
                          >
                            <ChevronRight
                              size={14}
                              aria-hidden="true"
                              className={`transition-transform ${isOpen ? "rotate-90" : ""}`}
                            />
                          </button>
                        )}
                      </td>
                      <td className="px-2 py-2.5 text-zinc-100">
                        {r.workflow_name || "—"}
                        {/* Next leaps 44-b: a run another app (Claude
                            desktop, Claude Code, Codex) started after your
                            card says so ("From Claude desktop", the origin
                            chip's words), from its record's started_by. */}
                        {appOriginLabel(String(r.started_by ?? "")) ? (
                          <span data-testid="run-from-app" className="ml-2 text-xs text-zinc-500">
                            {appOriginLabel(String(r.started_by ?? ""))}
                          </span>
                        ) : null}
                        {/* Idea 39 (39-a): run from a chat, its end is
                            reported there; while it runs, Stop reporting. */}
                        {isLiveRun(r) && r.id != null ? (
                          <ReportsTo kind="workflow" id={String(r.id)} to={r.reports_to} onChanged={reload} />
                        ) : null}
                      </td>
                      <td className="px-2 py-2.5">
                        <div className="flex flex-wrap items-center gap-2">
                          {/* v1.352.0 (G17): the run's state in the ONE
                              table's words ("Working", "Done", "Stopped" in
                              slate, "Waiting for you"), never the raw id;
                              runBadgeTone still decides the live tones. */}
                          <Badge
                            variant="calm"
                            value={statusWords(r.status || "unknown").word}
                            tone={runBadgeTone(r.status) ?? statusWords(r.status).tone}
                            keepCase
                          />
                          {r.status === "interrupted" && r.id != null && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                void resumeRun(String(r.id));
                              }}
                              disabled={resumingRunId != null}
                              className={WF_GHOST_ON_SM}
                            >
                              {resumingRunId === String(r.id)
                                ? "Resuming…"
                                : "Resume"}
                            </button>
                          )}
                          {/* v1.449.0 (plan 0h.5 item 12): every live row can
                              be stopped from here, like the canvas's Stop. A
                              run already stopping shows its state alone. */}
                          {isLiveRun(r) && r.status !== "cancelling" && r.id != null && (
                            <button
                              type="button"
                              data-testid={`run-stop-${String(r.id)}`}
                              // (review) a run parked on the user is stopped
                              // without an answer: the press says so.
                              title={
                                r.status === "waiting"
                                  ? "Stops the run now; the question it is waiting on is dropped."
                                  : r.status === WAITING_UNTIL
                                    ? "Stops the run now; it stops waiting and does nothing more."
                                    : "Stops the run before its next step."
                              }
                              onClick={(e) => {
                                e.stopPropagation();
                                void stopRun(String(r.id));
                              }}
                              disabled={stoppingRunId != null}
                              className={WF_GHOST_ON_SM}
                            >
                              {stoppingRunId === String(r.id) ? "Stopping…" : "Stop"}
                            </button>
                          )}
                          {/* v1.455.0 (Wave F, item 16): a failed run starts
                              again from here, as the canvas's Run does. */}
                          {FAILED_RUN.has(r.status ?? "") && r.workflow_name && r.id != null && (
                            <button
                              type="button"
                              data-testid={`run-again-${String(r.id)}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                void runAgain(r);
                              }}
                              disabled={rerunningId != null}
                              className={WF_GHOST_ON_SM}
                            >
                              {rerunningId === String(r.id) ? "Starting…" : "Run again"}
                            </button>
                          )}
                        </div>
                        {(() => {
                          // 09-c: what a waiting run waits for, on the
                          // collapsed row (its own line).
                          const line = waitingUntilLine(r);
                          if (!line) return null;
                          return (
                            <p
                              data-testid={`run-wait-line-${String(r.id)}`}
                              className="mt-1 max-w-[36rem] text-[12px] text-zinc-400 [overflow-wrap:anywhere]"
                            >
                              {line} It carries on by itself.
                            </p>
                          );
                        })()}
                        {(() => {
                          // v1.455.0 (Wave F, item 16): why it failed, on the
                          // collapsed row — the first failed step's words.
                          if (!FAILED_RUN.has(r.status ?? "")) return null;
                          const ff = firstFailedStep(r);
                          if (!ff) return null;
                          return (
                            <p
                              data-testid={`run-failed-step-${String(r.id)}`}
                              className="mt-1 max-w-[36rem] truncate text-[12px] text-tone-danger"
                              title={ff.words || undefined}
                            >
                              {ff.words ? `${ff.name} failed: ${ff.words}` : `${ff.name} failed.`}
                            </p>
                          );
                        })()}
                        {rerunNote && rerunNote.id === String(r.id) && (
                          <p
                            data-testid={`run-again-note-${String(r.id)}`}
                            role="status"
                            className={`mt-1 text-[12px] ${rerunNote.ok ? "text-zinc-400" : "text-tone-danger"}`}
                          >
                            {rerunNote.message}
                          </p>
                        )}
                        {resumeErr && resumeErr.id === String(r.id) && (
                          <p role="alert" className="mt-1 text-[12px] text-tone-danger">
                            {resumeErr.message}
                          </p>
                        )}
                        {stopErr && stopErr.id === String(r.id) && (
                          <p role="alert" data-testid={`run-stop-error-${String(r.id)}`} className="mt-1 text-[12px] text-tone-danger">
                            {stopErr.message}
                          </p>
                        )}
                      </td>
                      <td className="px-2 py-2.5 text-zinc-400">
                        {n} session{n === 1 ? "" : "s"}
                      </td>
                      <td className="px-2 py-2.5 text-zinc-500">
                        {ts ? timeAgo(ts) : "—"}
                      </td>
                    </tr>
                    {isOpen && (
                      <tr className="border-b border-white/[0.06]">
                        <td colSpan={5} className="px-3 pb-3 pt-1">
                          {parseNotes(r).map((note) => (
                            <p
                              key={note}
                              data-testid="run-note"
                              className="mb-2 text-[13px] leading-relaxed text-tone-warn"
                            >
                              {note}
                            </p>
                          ))}
                          {r.status === "interrupted" && (
                            <div className="mb-2 text-[12px] text-tone-warn">
                              This run was interrupted (Iron Jarvis restarted
                              mid-run). The steps below show how far it got.
                              Resume continues from the first unfinished step.
                            </div>
                          )}
                          {r.status === "waiting" && (
                            <div className="mb-3">
                              <p className="text-[13px] text-tone-warn">
                                {parseWaiting(r)?.question ??
                                  "This run is waiting for your answer."}
                              </p>
                              <div className="mt-1.5 flex items-center gap-1.5">
                                <input
                                  value={answerDraft[String(r.id)] ?? ""}
                                  disabled={answeringId === String(r.id)}
                                  onChange={(e) =>
                                    setAnswerDraft((d) => ({
                                      ...d,
                                      [String(r.id)]: e.target.value,
                                    }))
                                  }
                                  onKeyDown={(e) => {
                                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                                    if (e.key === "Enter")
                                      void submitAnswer(String(r.id));
                                  }}
                                  onClick={(e) => e.stopPropagation()}
                                  placeholder="Type your answer. The run continues from here."
                                  aria-label="Answer the workflow"
                                  className="field flex-1 py-1.5 text-[13px]"
                                />
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    void submitAnswer(String(r.id));
                                  }}
                                  disabled={
                                    answeringId === String(r.id) ||
                                    !(answerDraft[String(r.id)] ?? "").trim()
                                  }
                                  className={WF_GHOST_ON_SM}
                                >
                                  {answeringId === String(r.id)
                                    ? "Sending…"
                                    : "Answer"}
                                </button>
                              </div>
                              {answerErr && (
                                <p role="alert" className="mt-1 text-[12px] text-tone-danger">
                                  {answerErr}
                                </p>
                              )}
                            </div>
                          )}
                          <ol className="divide-y divide-white/[0.06]">
                            {defs.map((d, di) => {
                              const nm = d.name?.trim() || `step-${di + 1}`;
                              const o = outs[nm];
                              // Idea 09: a block a finished run ended inside
                              // reads Stopped, never Working.
                              const st0 = blockStatus(o?.status, !isLiveRun(r)) || "pending";
                              // 09-c: the step a run waits on reads "Waiting",
                              // never "Waiting for you".
                              const st = st0 === "waiting" && r.status === WAITING_UNTIL ? WAITING_UNTIL : st0;
                              const failed = st === "failed";
                              return (
                                <li
                                  key={`${nm}-${di}`}
                                  className="py-2"
                                >
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-white/[0.05] text-[11px] font-medium text-zinc-400">
                                      {di + 1}
                                    </span>
                                    <span className="text-[13px] font-medium text-zinc-100">
                                      {nm}
                                    </span>
                                    {(d.kind ?? "agent") === "agent" &&
                                      d.agent && (
                                        <span className="text-[11px] text-zinc-500">
                                          · {d.agent}
                                        </span>
                                      )}
                                    {stepKindHint(d) && (
                                      <span className="text-[11px] text-zinc-500">
                                        · {stepKindHint(d)}
                                      </span>
                                    )}
                                    <Badge
                                      variant="calm"
                                      value={statusWords(st).word}
                                      tone={statusWords(st).tone}
                                      keepCase
                                    />
                                  </div>
                                  {o?.summary && (
                                    <p
                                      className={`mt-1.5 whitespace-pre-wrap text-[12px] leading-relaxed ${
                                        failed ? "text-tone-danger" : "text-zinc-400"
                                      }`}
                                    >
                                      {o.summary}
                                    </p>
                                  )}
                                  {/* Idea 09 (09-a): a For each's row per
                                      item, an If's path and its steps. */}
                                  {isBlockKind(String(d.kind ?? "")) && (
                                    <BlockRunDetail
                                      name={nm}
                                      kind={String(d.kind)}
                                      steps={d.steps}
                                      elseSteps={d.else_steps}
                                      outputs={outs as Record<string, { status?: string; summary?: string }>}
                                      ended={!isLiveRun(r)}
                                    />
                                  )}
                                </li>
                              );
                            })}
                          </ol>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </CalmSection>
  );
}
