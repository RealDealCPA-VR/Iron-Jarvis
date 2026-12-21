"use client";

import { useEffect, useRef, useState } from "react";
import { Lock, Monitor, X } from "lucide-react";
import { get, post } from "@/lib/api";

export interface PluginScreenInfo {
  kit_id: string;
  name: string;
  kind: "saved_html" | "own_page" | string;
  path?: string;
  url?: string;
  sandbox: string;
}

interface PluginScreenFrameProps {
  screen: PluginScreenInfo;
  onClose: () => void;
}

/**
 * Sealed screen frame for saved mini-apps and localhost plug-in pages
 * (plug-in plan P5, docs/PACKS-PLAN-2026-12-19.md).
 *
 * A saved page is fetched with standard auth and rendered into an opaque
 * `srcDoc` iframe with `sandbox="allow-scripts"` (no `allow-same-origin`,
 * no sign-in token, no cookies, meta CSP `connect-src 'none'`). Any action
 * requested via `postMessage({ type: "jarvis:ask", tool, args })` goes
 * straight through `POST /plugins/{kit_id}/screen-ask` -> `ToolRegistry.invoke`.
 */
export function PluginScreenFrame({ screen, onClose }: PluginScreenFrameProps) {
  const [askStatus, setAskStatus] = useState<string | null>(null);
  const [htmlDoc, setHtmlDoc] = useState<string | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const isSaved = screen.kind !== "own_page";

  useEffect(() => {
    if (!isSaved) return;
    let alive = true;
    void (async () => {
      try {
        const res = await get<{ html?: string; csp?: string }>(
          `/plugins/${encodeURIComponent(screen.kit_id)}/screen?name=${encodeURIComponent(screen.name)}&format=json`,
        );
        if (!alive) return;
        const cspMeta = res?.csp
          ? `<meta http-equiv="Content-Security-Policy" content="${res.csp.replace(/"/g, "&quot;")}">`
          : `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; form-action 'none';">`;
        setHtmlDoc(`${cspMeta}${res?.html ?? ""}`);
      } catch (err) {
        if (!alive) return;
        setLoadErr(err instanceof Error ? err.message : "Could not load screen.");
      }
    })();
    return () => {
      alive = false;
    };
  }, [isSaved, screen.kit_id, screen.name]);

  useEffect(() => {
    function onMessage(ev: MessageEvent) {
      const frameWin = iframeRef.current?.contentWindow;
      if (!frameWin || ev.source !== frameWin) return;
      const msg = ev.data;
      if (!msg || typeof msg !== "object" || msg.type !== "jarvis:ask") return;
      const tool = typeof msg.tool === "string" ? msg.tool : "";
      const args = msg.args && typeof msg.args === "object" ? msg.args : {};
      const reqId = typeof msg.id === "string" || typeof msg.id === "number" ? msg.id : undefined;
      if (!tool) return;
      void (async () => {
        try {
          const res = await post<{ ok: boolean; output?: string; error?: string; data?: unknown }>(
            `/plugins/${encodeURIComponent(screen.kit_id)}/screen-ask`,
            { tool, args },
          );
          setAskStatus(res.ok ? `Ran ${tool}` : res.error || `${tool} was refused`);
          iframeRef.current?.contentWindow?.postMessage(
            {
              type: "jarvis:answer",
              id: reqId,
              ok: Boolean(res.ok),
              output: res.output ?? "",
              error: res.error ?? "",
              data: res.data ?? null,
            },
            "*",
          );
        } catch (err) {
          const errMsg = err instanceof Error ? err.message : "Action could not run";
          setAskStatus(errMsg);
          iframeRef.current?.contentWindow?.postMessage(
            {
              type: "jarvis:answer",
              id: reqId,
              ok: false,
              output: "",
              error: errMsg,
              data: null,
            },
            "*",
          );
        }
      })();
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [screen.kit_id]);

  useEffect(() => {
    function onKeyDown(ev: KeyboardEvent) {
      if (ev.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={screen.name}
      data-testid="plugin-screen-dialog"
      onClick={(ev) => {
        if (ev.target === ev.currentTarget) onClose();
      }}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4"
    >
      <div className="flex h-[80vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-white/[0.12] bg-zinc-950 shadow-2xl">
        <div className="flex items-center justify-between gap-3 border-b border-white/[0.08] px-4 py-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <span className="grid h-7 w-7 shrink-0 place-items-center rounded-lg border border-white/10 bg-white/[0.04] text-zinc-300">
              {isSaved ? <Lock size={14} aria-hidden /> : <Monitor size={14} aria-hidden />}
            </span>
            <div className="min-w-0">
              <h3 className="truncate text-sm font-semibold text-zinc-100">{screen.name}</h3>
              <p className="text-[11px] text-zinc-400">
                {isSaved
                  ? "Sealed frame · No network, no sign-in access, no file access"
                  : `Plug-in page · Allowed to reach ${screen.url}`}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close screen"
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-100"
          >
            <X size={16} aria-hidden />
          </button>
        </div>

        {loadErr ? (
          <div className="grid flex-1 place-items-center p-6 text-sm text-rose-400">{loadErr}</div>
        ) : isSaved ? (
          <iframe
            ref={iframeRef}
            title={screen.name}
            srcDoc={htmlDoc ?? ""}
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            className="h-full w-full flex-1 bg-zinc-950"
            data-testid="plugin-screen-iframe"
          />
        ) : (
          <iframe
            ref={iframeRef}
            title={screen.name}
            src={screen.url}
            sandbox="allow-scripts allow-forms allow-same-origin"
            referrerPolicy="no-referrer"
            className="h-full w-full flex-1 bg-zinc-950"
            data-testid="plugin-screen-iframe"
          />
        )}

        {askStatus && (
          <div className="border-t border-white/[0.08] px-4 py-2 text-xs text-zinc-400" role="status">
            {askStatus}
          </div>
        )}
      </div>
    </div>
  );
}
