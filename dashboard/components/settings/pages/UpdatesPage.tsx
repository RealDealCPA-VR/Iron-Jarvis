"use client";

import { useEffect, useRef, useState } from "react";
import {
  DownloadCloud,
  GitCommitHorizontal,
  RefreshCw,
  Rocket,
  TriangleAlert,
  Terminal,
  CheckCircle2,
  Loader2,
} from "lucide-react";
import Link from "next/link";
import { post, ApiError } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { useDaemon } from "@/lib/daemon";
import { helpGuideHref } from "@/lib/helpLinks";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { Markdown } from "@/components/Markdown";
import {
  Card,
  StatusDot,
  Badge,
  OfflineHint,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  SectionLabel,
  LoaderInline,
  Code,
} from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { PageGrid } from "@/components/PageGrid";
import { UpdateChannelChoice, type ChannelBridge } from "@/components/settings/UpdateChannelChoice";

interface UpdateStatus {
  available: boolean;
  behind?: number;
  current?: string | null;
  remote?: string | null;
  branch?: string | null;
  clean?: boolean;
  reason?: string;
}

interface ApplyLogEntry {
  step: string;
  cmd: string;
  returncode: number;
  ok: boolean;
  stdout: string;
  stderr: string;
}

interface ApplyResult {
  ok: boolean;
  reason?: string;
  restart_required?: boolean;
  log?: ApplyLogEntry[];
}

/** GET /updates/changelog?version= — one version's "what changed" paragraph
 *  (v1.450.0; `iron_jarvis.changelog`). `found` false with `nearest` means this
 *  exact version wrote no notes (a patch that only moved tests) and `text` is
 *  the newest version's below it; no `text` at all means nothing to show. */
interface Changelog {
  version: string;
  found: boolean;
  latest: string;
  nearest?: string;
  title: string;
  text: string;
  note?: string;
}

/** The changelog guide on the Help page (routes/helpdocs `_DOCS`). */
export const CHANGELOG_GUIDE_HREF = helpGuideHref("changelog");

/** "What changed in vX.Y.Z" under the installed version: the paragraph the
 *  daemon serves from docs/CHANGELOG.md for `version`, drawn as markdown.
 *  Nothing is drawn while the version is unknown, while the read is out, or
 *  when the daemon has no paragraph (a missing file is `found: false`, never
 *  an error here — the card is about installing, this is a footnote). */
export function WhatChanged({ version }: { version: string | null | undefined }) {
  const v = (version ?? "").trim();
  const { data } = useApi<Changelog>(v ? `/updates/changelog?version=${encodeURIComponent(v)}` : null);
  if (!v || !data || !data.text) return null;
  const shown = data.found ? data.version : data.nearest ?? "";
  return (
    <div className="border-t border-white/[0.06] pt-4" data-testid="what-changed">
      <div className="text-sm font-semibold text-zinc-100" data-testid="what-changed-title">
        What changed in {shown}
      </div>
      {!data.found && data.nearest && (
        <p className="mt-0.5 text-[11px] text-zinc-500" data-testid="what-changed-nearest">
          v{v.replace(/^v/, "")} brought no notes of its own; these are the newest before it.
        </p>
      )}
      <div className="mt-1.5 text-[13px] leading-relaxed text-zinc-400">
        <Markdown content={data.text} />
      </div>
      <Link href={CHANGELOG_GUIDE_HREF} className="mt-2 inline-block text-[12px] text-accent-soft hover:text-accent">
        Every version → Help
      </Link>
    </div>
  );
}

/** "not a source checkout" is reported as available:false with this reason text. */
function isSourceCheckout(data: UpdateStatus | null): boolean {
  return !!data && !(data.reason ?? "").toLowerCase().includes("not a source checkout");
}

/* -------------------------------------------------------------------------- */
/*  Desktop app auto-update (electron-updater) — the packaged-app path.        */
/*  Distinct from the git self-update below (which is for source checkouts).   */
/* -------------------------------------------------------------------------- */

type UpdateState = {
  status:
    | "idle"
    | "checking"
    | "up-to-date"
    | "available"
    | "downloading"
    | "downloaded"
    | "error"
    | "unsupported";
  current?: string | null;
  version?: string | null;
  percent?: number;
  error?: string | null;
  /** v1.405.0: the channel the next check reads ("fresh" | "stable"). */
  channel?: string | null;
  /** v1.540.0 (C-LX-2): sent by a LINUX desktop only — how this copy
   *  updates. Windows sends no such field. */
  install?: "appimage" | "deb" | "folder" | null;
};

/** The releases list (every version, with its Linux files once they land). */
export const RELEASES_LIST_URL = "https://github.com/RealDealCPA-VR/Iron-Jarvis/releases";

/** v1.540.0 (C-LX-2): one line per Linux copy. The `.deb` line promises only
 *  what has been tried: its own update has not been rehearsed yet. */
export const LINUX_INSTALL_WORDS: Record<"appimage" | "deb", string> = {
  appimage: "This copy updates itself: a new version installs when you close the app or press Restart & install.",
  deb: "Updates arrive by themselves; installing one may ask for your password.",
};

/** The Updates card's line for how this Linux copy updates; nothing for
 *  Windows (no `install` field) or a value this card does not know. */
function LinuxInstallLine({ install }: { install?: UpdateState["install"] }) {
  if (install === "appimage" || install === "deb") {
    return (
      <p className="mt-1 text-[12px] text-zinc-500" data-testid="update-install-line">
        {LINUX_INSTALL_WORDS[install]}
      </p>
    );
  }
  if (install === "folder") {
    return (
      <p className="text-[13px] text-zinc-400" data-testid="update-install-line">
        This copy cannot update itself. Download the newest version from the{" "}
        <a href={RELEASES_LIST_URL} target="_blank" rel="noopener noreferrer" className="text-accent-soft hover:text-accent">
          releases page
        </a>
        .
      </p>
    );
  }
  return null;
}

interface UpdateBridge {
  getState: () => Promise<UpdateState>;
  check: () => Promise<UpdateState>;
  apply: () => Promise<unknown>;
  onState: (cb: (s: UpdateState) => void) => () => void;
  /** v1.405.0: absent on a desktop shell older than the update channel. */
  channels?: ChannelBridge["channels"];
}

function updateBridge(): UpdateBridge | undefined {
  if (typeof window === "undefined") return undefined;
  return (window as unknown as { ironjarvis?: { update?: UpdateBridge } }).ironjarvis?.update;
}

function DesktopUpdateCard({ bridge }: { bridge: UpdateBridge }) {
  const [state, setState] = useState<UpdateState | null>(null);
  const checkBusyRef = useRef(false);
  const applyBusyRef = useRef(false);
  const mountedRef = useRef(true);
  const bridgeSeqRef = useRef(0);
  const prevBridgeRef = useRef(bridge);
  const [checking, setChecking] = useState(false);
  const [applying, setApplying] = useState(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      bridgeSeqRef.current += 1;
      checkBusyRef.current = false;
      applyBusyRef.current = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    if (prevBridgeRef.current !== bridge) {
      prevBridgeRef.current = bridge;
      bridgeSeqRef.current += 1;
      checkBusyRef.current = false;
      applyBusyRef.current = false;
      setChecking(false);
      setApplying(false);
    }
    const myBridgeSeq = bridgeSeqRef.current;
    bridge
      .getState()
      .then((next) => {
        if (active && mountedRef.current && bridgeSeqRef.current === myBridgeSeq) {
          setState(next);
        }
      })
      .catch(() => {});
    const off = bridge.onState((next) => {
      if (active && mountedRef.current && bridgeSeqRef.current === myBridgeSeq) {
        setState(next);
      }
    });
    return () => {
      active = false;
      off?.();
    };
  }, [bridge]);

  const s = state?.status ?? "idle";
  const busy = s === "checking" || s === "downloading" || checking;
  const current = state?.current ?? "—";
  // v1.540.0 (C-LX-2): an unpacked Linux folder says so in place of the
  // "check" and "isn't available" lines.
  const cannotUpdate = state?.install === "folder";

  return (
    <Card title="App updates" icon={<DownloadCloud size={15} />}>
      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <span className="flex items-center gap-2 text-sm text-zinc-300">
            <StatusDot
              status={
                s === "downloaded" || s === "available"
                  ? "pending"
                  : s === "error"
                    ? "error"
                    : "ok"
              }
            />
            Installed version
          </span>
          <Badge value={`v${current}`} tone="green" />
        </div>

        {/* Status line */}
        <div className="text-[13px] text-zinc-400">
          {s === "idle" && !cannotUpdate && "Click below to check for a new version."}
          {s === "checking" && (
            <span className="inline-flex items-center gap-2 text-accent-soft">
              <Loader2 size={13} className="animate-spin" /> Checking for updates…
            </span>
          )}
          {s === "up-to-date" && (
            <span className="inline-flex items-center gap-2 text-emerald-300">
              <CheckCircle2 size={13} /> You&apos;re on the latest version.
            </span>
          )}
          {s === "available" && (
            <span className="text-amber-200">
              Update <b>v{state?.version}</b> found. Downloading…
            </span>
          )}
          {s === "downloading" && (
            <div className="space-y-1.5">
              <span className="text-amber-200">
                Downloading v{state?.version ?? ""}… {state?.percent ?? 0}%
              </span>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/[0.06]">
                <div
                  className="h-full rounded-full bg-accent transition-[width]"
                  style={{ width: `${state?.percent ?? 0}%` }}
                />
              </div>
            </div>
          )}
          {s === "downloaded" && (
            <span className="inline-flex items-center gap-2 text-emerald-300">
              <CheckCircle2 size={13} /> v{state?.version} is ready. Restart to install.
            </span>
          )}
          {s === "error" && <span role="alert" className="text-rose-300">Update error: {state?.error}</span>}
          {s === "unsupported" && !cannotUpdate && "Auto-update isn't available in this build."}
          <LinuxInstallLine install={state?.install} />
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              if (checkBusyRef.current || busy) return;
              const myBridgeSeq = bridgeSeqRef.current;
              checkBusyRef.current = true;
              setChecking(true);
              void (async () => {
                try {
                  const next = await bridge.check();
                  if (!mountedRef.current || bridgeSeqRef.current !== myBridgeSeq) return;
                  setState(next);
                } catch (err: unknown) {
                  if (!mountedRef.current || bridgeSeqRef.current !== myBridgeSeq) return;
                  const msg =
                    err instanceof Error ? err.message : String(err || "Couldn't check for updates.");
                  setState((prev) => ({
                    status: "error",
                    current: prev?.current ?? state?.current ?? "",
                    error: msg || "Couldn't check for updates.",
                  }));
                } finally {
                  if (bridgeSeqRef.current === myBridgeSeq) {
                    checkBusyRef.current = false;
                    if (mountedRef.current) setChecking(false);
                  }
                }
              })();
            }}
            disabled={busy || applying}
            className="btn-ghost text-sm disabled:opacity-50"
          >
            <RefreshCw size={14} className={busy ? "animate-spin" : ""} /> Check for updates
          </button>
          {s === "downloaded" && (
            <button
              type="button"
              disabled={applying}
              onClick={() => {
                if (applyBusyRef.current) return;
                const myBridgeSeq = bridgeSeqRef.current;
                applyBusyRef.current = true;
                setApplying(true);
                void (async () => {
                  try {
                    await bridge.apply();
                  } catch (err: unknown) {
                    if (!mountedRef.current || bridgeSeqRef.current !== myBridgeSeq) return;
                    const msg =
                      err instanceof Error ? err.message : String(err || "Couldn't apply the update.");
                    setState((prev) => ({
                      status: "error",
                      current: prev?.current ?? state?.current ?? "",
                      error: msg || "Couldn't apply the update.",
                    }));
                  } finally {
                    if (bridgeSeqRef.current === myBridgeSeq) {
                      applyBusyRef.current = false;
                      if (mountedRef.current) setApplying(false);
                    }
                  }
                })();
              }}
              className="btn-accent text-sm disabled:opacity-50"
            >
              <Rocket size={14} /> Restart &amp; install
            </button>
          )}
        </div>

        <p className="text-[11px] leading-relaxed text-zinc-600">
          Updates download in the background and only install when you choose. A running
          session is never interrupted by surprise.
        </p>

        {/* v1.450.0: the installed version's release notes (they moved out
            of the Handbook into docs/CHANGELOG.md). */}
        <WhatChanged version={state?.current ?? null} />

        {/* v1.405.0: Stable / Fresh — only with a shell that reads the
            setting (an older one has no `channels` and would ignore it). */}
        {bridge.channels && (
          <div className="border-t border-white/[0.06] pt-4">
            <UpdateChannelChoice
              bridge={bridge as ChannelBridge}
              current={state?.current ?? null}
              onChecked={(s) => {
                if (s && typeof s === "object") setState(s as UpdateState);
              }}
            />
          </div>
        )}
      </div>
    </Card>
  );
}

function ShaPill({ label, sha }: { label: string; sha?: string | null }) {
  return (
    <div className="space-y-1">
      <SectionLabel>{label}</SectionLabel>
      <div className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-1 font-mono text-[12px] text-zinc-300">
        <GitCommitHorizontal size={13} className="text-accent-soft/70" />
        {sha ?? "—"}
      </div>
    </div>
  );
}

export default function UpdatesPage() {
  const bridge = updateBridge();
  const daemonVersion = useDaemon().health?.version ?? null;
  const { data, error, loading, reload } = useApi<UpdateStatus>("/update/check");
  const offline = error && error.status === 0;

  const applyBusyRef = useRef(false);
  const mountedRef = useRef(true);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ApplyResult | null>(null);
  const [applyError, setApplyError] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      applyBusyRef.current = false;
    };
  }, []);

  const sourceCheckout = isSourceCheckout(data);
  const available = !!data?.available;
  // v1.314.0: `clean: false` means TWO things on the daemon (core/updates.py):
  // real local changes, or a probe that threw ("git error: …"). Only the
  // first may be called local changes — the second is "couldn't check".
  const checkFailed = data?.clean === false && String(data?.reason ?? "").startsWith("git error");
  const localChanges = data?.clean === false && !checkFailed;

  async function applyUpdate() {
    if (applyBusyRef.current) return;
    applyBusyRef.current = true;
    setBusy(true);
    setApplyError(null);
    setResult(null);
    try {
      const res = await post<ApplyResult>("/update/apply", { build_dashboard: true });
      if (!mountedRef.current) return;
      setResult(res);
    } catch (err) {
      if (!mountedRef.current) return;
      setApplyError(err instanceof ApiError ? err.message : String(err));
    } finally {
      applyBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Updates"
          subtitle={
            bridge
              ? "Keep the Iron Jarvis desktop app up to date: check, download, and install the latest release."
              : "Check for and apply updates to the Iron Jarvis code this copy runs from. Applying downloads the new code, updates its packages, and rebuilds the dashboard, then you restart to load it."
          }
        />
      </Reveal>

      {bridge && (
        <Reveal>
          <DesktopUpdateCard bridge={bridge} />
        </Reveal>
      )}

      {offline && !bridge && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      {/* The git self-update path only applies to a source checkout (dev). In the
          packaged desktop app the card above is the real updater. */}
      {!bridge && (
      <Reveal>
        <PageGrid cols={3}>
          {/* Status */}
          <div className="lg:col-span-1">
            <Card
              title="Status"
              icon={<DownloadCloud size={15} />}
              right={
                <button
                  type="button"
                  onClick={reload}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2 py-1 text-[11px] text-zinc-400 transition-colors hover:border-accent/30 hover:text-accent-soft"
                  title="Re-check"
                >
                  <RefreshCw size={12} /> Re-check
                </button>
              }
            >
              {loading && !data ? (
                <SkeletonRows rows={3} />
              ) : data ? (
                !sourceCheckout ? (
                  <div className="space-y-3">
                    <div className="flex items-center gap-2 text-sm text-zinc-300">
                      <StatusDot status="idle" /> Installed app
                    </div>
                    {/* v1.232.0 (audit U7): this branch is what a phone or a
                        plain browser tab sees (no desktop bridge, not a git
                        clone). It used to read "run from a clone (uv)" —
                        developer advice for a user standing on their phone. */}
                    <p className="text-[13px] leading-relaxed text-zinc-500">
                      Updates install from the desktop app on your PC (tray → Restart
                      to update). This view can only show you the version; nothing
                      here installs.
                    </p>
                    <p className="text-[11px] leading-relaxed text-zinc-600">
                      Running from a git clone instead? Self-update appears here once
                      Iron Jarvis is started from that checkout.
                    </p>
                    <WhatChanged version={daemonVersion} />
                  </div>
                ) : (
                  <div className="space-y-4">
                    <div className="flex items-center justify-between">
                      <span className="flex items-center gap-2 text-sm text-zinc-300">
                        {/* v1.314.0: amber, not green, while local changes hold it. */}
                        <StatusDot status={available || data.clean === false ? "pending" : "ok"} />
                        Repository
                      </span>
                      {/* v1.314.0: "local changes", not git's "dirty". */}
                      <Badge
                        value={
                          available
                            ? `${data.behind ?? 0} behind`
                            : localChanges
                              ? "Local changes"
                              : checkFailed
                                ? "Couldn't check"
                                : "Up to date"
                        }
                        tone={available ? "amber" : data.clean === false ? "amber" : "green"}
                        keepCase
                      />
                    </div>

                    <div className="flex flex-wrap gap-x-6 gap-y-3">
                      <ShaPill label="Current" sha={data.current} />
                      <ShaPill label="Remote" sha={data.remote} />
                    </div>

                    <div className="space-y-1">
                      <SectionLabel>Branch</SectionLabel>
                      <div className="font-mono text-[12px] text-zinc-400">
                        {data.branch ?? "—"}
                      </div>
                    </div>

                    {/* v1.314.0 (UX wave 2): the plain sentence first; the
                        daemon's own reason (git's words: "commit or stash")
                        stays one click down, never deleted. */}
                    {localChanges && (
                      <p className="text-[13px] leading-relaxed text-amber-200/90">
                        You have local changes, so updates are paused until those changes are
                        committed or set aside.
                      </p>
                    )}
                    {checkFailed && (
                      <p className="text-[13px] leading-relaxed text-amber-200/90">
                        Couldn&apos;t check for updates. The reason is below.
                      </p>
                    )}
                    {data.reason && (
                      <details className="text-[12px] text-zinc-500">
                        <summary className="cursor-pointer select-none text-zinc-400 hover:text-zinc-200">
                          Technical details
                        </summary>
                        <p className="mt-1.5 break-words font-mono text-[11px] text-zinc-400">
                          {data.reason}
                        </p>
                      </details>
                    )}
                  </div>
                )
              ) : error ? (
                <LoadFailedLine thing="The update status" error={error} onRetry={reload} />
              ) : (
                <p className="text-sm text-zinc-500">Status unavailable.</p>
              )}
            </Card>
          </div>

          {/* Action + log */}
          <div className="lg:col-span-2 space-y-6">
            <Card title="Apply update" icon={<Rocket size={15} />}>
              {!sourceCheckout && data ? (
                <p className="text-sm text-zinc-500">
                  Nothing to apply: this instance isn&apos;t a git checkout.
                </p>
              ) : (
                <div className="space-y-4">
                  <p className="flex items-start gap-2 text-[13px] leading-relaxed text-zinc-400">
                    {/* v1.316.0: the caution is amber only while there IS an
                        update to apply. Up to date, an amber warning beside a
                        green "Up to date" badge was two signals at once. */}
                    <TriangleAlert
                      size={15}
                      className={`mt-0.5 shrink-0 ${available ? "text-amber-300/80" : "text-zinc-500"}`}
                    />
                    {/* v1.314.0 (UX wave 2): the sentence in words; the exact
                        commands moved one disclosure down (below). */}
                    <span>
                      Applying downloads the new code, updates its packages and rebuilds the
                      dashboard. It won&apos;t run while this copy has local changes.
                    </span>
                  </p>
                  {/* v1.313.0: <Code> chips (theme-true) instead of literal black chips,
                      which read as dark text on a muddy slab in Daylight. One <span> so
                      the sentence flows inline — bare text nodes in a flex row each
                      became a flex item and stacked the chips on a phone. */}
                  <details className="text-[12px] text-zinc-500">
                    <summary className="cursor-pointer select-none text-zinc-400 hover:text-zinc-200">
                      The exact steps
                    </summary>
                    <p className="mt-1.5 leading-relaxed">
                      <span>
                        Applying runs{" "}
                        {/* v1.316.0: whitespace-nowrap per chip (not in
                            .code-inline, which is shared): a command never
                            breaks letter by letter on a phone. */}
                        <Code className="whitespace-nowrap">git pull --ff-only</Code>{" "}
                        →{" "}
                        <Code className="whitespace-nowrap">uv sync</Code>{" "}
                        →{" "}
                        <Code className="whitespace-nowrap">pnpm build</Code>
                        . It refuses if the working tree has uncommitted changes.
                      </span>
                    </p>
                  </details>

                  <button
                    type="button"
                    onClick={applyUpdate}
                    disabled={busy || !available}
                    // v1.316.0: brand-filled ONLY when there is an update to
                    // apply. A disabled brand-filled "Up to date" (or "Paused")
                    // looked like the page's main action while saying nothing
                    // could be done; up to date, paused and couldn't-check are
                    // all the quiet ghost now. The disabled rule is unchanged.
                    className={`${available ? "btn-accent" : "btn-ghost"} w-full`}
                    title={
                      available
                        ? "Download and rebuild"
                        : localChanges
                          ? "Paused while this copy has local changes"
                          : checkFailed
                            ? "Couldn't check for updates"
                          : "No update available"
                    }
                  >
                    {busy ? (
                      <LoaderInline label="Updating… (pull + sync + build)" />
                    ) : (
                      <>
                        <DownloadCloud size={14} />{" "}
                        {/* v1.314.0: never "Up to date" while local changes
                            are what is holding the update back. */}
                        {/* v1.316.0: before the check answers, say so — it
                            read "Up to date" while nothing was known yet. */}
                        {!data
                          ? loading
                            ? "Checking…"
                            : "Status unavailable"
                          : available
                          ? `Apply update (${data?.behind ?? 0} commits)`
                          : localChanges
                            ? "Paused — local changes"
                            : checkFailed
                              ? "Couldn't check"
                            : "Up to date"}
                      </>
                    )}
                  </button>

                  {applyError && <ErrorNote>{applyError}</ErrorNote>}

                  {result && (
                    <div className="space-y-3">
                      {result.ok ? (
                        <SuccessNote>{result.reason ?? "Update complete."}</SuccessNote>
                      ) : (
                        <ErrorNote>{result.reason ?? "Update failed."}</ErrorNote>
                      )}

                      {result.restart_required && (
                        <div className="flex items-start gap-2.5 rounded-xl border border-amber-500/25 bg-amber-500/[0.07] px-3.5 py-3 text-[13px] text-amber-100/90">
                          <RefreshCw size={15} className="mt-0.5 shrink-0 text-amber-300" />
                          <div>
                            <div className="font-semibold text-amber-200">Restart required.</div>
                            <div className="mt-0.5 text-amber-100/70">
                              The files on disk are updated, but Iron Jarvis and the
                              dashboard you&apos;re viewing are still running the old
                              code. Restart{" "}
                              <Code>ironjarvis serve</Code>{" "}
                              (and the dashboard) to load it.
                            </div>
                          </div>
                        </div>
                      )}

                      {result.log && result.log.length > 0 && (
                        <div className="space-y-1.5">
                          <SectionLabel>Build log</SectionLabel>
                          <div className="space-y-2 rounded-xl border border-white/[0.06] bg-ink-900/70 p-3 font-mono text-[11px]">
                            {result.log.map((e, i) => (
                              <div key={i} className="space-y-1">
                                <div
                                  className={`flex items-center gap-2 ${
                                    e.ok ? "text-emerald-300" : "text-rose-300"
                                  }`}
                                >
                                  <Terminal size={12} className="shrink-0" />
                                  <span className="font-semibold">{e.step}</span>
                                  <span className="text-zinc-600">rc={e.returncode}</span>
                                </div>
                                {(e.stdout || e.stderr) && (
                                  <pre className="whitespace-pre-wrap break-all pl-5 text-zinc-500">
                                    {(e.stderr || e.stdout).slice(0, 1200)}
                                  </pre>
                                )}
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </Card>
          </div>
        </PageGrid>
      </Reveal>
      )}
    </PageShell>
  );
}
