"use client";

/**
 * Settings › System › Maintenance › Recent problems (Track 0).
 *
 * Collapsed by default so it makes zero network requests until opened.
 * Lists deduplicated, scrubbed problems recorded by Iron Jarvis and offers
 * one-click scrubbed report copy and resolution controls.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, Check, ChevronDown, ChevronRight, ClipboardCopy, RefreshCw, Trash2 } from "lucide-react";
import { ApiError, del, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useWaitWhileMounted } from "@/lib/useWaitWhileMounted";
import { copyPlain } from "@/components/settings/MaintenanceTools";
import { ErrorNote, LoaderInline } from "@/components/ui";

export interface DiagnosticIssue {
  fingerprint: string;
  subsystem: string;
  kind: string;
  severity: string;
  summary: string;
  location: string;
  last_trace_id: string;
  count: number;
  status: string;
  first_seen_at: string;
  last_seen_at: string;
}

export interface DiagnosticIssuesResponse {
  issues: DiagnosticIssue[];
  counts: {
    open: number;
    resolved: number;
    by_subsystem: Record<string, number>;
  };
}

/** Map internal subsystem slugs to plain-English VOCABULARY.md labels so
 *  retired engine words never appear on screen. */
const SUBSYSTEM_LABELS: Record<string, string> = {
  daemon: "Iron Jarvis",
  ui: "App screen",
  chat: "Chat",
  plugins: "Extensions",
  extensions: "Extensions",
  connections: "Connections",
  documents: "Documents",
  build: "Coding",
  agents: "Agent runs",
  automations: "Automations",
  memory: "Memory",
  clients: "Clients",
  projects: "Projects",
  browser: "Browser",
  messaging: "Messaging",
  peers: "Other computers",
  phone: "Phone",
  settings: "Settings",
  diagnostics: "Diagnostics",
  maintenance: "Maintenance",
  sandbox: "Commands",
  providers: "Models",
};

export function subsystemLabel(raw: string): string {
  const key = (raw || "").trim().toLowerCase();
  return SUBSYSTEM_LABELS[key] || "Iron Jarvis";
}

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err);
}

function fmtWhen(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function MaintenanceIssuesCard({ disabled = false }: { disabled?: boolean }) {
  const epoch = useDaemonEpoch();
  const waitWhileMounted = useWaitWhileMounted();
  const [expanded, setExpanded] = useState(false);
  const [filter, setFilter] = useState<"open" | "all">("open");
  const [data, setData] = useState<DiagnosticIssuesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busyFp, setBusyFp] = useState<string | null>(null);
  const [copiedFp, setCopiedFp] = useState<string | null>(null);
  const [fallbackBundle, setFallbackBundle] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);

  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const filterRef = useRef<"open" | "all">("open");
  const busyRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const selectFilter = useCallback((next: "open" | "all") => {
    filterRef.current = next;
    setFilter(next);
    setFallbackBundle(null);
  }, []);

  const load = useCallback(async (statusFilter: "open" | "all") => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    setErr(null);
    try {
      const res = await get<DiagnosticIssuesResponse>(
        `/diagnostics/issues?status=${encodeURIComponent(statusFilter)}&limit=30`,
      );
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setData(res);
    } catch (e) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setErr(errorText(e));
    } finally {
      if (mountedRef.current && seq === loadSeqRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!expanded) return;
    void load(filter);
  }, [expanded, filter, epoch, load]);

  async function copyReport(fp: string) {
    if (disabled || busyRef.current) return;
    busyRef.current = true;
    setBusyFp(fp);
    setErr(null);
    setFallbackBundle(null);
    try {
      const bundle = await get<Record<string, unknown>>(
        `/diagnostics/issues/${encodeURIComponent(fp)}/bundle`,
      );
      if (!mountedRef.current) return;
      const text = JSON.stringify(bundle, null, 2);
      const outcome = await copyPlain(text);
      if (!mountedRef.current) return;
      if (outcome === "copied") {
        setCopiedFp(fp);
        void waitWhileMounted(2500).then((alive) => {
          if (alive && mountedRef.current) {
            setCopiedFp((cur) => (cur === fp ? null : cur));
          }
        });
      } else {
        setFallbackBundle(text);
      }
    } catch (e) {
      if (mountedRef.current) setErr(errorText(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusyFp(null);
    }
  }

  async function markResolved(fp: string) {
    if (disabled || busyRef.current) return;
    busyRef.current = true;
    setBusyFp(fp);
    setErr(null);
    setFallbackBundle(null);
    try {
      await post(`/diagnostics/issues/${encodeURIComponent(fp)}/resolve`);
      if (!mountedRef.current) return;
      await load(filterRef.current);
    } catch (e) {
      if (mountedRef.current) setErr(errorText(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusyFp(null);
    }
  }

  async function clearResolved() {
    if (disabled || busyRef.current) return;
    busyRef.current = true;
    setClearing(true);
    setErr(null);
    setFallbackBundle(null);
    try {
      await del("/diagnostics/issues");
      if (!mountedRef.current) return;
      await load(filterRef.current);
    } catch (e) {
      if (mountedRef.current) setErr(errorText(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setClearing(false);
    }
  }

  const issues = data?.issues ?? [];
  const openCount = data?.counts?.open ?? 0;
  const resolvedCount = data?.counts?.resolved ?? 0;
  const actionLocked = disabled || busyFp !== null || clearing;

  return (
    <div className="border-t hairline pt-4" data-testid="maintenance-issues">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        disabled={disabled}
        aria-expanded={expanded}
        className="flex w-full items-center justify-between text-left text-[12px] font-medium text-zinc-200 hover:text-zinc-50"
      >
        <span className="flex items-center gap-1.5">
          {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          <AlertTriangle size={13} className="text-zinc-400" />
          <span>Recent problems</span>
          {data && openCount > 0 && (
            <span className="rounded-full bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-300">
              {openCount} open
            </span>
          )}
        </span>
        <span className="text-[11px] font-normal text-zinc-500">
          {expanded ? "Hide" : "Inspect"}
        </span>
      </button>

      {expanded && (
        <div className="mt-3 space-y-2.5">
          <p className="text-[11px] leading-relaxed text-zinc-500">
            Problems Iron Jarvis recorded, grouped by cause. Copied reports leave out keys, paths and client names.
          </p>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => selectFilter("open")}
                className={`rounded px-2 py-0.5 text-[11px] ${
                  filter === "open"
                    ? "bg-zinc-800 text-zinc-100"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                Open{data ? ` (${openCount})` : ""}
              </button>
              <button
                type="button"
                onClick={() => selectFilter("all")}
                className={`rounded px-2 py-0.5 text-[11px] ${
                  filter === "all"
                    ? "bg-zinc-800 text-zinc-100"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                All{data ? ` (${openCount + resolvedCount})` : ""}
              </button>
            </div>
            <div className="flex items-center gap-1.5">
              {resolvedCount > 0 && (
                <button
                  type="button"
                  onClick={() => void clearResolved()}
                  disabled={actionLocked}
                  className="btn-ghost py-0.5 px-2 text-[11px]"
                >
                  <Trash2 size={12} /> {clearing ? "Clearing…" : "Clear resolved"}
                </button>
              )}
              <button
                type="button"
                onClick={() => void load(filterRef.current)}
                disabled={disabled || loading}
                className="btn-ghost py-0.5 px-2 text-[11px]"
                aria-label="Refresh problems"
              >
                <RefreshCw size={12} className={loading ? "animate-spin" : ""} /> Refresh
              </button>
            </div>
          </div>

          {loading && !data && <LoaderInline label="Loading problems…" />}
          {err && <ErrorNote>{err}</ErrorNote>}

          {!loading && data && issues.length === 0 && (
            <p className="rounded-lg border hairline bg-zinc-950/40 px-3 py-2.5 text-[12px] text-zinc-500">
              No recent problems recorded.
            </p>
          )}

          {issues.length > 0 && (
            <ul className="space-y-2">
              {issues.map((item) => (
                <li
                  key={item.fingerprint}
                  className="rounded-lg border hairline bg-zinc-950/50 p-2.5 text-[12px]"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <div className="flex items-center gap-1.5">
                      <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] font-medium text-zinc-300">
                        {subsystemLabel(item.subsystem)}
                      </span>
                      {item.count > 1 && (
                        <span className="text-[11px] text-amber-300/90">
                          {item.count} times
                        </span>
                      )}
                      {item.status === "resolved" && (
                        <span className="text-[11px] text-zinc-500">Resolved</span>
                      )}
                    </div>
                    <span className="text-[10px] text-zinc-500">
                      {fmtWhen(item.last_seen_at)}
                    </span>
                  </div>

                  <p className="mt-1.5 break-words text-zinc-200">{item.summary}</p>

                  {(item.location || item.last_trace_id) && (
                    <p className="mt-1 break-all font-mono text-[10px] text-zinc-500">
                      {item.location}
                      {item.location && item.last_trace_id ? " · " : ""}
                      {item.last_trace_id ? `Ref ${item.last_trace_id}` : ""}
                    </p>
                  )}

                  <div className="mt-2 flex flex-wrap gap-1.5">
                    <button
                      type="button"
                      onClick={() => void copyReport(item.fingerprint)}
                      disabled={actionLocked}
                      className="btn-ghost py-1 px-2 text-[11px]"
                    >
                      <ClipboardCopy size={12} />{" "}
                      {copiedFp === item.fingerprint ? "Copied" : "Copy report"}
                    </button>
                    {item.status === "open" && (
                      <button
                        type="button"
                        onClick={() => void markResolved(item.fingerprint)}
                        disabled={actionLocked}
                        className="btn-ghost py-1 px-2 text-[11px]"
                      >
                        <Check size={12} /> Mark resolved
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}

          {fallbackBundle && (
            <div className="rounded-lg border hairline bg-zinc-950/70 p-2.5">
              <p className="text-[11px] text-zinc-400">
                Clipboard unavailable. Copy the report below:
              </p>
              <textarea
                readOnly
                value={fallbackBundle}
                rows={6}
                aria-label="Problem report text"
                className="mt-1.5 w-full rounded border hairline bg-zinc-950 p-2 font-mono text-[10px] text-zinc-300"
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
