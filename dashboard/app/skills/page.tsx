"use client";

import { useEffect, useRef, useState } from "react";
import { Sparkles, BookOpen, Plus, Save, RefreshCw, Play, Copy, Check, Cpu, Pin, Archive, Search } from "lucide-react";
import { useApi } from "@/lib/useApi";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { useModels } from "@/lib/useModels";
import { post, ApiError } from "@/lib/api";
import type { Skill, SkillCuratorView, SkillDetail, SkillLearningOverview } from "@/lib/types";
import { SuggestedSkills } from "@/components/skills/SuggestedSkills";
import { SkillCurator } from "@/components/skills/SkillCurator";
import { SkillBundles } from "@/components/templates/SkillBundles";

/** Response of POST /skills/{name}/apply — a one-shot "use it right now" run. */
interface SkillApplyResult {
  reply: string;
  skill: string;
  provider: string;
  model: string;
}

/** Small copy-to-clipboard button with a transient "Copied" state. */
function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const mountedRef = useRef(true);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      if (!mountedRef.current) return;
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
      setCopied(true);
      timerRef.current = window.setTimeout(() => {
        timerRef.current = null;
        if (mountedRef.current) setCopied(false);
      }, 1500);
    } catch {
      /* clipboard unavailable (permissions / insecure context) — quiet no-op */
    }
  }
  return (
    <button
      type="button"
      onClick={() => void copy()}
      title="Copy the reply"
      className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-white/10 px-2 py-1 text-[11px] font-medium text-zinc-400 transition-colors hover:border-accent/40 hover:text-accent-soft"
    >
      {copied ? <Check size={12} /> : <Copy size={12} />} {copied ? "Copied" : "Copy"}
    </button>
  );
}

// Where a skill came from — a small colored badge so Claude/Codex skills are
// visually distinct from Iron Jarvis's own.
const SOURCE_META: Record<string, { label: string; cls: string }> = {
  claude: { label: "Claude", cls: "border-orange-500/30 bg-orange-500/10 text-orange-300" },
  codex: { label: "Codex", cls: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300" },
  builtin: { label: "Built-in", cls: "border-accent/30 bg-accent/10 text-accent-soft" },
  user: { label: "Yours", cls: "border-violet-500/30 bg-violet-500/10 text-violet-300" },
  custom: { label: "Custom", cls: "border-sky-500/30 bg-sky-500/10 text-sky-300" },
};

// v1.297.0 (skill curator): WHO wrote it, next to WHERE it lives. An
// agent-made skill and one landed from a learning-loop proposal are the ones
// the curator sweeps, so they are told apart at a glance. "user" gets no
// second badge — the source badge already says Yours.
const PROVENANCE_META: Record<string, { label: string; cls: string }> = {
  agent: { label: "Agent-made", cls: "border-amber-500/30 bg-amber-500/10 text-amber-300" },
  proposal: { label: "From a suggestion", cls: "border-fuchsia-500/30 bg-fuchsia-500/10 text-fuchsia-300" },
  // v1.458.0: a task the user recorded in the browser add-on.
  recording: { label: "Recorded in the browser", cls: "border-cyan-500/25 bg-cyan-500/[0.06] text-cyan-300" },
  // v1.464.0: loaded from a starter bundle (Templates), or from GitHub.
  starter: { label: "Starter skill", cls: "border-emerald-500/25 bg-emerald-500/[0.06] text-emerald-300" },
  github: { label: "From GitHub", cls: "border-amber-500/30 bg-amber-500/10 text-amber-300" },
};

function SourceBadge({ source, createdBy }: { source?: string; createdBy?: string }) {
  const meta = SOURCE_META[source ?? "user"] ?? SOURCE_META.user;
  const prov = createdBy ? PROVENANCE_META[createdBy] : undefined;
  return (
    <>
      <span
        className={`inline-flex shrink-0 items-center rounded-full border px-1.5 py-0.5 text-[10px] font-medium ${meta.cls}`}
      >
        {meta.label}
      </span>
      {prov && (
        <span
          data-testid="skill-provenance"
          className={`inline-flex shrink-0 items-center rounded-full border px-1.5 py-0.5 text-[10px] font-medium ${prov.cls}`}
        >
          {prov.label}
        </span>
      )}
    </>
  );
}
import {
  Card,
  Spinner,
  OfflineHint,
  Empty,
  SkeletonRows,
  SuccessNote,
  ErrorNote,
  LoaderInline,
} from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { modelPickTitle, modelPickWords } from "@/lib/onboarding";
import { PageShell, Reveal } from "@/components/motion";
import { PageGrid } from "@/components/PageGrid";

export default function SkillsPage() {
  // v1.360.0 (lane 10B fix): the catalog the answer's model line names the
  // "fleet" pick from (the one /models reader, cached and shared).
  const { models: modelCatalog } = useModels();
  const { data, error, loading, reload } = useApi<{
    skills: Skill[];
    counts?: Record<string, number>;
  }>("/skills");
  const [selected, setSelected] = useState<string | null>(null);
  const detail = useApi<SkillDetail>(
    selected ? `/skills/${encodeURIComponent(selected)}` : null,
    [selected],
  );

  // The skill learning loop (v1.135.0): pending suggestions + settings + per-
  // skill stats. On daemons without the endpoint this just stays null and the
  // page renders exactly as before.
  const learning = useApi<SkillLearningOverview>("/skills/learning");
  const statByName = new Map((learning.data?.stats ?? []).map((st) => [st.skill_name, st]));

  // The skill curator (v1.297.0): candidates for the archive, the archive,
  // sweep settings. A daemon without it (404) hides the panel AND the per-card
  // pin/archive actions — the routes they POST to do not exist there.
  const curator = useApi<SkillCuratorView>("/skills/curator");
  const curated = curator.data != null;
  const mountedRef = useRef(true);
  const applyGenRef = useRef(0);
  const revealTimerRef = useRef<number | null>(null);
  const cardBusyRef = useRef(false);
  const [cardBusy, setCardBusy] = useState<string | null>(null);
  const [archiveArmed, setArchiveArmed] = useState<string | null>(null);
  const [cardError, setCardError] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      applyGenRef.current += 1;
      applyBusyRef.current = false;
      cardBusyRef.current = false;
      rescanningRef.current = false;
      createBusyRef.current = false;
      if (revealTimerRef.current !== null) {
        window.clearTimeout(revealTimerRef.current);
        revealTimerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!archiveArmed) return;
    const t = window.setTimeout(() => setArchiveArmed(null), 3000);
    return () => window.clearTimeout(t);
  }, [archiveArmed]);

  async function togglePin(s: Skill) {
    const key = `pin:${s.name}`;
    if (cardBusy || cardBusyRef.current) return;
    cardBusyRef.current = true;
    setCardBusy(key);
    setCardError(null);
    try {
      await post(`/skills/curator/${encodeURIComponent(s.name)}/${s.pinned ? "unpin" : "pin"}`);
      if (!mountedRef.current) return;
      reload();
      curator.reload();
    } catch (err) {
      if (mountedRef.current) setCardError(err instanceof ApiError ? err.message : String(err));
    } finally {
      cardBusyRef.current = false;
      if (mountedRef.current) setCardBusy(null);
    }
  }

  async function archiveSkill(s: Skill) {
    if (cardBusy || cardBusyRef.current) return;
    if (archiveArmed !== s.name) {
      setArchiveArmed(s.name);
      return;
    }
    const targetName = s.name;
    cardBusyRef.current = true;
    setCardBusy(`archive:${targetName}`);
    setArchiveArmed(null);
    setCardError(null);
    try {
      await post(`/skills/curator/${encodeURIComponent(targetName)}/archive`);
      if (!mountedRef.current) return;
      if (selectedRef.current === targetName) {
        applyGenRef.current += 1;
        applyBusyRef.current = false;
        selectedRef.current = null;
        setApplyBusy(false);
        setApplyReq("");
        setApplyError(null);
        setApplyResult(null);
        setSelected(null);
      }
      reload();
      curator.reload();
    } catch (err) {
      if (mountedRef.current) setCardError(err instanceof ApiError ? err.message : String(err));
    } finally {
      cardBusyRef.current = false;
      if (mountedRef.current) setCardBusy(null);
    }
  }

  // --- "Use this skill" bubble state -----------------------------------------
  // Cleared whenever a different skill is selected; the monotonic gen ref lets
  // an in-flight run detect any switch (including A -> B -> A) so a stale reply
  // or finally never leaks into the fresh view.
  const [applyReq, setApplyReq] = useState("");
  const [applyBusy, setApplyBusy] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [applyResult, setApplyResult] = useState<SkillApplyResult | null>(null);
  const selectedRef = useRef<string | null>(null);

  function selectSkill(name: string) {
    if (name !== selectedRef.current || name !== selected) {
      applyGenRef.current += 1;
      applyBusyRef.current = false;
      setApplyBusy(false);
      setApplyReq("");
      setApplyError(null);
      setApplyResult(null);
    }
    selectedRef.current = name;
    setSelected(name);
    // v1.316.0: below lg the instructions column sits UNDER the whole list,
    // so a tap changed nothing visible on screen. Bring it into view there;
    // on a desktop it is already beside the list and nothing moves.
    try {
      if (window.matchMedia?.("(max-width: 1023px)")?.matches) {
        revealPending.current = true;
        if (revealTimerRef.current !== null) {
          window.clearTimeout(revealTimerRef.current);
        }
        // After this render, so the column already shows the chosen skill.
        revealTimerRef.current = window.setTimeout(() => {
          revealTimerRef.current = null;
          if (mountedRef.current) revealInstructions();
        }, 0);
      }
    } catch {
      /* no matchMedia (old engine) — nothing to scroll */
    }
  }

  // While the instructions load the column is short, so the first scroll can
  // stop early (nothing below it to scroll into); land again once they arrive.
  const revealPending = useRef(false);
  function revealInstructions() {
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches === true;
    document
      .getElementById("skill-instructions")
      ?.scrollIntoView?.({ block: "start", behavior: reduce ? "auto" : "smooth" });
  }
  useEffect(() => {
    if (!revealPending.current || !selected || detail.loading || !detail.data) return;
    revealPending.current = false;
    revealInstructions();
  }, [selected, detail.loading, detail.data]);

  const applyBusyRef = useRef(false);
  async function runSkill(e: React.FormEvent) {
    e.preventDefault();
    const target = selected;
    const request = applyReq.trim();
    if (!target || !request || applyBusy || applyBusyRef.current) return;
    const gen = ++applyGenRef.current;
    applyBusyRef.current = true;
    setApplyBusy(true);
    setApplyError(null);
    setApplyResult(null);
    try {
      const res = await post<SkillApplyResult>(
        `/skills/${encodeURIComponent(target)}/apply`,
        { request },
      );
      if (!mountedRef.current || gen !== applyGenRef.current || selectedRef.current !== target) return;
      setApplyResult(res);
    } catch (err) {
      if (!mountedRef.current || gen !== applyGenRef.current || selectedRef.current !== target) return;
      setApplyError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (gen === applyGenRef.current) {
        applyBusyRef.current = false;
        if (mountedRef.current) setApplyBusy(false);
      }
    }
  }

  // Filter by source (All / Claude / Codex / …) + a re-scan action so newly
  // added external skills show up without restarting the daemon.
  const [sourceFilter, setSourceFilter] = useState<string>("all");
  // v1.316.0: a text filter over name AND description, combined with the
  // source chips — 40+ skills in one list could only be narrowed by source.
  const [query, setQuery] = useState("");
  const [rescanning, setRescanning] = useState(false);
  const rescanningRef = useRef(false);
  const [rescanError, setRescanError] = useState<string | null>(null);
  async function rescan() {
    if (rescanning || rescanningRef.current) return;
    rescanningRef.current = true;
    setRescanning(true);
    setRescanError(null);
    try {
      await post("/skills/rescan");
      if (!mountedRef.current) return;
      reload();
    } catch (err) {
      if (mountedRef.current) setRescanError(err instanceof ApiError ? err.message : String(err));
    } finally {
      rescanningRef.current = false;
      if (mountedRef.current) setRescanning(false);
    }
  }

  // --- New-skill form state -------------------------------------------------
  const [showForm, setShowForm] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [instructions, setInstructions] = useState("");
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [created, setCreated] = useState<string | null>(null);

  const offline = error && error.status === 0;
  const allSkills = data?.skills ?? [];
  const needle = query.trim().toLowerCase();
  const matching = needle
    ? allSkills.filter(
        (s) =>
          s.name.toLowerCase().includes(needle) ||
          (s.description ?? "").toLowerCase().includes(needle),
      )
    : allSkills;
  // The chip counts follow the search: with words typed they count the
  // matches per source; with none they are the daemon's own counts.
  const counts: Record<string, number> = needle
    ? matching.reduce<Record<string, number>>((acc, s) => {
        const k = s.source ?? "user";
        acc[k] = (acc[k] ?? 0) + 1;
        return acc;
      }, {})
    : (data?.counts ?? {});
  const skills =
    sourceFilter === "all"
      ? matching
      : matching.filter((s) => (s.source ?? "user") === sourceFilter);
  // Sources present, ordered, for the filter chips (only show chips that exist).
  const sourceOrder = ["user", "claude", "codex", "builtin", "custom"];
  // Chips exist for the sources the daemon has (stable while typing).
  const presentSources = sourceOrder.filter((s) => (data?.counts?.[s] ?? 0) > 0);
  const canSubmit = !busy && name.trim().length > 0 && instructions.trim().length > 0;

  function resetForm() {
    setName("");
    setDescription("");
    setInstructions("");
    setFormError(null);
  }

  const createBusyRef = useRef(false);
  async function createSkill(e: React.FormEvent) {
    e.preventDefault();
    if (!canSubmit || createBusyRef.current) return;
    const trimmedName = name.trim();
    createBusyRef.current = true;
    setBusy(true);
    setFormError(null);
    setCreated(null);
    try {
      await post("/skills", {
        name: trimmedName,
        description: description.trim(),
        instructions: instructions.trim(),
      });
      if (!mountedRef.current) return;
      setCreated(trimmedName);
      setShowForm(false);
      resetForm();
      reload();
    } catch (err) {
      if (mountedRef.current) setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      createBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Skills"
          subtitle="Reusable skills your agents call on for specialized tasks — including the ones you already have in Claude Code and Codex, discovered automatically."
          actions={
            <div className="flex items-center gap-2">
              <button
                onClick={rescan}
                disabled={rescanning}
                title="Re-scan Claude, Codex, and your skill folders"
                className="btn-ghost py-1.5 text-xs disabled:opacity-50"
              >
                <RefreshCw size={14} className={rescanning ? "animate-spin" : ""} /> Rescan
              </button>
              <button
                onClick={() => {
                  setShowForm((v) => !v);
                  setCreated(null);
                  setFormError(null);
                }}
                className={`${showForm ? "btn-ghost" : "btn-accent"} py-1.5 text-xs`}
              >
                <Plus size={14} /> New skill
              </button>
            </div>
          }
        />
      </Reveal>
      {/* v1.793.0 (Phase 4B): starter skill bundles live right on Skills. */}
      <Reveal>
        <SkillBundles onLoaded={reload} />
      </Reveal>
      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}
      {rescanError && (
        <Reveal>
          <ErrorNote>{rescanError}</ErrorNote>
        </Reveal>
      )}

      {created && !showForm && (
        <Reveal>
          <SuccessNote>Skill &ldquo;{created}&rdquo; created.</SuccessNote>
        </Reveal>
      )}

      {/* The curator (v1.297.0) — one collapsed line above everything; absent
          on daemons without it. */}
      {curator.data && (
        <Reveal>
          <SkillCurator
            view={curator.data}
            onRefresh={curator.reload}
            onSkillsChanged={reload}
          />
        </Reveal>
      )}

      {/* Suggested skills — full-width review strip above the lists so drafts
          awaiting a decision are seen before the catalog. Absent entirely on
          daemons without the learning loop. */}
      {learning.data && (
        <Reveal>
          <SuggestedSkills
            overview={learning.data}
            onRefresh={learning.reload}
            onSkillsChanged={reload}
          />
        </Reveal>
      )}

      <Reveal>
        <PageGrid cols={3}>
          <div className="space-y-6 lg:col-span-1">
            {showForm && (
              <Card title="New skill" icon={<Plus size={15} />}>
                <form onSubmit={createSkill} className="space-y-3">
                  <div className="space-y-1.5">
                    <label className="text-[11px] font-medium uppercase tracking-[0.12em] text-zinc-400">
                      Name
                    </label>
                    <input
                      type="text"
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      placeholder="e.g. summarize-pdf"
                      aria-label="Skill name"
                      autoComplete="off"
                      autoFocus
                      className="field text-sm"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label className="text-[11px] font-medium uppercase tracking-[0.12em] text-zinc-400">
                      Description
                    </label>
                    <input
                      type="text"
                      value={description}
                      onChange={(e) => setDescription(e.target.value)}
                      placeholder="One line on when to use it"
                      aria-label="Skill description"
                      autoComplete="off"
                      className="field text-sm"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label className="text-[11px] font-medium uppercase tracking-[0.12em] text-zinc-400">
                      Instructions
                    </label>
                    <textarea
                      value={instructions}
                      onChange={(e) => setInstructions(e.target.value)}
                      placeholder={"# How to…\n\nStep-by-step guidance the agent follows."}
                      aria-label="Skill instructions"
                      rows={8}
                      className="field font-mono text-xs leading-relaxed"
                    />
                    <p className="text-[11px] leading-relaxed text-zinc-500">
                      Instructions are what an agent reads when it uses this skill. Write
                      them like a how-to.
                    </p>
                  </div>
                  {formError && <ErrorNote>{formError}</ErrorNote>}
                  <div className="flex items-center gap-2">
                    <button
                      type="submit"
                      disabled={!canSubmit}
                      className="btn-accent flex-1 py-1.5 text-xs"
                    >
                      {busy ? (
                        <LoaderInline label="Creating…" />
                      ) : (
                        <>
                          <Save size={14} /> Create skill
                        </>
                      )}
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setShowForm(false);
                        resetForm();
                      }}
                      className="btn-ghost py-1.5 text-xs"
                    >
                      Cancel
                    </button>
                  </div>
                </form>
              </Card>
            )}

            <Card
              title={`Available · ${needle ? `${matching.length} of ${allSkills.length}` : allSkills.length}`}
              icon={<Sparkles size={15} />}
            >
              {allSkills.length > 0 && (
                <div className="relative isolate mb-3">
                  <Search
                    size={14}
                    aria-hidden
                    className="pointer-events-none absolute left-3 top-1/2 z-[1] -translate-y-1/2 text-zinc-600"
                  />
                  <input
                    type="search"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="Find a skill by name or what it does"
                    aria-label="Search skills"
                    className="field py-1.5 pl-9 text-[13px]"
                  />
                </div>
              )}
              {/* Source filter chips — only sources that actually exist show up. */}
              {presentSources.length > 1 && (
                <div className="mb-3 flex flex-wrap gap-1.5">
                  <button
                    onClick={() => setSourceFilter("all")}
                    className={`rounded-full border px-2 py-0.5 text-[11px] transition-colors ${
                      sourceFilter === "all"
                        ? "border-white/20 bg-white/10 text-zinc-100"
                        : "border-white/10 text-zinc-400 hover:bg-white/[0.04]"
                    }`}
                  >
                    All {matching.length}
                  </button>
                  {presentSources.map((src) => {
                    const meta = SOURCE_META[src] ?? SOURCE_META.user;
                    const active = sourceFilter === src;
                    return (
                      <button
                        key={src}
                        onClick={() => setSourceFilter(src)}
                        className={`rounded-full border px-2 py-0.5 text-[11px] transition-colors ${
                          active ? meta.cls : "border-white/10 text-zinc-400 hover:bg-white/[0.04]"
                        }`}
                      >
                        {meta.label} {counts[src] ?? 0}
                      </button>
                    );
                  })}
                </div>
              )}
              {cardError && (
                <div className="mb-2">
                  <ErrorNote>{cardError}</ErrorNote>
                </div>
              )}
              {loading && !data ? (
                <SkeletonRows rows={5} />
              ) : error && !data ? (
                <LoadFailedLine thing="Skills" error={error} onRetry={reload} />
              ) : skills.length === 0 ? (
                needle ? (
                  <p className="py-3 text-center text-xs text-zinc-500">
                    No skill matches &ldquo;{query.trim()}&rdquo;
                    {sourceFilter !== "all" ? " in this source" : ""}.
                  </p>
                ) : (
                  <Empty icon={<Sparkles size={22} />}>No skills.</Empty>
                )
              ) : (
                <ul className="max-h-[70vh] space-y-1 overflow-auto">
                  {skills.map((s) => {
                    // Subtle usage hint from the learning loop, when it has one.
                    const stat = statByName.get(s.name);
                    const pct =
                      stat?.success_rate == null
                        ? null
                        : Math.round(stat.success_rate <= 1 ? stat.success_rate * 100 : stat.success_rate);
                    const pinned = s.pinned === true;
                    const armed = archiveArmed === s.name;
                    return (
                      <li key={s.name} className="flex items-stretch gap-1">
                        <button
                          onClick={() => selectSkill(s.name)}
                          className={`min-w-0 flex-1 rounded-xl border px-3 py-2.5 text-left text-sm transition-colors ${
                            selected === s.name
                              ? "border-accent/30 bg-accent/[0.08] text-accent-soft"
                              : "border-transparent text-zinc-300 hover:border-white/10 hover:bg-white/[0.04]"
                          }`}
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="min-w-0 flex-1 truncate font-medium">{s.name}</span>
                            <SourceBadge source={s.source} createdBy={s.created_by} />
                          </div>
                          <div className="truncate text-xs text-zinc-500">{s.description}</div>
                          {stat && stat.use_count > 0 && (
                            <div className="mt-0.5 truncate text-[10px] text-zinc-600">
                              {stat.use_count} {stat.use_count === 1 ? "use" : "uses"}
                              {pct != null ? ` · ${pct}% success` : ""}
                            </div>
                          )}
                        </button>
                        {/* Pin + Archive (v1.297.0) — siblings of the select
                            button, never nested in it. Only with a curator. */}
                        {curated && (
                          <div className="flex shrink-0 flex-col items-center justify-center gap-1">
                            <button
                              type="button"
                              data-testid={`skill-pin-${s.name}`}
                              aria-pressed={pinned}
                              aria-label={pinned ? `Unpin ${s.name}` : `Pin ${s.name}`}
                              title={pinned ? "Pinned — never swept into the archive" : "Pin — keep it out of the sweep"}
                              onClick={() => void togglePin(s)}
                              disabled={cardBusy !== null}
                              className={`rounded-md border p-1 transition-colors disabled:opacity-50 ${
                                pinned
                                  ? "border-accent/40 bg-accent/10 text-accent-soft"
                                  : "border-transparent text-zinc-600 hover:border-white/10 hover:text-zinc-300"
                              }`}
                            >
                              <Pin size={12} fill={pinned ? "currentColor" : "none"} aria-hidden />
                            </button>
                            <button
                              type="button"
                              data-testid={`skill-archive-${s.name}`}
                              aria-label={armed ? `Archive ${s.name}?` : `Archive ${s.name}`}
                              title={armed ? "Click again to archive" : "Archive (restorable from the curator)"}
                              onClick={() => void archiveSkill(s)}
                              disabled={cardBusy !== null}
                              className={`rounded-md border p-1 text-[10px] transition-colors disabled:opacity-50 ${
                                armed
                                  ? "border-rose-500/50 bg-rose-500/15 text-rose-200"
                                  : "border-transparent text-zinc-600 hover:border-white/10 hover:text-rose-300"
                              }`}
                            >
                              {armed ? "Sure?" : <Archive size={12} aria-hidden />}
                            </button>
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </Card>
          </div>

          <div id="skill-instructions" className="scroll-mt-14 lg:col-span-2">
            <Card title={selected ?? "Instructions"} icon={<BookOpen size={15} />}>
              {!selected ? (
                <Empty icon={<BookOpen size={22} />}>Select a skill to view its instructions.</Empty>
              ) : detail.loading && !detail.data ? (
                <Spinner />
              ) : detail.data ? (
                <div className="space-y-3">
                  <p className="text-sm text-zinc-400">{detail.data.description}</p>
                  <pre className="max-h-[60vh] overflow-auto whitespace-pre-wrap rounded-xl border border-white/[0.06] bg-ink-950 p-4 text-xs leading-relaxed text-zinc-300">
                    {detail.data.instructions}
                  </pre>

                  {/* "Use this skill" bubble — run it on a request right here */}
                  <div className="rounded-2xl border border-white/[0.07] bg-white/[0.02] p-3.5">
                    <div className="mb-2.5 text-[11px] font-medium uppercase tracking-[0.12em] text-zinc-400">
                      Use this skill
                    </div>
                    <form onSubmit={runSkill} className="space-y-2.5">
                      <textarea
                        value={applyReq}
                        onChange={(e) => setApplyReq(e.target.value)}
                        rows={3}
                        placeholder="Ask for something using this skill (e.g. 'draft the storyboard for a 30s ad')"
                        aria-label="What do you want this skill to do?"
                        className="field resize-y text-sm"
                      />
                      <div className="flex flex-wrap items-center gap-3">
                        <button
                          type="submit"
                          disabled={applyBusy || !applyReq.trim()}
                          className="btn-accent py-1.5 text-xs"
                        >
                          {applyBusy ? (
                            <LoaderInline label="Running…" />
                          ) : (
                            <>
                              <Play size={14} /> Run
                            </>
                          )}
                        </button>
                        <span className="text-[11px] text-zinc-600">
                          {applyBusy
                            ? "Following the skill's instructions (usually 5–30 seconds)."
                            : "Answers right here, following the skill's instructions."}
                        </span>
                      </div>
                    </form>
                    {applyError && (
                      <div className="mt-2.5">
                        <ErrorNote>{applyError}</ErrorNote>
                      </div>
                    )}
                    {applyResult && (
                      <div className="mt-3 overflow-hidden rounded-xl border border-accent/20 bg-accent/[0.04]">
                        <div className="flex items-center justify-between gap-2 border-b border-white/[0.06] px-3.5 py-2">
                          <span className="inline-flex min-w-0 items-center gap-1.5 font-mono text-[11px] text-zinc-500">
                            <Cpu size={11} className="shrink-0" />
                            {/* v1.359.0 re-review: the model in words, raw pair as title. */}
                            <span className="truncate" title={modelPickTitle(applyResult)}>
                              {modelPickWords(applyResult, modelCatalog)}
                            </span>
                          </span>
                          <CopyButton text={applyResult.reply} />
                        </div>
                        <div className="max-h-[45vh] overflow-auto whitespace-pre-wrap px-3.5 py-3 text-sm leading-relaxed text-zinc-200">
                          {applyResult.reply}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              ) : (
                <LoadFailedLine thing="This skill" error={detail.error} onRetry={detail.reload} />
              )}
            </Card>
          </div>
        </PageGrid>
      </Reveal>
    </PageShell>
  );
}
