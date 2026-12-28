"use client";

/**
 * CliUpdatesModal (v1.801.0) — quiet, on-demand modal for checking installed
 * coding tool versions, compatibility status, refreshing models & commands,
 * and updating a coding tool inside a Build terminal.
 *
 * Built on shared <Modal> (portal to document.body, Escape + backdrop dismiss,
 * focus trap & restore, body scroll lock, dark & light Mark theme safe).
 * Opens ONLY on explicit user click ("Coding tool updates…").
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpCircle,
  CheckCircle2,
  Loader2,
  RefreshCw,
  Terminal,
  X,
} from "lucide-react";
import { ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { Modal } from "@/components/Modal";
import { ToolMark, hasToolMark } from "@/components/buildCode/ToolMark";
import { toolLabel } from "@/lib/buildApp";
import {
  fetchCliStatus,
  formatCliVersion,
  mergeRefreshedCliTools,
  refreshCliStatus,
  startCliUpdateInTerminal,
  type CliToolStatus,
} from "@/lib/buildCliUpdates";
import type { TerminalInfo } from "@/lib/types";

const QUIET_BTN =
  "inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const MAIN_BTN =
  "inline-flex h-7 items-center gap-1.5 rounded-lg border border-accent/35 bg-accent/[0.1] px-2.5 text-[12px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.16] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const SUBTLE_BTN =
  "inline-flex h-7 items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.07] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";

function errorWords(e: unknown, fallback: string): string {
  if (e instanceof ApiError && e.message) return e.message;
  if (e instanceof Error && e.message) return e.message;
  return fallback;
}

export interface CliUpdatesModalProps {
  open: boolean;
  onClose: () => void;
  /** Called when "Update in terminal" opens a Build terminal so Build switches to it. */
  onOpenedTerminal?: (terminalId: string, pane?: TerminalInfo) => void;
  /** Called after models & commands are refreshed so Build refreshes its tool catalog. */
  onRefreshed?: () => void;
}

export function CliUpdatesModal({
  open,
  onClose,
  onOpenedTerminal,
  onRefreshed,
}: CliUpdatesModalProps) {
  const [tools, setTools] = useState<CliToolStatus[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [checkingLatest, setCheckingLatest] = useState(false);
  const [refreshingId, setRefreshingId] = useState<string | null>(null);
  const [updatingId, setUpdatingId] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const busyRef = useRef(false);
  const openRef = useRef(open);
  openRef.current = open;
  const onRefreshedRef = useRef(onRefreshed);
  onRefreshedRef.current = onRefreshed;
  const loadErrorRef = useRef(loadError);
  loadErrorRef.current = loadError;
  const epoch = useDaemonEpoch();
  const prevEpochRef = useRef(epoch);

  const load = useCallback(async (checkLatest: boolean) => {
    if (busyRef.current) return;
    busyRef.current = true;
    const seq = ++reqSeqRef.current;
    if (checkLatest) {
      setCheckingLatest(true);
    } else {
      setLoading(true);
    }
    setRefreshingId(null);
    setLoadError(null);
    setError(null);
    try {
      const list = await fetchCliStatus(checkLatest);
      if (seq !== reqSeqRef.current || !openRef.current) return;
      setTools(list);
      if (list.some((t) => t.fingerprintChanged)) {
        onRefreshedRef.current?.();
      }
      if (checkLatest) {
        const updates = list.filter((t) => t.updateAvailable).length;
        setStatus(
          updates > 0
            ? `Checked for updates: ${updates} ${updates === 1 ? "update" : "updates"} available.`
            : "Checked for updates: all checked coding tools are up to date.",
        );
      }
    } catch (e) {
      if (seq !== reqSeqRef.current || !openRef.current) return;
      const words = errorWords(
        e,
        checkLatest ? "Could not check for updates." : "Coding tool status could not be loaded.",
      );
      if (checkLatest) setError(words);
      else setLoadError(words);
    } finally {
      if (seq === reqSeqRef.current) {
        busyRef.current = false;
      }
      if (seq === reqSeqRef.current && openRef.current) {
        setLoading(false);
        setCheckingLatest(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) {
      reqSeqRef.current += 1;
      busyRef.current = false;
      setLoading(false);
      setCheckingLatest(false);
      setRefreshingId(null);
      setUpdatingId(null);
      return;
    }
    setStatus(null);
    setError(null);
    void load(false);
  }, [open, load]);

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (openRef.current && loadErrorRef.current) {
      void load(false);
    }
  }, [epoch, load]);

  const busy = loading || checkingLatest || refreshingId !== null || updatingId !== null;
  const lockDismiss = updatingId !== null;

  const summary = useMemo(() => {
    if (!tools) return "";
    const installedCount = tools.filter((t) => t.installed).length;
    const updatesCount = tools.filter((t) => t.updateAvailable).length;
    const parts = [`${installedCount} of ${tools.length} coding tools installed`];
    if (updatesCount > 0) {
      parts.push(`${updatesCount} ${updatesCount === 1 ? "update" : "updates"} available`);
    }
    return parts.join(" · ");
  }, [tools]);

  if (!open) return null;

  async function handleRefresh(toolId?: string) {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const seq = ++reqSeqRef.current;
    const targetId = toolId ?? "__all__";
    setRefreshingId(targetId);
    setStatus(null);
    setError(null);
    try {
      const res = await refreshCliStatus({ ...(toolId ? { tool: toolId } : {}), checkLatest: false });
      if (seq !== reqSeqRef.current || !openRef.current) return;
      if (res.tools.length > 0) setTools((cur) => mergeRefreshedCliTools(cur, res.tools));
      const names = res.refreshed.map((id) => toolLabel(id));
      setStatus(
        names.length > 0
          ? `Refreshed models and commands for ${names.join(", ")}.`
          : toolId
            ? `Refreshed models and commands for ${toolLabel(toolId)}.`
            : "Refreshed models and commands.",
      );
      onRefreshed?.();
    } catch (e) {
      if (seq !== reqSeqRef.current || !openRef.current) return;
      setError(errorWords(e, "Models and commands could not be refreshed."));
    } finally {
      if (seq === reqSeqRef.current) {
        busyRef.current = false;
      }
      if (openRef.current) {
        setRefreshingId((cur) => (cur === targetId ? null : cur));
      }
    }
  }

  async function handleUpdateInTerminal(t: CliToolStatus) {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const seq = ++reqSeqRef.current;
    setUpdatingId(t.id);
    setStatus(null);
    setError(null);
    try {
      const res = await startCliUpdateInTerminal(t.id);
      if (seq !== reqSeqRef.current || !openRef.current) return;
      if (!res.terminalId) {
        setError(`The update terminal for ${t.label} did not open.`);
        return;
      }
      onClose();
      if (res.pane) onOpenedTerminal?.(res.terminalId, res.pane);
      else onOpenedTerminal?.(res.terminalId);
    } catch (e) {
      if (seq !== reqSeqRef.current || !openRef.current) return;
      setError(errorWords(e, `Could not open an update terminal for ${t.label}.`));
    } finally {
      if (seq === reqSeqRef.current) {
        busyRef.current = false;
      }
      if (openRef.current) {
        setUpdatingId((cur) => (cur === t.id ? null : cur));
      }
    }
  }

  return (
    <Modal
      label="Coding tool updates"
      onClose={onClose}
      busy={lockDismiss}
      className="w-full max-w-3xl"
      testId="cli-updates-modal"
    >
      {/* Header */}
      <div className="flex shrink-0 items-center justify-between gap-3 border-b border-white/[0.08] px-5 py-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <ArrowUpCircle size={18} aria-hidden="true" className="shrink-0 text-accent-soft" />
          <div className="min-w-0">
            <h2 className="text-[15px] font-medium text-zinc-100">Coding tool updates</h2>
            <p className="truncate text-[12px] text-zinc-500">
              Installed versions, compatibility checks, and terminal updates for your coding tools.
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          disabled={lockDismiss}
          aria-label="Close"
          data-testid="cli-updates-x"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          <X size={15} />
        </button>
      </div>

      {/* Action toolbar */}
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-white/[0.06] px-5 py-2.5">
        <button
          type="button"
          data-testid="cli-updates-check-latest"
          disabled={busy}
          onClick={() => void load(true)}
          className={MAIN_BTN}
        >
          {checkingLatest ? (
            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
          ) : (
            <ArrowUpCircle size={12} aria-hidden="true" />
          )}
          {checkingLatest ? "Checking…" : "Check for updates"}
        </button>
        <button
          type="button"
          data-testid="cli-updates-refresh-all"
          disabled={busy}
          onClick={() => void handleRefresh()}
          className={SUBTLE_BTN}
        >
          {refreshingId === "__all__" ? (
            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
          ) : (
            <RefreshCw size={12} aria-hidden="true" />
          )}
          Refresh models &amp; commands
        </button>
        {status ? (
          <p
            data-testid="cli-updates-status"
            role="status"
            className="ml-auto min-w-0 truncate text-[12px] text-zinc-400"
          >
            {status}
          </p>
        ) : null}
      </div>

      {/* Body */}
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        {error ? (
          <p
            data-testid="cli-updates-error"
            role="alert"
            className="mb-3 rounded-lg border border-tone-danger/30 bg-tone-danger/10 px-3 py-2 text-[12px] text-tone-danger"
          >
            {error}
          </p>
        ) : null}

        {loading && !tools ? (
          <div data-testid="cli-updates-loading" className="flex items-center gap-2 py-10 text-[13px] text-zinc-400">
            <Loader2 size={15} className="animate-spin" aria-hidden="true" />
            Checking installed coding tools…
          </div>
        ) : loadError && !tools ? (
          <div data-testid="cli-updates-load-error" className="space-y-3 py-8">
            <p role="alert" className="text-[13px] text-tone-danger">
              {loadError}
            </p>
            <button type="button" onClick={() => void load(false)} className={SUBTLE_BTN}>
              <RefreshCw size={12} aria-hidden="true" /> Try again
            </button>
          </div>
        ) : !tools || tools.length === 0 ? (
          <p data-testid="cli-updates-empty" className="py-8 text-center text-[13px] text-zinc-500">
            No coding tools were reported.
          </p>
        ) : (
          <ul data-testid="cli-updates-list" className="space-y-2.5">
            {tools.map((t) => {
              const instVer = formatCliVersion(t.installedVersion);
              const latestVer = formatCliVersion(t.latestVersion);
              const isRefreshing = refreshingId === t.id;
              const isUpdating = updatingId === t.id;
              return (
                <li
                  key={t.id}
                  data-testid={`cli-tool-row-${t.id}`}
                  className="rounded-xl border border-white/[0.08] bg-ink-900/50 px-3.5 py-3"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="flex min-w-0 flex-1 items-start gap-2.5">
                      <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-white/[0.04]">
                        {hasToolMark(t.id) ? (
                          <ToolMark id={t.id} size={16} />
                        ) : (
                          <Terminal size={15} aria-hidden="true" className="text-zinc-400" />
                        )}
                      </span>
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-[13px] font-medium text-zinc-100">{t.label}</span>
                          {t.installed ? (
                            <span
                              data-testid={`cli-tool-version-${t.id}`}
                              className="rounded-md bg-white/[0.05] px-1.5 py-0.5 font-mono text-[11px] text-zinc-300"
                            >
                              {instVer || "Installed"}
                            </span>
                          ) : (
                            <span
                              data-testid={`cli-tool-version-${t.id}`}
                              className="rounded-md bg-white/[0.04] px-1.5 py-0.5 text-[11px] text-zinc-500"
                            >
                              Not installed
                            </span>
                          )}
                          {t.updateAvailable && latestVer ? (
                            <span
                              data-testid={`cli-tool-update-badge-${t.id}`}
                              className="rounded-md border border-accent/35 bg-accent/[0.12] px-1.5 py-0.5 text-[11px] font-medium text-accent-soft"
                            >
                              Update available ({latestVer})
                            </span>
                          ) : latestVer && t.installed ? (
                            <span
                              data-testid={`cli-tool-uptodate-${t.id}`}
                              className="rounded-md bg-white/[0.04] px-1.5 py-0.5 text-[11px] text-zinc-400"
                            >
                              Up to date ({latestVer})
                            </span>
                          ) : null}
                          {t.installed && t.doctorOk === true ? (
                            <span
                              data-testid={`cli-tool-doctor-${t.id}`}
                              title={t.doctorNote || "Compatibility check passed"}
                              className="inline-flex items-center gap-1 rounded-md border border-tone-success/25 bg-tone-success/10 px-1.5 py-0.5 text-[11px] text-tone-success"
                            >
                              <CheckCircle2 size={11} aria-hidden="true" />
                              Compatible
                            </span>
                          ) : t.installed && t.doctorOk === false ? (
                            <span
                              data-testid={`cli-tool-doctor-${t.id}`}
                              title={t.doctorNote || "Compatibility check reported a warning"}
                              className="inline-flex items-center gap-1 rounded-md border border-tone-warn/30 bg-tone-warn/10 px-1.5 py-0.5 text-[11px] text-tone-warn"
                            >
                              <AlertTriangle size={11} aria-hidden="true" />
                              Check warning
                            </span>
                          ) : null}
                        </div>

                        {t.installed && t.binaryPath ? (
                          <p
                            data-testid={`cli-tool-path-${t.id}`}
                            className="truncate font-mono text-[11px] text-zinc-500"
                            title={t.binaryPath}
                          >
                            {t.binaryPath}
                          </p>
                        ) : null}

                        {t.doctorNote ? (
                          <p
                            data-testid={`cli-tool-doctor-note-${t.id}`}
                            className={`text-[12px] ${t.installed && t.doctorOk === false ? "text-tone-warn" : "text-zinc-500"}`}
                          >
                            {t.doctorNote}
                          </p>
                        ) : null}

                        {t.fingerprintChanged ? (
                          <p
                            data-testid={`cli-tool-changed-${t.id}`}
                            className="text-[12px] text-accent-soft"
                          >
                            Updated on disk: refresh models &amp; commands to pick up new capabilities.
                          </p>
                        ) : null}
                      </div>
                    </div>

                    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                      {t.installed ? (
                        <button
                          type="button"
                          data-testid={`cli-tool-refresh-${t.id}`}
                          disabled={busy}
                          title={`Refresh models and commands for ${t.label}`}
                          onClick={() => void handleRefresh(t.id)}
                          className={SUBTLE_BTN}
                        >
                          {isRefreshing ? (
                            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
                          ) : (
                            <RefreshCw size={12} aria-hidden="true" />
                          )}
                          Refresh
                        </button>
                      ) : null}
                      {t.updateCommand ? (
                        <button
                          type="button"
                          data-testid={`cli-tool-update-${t.id}`}
                          disabled={busy}
                          title={t.updateCommand}
                          onClick={() => void handleUpdateInTerminal(t)}
                          className={t.updateAvailable ? MAIN_BTN : SUBTLE_BTN}
                        >
                          {isUpdating ? (
                            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
                          ) : (
                            <Terminal size={12} aria-hidden="true" />
                          )}
                          {isUpdating ? "Opening…" : t.installed ? "Update in terminal" : "Install in terminal"}
                        </button>
                      ) : null}
                    </div>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {/* Footer */}
      <div className="flex shrink-0 items-center justify-between gap-3 border-t border-white/[0.08] px-5 py-3">
        <p data-testid="cli-updates-summary" className="truncate text-[12px] text-zinc-500">
          {summary}
        </p>
        <button
          type="button"
          data-testid="cli-updates-close"
          disabled={lockDismiss}
          onClick={onClose}
          className={QUIET_BTN}
        >
          Close
        </button>
      </div>
    </Modal>
  );
}

export default CliUpdatesModal;
