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
import { PageHeader } from "@/components/PageHeader";
import { ReportsTo } from "@/components/ReportsTo";
import { startsRuleWords } from "@/lib/reflexRules";
// v1.316.0 (agent-names-raw-lowercase): THE agent-name rule — built-ins
// read as words ("maintainer" → "Maintainer"), a custom agent keeps the name
// the user typed. The workflow editor's map knew only its own five agents.
import { agentLabel } from "@/lib/agentWorlds";
import { PageShell, Reveal } from "@/components/motion";

/** One watcher, as returned by the daemon's `_sentinel_view` (GET /sentinels). */
interface Sentinel {
  id: string;
  name: string;
  kind: string;
  /** Kind-specific watch spec. For "file": { path, glob? }. */
  config: Record<string, unknown>;
  task: string;
  agent_type: string;
  risk: string;
  enabled: boolean;
  last_checked_at: string | null;
  /** v1.231.0 (audit AE7): "root unreachable since <t>" while the watched
   *  folder is gone (USB / OneDrive), else the last scan error; null when
   *  the last scan succeeded. */
  last_error?: string | null;
  created_at: string;
  /** Idea 39 (39-a): the chat it reports to (null = none). */
  reports_to?: { thread_id: string; title: string } | null;
  /** Leap 05-a: "rule" = it STARTS a rule (its folder is the rule's), named
   *  by `rule_name`; changed and removed with the rule, on Rules. */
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

// Matches the backend's sentinels/models.py KINDS — only "file" is wired in
// this build (email/calendar watchers arrive with the integration layer).
const KINDS = ["file"];

// Fallback agent types when the daemon hasn't reported any agents yet
// (same list the Templates page uses).
const FALLBACK_AGENTS = ["builder", "planner", "researcher", "reviewer", "supervisor"];

// A noticed signal is never auto-high — the backend accepts low | med here.
const RISKS = ["low", "med"];

/** Human summary of a sentinel's watch spec (path + optional glob). */
function watchSummary(s: Sentinel): string {
  const path = typeof s.config.path === "string" ? s.config.path : "";
  const glob = typeof s.config.glob === "string" ? s.config.glob : "";
  if (!path) return "—";
  return glob ? `${path} · ${glob}` : path;
}

export default function SentinelsPage() {
  const { data, error, loading, reload } = usePolledApi<SentinelsResponse>(
    "/sentinels",
    10000,
  );
  // Next leaps 38-a: a change from Chat beside reads the rows again at once.
  useRecordChanged(RECORD_KEY_PREFIXES.watchers, reload);
  const offline = error && error.status === 0;
  const sentinels = data?.sentinels ?? [];
  const featureEnabled = data?.enabled ?? false;
  // Leap 05-a: a rule's own watcher is checked whatever the switch says.
  const ruleWatching = sentinels.some((s) => s.mode === "rule" && s.enabled !== false);

  // Agent types a fired sentinel can suggest (built-in + dynamic).
  const { data: agentsData } = useApi<AgentsResponse>("/agents");
  const agentTypes = (() => {
    const names = [
      ...(agentsData?.builtin ?? []),
      ...(agentsData?.dynamic ?? []).map((d) => d.name),
    ];
    return names.length ? names : FALLBACK_AGENTS;
  })();
  // Built-in comes from the roster (GET /agents' builtin list); before it
  // answers, the fallback names ARE built-ins.
  const builtinAgents = new Set(agentsData ? agentsData.builtin ?? [] : FALLBACK_AGENTS);
  const nameOf = (a: string) => agentLabel(a, { builtin: builtinAgents.has(a) });

  // Status banner actions (enable + poll now).
  const [enabling, setEnabling] = useState(false);
  const [polling, setPolling] = useState(false);
  const [statusOk, setStatusOk] = useState<string | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);

  // Add form
  const [open, setOpen] = useState(false);
  // v1.316.0 (form-labels-not-associated): ties each label to its field.
  const fid = useId();
  // v1.316.0 (carry-empty-add-scrolls-to-form): "Watch a folder" opens THIS
  // form, which sits ABOVE the list — on a phone a scrolled-down user saw
  // nothing happen. Every press bumps the counter; the effect scrolls the form
  // into view and focuses its first field (Schedules' pattern), also when the
  // header already opened it. The header Add still toggles.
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
  // v1.449.0 (Wave D item 34): the watcher being edited (its name — the key).
  // Edit opens THIS form prefilled and saves with PATCH /sentinels/{name}.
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
    setEditingName(s.name);
    setName(s.name);
    setKind(s.kind);
    setPath(typeof s.config.path === "string" ? s.config.path : "");
    setGlob(typeof s.config.glob === "string" ? s.config.glob : "");
    setTask(s.task);
    setAgentType(s.agent_type);
    setRisk(s.risk);
    setFormError(null);
    setOk(null);
    setOpen(true);
    setFocusForm((n) => n + 1);
  }

  async function enableSentinels() {
    setEnabling(true);
    setStatusOk(null);
    setStatusError(null);
    try {
      await put("/settings", { values: { sentinels_enabled: true } });
      // v1.314.0: plain words. The loop's first check runs ~30 s after it is
      // armed, then every sentinels_tick_seconds (300 s by default, config.py)
      // — so "every few minutes", never "every 30 seconds".
      setStatusOk(
        "Watchers are on. The first check runs in about half a minute, then every few " +
          "minutes. “Check now” works right away too.",
      );
      reload();
    } catch (err) {
      setStatusError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setEnabling(false);
    }
  }

  async function pollNow() {
    setPolling(true);
    setStatusOk(null);
    setStatusError(null);
    try {
      const r = await post<PollResult>("/sentinels/poll");
      if (!r.ran) {
        setStatusOk(
          "Nothing was checked — watchers are off. Turn them on first, then check again.",
        );
      } else {
        // Review (05-a): "Check now" checks the watchers that suggest; a
        // rule's folder is checked on its own (that is where it starts its
        // rule), so the sentence never stands for a rule's folder.
        const rulesToo = ruleWatching
          ? " The folders your rules watch are checked on their own every few minutes."
          : "";
        if (r.proposals.length === 0) {
          setStatusOk(`Checked — no changes noticed, nothing to suggest.${rulesToo}`);
        } else {
          setStatusOk(
            `Checked — ${r.proposals.length} suggestion${r.proposals.length === 1 ? "" : "s"} waiting for you. Review them in Autonomy → Suggestions.${rulesToo}`,
          );
        }
      }
      reload();
    } catch (err) {
      setStatusError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setPolling(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || !path.trim()) return;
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
        // Partial on the daemon; the form holds every field, so all ride.
        // "" for the pattern removes it. A new folder starts a new baseline.
        await patch(`/sentinels/${encodeURIComponent(editingName)}`, {
          path: path.trim(),
          glob: glob.trim(),
          task: task.trim(),
          agent_type: agentType,
          risk,
        });
        setOk(`Watcher "${editingName}" saved.`);
        resetForm();
        setOpen(false);
        reload();
        return;
      }
      await post("/sentinels", body);
      setOk(
        `Watcher "${name.trim()}" added. Its first check records a baseline — pre-existing files never fire.`,
      );
      setName("");
      setPath("");
      setGlob("");
      setTask("");
      setAgentType("builder");
      setRisk("low");
      reload();
    } catch (err) {
      // The daemon's 400 detail is already specific (protected path, bad glob,
      // duplicate name, unknown kind) — show it verbatim.
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function remove(sentinelName: string) {
    setDeleteError(null);
    try {
      await del(`/sentinels/${encodeURIComponent(sentinelName)}`);
      reload();
    } catch (err) {
      setDeleteError(err instanceof ApiError ? err.message : String(err));
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Watchers"
          subtitle="Each watcher keeps an eye on a folder and SUGGESTS a next step when files change. Each suggestion waits in Autonomy → Suggestions for your approval."
          actions={
            <div className="flex items-center gap-2">
              {/* v1.314.0: "Check now" (was "Poll now"). While sentinels are
                  off it stays pressable — the reply says why nothing ran —
                  and its tooltip says so before the press. */}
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
              {/* While watchers are off, "Turn watchers on" is THE primary on
                  the page; Add stays here, quieter, one press as before. */}
              <button
                type="button"
                onClick={() => {
                  // An open Edit becomes a fresh Add.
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
          }
        />
      </Reveal>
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
                  // Review (05-a): a rule's folder is checked even while
                  // suggestion watchers are off, so "nothing is being
                  // watched" would be untrue.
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
                    title={editingName ? "The name is the watcher's key — delete and re-add to rename it" : undefined}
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
                    {/* v1.449.0 (Wave D): the shared picker — Windows' own
                        folder dialog in the desktop app. */}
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
                  Becomes the suggestion's task when this watcher fires. Leave blank for a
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
                    {/* v1.316.0: built-ins in words, custom names as typed
                        (lib/agentWorlds.agentLabel); the value stays the agent
                        id the daemon stores. */}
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
                    Carried onto the suggestion — a noticed change is never marked high risk.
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
                Adding never scans or fires — the first check records a baseline, so
                pre-existing files won't flood the backlog.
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
          ) : sentinels.length === 0 ? (
            // v1.314.0: teach on a fresh install (the explanation lives in the
            // (i) popover). A fired sentinel mints SUGGEST-ONLY proposals; the
            // wording stays "suggests … for you to approve" — never an absolute
            // "never acts", because execution still flows through the dial.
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
                        {/* Idea 39 (39-a): made in a chat, it reports there. */}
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
                          // Leap 05-a: this watcher starts a rule, not a suggestion.
                          <Link
                            href={s.rule_id ? `/reflex?rule=${encodeURIComponent(s.rule_id)}` : "/reflex"}
                            data-testid={`sentinel-starts-rule-${s.id}`}
                            className="block truncate text-[12px] text-accent-soft underline-offset-2 hover:underline"
                          >
                            {startsRuleWords(s.rule_name)}
                          </Link>
                        ) : (
                          <>
                            <span
                              className="block truncate text-[12px] text-zinc-400"
                              title={s.task || undefined}
                            >
                              {s.task || <span className="text-zinc-600">review what changed</span>}
                            </span>
                            {/* v1.316.0: the agent's name; its id stays in title. */}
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
                          // Leap 05-a: its rule owns it — changed and removed there.
                          <Link
                            href={s.rule_id ? `/reflex?rule=${encodeURIComponent(s.rule_id)}` : "/reflex"}
                            className="text-xs text-zinc-400 hover:text-zinc-100"
                          >
                            Change it on Rules
                          </Link>
                        ) : (
                          <>
                            <button
                              type="button"
                              onClick={() => startEdit(s)}
                              data-testid={`sentinel-edit-${s.id}`}
                              title={`Edit watcher "${s.name}"`}
                              aria-label={`Edit watcher ${s.name}`}
                              className="mr-1.5 inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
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
    </PageShell>
  );
}
