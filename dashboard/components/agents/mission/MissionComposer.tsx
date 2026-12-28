"use client";

// NEW TASK (v1.307.0): one objective for the whole team. The user does not
// pick agents — Jarvis (a supervisor run) splits the work and hands the parts
// out; the right-hand cards show who it chose. A project is optional: picking
// one grounds the run in that project and works in its folder, exactly as a
// project task does (the daemon's create_session seam).
//
// v1.309.0 (UX/speed wave 1):
// * PREFLIGHT. When the default model is KNOWN down (unreachable, signed out,
//   or in the router's cooldown), the door says so above Start, in plain
//   words, with the way to Connections — before the user spends a paragraph
//   on a mission that will fail. Read off the app's ONE shared /health
//   (`useDaemon().health`), never a poller of its own; silent while nothing
//   is known, and softened to "could not check" when the last /health could
//   not reach the daemon (chat's stale rule). It never switches models:
//   Start still sends the objective
//   alone (the never-auto-switch rule — a local default moving to a cloud
//   API is the user's privacy decision).
// * "NEEDS YOU". A recent row whose mission (or a teammate) is parked on an
//   ask says so in amber, sorted first, instead of "Working".

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { takeMissionStart } from "@/lib/missionStart";
import { ArrowUp, FolderKanban } from "lucide-react";
import { COMPOSER_CARD_EDGE, composerChipClass } from "@/lib/composerChips";
import { ApiError, post } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { useDaemon } from "@/lib/daemon";
import type { Health, Project } from "@/lib/types";
import { clock, decodeMissions, missionRowWords, type MissionRow } from "@/lib/mission";
import { providerWords } from "@/lib/onboarding";
import { subscriptionCliFor } from "@/lib/cliSignIn";
import { CliSignInPress } from "@/components/connections/CliSignInPress";

/** One sentence when the DEFAULT provider is known not to answer, else "".
 *  Unknown is never a warning: no /health yet, no row for it, or "auto".
 *
 *  `stale` (v1.309.0 review) mirrors chat's PreflightNote: when the last
 *  /health check could not reach the daemon (`!checking && !online`, the
 *  rule `useProviderHealth` uses), the rows are the LAST KNOWN ones — so the
 *  door says it could not check the default model, never that a task "will
 *  fail" on evidence that may be minutes old. */
export function preflightProblem(
  health: Health | null | undefined,
  stale = false,
): { provider: string; text: string; signIn?: boolean } | null {
  const provider = (health?.default_provider ?? "").trim();
  if (!provider || provider === "auto") return null;
  const row = (health?.providers ?? []).find((p) => p && p.provider === provider);
  if (!row) return null;
  const wait = row.circuit?.open ? Math.max(0, Number(row.circuit.retry_in_s) || 0) : 0;
  if (row.available !== false && wait <= 0) return null;
  // Readiness 12A (G33): the default named as a person knows it ("Claude
  // Code", "your model server"), never "claude-cli" / "fleet-custom".
  const name = providerWords(provider) || provider;
  if (stale) {
    return {
      provider,
      // v1.354.0 (G59): the app's name, never "the daemon".
      text: `Iron Jarvis isn't responding, so it could not check your default model, ${name}. The model looked unavailable at the last check. If a task fails, check it on Connections.`,
    };
  }
  if (row.available === false) {
    if (row.installed && row.signed_in === false) {
      // Readiness 12A (G33): the ONE Sign in press sits under these words
      // (`signIn`), for Claude Code and Codex; nothing to type anywhere.
      const press = !!subscriptionCliFor(provider);
      return {
        provider,
        signIn: press,
        text: press
          ? `Your default model, ${name}, is installed but not signed in. A task started now will fail. Sign in first:`
          : `Your default model, ${name}, is installed but not signed in. A task started now will fail. Sign it in on Connections first.`,
      };
    }
    return {
      provider,
      text: `Your default model, ${name}, isn't reachable right now. A task started now will fail. Bring it back, or choose another default on Connections.`,
    };
  }
  return {
    provider,
    text: `Your default model, ${name}, failed repeatedly and is paused for ${wait} s. A task started now is refused. Wait, or choose another default on Connections.`,
  };
}

/** Leap 08-d: the tag on a recent objective that is one try of a goal given
 *  to the team (its row's `goal_id`). VOCABULARY.md ("A goal's try"). */
export const GOAL_TRY_TAG = "A goal's try";

/** Still open AND parked on an ask (the mission's or a teammate's). */
function parked(r: MissionRow): boolean {
  return r.waiting && (r.status === "active" || r.status === "queued");
}

/** A recent row's status word and tone — "Needs you" beats "Working" for a
 *  parked ask. v1.358.0 (lane 8A): the rail keeps no table of its own: it
 *  reads the ONE status table through lib/mission.missionRowWords, so a
 *  finished objective LEADS with its outcome ("Needs you" / "Part failed",
 *  in the warn tone) and never shows a plain "Done" over a mission whose
 *  screen and bell say part of it failed. */
function rowWords(r: MissionRow): { word: string; warn: boolean } {
  const w = missionRowWords(r);
  return { word: w.word, warn: w.tone === "amber" };
}

export function MissionComposer({
  onStarted,
  onOpen,
  fixedProject = "",
  projectName = "",
}: {
  /** The mission started — open it (inside its project when it has one). */
  onStarted: (id: string, projectId: string) => void;
  onOpen: (id: string, projectId: string) => void;
  /** v1.308.0: a PROJECT's mission screen — the project is not a choice, the
   *  recent list is that project's, and its team does the work. */
  fixedProject?: string;
  projectName?: string;
}) {
  const [objective, setObjective] = useState("");
  // v1.455.0 (readiness Wave G, item 26): a chat's "Give this to the team as
  // an objective" door put the request in this tab (lib/missionStart); it is
  // taken once, into the box — nothing starts until Start is pressed.
  useEffect(() => {
    const carried = takeMissionStart();
    if (carried) setObjective((cur) => (cur.trim() ? cur : carried));
  }, []);
  const [picked, setPicked] = useState("");
  const projectId = fixedProject || picked;
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const { data: projData } = useApi<{ projects: Project[] }>(fixedProject ? null : "/projects");
  const { data: missionData } = useApi<unknown>(
    fixedProject ? `/missions?project_id=${encodeURIComponent(fixedProject)}` : "/missions",
  );
  const projects = (projData?.projects ?? []).filter((p) => p.status !== "archived");
  // Parked missions first (a stable sort keeps newest-first inside each).
  const recent: MissionRow[] = decodeMissions(missionData)
    .map((r, i) => ({ r, i }))
    .sort((a, b) => Number(parked(b.r)) - Number(parked(a.r)) || a.i - b.i)
    .map(({ r }) => r);
  const daemon = useDaemon();
  const preflight = preflightProblem(daemon.health, !daemon.checking && !daemon.online);

  const start = async () => {
    const text = objective.trim();
    if (!text || busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const row = await post<{ id?: string }>("/missions", {
        objective: text,
        ...(projectId ? { project_id: projectId } : {}),
      });
      if (row && typeof row.id === "string" && row.id) onStarted(row.id, projectId);
      else setError("The objective may have started, but Iron Jarvis did not say which one. Check your objectives before starting it again.");
    } catch (e) {
      setError(
        e instanceof ApiError && (e.status === 404 || e.status === 405)
          ? "Restart Iron Jarvis to finish updating."
          : e instanceof Error
            ? e.message
            : "Could not start the objective.",
      );
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  const ready = !busy && Boolean(objective.trim());

  return (
    <div className="space-y-8">
      <section data-testid="mission-composer" className="space-y-3">
        <div className="px-2 text-center">
          <h1 className="text-[22px] font-medium tracking-tight text-zinc-100">
            {fixedProject
              ? `What should the ${projectName || "project"} team get done?`
              : "What should the team get done?"}
          </h1>
          <p className="mx-auto mt-1.5 max-w-[36rem] text-[13px] leading-relaxed text-zinc-400">
            {fixedProject
              ? "Give Jarvis one objective for this project. It works in the project's context and folder, hands each part to the project's team, and puts the result here."
              : "Give Jarvis one objective. It splits the work, hands each part to the right agent, and puts the result here. You can watch the team work underneath."}
          </p>
        </div>
        {/* v1.329.0 (calm chat wave 8, J4): the page's ONE card, drawn like
            the chat composer. The box is borderless inside it, the project is
            a ghost chip, and Start is the one clear action: quiet until there
            is an objective to start, then the accent. */}
        <div
          data-testid="mission-composer-card"
          className={`flex flex-col rounded-[24px] bg-ink-800 ${COMPOSER_CARD_EDGE}`}
        >
          <textarea
            data-testid="mission-input"
            value={objective}
            onChange={(e) => setObjective(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                e.preventDefault();
                void start();
              }
            }}
            rows={3}
            placeholder="e.g. Research our three main competitors and write a market strategy report"
            className="block max-h-60 min-h-[5.25rem] w-full resize-none bg-transparent px-[18px] pb-1 pt-4 text-sm leading-6 text-zinc-100 caret-accent outline-none placeholder:text-zinc-500"
            aria-label="Objective"
          />
          <div data-testid="mission-composer-toolbar" className="flex flex-wrap items-center gap-1 px-2 pb-2 pt-1">
            {!fixedProject && (
              <label className="flex min-w-0 items-center">
                <span className="sr-only">Project</span>
                <FolderKanban size={14} aria-hidden className="ml-2 mr-0.5 shrink-0 text-zinc-500" />
                <select
                  data-testid="mission-project"
                  value={picked}
                  onChange={(e) => setPicked(e.target.value)}
                  title="Pick a project to work in its context and folder"
                  className={`${composerChipClass(Boolean(picked))} max-w-[14rem] cursor-pointer truncate bg-transparent`}
                >
                  <option value="">No project</option>
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button
              type="button"
              data-testid="mission-start"
              disabled={!ready}
              onClick={() => void start()}
              title="Start (Enter)"
              className={`ml-auto inline-flex h-[34px] shrink-0 items-center gap-1.5 rounded-full px-3.5 text-[13px] ${
                ready ? "btn-accent" : "cursor-not-allowed bg-white/[0.06] text-zinc-500"
              }`}
            >
              <ArrowUp size={15} /> {busy ? "Starting…" : "Start"}
            </button>
          </div>
        </div>
        <p className="px-2 text-center text-[12px] text-zinc-500">Enter starts. Shift+Enter adds a line.</p>
        {preflight && (
          <p data-testid="mission-preflight" role="status" className="px-2 text-[13px] leading-relaxed text-tone-warn">
            {preflight.text}{" "}
            {preflight.signIn ? (
              <CliSignInPress
                provider={preflight.provider}
                variant="inline"
                testIdPrefix="mission"
                onLaunched={() => daemon.refresh()}
              />
            ) : (
              <Link href="/connections" className="font-medium text-tone-warn underline hover:opacity-80">
                Open Connections
              </Link>
            )}
          </p>
        )}
        {error && (
          <p data-testid="mission-start-error" role="alert" className="px-2 text-[12px] text-tone-danger">
            {error}
          </p>
        )}
      </section>

      {recent.length > 0 && (
        <section data-testid="mission-recent">
          <h2 className="px-2 pb-1.5 text-[13px] font-medium text-zinc-400">
            {fixedProject ? "This project's objectives" : "Recent objectives"}
          </h2>
          <ul className="divide-y divide-white/[0.06] border-t hairline">
            {recent.slice(0, 8).map((r) => (
              <li key={r.id}>
                <button
                  type="button"
                  onClick={() => onOpen(r.id, r.project_id ?? "")}
                  className="flex w-full items-center gap-3 rounded-lg px-2 py-2.5 text-left transition-colors hover:bg-white/[0.04]"
                >
                  <span className="min-w-0 flex-1 truncate text-[13px] text-zinc-200">{r.objective}</span>
                  {/* Leap 08-d: one try of a goal given to the team. */}
                  {r.goal_id ? (
                    <span data-testid={`mission-recent-goal-${r.id}`} className="shrink-0 text-[11px] text-zinc-500">
                      {GOAL_TRY_TAG}
                    </span>
                  ) : null}
                  <span className="shrink-0 text-[11px] text-zinc-500">{clock(r.created_at)}</span>
                  <span
                    data-testid={`mission-recent-status-${r.id}`}
                    className={`w-16 shrink-0 text-right text-[11px] ${
                      rowWords(r).warn ? "font-medium text-tone-warn" : "text-zinc-400"
                    }`}
                  >
                    {rowWords(r).word}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
