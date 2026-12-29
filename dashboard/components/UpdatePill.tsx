"use client";

import { useEffect, useRef, useState } from "react";
import { DownloadCloud } from "lucide-react";

/** Minimal slice of Electron's window.ironjarvis.update bridge needed to show
 *  a quiet in-app "Update ready · Restart" pill when a release has finished
 *  downloading (so silenced OS toasts never hide a ready update). */
export interface UpdatePillState {
  status:
    | "idle"
    | "checking"
    | "up-to-date"
    | "available"
    | "downloading"
    | "downloaded"
    | "error"
    | "unsupported";
  version?: string | null;
}

export interface UpdatePillBridge {
  getState: () => Promise<UpdatePillState>;
  apply: () => Promise<unknown>;
  onState: (cb: (s: UpdatePillState) => void) => () => void;
}

function readUpdateBridge(): UpdatePillBridge | null {
  if (typeof window === "undefined") return null;
  const u = (window as unknown as { ironjarvis?: { update?: UpdatePillBridge } }).ironjarvis?.update;
  if (!u || typeof u.getState !== "function" || typeof u.onState !== "function" || typeof u.apply !== "function") {
    return null;
  }
  return u;
}

/**
 * Quiet in-app update readiness pill.
 *
 * Renders NOTHING until Electron reports `status === "downloaded"`, then shows
 * one calm pill ("vX.Y.Z ready · Restart") that invokes `update.apply()` (which
 * respects Electron's busy guard and tidy daemon shutdown). Uses `ring-1`
 * instead of `border` so placing it inside SidebarFooter preserves the sidebar
 * foot's single-line rule.
 */
export function UpdatePill({
  variant = "sidebar",
  className = "",
}: {
  variant?: "sidebar" | "bar";
  className?: string;
}) {
  const [state, setState] = useState<UpdatePillState | null>(null);
  const [applying, setApplying] = useState(false);
  const applyingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    const bridge = readUpdateBridge();
    if (!bridge) {
      return () => {
        mountedRef.current = false;
      };
    }
    let alive = true;
    let receivedPush = false;
    let off: (() => void) | undefined;
    try {
      off = bridge.onState((s) => {
        if (!alive || !s) return;
        receivedPush = true;
        setState(s);
      });
    } catch {
      /* bridge subscription threw synchronously */
    }
    try {
      Promise.resolve(bridge.getState())
        .then((s) => {
          if (alive && !receivedPush && s) setState(s);
        })
        .catch(() => {});
    } catch {
      /* bridge getState threw synchronously */
    }
    return () => {
      alive = false;
      mountedRef.current = false;
      try {
        if (typeof off === "function") off();
      } catch {
        /* ignore unsubscribe error */
      }
    };
  }, []);

  if (state?.status !== "downloaded") return null;

  const ver = state.version ? `v${String(state.version).replace(/^v/i, "")}` : "Update";
  const label = applying ? "Restarting…" : `${ver} ready · Restart`;

  async function onRestart() {
    const bridge = readUpdateBridge();
    if (!bridge || applyingRef.current || applying) return;
    applyingRef.current = true;
    setApplying(true);
    try {
      await bridge.apply();
    } catch {
      /* Updates page carries full error details */
    } finally {
      // If Electron's busy guard deferred ("Install when idle" / "Cancel"),
      // re-enable the pill so the user can press it again later.
      applyingRef.current = false;
      if (mountedRef.current) setApplying(false);
    }
  }

  if (variant === "bar") {
    return (
      <button
        type="button"
        data-testid="update-ready-pill"
        onClick={() => void onRestart()}
        disabled={applying}
        title={`${ver} is downloaded and ready — click to restart and install`}
        style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
        className={`inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-tone-success/15 px-2.5 text-[12px] font-medium text-tone-success ring-1 ring-inset ring-tone-success/30 transition-colors hover:bg-tone-success/25 disabled:opacity-60 ${className}`}
      >
        <DownloadCloud size={13} aria-hidden className="shrink-0" />
        <span className="whitespace-nowrap">{label}</span>
      </button>
    );
  }

  return (
    <button
      type="button"
      data-testid="update-ready-pill"
      onClick={() => void onRestart()}
      disabled={applying}
      title={`${ver} is downloaded and ready — click to restart and install`}
      className={`mb-1 flex w-full items-center justify-between gap-2 rounded-lg bg-tone-success/15 px-2.5 py-1.5 text-left text-[12px] font-medium text-tone-success ring-1 ring-inset ring-tone-success/30 transition-colors hover:bg-tone-success/25 disabled:opacity-60 ${className}`}
    >
      <span className="flex min-w-0 items-center gap-1.5">
        <DownloadCloud size={13} aria-hidden className="shrink-0" />
        <span className="truncate">{ver} ready</span>
      </span>
      <span className="shrink-0 underline decoration-tone-success/50 underline-offset-2">
        {applying ? "Restarting…" : "Restart"}
      </span>
    </button>
  );
}
