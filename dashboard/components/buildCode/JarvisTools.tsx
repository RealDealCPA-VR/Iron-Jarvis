"use client";

/**
 * v1.414.0: Build › Code knows the user — with consent.
 *
 * `JarvisToolsChip` — the session's "Iron Jarvis tools" boxes: Memory and
 * Browser, the two Capabilities Iron Jarvis serves to a coding tool (the
 * same two a Build terminal's Capabilities give it), and (v1.474.0) Hand off,
 * Build › Code's own: the tool may start another coding tool on a piece of
 * its work (never offered in a helper session). ALL OFF until the user
 * ticks one; a ticked box hands the REAL Claude Code / Codex / Pi / OpenCode
 * Iron Jarvis's own MCP connection for this session (the daemon's
 * `hosted/jarvis_tools`). Each box says what it gives and who sees it BEFORE
 * the press. A box turned on (or the last one off) reaches the tool from the
 * next message; a box turned off is refused on the tool's very next call.
 *
 * `ProfileShareOffer` — one quiet line in a new session whose tool's
 * "Share my profile with <tool>" switch is off: Share turns that existing
 * setting on through the existing route (`PUT /profile/share`); "No thanks"
 * dismisses it for good (this browser). Never automatic.
 */

import { memo, useCallback, useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import { get, patch, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { hasOpenModal } from "@/components/Modal";
import { PLUGINS_HREF, PLUGINS_LABEL } from "@/lib/pluginWords";
import { getMcpPassthroughSetting } from "@/lib/v1806Client";
import {
  JARVIS_TOOL_LABELS,
  jarvisToolKeysFor,
  appliedNextWords,
  decodeCodeSession,
  jarvisToolHint,
  jarvisToolsWords,
  shareCliOf,
  shareOfferDismissKey,
  type CodeSession,
  type JarvisTools,
} from "@/lib/buildApp";
import { decodeShareView, fileLine, shareSentence, type ShareCli } from "@/lib/profileShare";

const SESSIONS = "/build/app/sessions";

export const JarvisToolsChip = memo(function JarvisToolsChip({
  session,
  toolName,
  onChanged,
  onInfo,
  disabled = false,
}: {
  session: CodeSession;
  toolName: string;
  onChanged: (s: CodeSession) => void;
  onInfo: (words: string) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [passthrough, setPassthrough] = useState<"idle" | "on" | "off" | "err">("idle");
  const epoch = useDaemonEpoch();
  const boxRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const prevSessionIdRef = useRef(session.id);
  const id = useId();
  const tools: JarvisTools = session.jarvisTools ?? { memory: false, browser: false, handoff: false, delegate: false };
  const keys = jarvisToolKeysFor(session);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevSessionIdRef.current === session.id) return;
    prevSessionIdRef.current = session.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(null);
    setError(null);
  }, [session.id]);

  // Lazy-read extension passthrough status only when the popover opens,
  // and recover on daemon reconnect.
  useEffect(() => {
    if (!open) return;
    let alive = true;
    getMcpPassthroughSetting()
      .then((on) => {
        if (alive) setPassthrough(on ? "on" : "off");
      })
      .catch(() => {
        if (alive) setPassthrough("err");
      });
    return () => {
      alive = false;
    };
  }, [open, epoch]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Escape") {
        if (hasOpenModal()) return;
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const flip = useCallback(
    async (key: keyof JarvisTools) => {
      if (busyRef.current) return;
      busyRef.current = true;
      const mine = genRef.current;
      setBusy(key);
      setError(null);
      try {
        const raw = await patch<unknown>(`${SESSIONS}/${encodeURIComponent(session.id)}`, {
          capabilities: { [key]: !Boolean(tools[key]) },
        });
        if (!mountedRef.current || genRef.current !== mine) return;
        const next = decodeCodeSession(raw);
        if (next) onChanged(next);
        const later = appliedNextWords(raw);
        if (later) onInfo(later);
      } catch {
        if (!mountedRef.current || genRef.current !== mine) return;
        setError("That did not save. The session keeps the tools it had.");
      } finally {
        if (genRef.current === mine) {
          busyRef.current = false;
          if (mountedRef.current) setBusy(null);
        }
      }
    },
    [session.id, tools, onChanged, onInfo],
  );

  // A conversation found on disk (not started here) has no boxes yet.
  if (!session.jarvisTools) return null;
  const on = keys.some((k) => Boolean(tools[k]));
  return (
    <div className="relative" ref={boxRef}>
      <button
        ref={triggerRef}
        type="button"
        data-testid="code-jarvis-tools"
        data-on={on ? "true" : "false"}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={`${id}-panel`}
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
        className={`rounded-md px-2 py-1 text-[12px] transition-colors hover:bg-white/[0.06] disabled:opacity-50 ${
          on ? "text-accent-soft" : "text-zinc-500 hover:text-zinc-200"
        }`}
      >
        {jarvisToolsWords(tools)}
      </button>
      {open ? (
        <div
          id={`${id}-panel`}
          role="dialog"
          aria-label="Iron Jarvis tools for this session"
          data-testid="code-jarvis-tools-panel"
          className="absolute right-0 top-full z-20 mt-1 w-80 max-w-[calc(100vw-2rem)] rounded-xl bg-ink-800 p-3 shadow-card"
        >
          <p className="mb-2 text-[12px] text-zinc-400">
            Let {toolName} use Iron Jarvis&apos;s own tools in this session. Off until you tick one.
          </p>
          <ul className="space-y-2">
            {keys.map((key) => (
              <li key={key}>
                <label className="flex cursor-pointer items-start gap-2 text-[13px] text-zinc-200">
                  <input
                    type="checkbox"
                    data-testid={`code-jarvis-tool-${key}`}
                    checked={Boolean(tools[key])}
                    disabled={busy !== null}
                    onChange={() => void flip(key)}
                    className="mt-0.5"
                  />
                  <span>
                    <span className="block">{JARVIS_TOOL_LABELS[key]}</span>
                    <span className="block text-[12px] text-zinc-500">
                      {jarvisToolHint(key, toolName, session.tool)}
                    </span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
          {error ? (
            <p role="alert" className="mt-2 text-[12px] text-tone-danger">
              {error}
            </p>
          ) : null}
          <div
            data-testid="code-jarvis-tools-passthrough"
            className="mt-2.5 flex items-center justify-between gap-2 border-t border-white/[0.06] pt-2 text-[11px] text-zinc-400"
          >
            <span>
              Extensions from {PLUGINS_LABEL}:{" "}
              <span className={passthrough === "on" ? "text-tone-success" : "text-zinc-300"}>
                {passthrough === "on"
                  ? "on"
                  : passthrough === "off"
                    ? "off"
                    : passthrough === "err"
                      ? "not checked"
                      : "…"}
              </span>
            </span>
            <Link
              href={PLUGINS_HREF}
              data-testid="code-jarvis-tools-manage-extensions"
              onClick={() => setOpen(false)}
              className="text-accent-soft underline-offset-2 hover:underline"
            >
              Manage
            </Link>
          </div>
        </div>
      ) : null}
    </div>
  );
});

function dismissed(cli: string): boolean {
  try {
    return window.localStorage.getItem(shareOfferDismissKey(cli)) === "1";
  } catch {
    return false;
  }
}

export function ProfileShareOffer({ tool, toolName }: { tool: string; toolName: string }) {
  const cli = shareCliOf(tool);
  const epoch = useDaemonEpoch();
  const [row, setRow] = useState<ShareCli | null>(null);
  const [gone, setGone] = useState(() => !cli || (typeof window !== "undefined" && dismissed(cli)));
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const loadedForCliRef = useRef<string | null>(null);
  const prevCliRef = useRef(cli);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevCliRef.current === cli) return;
    prevCliRef.current = cli;
    genRef.current += 1;
    busyRef.current = false;
    loadedForCliRef.current = null;
    setRow(null);
    setGone(!cli || (typeof window !== "undefined" && dismissed(cli)));
    setBusy(false);
    setDone(false);
    setError(null);
  }, [cli]);

  useEffect(() => {
    if (!cli || gone || (typeof window !== "undefined" && dismissed(cli))) return;
    if (loadedForCliRef.current === cli) return;
    let live = true;
    const mine = genRef.current;
    get<unknown>("/profile/share")
      .then((raw) => {
        if (!live || !mountedRef.current || genRef.current !== mine) return;
        const view = decodeShareView(raw);
        loadedForCliRef.current = cli;
        setRow(view?.find((c) => c.cli === cli) ?? null);
      })
      .catch(() => {
        // An older Iron Jarvis (404) or none answering: no offer yet; retry on reconnect epoch.
        if (live && mountedRef.current && genRef.current === mine) {
          loadedForCliRef.current = null;
          setRow(null);
        }
      });
    return () => {
      live = false;
    };
  }, [cli, gone, epoch]);

  const share = useCallback(async () => {
    if (busyRef.current || !cli) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy(true);
    setError(null);
    try {
      const raw = await put<unknown>("/profile/share", { cli, on: true });
      if (!mountedRef.current || genRef.current !== mine) return;
      // v1.414.0 review: the answer is the view AFTER the write. A file that
      // could not be written (OpenCode's AGENTS.md while it reads your Claude
      // Code CLAUDE.md, a linked file, …) is said, never "shared".
      const after = decodeShareView(raw)?.find((c) => c.cli === cli);
      const refused = after?.files.map(fileLine).find((line, i) => line && after.files[i].error) ?? null;
      if (refused) {
        setError(refused);
        return;
      }
      setDone(true);
    } catch {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError("Sharing did not start. You can turn it on in Settings › Memory & you.");
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }, [cli]);

  const noThanks = useCallback(() => {
    if (busyRef.current) return;
    try {
      window.localStorage.setItem(shareOfferDismissKey(cli), "1");
    } catch {
      /* no storage: hidden for this visit */
    }
    setGone(true);
  }, [cli]);

  if (
    gone ||
    !cli ||
    (typeof window !== "undefined" && dismissed(cli)) ||
    !row ||
    row.cli !== cli ||
    !row.available ||
    (row.on && !done)
  ) {
    return null;
  }
  if (done) {
    return (
      <p role="status" data-testid="code-share-offer-done" className="mb-3 text-center text-[12px] text-zinc-500">
        Your profile is shared with {toolName}. It applies from its next start.
      </p>
    );
  }
  return (
    <div data-testid="code-share-offer" className="mb-3 rounded-lg px-3 py-2 text-[12px] text-zinc-400">
      <p>
        Share your profile with {toolName}? {shareSentence(row)}
      </p>
      <div className="mt-1.5 flex gap-2">
        <button
          type="button"
          data-testid="code-share-offer-yes"
          disabled={busy}
          onClick={() => void share()}
          className="rounded-md px-2 py-1 text-accent-soft hover:bg-white/[0.06] disabled:opacity-50"
        >
          Share your profile with {toolName}
        </button>
        <button
          type="button"
          data-testid="code-share-offer-no"
          disabled={busy}
          onClick={noThanks}
          className="rounded-md px-2 py-1 text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
        >
          No thanks
        </button>
      </div>
      {error ? (
        <p role="alert" className="mt-1 text-tone-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}
