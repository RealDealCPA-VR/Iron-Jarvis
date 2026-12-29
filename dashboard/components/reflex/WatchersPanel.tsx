"use client";

import { useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import {
  Radar,
  Plus,
  X,
  ArrowRight,
  Power,
  Eye,
  FolderSearch,
  Pencil,
} from "lucide-react";
import { post, del, put, patch, ApiError } from "@/lib/api";
import { CHOOSE_FOLDER_WORDS, useFolderPicker } from "@/components/folders/FolderChip";
import { usePolledApi, useApi } from "@/lib/useApi";
import { useRecordChanged, RECORD_KEY_PREFIXES } from "@/lib/recordChanged";
import type { AgentsResponse } from "@/lib/types";
import {
  Card,
  Badge,
  Dot,
  OfflineHint,
  Empty,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  LoaderInline,
  ConfirmButton,
} from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { PageHeader } from "@/components/PageHeader";
import { ReportsTo } from "@/components/ReportsTo";
import { startsRuleWords } from "@/lib/reflexRules";
import { agentLabel } from "@/lib/agentWorlds";
import { PageShell, Reveal } from "@/components/motion";

/** One watcher, as returned by the daemon's `_sentinel_view` (GET /sentinels). */
interface Sentinel {
  id: string;
  name: string;
  kind: string;
  config: Record<string, unknown>;
  task: string;
  agent_type: string;
  risk: string;
  enabled: boolean;
  last_checked_at: string | null;
  last_error?: string | null;
  created_at: string;
  reports_to?: { thread_id: string; title: string } | null;
  mode?: string;
  rule_id?: string;
  rule_name?: string;
}

interface SentinelsResponse {
  enabled: boolean;
  sentinels: Sentinel[];
}

/** POST /sentinels/poll result. */
interface PollResult {
  ran: boolean;
  reason?: string;
  proposals: string[];
}

const KINDS = ["file"];
const FALLBACK_AGENTS = ["builder", "planner", "researcher", "reviewer", "supervisor"];
const RISKS = ["low", "med"];

function watchSummary(s: Sentinel): string {
  const cfg = s?.config && typeof s.config === "object" ? s.config : null;
  const path = typeof cfg?.path === "string" ? cfg.path : "";
  const glob = typeof cfg?.glob === "string" ? cfg.glob : "";
  if (!path) return "—";
  return glob ? `${path} · ${glob}` : path;
}

export interface WatchersPanelProps {
  embedded?: boolean;
  onOpenRules?: (ruleId?: string) => void;
}

export function WatchersPanel({ embedded = false, onOpenRules }: WatchersPanelProps = {}) {
  const { data, error, loading, reload } = usePolledApi<SentinelsResponse>(
    "/sentinels",
    10000,
  );
  // Next leaps 38-a: a change from Chat beside reads the rows again at once.
  useRecordChanged(RECORD_KEY_PREFIXES.watchers, reload);
  const offline = error && error.status === 0;
  const sentinels = Array.isArray(data?.sentinels) ? data.sentinels : [];
  const featureEnabled = data?.enabled ?? false;
  // Leap 05-a: a rule's own watcher is checked whatever the switch says.
  const ruleWatching = sentinels.some((s) => s.mode === "rule" && s.enabled !== false);

  const { data: agentsData } = useApi<AgentsResponse>("/agents");
  const agentTypes = (() => {
    const names = [
      ...(agentsData?.builtin ?? []),
      ...(agentsData?.dynamic ?? []).map((d) => d.name),
    ];
    return names.length ? names : FALLBACK_AGENTS;
  })();
  const builtinAgents = new Set(agentsData ? agentsData.builtin ?? [] : FALLBACK_AGENTS);
  const nameOf = (a: string) => agentLabel(a, { builtin: builtinAgents.has(a) });

  const [enabling, setEnabling] = useState(false);
  const [polling, setPolling] = useState(false);
  const enablingRef = useRef(false);
  const pollingRef = useRef(false);
  const submitRef = useRef(false);
  const removingRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);
  const editGenRef = useRef(0);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      editGenRef.current += 1;
      enablingRef.current = false;
      pollingRef.current = false;
      submitRef.current = false;
      removingRef.current.clear();
    };
  }, []);
  const [statusOk, setStatusOk] = useState<string | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [open, setOpen] = useState(false);
  const fid = useId();
  const formStartRef = useRef<HTMLInputElement | null>(null);
  const [focusForm, setFocusForm] = useState(0);
  useEffect(() => {
    if (!focusForm) return;
    const el = formStartRef.current;
    if (!el) return;
    el.scrollIntoView?.({ behavior: "smooth", block: "center" });
    el.focus();
  }, [focusForm]);
  const openFromEmpty = () => {
    editGenRef.current += 1;
    resetForm();
    setOpen(true);
    setFocusForm((n) => n + 1);
  };
  const [name, setName] = useState("");
  const [kind, setKind] = useState("file");
  const [path, setPath] = useState("");
  const [glob, setGlob] = useState("");
  const [task, setTask] = useState("");
  const [agentType, setAgentType] = useState("builder");
  const [risk, setRisk] = useState("low");
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [editingName, setEditingName] = useState<string | null>(null);
  const folderPicker = useFolderPicker({
    folder: path.trim() || null,
    onPick: setPath,
    testId: "sentinel-folder-picker",
  });

  function resetForm() {
    setName("");
    setPath("");
    setGlob("");
    setTask("");
    setAgentType("builder");
    setRisk("low");
    setEditingName(null);
  }

  function startEdit(s: Sentinel) {
    if (submitRef.current || busy) return;
    editGenRef.current += 1;
    const cfg = s?.config && typeof s.config === "object" ? s.config : null;
    setEditingName(s.name);
    setName(s.name);
    setKind(s.kind);
    setPath(typeof cfg?.path === "string" ? cfg.path : "");
    setGlob(typeof cfg?.glob === "string" ? cfg.glob : "");
    setTask(s.task);
    setAgentType(s.agent_type);
    setRisk(s.risk);
    setFormError(null);
    setOk(null);
    setOpen(true);
    setFocusForm((n) => n + 1);
  }

  async function enableSentinels() {
    if (enablingRef.current || enabling) return;
    enablingRef.current = true;
    setEnabling(true);
    setStatusOk(null);
    setStatusError(null);
    try {
      await put("/settings", { values: { sentinels_enabled: true } });
      if (!mountedRef.current) return;
      setStatusOk(
        "Watchers are on. The first check runs in about half a minute, then every few " +
          "minutes. “Check now” works right away too.",
      );
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setStatusError(err instanceof ApiError ? err.message : String(err));
    } finally {
      enablingRef.current = false;
      if (mountedRef.current) setEnabling(false);
    }
  }

  async function pollNow() {
    if (pollingRef.current || polling) return;
    pollingRef.current = true;
    setPolling(true);
    setStatusOk(null);
    setStatusError(null);
    try {
      const r = await post<PollResult>("/sentinels/poll");
      if (!mountedRef.current) return;
      const proposals = Array.isArray(r?.proposals) ? r.proposals : [];
      if (!r?.ran) {
        setStatusOk(
          "Nothing was checked — watchers are off. Turn them on first, then check again.",
        );
      } else {
        const rulesToo = ruleWatching
          ? " The folders your rules watch are checked on their own every few minutes."
          : "";
        if (proposals.length === 0) {
          setStatusOk(`Checked — no changes noticed, nothing to suggest.${rulesToo}`);
        } else {
          setStatusOk(
            `Checked — ${proposals.length} suggestion${proposals.length === 1 ? "" : "s"} waiting for you. Review them in Autonomy → Suggestions.${rulesToo}`,
          );
        }
      }
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setStatusError(err instanceof ApiError ? err.message : String(err));
    } finally {
      pollingRef.current = false;
      if (mountedRef.current) setPolling(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (submitRef.current || busy) return;
    if (!name.trim() || !path.trim()) return;
    const mine = ++editGenRef.current;
    submitRef.current = true;
    setBusy(true);
    setFormError(null);
    setOk(null);
    const body: Record<string, unknown> = {
      name: name.trim(),
      kind,
      path: path.trim(),
      task: task.trim(),
      agent_type: agentType,
      risk,
    };
    if (glob.trim()) body.glob = glob.trim();
    try {
      if (editingName) {
        await patch(`/sentinels/${encodeURIComponent(editingName)}`, {
          path: path.trim(),
          glob: glob.trim(),
          task: task.trim(),
          agent_type: agentType,
          risk,
        });
        if (!mountedRef.current) return;
        if (editGenRef.current === mine) {
          setOk(`Watcher "${editingName}" saved.`);
          resetForm();
          setOpen(false);
        }
        reload();
        return;
      }
      await post("/sentinels", body);
      if (!mountedRef.current) return;
      if (editGenRef.current === mine) {
        setOk(
          `Watcher "${name.trim()}" added. Its first check records a baseline, so pre-existing files never fire.`,
        );
        setName("");
        setPath("");
        setGlob("");
        setTask("");
        setAgentType("builder");
        setRisk("low");
      }
      reload();
    } catch (err) {
      if (!mountedRef.current || editGenRef.current !== mine) return;
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      submitRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  async function remove(sentinelName: string) {
    if (removingRef.current.has(sentinelName)) return;
    removingRef.current.add(sentinelName);
    setDeleteError(null);
    try {
      await del(`/sentinels/${encodeURIComponent(sentinelName)}`);
      if (!mountedRef.current) return;
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setDeleteError(err instanceof ApiError ? err.message : String(err));
    } finally {
      removingRef.current.delete(sentinelName);
    }
  }

  const headerActions = (
    <div className="flex items-center gap-2">
      <button
        type="button"
        onClick={pollNow}
        disabled={polling}
        title={
          !featureEnabled
            ? "Turn watchers on first"
            : ruleWatching
              ? "Check the folders of the watchers that suggest now"
              : "Check every watched folder now"
        }
        className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 px-3 py-2 text-sm text-zinc-300 transition-colors hover:border-accent/40 hover:text-accent-soft disabled:opacity-40"
      >
        {polling ? <LoaderInline label="Checking…" /> : <><Radar size={14} /> Check now</>}
      </button>
      <button
        type="button"
        onClick={() => {
          if (editingName) {
            resetForm();
            setOpen(true);
          } else setOpen((v) => !v);
        }}
        className={featureEnabled ? "btn-accent" : "btn-ghost"}
      >
        <Plus size={14} /> Add watcher
      </button>
    </div>
  );

  const body = (
    <>
      {embedded && (
        <div className="flex flex-wrap items-center justify-between gap-2" data-testid="watchers-panel-bar">
          <p className="text-sm text-zinc-400">
            Each watcher keeps an eye on a folder and suggests a next step in Autonomy → Suggestions when files change.
          </p>
          {headerActions}
        </div>
      )}

      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      <Reveal>
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <Dot on={featureEnabled} />
              <div className="text-sm">
                {featureEnabled ? (
                  <span className="text-zinc-200">
                    Watchers are <span className="text-emerald-300">on</span> — your watched
                    folders are checked every few minutes.
                  </span>
                ) : ruleWatching ? (
                  <span className="text-zinc-300" data-testid="watchers-off-rules-on">
                    Watchers that suggest are <span className="text-amber-300">off</span>. The
                    folders your rules watch are still checked every few minutes.
                  </span>
                ) : (
                  <span className="text-zinc-300">
                    Watchers are <span className="text-amber-300">off</span> — nothing is being
                    watched. Your watchers are kept and start again when you turn watchers on.
                  </span>
                )}
                <div className="mt-0.5 text-[11px] text-zinc-500">
                  Suggestions land in{" "}
                  <Link
                    href="/autonomy"
                    className="text-accent-soft underline-offset-2 hover:underline"
                  >
                    Autonomy → Suggestions
                  </Link>{" "}
                  for your review — anything they suggest still goes through Autonomy&apos;s
                  settings, budget and approvals.
                </div>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {!featureEnabled && (
                <button
                  type="button"
                  onClick={enableSentinels}
                  disabled={enabling}
                  className="btn-accent"
                >
                  {enabling ? (
                    <LoaderInline label="Enabling…" />
                  ) : (
                    <><Power size={14} /> Turn watchers on</>
                  )}
                </button>
              )}
              <Link
                href="/autonomy"
                className="inline-flex items-center gap-1.5 rounded-xl border border-accent/30 bg-accent/[0.08] px-3 py-1.5 text-xs font-medium text-accent-soft transition-colors hover:bg-accent/[0.14]"
              >
                Review suggestions <ArrowRight size={13} />
              </Link>
            </div>
          </div>
          {!featureEnabled && (
            <div className="mt-2 text-[11px] text-zinc-600">
              Same switch as in Settings. It takes effect right away — no restart needed.
            </div>
          )}
          {(statusOk || statusError) && (
            <div className="mt-3 space-y-2">
              {statusOk && <SuccessNote>{statusOk}</SuccessNote>}
              {statusError && <ErrorNote>{statusError}</ErrorNote>}
            </div>
          )}
        </Card>
      </Reveal>

      {open && (
        <Reveal>
          <Card
            title={editingName ? `Edit watcher “${editingName}”` : "Add watcher"}
            icon={editingName ? <Pencil size={15} /> : <Plus size={15} />}
          >
            <form onSubmit={submit} className="space-y-3.5">
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor={`${fid}-name`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Name
                  </label>
                  <input
                    id={`${fid}-name`}
                    ref={formStartRef}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="downloads-watch"
                    readOnly={!!editingName}
                    title={editingName ? "The name is the watcher's key. Delete and re-add to rename it" : undefined}
                    className={`field ${editingName ? "opacity-70" : ""}`}
                  />
                </div>
                <div>
                  <label htmlFor={`${fid}-kind`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Kind
                  </label>
                  {KINDS.length <= 1 ? (
                    <input
                      id={`${fid}-kind`}
                      aria-label="Watcher kind"
                      value="Files & folders"
                      readOnly
                      className="field cursor-default opacity-80"
                    />
                  ) : (
                    <select
                      id={`${fid}-kind`}
                      aria-label="Watcher kind"
                      value={kind}
                      onChange={(e) => setKind(e.target.value)}
                      className="field"
                    >
                      {KINDS.map((k) => (
                        <option key={k} value={k}>
                          {k === "file" ? "Files & folders" : k}
                        </option>
                      ))}
                    </select>
                  )}
                  <div className="mt-1 text-[11px] text-zinc-600">
                    Watches a file or folder on this computer.
                  </div>
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor={`${fid}-path`} className="mb-1.5 flex items-center gap-1.5 text-[12px] font-medium text-zinc-400">
                    <FolderSearch size={12} /> Path to watch
                  </label>
                  <div className="flex items-center gap-1.5">
                    <input
                      id={`${fid}-path`}
                      value={path}
                      onChange={(e) => setPath(e.target.value)}
                      placeholder="C:\Users\you\Downloads"
                      className="field min-w-0 flex-1 font-mono"
                    />
                    <button
                      type="button"
                      onClick={() => void folderPicker.choose()}
                      disabled={folderPicker.asking}
                      data-testid="sentinel-folder-choose"
                      className="btn-ghost shrink-0"
                    >
                      {CHOOSE_FOLDER_WORDS}
                    </button>
                  </div>
                  {folderPicker.dialog}
                  <div className="mt-1 text-[11px] text-zinc-600">
                    A file, directory or glob. Protected paths and paths outside the allowed
                    roots are rejected.
                  </div>
                </div>
                <div>
                  <label htmlFor={`${fid}-glob`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Glob (optional)
                  </label>
                  <input
                    id={`${fid}-glob`}
                    value={glob}
                    onChange={(e) => setGlob(e.target.value)}
                    placeholder="*.pdf"
                    className="field font-mono"
                  />
                  <div className="mt-1 text-[11px] text-zinc-600">
                    Pattern relative to the path, e.g. <code className="font-mono">**/*.csv</code>.
                  </div>
                </div>
              </div>

              <div>
                <label htmlFor={`${fid}-task`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                  Suggested task (optional)
                </label>
                <input
                  id={`${fid}-task`}
                  value={task}
                  onChange={(e) => setTask(e.target.value)}
                  placeholder="Summarise any new bank statements and flag anything unusual"
                  className="field"
                />
                <div className="mt-1 text-[11px] text-zinc-600">
                  Becomes the suggestion&apos;s task when this watcher fires. Leave blank for a
                  generic “review what changed” suggestion.
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor={`${fid}-agent`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Agent type
                  </label>
                  <select
                    id={`${fid}-agent`}
                    aria-label="Agent type"
                    value={agentType}
                    onChange={(e) => setAgentType(e.target.value)}
                    className="field"
                  >
                    {agentTypes.map((a) => (
                      <option key={a} value={a}>
                        {nameOf(a)}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor={`${fid}-risk`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Risk
                  </label>
                  <select
                    id={`${fid}-risk`}
                    aria-label="Risk"
                    value={risk}
                    onChange={(e) => setRisk(e.target.value)}
                    className="field"
                  >
                    {RISKS.map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </select>
                  <div className="mt-1 text-[11px] text-zinc-600">
                    Carried onto the suggestion. A noticed change is never marked high risk.
                  </div>
                </div>
              </div>

              <div className="flex items-center gap-2">
                <button
                  type="submit"
                  disabled={busy || !name.trim() || !path.trim()}
                  className="btn-accent"
                >
                  {busy ? (
                    <LoaderInline label={editingName ? "Saving…" : "Adding…"} />
                  ) : editingName ? (
                    "Save changes"
                  ) : (
                    <><Plus size={14} /> Add watcher</>
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setOpen(false);
                    if (editingName) resetForm();
                  }}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 px-3 py-2 text-sm text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-200"
                >
                  <X size={14} /> Cancel
                </button>
              </div>
              <div className="text-[11px] text-zinc-600">
                Adding never scans or fires. The first check records a baseline, so
                pre-existing files won&apos;t flood the backlog.
              </div>
              {ok && <SuccessNote>{ok}</SuccessNote>}
              {formError && <ErrorNote>{formError}</ErrorNote>}
            </form>
          </Card>
        </Reveal>
      )}

      <Reveal>
        <Card
          title={`Your watchers${sentinels.length ? ` · ${sentinels.length}` : ""}`}
          icon={<Eye size={15} />}
        >
          {deleteError && (
            <div className="mb-3">
              <ErrorNote>{deleteError}</ErrorNote>
            </div>
          )}
          {loading && !data ? (
            <SkeletonRows rows={4} />
          ) : error && !data ? (
            <LoadFailedLine thing="Your watchers" error={error} onRetry={reload} />
          ) : sentinels.length === 0 ? (
            <Empty
              icon={<Radar size={24} />}
              title="Keep an eye on a folder"
              examples={[
                "When a new scan lands in your intake folder, suggest sorting it",
                "When a statement appears in Downloads, suggest filing it",
              ]}
              action={{ label: "Watch a folder", onClick: openFromEmpty }}
            >
              A watcher keeps an eye on a folder. When files change, it suggests a next step for you to
              approve.
            </Empty>
          ) : (
            <div className="-mx-1 overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b hairline text-[12px] font-medium text-zinc-400">
                    <th className="px-2 py-2.5 font-medium">Name</th>
                    <th className="px-2 py-2.5 font-medium">Kind</th>
                    <th className="px-2 py-2.5 font-medium">Watches</th>
                    <th className="px-2 py-2.5 font-medium">Suggests</th>
                    <th className="px-2 py-2.5 font-medium">Risk</th>
                    <th className="px-2 py-2.5 font-medium">Last checked</th>
                    <th className="px-2 py-2.5 font-medium" />
                  </tr>
                </thead>
                <tbody>
                  {sentinels.map((s) => (
                    <tr
                      key={s.id}
                      className="border-b border-white/[0.04] align-middle last:border-0 hover:bg-white/[0.02]"
                    >
                      <td className="px-2 py-2.5">
                        <span className="flex items-center gap-2">
                          <Dot on={!!s.enabled} />
                          <span className="text-zinc-100">{s.name}</span>
                        </span>
                        <ReportsTo kind="watcher" id={s.id} to={s.reports_to} onChanged={reload} />
                      </td>
                      <td className="px-2 py-2.5">
                        <Badge value={s.kind} tone="cyan" />
                      </td>
                      <td className="max-w-xs px-2 py-2.5">
                        <span
                          className="block truncate font-mono text-[11px] text-zinc-400"
                          title={watchSummary(s)}
                        >
                          {watchSummary(s)}
                        </span>
                      </td>
                      <td className="max-w-[14rem] px-2 py-2.5">
                        {s.mode === "rule" ? (
                          onOpenRules ? (
                            <button
                              type="button"
                              onClick={() => onOpenRules(s.rule_id)}
                              data-testid={`sentinel-starts-rule-${s.id}`}
                              className="block truncate text-left text-[12px] text-accent-soft underline-offset-2 hover:underline"
                            >
                              {startsRuleWords(s.rule_name)}
                            </button>
                          ) : (
                            <Link
                              href={s.rule_id ? `/reflex?rule=${encodeURIComponent(s.rule_id)}` : "/reflex"}
                              data-testid={`sentinel-starts-rule-${s.id}`}
                              className="block truncate text-[12px] text-accent-soft underline-offset-2 hover:underline"
                            >
                              {startsRuleWords(s.rule_name)}
                            </Link>
                          )
                        ) : (
                          <>
                            <span
                              className="block truncate text-[12px] text-zinc-400"
                              title={s.task || undefined}
                            >
                              {s.task || <span className="text-zinc-600">review what changed</span>}
                            </span>
                            <span className="text-[11px] text-zinc-600" title={s.agent_type}>
                              → {nameOf(s.agent_type)}
                            </span>
                          </>
                        )}
                      </td>
                      <td className="px-2 py-2.5">
                        <Badge value={s.risk} tone={s.risk === "low" ? "green" : "amber"} />
                      </td>
                      <td className="px-2 py-2.5 text-zinc-500">
                        {s.last_checked_at
                          ? new Date(s.last_checked_at).toLocaleString()
                          : "never (baseline pending)"}
                        {s.last_error && (
                          <span
                            data-testid={`sentinel-last-error-${s.id}`}
                            className="block max-w-[16rem] truncate text-[11px] text-amber-300"
                            title={s.last_error}
                          >
                            {s.last_error}
                          </span>
                        )}
                      </td>
                      <td className="px-2 py-2.5 text-right">
                        {s.mode === "rule" ? (
                          onOpenRules ? (
                            <button
                              type="button"
                              onClick={() => onOpenRules(s.rule_id)}
                              className="text-xs text-zinc-400 hover:text-zinc-100"
                            >
                              Change it on Rules
                            </button>
                          ) : (
                            <Link
                              href={s.rule_id ? `/reflex?rule=${encodeURIComponent(s.rule_id)}` : "/reflex"}
                              className="text-xs text-zinc-400 hover:text-zinc-100"
                            >
                              Change it on Rules
                            </Link>
                          )
                        ) : (
                          <>
                            <button
                              type="button"
                              onClick={() => startEdit(s)}
                              disabled={busy}
                              data-testid={`sentinel-edit-${s.id}`}
                              title={`Edit watcher "${s.name}"`}
                              aria-label={`Edit watcher ${s.name}`}
                              className="mr-1.5 inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-40"
                            >
                              <Pencil size={13} /> Edit
                            </button>
                            <ConfirmButton
                              onConfirm={() => remove(s.name)}
                              label="Delete"
                              title={`Delete watcher "${s.name}"`}
                            />
                          </>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </Reveal>
    </>
  );

  if (embedded) {
    return <div className="space-y-5" data-testid="watchers-panel">{body}</div>;
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Watchers"
          subtitle="Each watcher keeps an eye on a folder and SUGGESTS a next step when files change. Each suggestion waits in Autonomy → Suggestions for your approval."
          actions={headerActions}
        />
      </Reveal>
      {body}
    </PageShell>
  );
}

export default WatchersPanel;
