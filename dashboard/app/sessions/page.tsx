"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import SessionBoard from "@/components/sessions/SessionBoard";
import Link from "next/link";
import {
  Boxes,
  Plus,
  ArrowUpRight,
  Search,
  ChevronUp,
  ChevronDown,
  Square,
  Trash2,
  FolderKanban,
} from "lucide-react";
import { useApi, usePolledApi } from "@/lib/useApi";
import { post, del, ApiError } from "@/lib/api";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import type { Project, SessionView } from "@/lib/types";
import {
  Card,
  Badge,
  StatusDot,
  OfflineHint,
  Empty,
  MockChip,
  SkeletonRows,
  ConfirmButton,
  SuccessNote,
  ErrorNote,
  LoaderInline,
} from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { PageHeader } from "@/components/PageHeader";
import { NewSessionForm, NEW_SESSION_TASK_ID } from "@/components/NewSessionForm";
import OriginChip, { originKind, originLabel } from "@/components/sessions/OriginChip";
import { CopyIconButton } from "@/components/CopyIconButton";
import { SessionStatusBadge } from "@/components/sessions/SessionStatusBadge";
import { SESSION_FILTER_STATUSES, statusWords } from "@/lib/statusWords";
import { PageShell, Reveal } from "@/components/motion";
import { PageGrid } from "@/components/PageGrid";
import { timeAgo, shortId } from "@/lib/format";
import { agentDisplayName, agentLabel } from "@/lib/agentWorlds";
import { clearTitle, clearedWords } from "@/lib/clearWords";
import { withoutGoalList } from "@/lib/goalTryWords";

const ACTIVE = new Set(["active", "running", "pending"]);

// Sentinel <select> value for "sessions with no project" — there is no server
// param for the null case, so it is narrowed client-side.
const NO_PROJECT = "__none__";

// Origin-filter sentinels (v1.168.0). Kind values are PREFIXED ("kind:…")
// because the origin charset allows underscores — a literal origin could
// otherwise collide with a sentinel and filter the wrong rows.
const ORIGIN_MINE = "__mine__";
const ORIGIN_AUTOMATED = "__auto__";
const ORIGIN_KIND_PREFIX = "kind:";

/** v1.314.0: focus the New-session form's own task box (the empty list's
 *  way forward). scrollIntoView is guarded — not every host implements it. */
function focusTaskBox() {
  const el = document.getElementById(NEW_SESSION_TASK_ID) as HTMLTextAreaElement | null;
  if (!el) return;
  try {
    el.scrollIntoView?.({ behavior: "smooth", block: "center" });
  } catch {
    /* no scroll support — focusing is what matters */
  }
  el.focus();
}

function SessionsList() {
  // Toolbar state. `query`/`statusFilter`/`agentFilter` filter the fetched list
  // client-side; `projectFilter` is server-SCOPED — it changes the fetch path.
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [agentFilter, setAgentFilter] = useState("");
  const [originFilter, setOriginFilter] = useState("");
  const [projectFilter, setProjectFilter] = useState("");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");

  // A real project id scopes the fetch server-side; "All" (empty) and
  // "No project" both fetch the full list (the null case is narrowed in
  // `visible`). Polling carries whatever path is current, so the scope sticks.
  const sessionsPath =
    projectFilter && projectFilter !== NO_PROJECT
      ? `/sessions?project_id=${encodeURIComponent(projectFilter)}`
      : "/sessions";

  const { data, error, loading, reload } = usePolledApi<{
    sessions: SessionView[];
  }>(sessionsPath, 4000);

  // One-time projects fetch → id→name map (for badges) + the filter dropdown.
  const { data: projData } = useApi<{ projects: Project[] }>("/projects");
  const projects = useMemo(
    () =>
      [...(projData?.projects ?? [])].sort((a, b) =>
        a.name.localeCompare(b.name),
      ),
    [projData],
  );
  const projectsById = useMemo(() => {
    const m = new Map<string, string>();
    for (const p of projects) m.set(p.id, p.name);
    return m;
  }, [projects]);
  const projectsLoaded = projData != null;

  // v1.316.0 (UX wave 4, agent names): which agent ids are BUILT-IN comes from
  // the daemon's GET /agents list, never a list kept in this page — so a
  // built-in reads as a word in the filter ("tax_helper" → "Tax helper").
  // Until /agents answers (or if it fails) every option shows its raw id,
  // exactly as before; a custom agent always keeps the name the user typed.
  const { data: agentsData } = useApi<{ builtin?: string[] }>("/agents");
  const builtinAgents = useMemo(
    () => new Set(Array.isArray(agentsData?.builtin) ? agentsData!.builtin : []),
    [agentsData],
  );

  const offline = error && error.status === 0;
  const sessions = useMemo(() => data?.sessions ?? [], [data]);

  // Row + maintenance action state.
  const stoppingRef = useRef(new Set<string>());
  const [stoppingIds, setStoppingIds] = useState<Set<string>>(() => new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  // Per-row delete: first click arms ("Confirm?"), second click deletes.
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const deletingRef = useRef(new Set<string>());
  const [deletingIds, setDeletingIds] = useState<Set<string>>(() => new Set());
  const mountedRef = useRef(true);
  const clearBusyRef = useRef(false);
  const [clearing, setClearing] = useState(false);
  const pruneBusyRef = useRef(false);
  const [pruning, setPruning] = useState(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearBusyRef.current = false;
      pruneBusyRef.current = false;
    };
  }, []);

  // Auto-dismiss the maintenance "toast".
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 5000);
    return () => clearTimeout(t);
  }, [notice]);

  // Disarm a pending row-delete confirmation after 3s (mirrors ConfirmButton).
  useEffect(() => {
    if (!confirmDeleteId) return;
    const t = setTimeout(() => setConfirmDeleteId(null), 3000);
    return () => clearTimeout(t);
  }, [confirmDeleteId]);

  // v1.352.0 (G17): the filter offers every session state in WORDS, in the
  // order a person reads them (Working, Queued, Done, Failed, Stopped — the
  // one table's words, the same the badges in the table say), whether or not
  // a row holds it yet; a status the table does not know is still offered,
  // as itself, after them. The option VALUE stays the raw status the rows
  // are matched on.
  const statusOptions = useMemo(() => {
    const extra = Array.from(new Set(sessions.map((s) => s.status)))
      .filter((s) => typeof s === "string" && s && !SESSION_FILTER_STATUSES.includes(s))
      .sort();
    return [...SESSION_FILTER_STATUSES, ...extra];
  }, [sessions]);
  const agentOptions = useMemo(
    () => Array.from(new Set(sessions.map((s) => s.agent_type))).sort(),
    [sessions],
  );
  // v1.315.0 (UX wave 3, "one AI identity"): an option's LABEL names what the
  // table rows it selects read as — "Jarvis" when every "supervisor" row is a
  // mission coordinator, "Jarvis / supervisor" when coordinators and plain
  // supervisor runs are mixed. The option VALUE stays the raw id (the filter
  // matches agent_type exactly, so one choice still selects both kinds).
  // v1.316.0: option text is TEXT (CSS `capitalize` cannot reach an
  // <option>), so a built-in reads as a name via agentLabel — "Jarvis /
  // Supervisor" — while the Jarvis rule stays agentDisplayName's.
  const agentOptionLabels = useMemo(() => {
    const names = new Map<string, Set<string>>();
    for (const s of sessions) {
      const set = names.get(s.agent_type) ?? new Set<string>();
      set.add(agentLabel(s.agent_type, { builtin: builtinAgents.has(s.agent_type), origin: s.origin }));
      names.set(s.agent_type, set);
    }
    const out = new Map<string, string>();
    for (const [raw, set] of names) {
      out.set(raw, Array.from(set).sort((a, b) => (a === "Jarvis" ? -1 : b === "Jarvis" ? 1 : a.localeCompare(b))).join(" / "));
    }
    return out;
  }, [sessions, builtinAgents]);
  // Origin KINDS present in the fetched list (prefix before ":", e.g.
  // "schedule:nightly" → schedule) — the per-kind filter options.
  const originKindOptions = useMemo(
    () =>
      Array.from(
        new Set(
          sessions
            .map((s) => originKind((s.origin || "").trim()))
            .filter(Boolean),
        ),
      ).sort(),
    [sessions],
  );

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    let rows = sessions;
    if (q)
      rows = rows.filter(
        (s) => s.task.toLowerCase().includes(q) || s.id.toLowerCase().includes(q),
      );
    if (statusFilter) rows = rows.filter((s) => s.status === statusFilter);
    if (agentFilter) rows = rows.filter((s) => s.agent_type === agentFilter);
    // Provenance (v1.168.0): "Mine" = no origin tag (historically how
    // user-started lanes record themselves), "Automated" = any non-empty
    // origin, or one specific kind.
    if (originFilter === ORIGIN_MINE)
      rows = rows.filter((s) => !(s.origin || "").trim());
    else if (originFilter === ORIGIN_AUTOMATED)
      rows = rows.filter((s) => (s.origin || "").trim());
    else if (originFilter.startsWith(ORIGIN_KIND_PREFIX)) {
      const kind = originFilter.slice(ORIGIN_KIND_PREFIX.length);
      rows = rows.filter(
        (s) => originKind((s.origin || "").trim()) === kind,
      );
    }
    // Project scope is served server-side, but re-apply it here so the filter
    // still works if the daemon predates the ?project_id= param, and so the
    // "No project" case (which has no server param) is honoured.
    if (projectFilter === NO_PROJECT) rows = rows.filter((s) => !s.project_id);
    else if (projectFilter)
      rows = rows.filter((s) => s.project_id === projectFilter);
    return [...rows].sort((a, b) => {
      const da = new Date(a.created_at).getTime();
      const db = new Date(b.created_at).getTime();
      return sortDir === "asc" ? da - db : db - da;
    });
  }, [sessions, query, statusFilter, agentFilter, originFilter, projectFilter, sortDir]);

  // Any active filter — used to keep the toolbar reachable and to show the
  // right empty state when a server-scoped fetch legitimately returns nothing.
  const anyFilter = Boolean(
    query || statusFilter || agentFilter || originFilter || projectFilter,
  );

  async function stopSession(id: string) {
    if (stoppingRef.current.has(id)) return;
    stoppingRef.current.add(id);
    setStoppingIds(new Set(stoppingRef.current));
    setActionError(null);
    try {
      await post(`/sessions/${encodeURIComponent(id)}/cancel`);
      reload();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : String(err));
    } finally {
      stoppingRef.current.delete(id);
      setStoppingIds(new Set(stoppingRef.current));
    }
  }

  async function deleteSession(id: string) {
    if (deletingRef.current.has(id)) return;
    deletingRef.current.add(id);
    setDeletingIds(new Set(deletingRef.current));
    setActionError(null);
    try {
      await del(`/sessions/${encodeURIComponent(id)}`);
      reload();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : String(err));
    } finally {
      deletingRef.current.delete(id);
      setDeletingIds(new Set(deletingRef.current));
      setConfirmDeleteId((cur) => (cur === id ? null : cur));
    }
  }

  async function clearFinished() {
    if (clearBusyRef.current) return;
    clearBusyRef.current = true;
    setClearing(true);
    setActionError(null);
    setNotice(null);
    try {
      const res = await post<{ cleared: number; trash?: string }>("/sessions/clear", {
        statuses: ["completed", "failed", "cancelled"],
      });
      if (!mountedRef.current) return;
      const n = res?.cleared ?? 0;
      // v1.356.0 (G77): the notice names all three kinds it removed.
      // v1.504.0 (north-star plan 4.2, D7): they MOVED to the app's trash,
      // and the notice says where.
      setNotice(clearedWords(n, res?.trash, "finished"));
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setActionError(err instanceof ApiError ? err.message : String(err));
    } finally {
      clearBusyRef.current = false;
      if (mountedRef.current) setClearing(false);
    }
  }

  async function pruneWorktrees() {
    if (pruneBusyRef.current) return;
    pruneBusyRef.current = true;
    setPruning(true);
    setActionError(null);
    setNotice(null);
    try {
      const res = await post<{ pruned: string[] }>("/worktrees/prune");
      if (!mountedRef.current) return;
      const n = res?.pruned?.length ?? 0;
      setNotice(
        // Readiness 12A (0d.6): the button's own words ("Clean up leftover
        // folders"), never "orphaned worktrees to prune".
        n === 0
          ? "No leftover folders to clean up."
          : // v1.504.0 (north-star plan 4.6): they MOVE to the trash and
            // their branches are kept.
            `Moved ${n} leftover folder${n === 1 ? "" : "s"} to the app's trash. ${n === 1 ? "Its branch is" : "Their branches are"} kept.`,
      );
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setActionError(err instanceof ApiError ? err.message : String(err));
    } finally {
      pruneBusyRef.current = false;
      if (mountedRef.current) setPruning(false);
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Agent runs"
          subtitle="Hand an agent a task, and look back at every run it made."
          actions={
            // v1.356.0 (G77): the button says everything it removes —
            // "Clear finished" also deleted failed and stopped sessions.
            // v1.358.0 (lane 8C): the page's neutral look is for the FIRST
            // press only (`idleClassName`); the armed second press wears the
            // calm danger cue (tone-danger text on its fill), which the old
            // `!text-zinc-400` override had painted over.
            // v1.450.0 (ease item 73): a press that deletes every finished
            // run is not the page's main button — it sits in a ⋯ menu, and
            // still takes two presses.
            // Escape closes the menu and puts the caret back on ⋯ (a bare
            // <details> ignores Escape); the wipe still takes two presses.
            <details
              className="relative"
              data-testid="sessions-more"
              onKeyDown={(e) => {
                const menu = e.currentTarget;
                if (e.key !== "Escape" || !menu.open) return;
                e.preventDefault();
                e.stopPropagation();
                menu.open = false;
                menu.querySelector("summary")?.focus();
              }}
            >
              <summary
                aria-label="More actions"
                title="More actions"
                className="grid h-8 w-8 cursor-pointer list-none place-items-center rounded-lg border border-white/10 text-zinc-400 transition-colors hover:text-zinc-100 [&::-webkit-details-marker]:hidden"
              >
                ⋯
              </summary>
              <div className="absolute right-0 z-20 mt-1 whitespace-nowrap rounded-xl border border-white/10 bg-ink-900 p-1.5 shadow-card-hover">
                <ConfirmButton
                  label="Clear finished, failed and stopped"
                  confirmLabel="Move them to the trash?"
                  onConfirm={clearFinished}
                  disabled={clearing}
                  title={clearTitle("finished")}
                  idleClassName="hover:!text-accent-soft"
                />
              </div>
            </details>
          }
        />
      </Reveal>

      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      <Reveal>
        <PageGrid cols={3}>
          <div className="lg:col-span-1">
            <Card title="New agent run" icon={<Plus size={15} />}>
              <NewSessionForm onCreated={reload} />
            </Card>
          </div>

          <div className="lg:col-span-2">
            <Card
              title={`All agent runs${sessions.length ? ` · ${sessions.length}` : ""}`}
              icon={<Boxes size={15} />}
              right={
                // v1.360.0 (lane 10A, G80's other half): the same rule as
                // "Clear finished" above. The neutral grey and the accent
                // hover belong to the FIRST press (`idleClassName`); the
                // armed "Clean up now?" wears ConfirmButton's calm danger
                // cue, which a forced `!text-zinc-400` had painted grey.
                <ConfirmButton
                  label="Clean up leftover folders"
                  confirmLabel="Clean up now?"
                  onConfirm={pruneWorktrees}
                  disabled={pruning}
                  title="Move the work folders left behind by runs that ended to the app's trash. Their branches are kept, and a run that can be continued keeps its folder."
                  idleClassName="!text-zinc-400 hover:!text-accent-soft"
                />
              }
            >
              {/* Toolbar: search + filters. Stays mounted while any filter is
                  active so a zero-result scope can still be cleared. */}
              {(sessions.length > 0 || anyFilter) && (
                <div className="mb-3 flex flex-wrap items-center gap-2">
                  <div className="relative min-w-[180px] flex-1">
                    <Search
                      size={14}
                      className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-600"
                    />
                    <input
                      value={query}
                      onChange={(e) => setQuery(e.target.value)}
                      placeholder="Search task or id…"
                      className="w-full rounded-lg border border-white/[0.08] bg-ink-900/80 py-1.5 pl-8 pr-3 text-sm text-zinc-100 transition-colors placeholder:text-zinc-600 focus:border-accent/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                    />
                  </div>
                  <select
                    aria-label="Filter by status"
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                    className="rounded-lg border border-white/[0.08] bg-ink-900/80 px-2.5 py-1.5 text-sm text-zinc-300 focus:border-accent/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                  >
                    <option value="">All statuses</option>
                    {statusOptions.map((s) => (
                      <option key={s} value={s}>
                        {statusWords(s).word}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Filter by agent"
                    value={agentFilter}
                    onChange={(e) => setAgentFilter(e.target.value)}
                    className="rounded-lg border border-white/[0.08] bg-ink-900/80 px-2.5 py-1.5 text-sm text-zinc-300 focus:border-accent/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                  >
                    <option value="">All agents</option>
                    {agentOptions.map((a) => (
                      <option key={a} value={a}>
                        {agentOptionLabels.get(a) ?? a}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Filter by origin"
                    title='Who started the run — "Mine" = started by you, "Automated" = started by a schedule, task, or workflow…'
                    value={originFilter}
                    onChange={(e) => setOriginFilter(e.target.value)}
                    className="rounded-lg border border-white/[0.08] bg-ink-900/80 px-2.5 py-1.5 text-sm text-zinc-300 focus:border-accent/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                  >
                    <option value="">All origins</option>
                    <option value={ORIGIN_MINE}>Mine</option>
                    <option value={ORIGIN_AUTOMATED}>Automated</option>
                    {originKindOptions.map((k) => (
                      // v1.314.0: plain words ("Schedule", "Message"); the
                      // VALUE stays the raw kind the filter keys on.
                      <option key={k} value={`${ORIGIN_KIND_PREFIX}${k}`}>
                        {originLabel(k)}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Filter by project"
                    value={projectFilter}
                    onChange={(e) => setProjectFilter(e.target.value)}
                    className="rounded-lg border border-white/[0.08] bg-ink-900/80 px-2.5 py-1.5 text-sm text-zinc-300 focus:border-accent/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                  >
                    <option value="">All projects</option>
                    <option value={NO_PROJECT}>No project</option>
                    {projects.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              {notice && (
                <div className="mb-3">
                  <SuccessNote>{notice}</SuccessNote>
                </div>
              )}
              {actionError && (
                <div className="mb-3">
                  <ErrorNote>{actionError}</ErrorNote>
                </div>
              )}
              {error && data && error.status !== 0 && (
                <div className="mb-3">
                  <LoadFailedLine thing="Agent runs" error={error} onRetry={reload} />
                </div>
              )}

              {loading && !data ? (
                <SkeletonRows rows={6} />
              ) : error && !data ? (
                <LoadFailedLine thing="Agent runs" error={error} onRetry={reload} />
              ) : sessions.length === 0 ? (
                anyFilter ? (
                  <Empty icon={<Search size={24} />}>
                    No runs match your filters.
                  </Empty>
                ) : (
                  // v1.314.0 (UX wave 2): "on the left" was false on a phone,
                  // where the form sits ABOVE the list. The press focuses the
                  // page's OWN task box (one box — never a second form).
                  <Empty
                    icon={<Boxes size={26} />}
                    title="No agent runs yet"
                    action={{ label: "Describe a task", onClick: focusTaskBox }}
                  >
                    An agent run is one task you hand to an agent. Describe it in the New agent run box and it shows up here.
                  </Empty>
                )
              ) : visible.length === 0 ? (
                <Empty icon={<Search size={24} />}>
                  No runs match your filters.
                </Empty>
              ) : (
                <div className="-mx-1 overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b hairline text-[12px] font-medium text-zinc-400">
                        <th className="px-2 py-2.5 font-medium">Task</th>
                        <th className="px-2 py-2.5 font-medium">Agent</th>
                        <th className="px-2 py-2.5 font-medium">Status</th>
                        <th className="px-2 py-2.5 font-medium">
                          <button
                            type="button"
                            onClick={() =>
                              setSortDir((d) => (d === "asc" ? "desc" : "asc"))
                            }
                            className="inline-flex items-center gap-1 uppercase tracking-[0.1em] transition-colors hover:text-zinc-300"
                            title="Sort by creation time"
                          >
                            Created
                            {sortDir === "asc" ? (
                              <ChevronUp size={12} />
                            ) : (
                              <ChevronDown size={12} />
                            )}
                          </button>
                        </th>
                        <th className="px-2 py-2.5 text-right font-medium">Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visible.map((s) => {
                        const active = ACTIVE.has(s.status.toLowerCase());
                        const projectName = s.project_id
                          ? projectsById.get(s.project_id)
                          : undefined;
                        // Leap 08-b: a goal's try reads in its goal's words.
                        const asked = withoutGoalList(s.task);
                        return (
                          <tr
                            key={s.id}
                            className="group border-b border-white/[0.04] transition-colors last:border-0 hover:bg-white/[0.03]"
                          >
                            <td className="px-2 py-2.5">
                              <Link
                                href={`/sessions/${s.id}`}
                                className="flex items-center gap-2"
                                title={asked || "Untitled run"}
                                aria-label={asked || "Untitled run"}
                              >
                                <StatusDot status={s.status} />
                                <span className="block max-w-md truncate text-zinc-100 transition-colors group-hover:text-accent-soft">
                                  {asked || "Untitled run"}
                                </span>
                                <ArrowUpRight
                                  size={13}
                                  className="shrink-0 text-zinc-600 opacity-0 transition-opacity group-hover:opacity-100"
                                />
                              </Link>
                              <span className="flex flex-wrap items-center gap-2 pl-4">
                                {s.provider === "mock" && <MockChip />}
                                {/* Provenance (v1.168.0): who dispatched this
                                    session; renders nothing when untagged. */}
                                <OriginChip origin={s.origin} />
                                {/* Context spine: which project produced this
                                    session. Links to the project; unresolved
                                    (deleted) ids degrade to a neutral, unlinked
                                    chip instead of a 404. */}
                                {s.project_id &&
                                  (projectName ? (
                                    <Link
                                      href={`/projects/${s.project_id}`}
                                      onClick={(e) => e.stopPropagation()}
                                      title={`Project: ${projectName}`}
                                      className="inline-flex items-center gap-1 rounded-full border border-accent/30 bg-accent/[0.08] px-2 py-0.5 text-[10px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.14]"
                                    >
                                      <FolderKanban size={10} className="shrink-0" />
                                      <span className="max-w-[10rem] truncate">
                                        {projectName}
                                      </span>
                                    </Link>
                                  ) : projectsLoaded ? (
                                    <span
                                      title="This run's project no longer exists"
                                      className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-white/[0.03] px-2 py-0.5 text-[10px] font-medium text-zinc-500"
                                    >
                                      <FolderKanban size={10} className="shrink-0" />{" "}
                                      project
                                    </span>
                                  ) : null)}
                                {/* v1.314.0 (UX wave 2): the id no longer prints
                                    on every row — it is a record, kept one
                                    press away (copy, the full id in the title)
                                    and still found by the search box. Last in
                                    the row, so the hover-revealed button leaves
                                    no gap before the chips. */}
                                <CopyIconButton
                                  text={s.id}
                                  title={`Copy run id ${s.id}`}
                                  className="grid h-5 w-5 place-items-center rounded-md text-zinc-600 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
                                />
                              </span>
                            </td>
                            {/* v1.315.0 (one AI identity): a mission's
                                coordinator reads "Jarvis"; any other id keeps
                                its text, title-cased by CSS. The raw id stays
                                in the title, and the agent FILTER still
                                matches on it. */}
                            <td className="px-2 py-2.5 text-zinc-400" title={s.agent_type}>
                              <span className="capitalize">{agentDisplayName(s.agent_type, s.origin)}</span>
                            </td>
                            <td className="px-2 py-2.5">
                              {/* Amber when the run is paused for the user or
                                  finished short of the job (v1.227.0) —
                                  green only when "completed" earned it. */}
                              <SessionStatusBadge session={s} />
                            </td>
                            <td className="px-2 py-2.5 text-zinc-500">
                              {timeAgo(s.created_at)}
                            </td>
                            <td className="px-2 py-2.5">
                              <div className="flex items-center justify-end gap-1.5">
                                {active && (
                                  <button
                                    type="button"
                                    onClick={() => void stopSession(s.id)}
                                    disabled={stoppingIds.has(s.id)}
                                    title="Stop this run"
                                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2.5 py-1 text-xs font-medium text-zinc-400 transition-colors hover:border-amber-500/40 hover:text-amber-300 disabled:opacity-50"
                                  >
                                    {stoppingIds.has(s.id) ? (
                                      <LoaderInline label="Stopping…" />
                                    ) : (
                                      <>
                                        <Square size={12} /> Stop
                                      </>
                                    )}
                                  </button>
                                )}
                                {/* Delete is hidden on active sessions (the daemon
                                    409s on them) — stop it first, then delete. */}
                                {!active && (
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.preventDefault();
                                      e.stopPropagation();
                                      if (deletingRef.current.has(s.id)) return;
                                      if (confirmDeleteId !== s.id) {
                                        setConfirmDeleteId(s.id);
                                        return;
                                      }
                                      void deleteSession(s.id);
                                    }}
                                    disabled={deletingIds.has(s.id)}
                                    title={
                                      confirmDeleteId === s.id
                                        ? "Click again to move this run to the app's trash"
                                        : "Delete this run: its files and record go to the app's trash"
                                    }
                                    aria-label={`Delete run ${shortId(s.id)}`}
                                    className={`inline-flex items-center gap-1.5 rounded-lg py-1 text-xs font-medium transition-colors disabled:opacity-50 ${
                                      confirmDeleteId === s.id
                                        ? "border border-rose-500/50 bg-rose-500/15 px-2.5 text-rose-200"
                                        : "px-1.5 text-zinc-500 hover:bg-rose-500/10 hover:text-rose-300"
                                    }`}
                                  >
                                    {deletingIds.has(s.id) ? (
                                      <LoaderInline />
                                    ) : confirmDeleteId === s.id ? (
                                      <>
                                        <Trash2 size={12} /> Confirm?
                                      </>
                                    ) : (
                                      <Trash2 size={14} />
                                    )}
                                  </button>
                                )}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </div>
        </PageGrid>
      </Reveal>
    </PageShell>
  );
}

/**
 * Sessions as a LIST or a BOARD (calm UI redesign S10, AUDIT Q4a): the
 * Session board was its own page (/kanban, which now redirects here with
 * ?view=board). Same sessions, two views, one place.
 */
export default function SessionsPage() {
  const [view, setView] = useState<"list" | "board">("list");
  useEffect(() => {
    try {
      if (new URLSearchParams(window.location.search).get("view") === "board") setView("board");
    } catch {
      /* no location (tests) */
    }
  }, []);
  function choose(next: "list" | "board") {
    setView(next);
    try {
      const url = new URL(window.location.href);
      if (next === "board") url.searchParams.set("view", "board");
      else url.searchParams.delete("view");
      window.history.replaceState(window.history.state, "", url.toString());
    } catch {
      /* no history (tests) */
    }
  }
  return (
    <div>
      <div role="tablist" aria-label="Agent runs view" className="mb-3 flex gap-1" data-testid="sessions-view">
        {(
          [
            ["list", "List"],
            ["board", "Board"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            id={`sessions-view-tab-${key}`}
            aria-selected={view === key}
            aria-controls={`sessions-view-panel-${key}`}
            tabIndex={view === key ? 0 : -1}
            onClick={() => choose(key)}
            onKeyDown={(e) => onTabListKeyDown(e, ["list", "board"] as const, view, choose)}
            className={`rounded-lg px-3 py-1.5 text-[13px] ${
              view === key ? "bg-accent/[0.08] text-accent-soft" : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"
            }`}
          >
            {label}
          </button>
        ))}
      </div>
      <div
        id={`sessions-view-panel-${view}`}
        role="tabpanel"
        aria-labelledby={`sessions-view-tab-${view}`}
      >
        {view === "board" ? <SessionBoard /> : <SessionsList />}
      </div>
    </div>
  );
}
