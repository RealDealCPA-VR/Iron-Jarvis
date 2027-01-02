"use client";

/**
 * Managed portable runtimes card on /plugins (Track 3, M3.1).
 *
 * Collapsed by default so mounting /plugins makes zero extra network requests.
 * When expanded, loads GET /plugins/runtimes once and offers an explicit
 * two-step approval panel to install a pinned runtime verified by SHA-256
 * inside Iron Jarvis's own runtimes folder (never changing system PATH).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  Download,
  Loader2,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { Card, ErrorNote, LoaderInline, SuccessNote } from "@/components/ui";

export interface ManagedRuntimeItem {
  id: string;
  label: string;
  status: "managed" | "system" | "missing" | string;
  version?: string | null;
  pinned_version?: string | null;
  sha256_verified?: boolean;
  managed_path?: string | null;
  detail?: string | null;
}

export interface ManagedRuntimesResponse {
  runtimes: ManagedRuntimeItem[];
}

function errWords(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.message) return err.message;
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

function statusPill(status: string): { label: string; cls: string } {
  if (status === "managed") {
    return {
      label: "Ready (managed)",
      cls: "border-tone-ok/25 bg-tone-ok/10 text-tone-ok",
    };
  }
  if (status === "system") {
    return {
      label: "System",
      cls: "border-white/[0.1] bg-white/[0.04] text-zinc-300",
    };
  }
  return {
    label: "Missing",
    cls: "border-tone-warn/25 bg-tone-warn/10 text-tone-warn",
  };
}

export function PluginRuntimesCard() {
  const epoch = useDaemonEpoch();
  const [expanded, setExpanded] = useState(false);
  const [runtimes, setRuntimes] = useState<ManagedRuntimeItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadErr, setLoadErr] = useState("");
  const [pendingInstall, setPendingInstall] = useState<ManagedRuntimeItem | null>(null);
  const [installingId, setInstallingId] = useState<string | null>(null);
  const [actionErr, setActionErr] = useState("");
  const [actionNote, setActionNote] = useState("");

  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const busyRef = useRef(false);
  const loadedRef = useRef(false);
  loadedRef.current = loaded;
  const loadErrRef = useRef("");
  loadErrRef.current = loadErr;
  const expandedRef = useRef(false);
  expandedRef.current = expanded;
  const seenEpochRef = useRef(epoch);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    const seq = ++seqRef.current;
    setLoading(true);
    setLoadErr("");
    try {
      const res = await get<ManagedRuntimesResponse>("/plugins/runtimes");
      if (!mountedRef.current || seq !== seqRef.current) return;
      setRuntimes(Array.isArray(res?.runtimes) ? res.runtimes : []);
      setLoaded(true);
    } catch (err) {
      if (!mountedRef.current || seq !== seqRef.current) return;
      setLoadErr(errWords(err, "Managed runtimes could not be read."));
    } finally {
      if (mountedRef.current && seq === seqRef.current) setLoading(false);
    }
  }, []);

  // Fetch lazily only when the user opens the disclosure.
  useEffect(() => {
    if (!expanded) return;
    if (!loadedRef.current || loadErrRef.current) void load();
  }, [expanded, load]);

  // Recover automatically if Iron Jarvis reconnects while the card is open.
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (expandedRef.current && !loadedRef.current && loadErrRef.current) void load();
  }, [epoch, load]);

  async function confirmInstall(item: ManagedRuntimeItem) {
    if (busyRef.current) return;
    busyRef.current = true;
    setInstallingId(item.id);
    setActionErr("");
    setActionNote("");
    try {
      const res = await post<{ ok?: boolean; version?: string; runtime?: ManagedRuntimeItem; error?: string }>(
        "/plugins/runtimes/install",
        { runtime: item.id, approved: true },
      );
      if (!mountedRef.current) return;
      if (res && res.ok === false) {
        setActionErr(res.error || `Could not install ${item.label}.`);
        return;
      }
      const ver = res?.runtime?.version || res?.version || item.pinned_version || "";
      setPendingInstall(null);
      setActionNote(
        ver
          ? `Installed ${item.label} ${ver} (verified by pinned SHA-256).`
          : `Installed ${item.label} (verified by pinned SHA-256).`,
      );
      await load();
    } catch (err) {
      if (!mountedRef.current) return;
      setActionErr(errWords(err, `Could not install ${item.label}.`));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setInstallingId(null);
    }
  }

  return (
    <div data-testid="plugin-runtimes-card">
      <Card
        title="Managed runtimes"
        icon={<Cpu size={14} aria-hidden="true" />}
        right={
          <div className="flex items-center gap-1.5">
            {expanded && (
              <button
                type="button"
                onClick={() => void load()}
                disabled={loading || installingId !== null}
                aria-label="Refresh runtimes"
                className="btn-ghost btn-sm"
              >
                <RefreshCw size={12} className={loading ? "animate-spin" : ""} aria-hidden="true" />
                Refresh
              </button>
            )}
            <button
              type="button"
              data-testid="plugin-runtimes-toggle"
              aria-expanded={expanded}
              disabled={installingId !== null}
              onClick={() => setExpanded((v) => !v)}
              className="btn-ghost btn-sm"
            >
              {expanded ? (
                <ChevronDown size={12} aria-hidden="true" />
              ) : (
                <ChevronRight size={12} aria-hidden="true" />
              )}
              {expanded ? "Hide" : "Check or install"}
            </button>
          </div>
        }
      >
        <p className="text-xs leading-relaxed text-zinc-400">
          Portable runtimes for plug-ins. Kept inside Iron Jarvis; never changes your system PATH.
        </p>

        {expanded && (
          <>
            {loading && !loaded && (
              <div className="mt-3">
                <LoaderInline label="Checking runtimes…" />
              </div>
            )}

            {loadErr && (
              <div className="mt-3">
                <ErrorNote>
                  <span className="flex flex-wrap items-center gap-2">
                    <span>{loadErr}</span>
                    <button
                      type="button"
                      onClick={() => void load()}
                      className="underline underline-offset-2 hover:text-zinc-100"
                    >
                      Try again
                    </button>
                  </span>
                </ErrorNote>
              </div>
            )}

            {actionErr && (
              <div className="mt-3" data-testid="plugin-runtimes-error">
                <ErrorNote>{actionErr}</ErrorNote>
              </div>
            )}

            {actionNote && (
              <div className="mt-3" data-testid="plugin-runtimes-success">
                <SuccessNote>{actionNote}</SuccessNote>
              </div>
            )}

            {loaded && runtimes.length === 0 && !loadErr && (
              <p className="mt-3 text-xs text-zinc-500">No managed runtimes are listed for this PC.</p>
            )}

            {runtimes.length > 0 && (
              <ul className="mt-3 divide-y divide-white/[0.06] rounded-xl border border-white/[0.06] bg-ink-900/40">
                {runtimes.map((item) => {
                  const pill = statusPill(item.status);
                  const canInstall = item.status !== "managed" && Boolean(item.pinned_version);
                  const isPending = pendingInstall?.id === item.id;
                  const isInstalling = installingId === item.id;
                  return (
                    <li
                      key={item.id}
                      data-testid={`plugin-runtime-row-${item.id}`}
                      className="px-3.5 py-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="min-w-0 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[13px] font-medium text-zinc-100">{item.label}</span>
                            <span
                              data-testid={`plugin-runtime-status-${item.id}`}
                              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${pill.cls}`}
                            >
                              {item.status === "managed" && <CheckCircle2 size={11} aria-hidden="true" />}
                              {pill.label}
                            </span>
                            {item.version && (
                              <span className="font-mono text-[11px] text-zinc-400">{item.version}</span>
                            )}
                            {item.sha256_verified && (
                              <span className="inline-flex items-center gap-1 text-[11px] text-tone-ok">
                                <ShieldCheck size={11} aria-hidden="true" />
                                SHA-256 verified
                              </span>
                            )}
                          </div>
                          {item.detail && (
                            <p className="text-xs text-zinc-400">{item.detail}</p>
                          )}
                        </div>
                        {canInstall && !isPending && (
                          <button
                            type="button"
                            data-testid={`plugin-runtime-install-open-${item.id}`}
                            disabled={installingId !== null}
                            onClick={() => {
                              setActionErr("");
                              setActionNote("");
                              setPendingInstall(item);
                            }}
                            className="btn-ghost btn-sm"
                          >
                            <Download size={12} aria-hidden="true" />
                            Install…
                          </button>
                        )}
                      </div>

                      {isPending && (
                        <div
                          data-testid={`plugin-runtime-approval-${item.id}`}
                          className="mt-3 rounded-lg border border-white/[0.1] bg-white/[0.03] p-3 text-xs text-zinc-300"
                        >
                          <p className="font-medium text-zinc-100">
                            Install {item.label} {item.pinned_version ? `(${item.pinned_version})` : ""}?
                          </p>
                          <p className="mt-1 leading-relaxed text-zinc-400">
                            Verified by pinned SHA-256 before extracting into Iron Jarvis&apos;s own runtimes folder. Never changes your system PATH.
                          </p>
                          <div className="mt-2.5 flex flex-wrap items-center gap-2">
                            <button
                              type="button"
                              data-testid={`plugin-runtime-install-confirm-${item.id}`}
                              disabled={isInstalling}
                              onClick={() => void confirmInstall(item)}
                              className="btn-accent btn-sm"
                            >
                              {isInstalling && <Loader2 size={12} className="animate-spin" aria-hidden="true" />}
                              {isInstalling ? "Installing…" : "Install runtime"}
                            </button>
                            <button
                              type="button"
                              data-testid={`plugin-runtime-install-cancel-${item.id}`}
                              disabled={isInstalling}
                              onClick={() => setPendingInstall(null)}
                              className="btn-ghost btn-sm"
                            >
                              Cancel
                            </button>
                          </div>
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </>
        )}
      </Card>
    </div>
  );
}
