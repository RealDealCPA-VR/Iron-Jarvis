"use client";

import { useEffect, useRef, useState } from "react";
import { Lock, Monitor, X } from "lucide-react";
import { Modal } from "@/components/Modal";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { safePluginPageUrl } from "@/lib/safeExternalUrl";

function escapeHtmlAttr(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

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
  const daemonEpoch = useDaemonEpoch();
  const [askStatus, setAskStatus] = useState<string | null>(null);
  const [htmlDoc, setHtmlDoc] = useState<string | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const mountedRef = useRef(true);
  const screenGenRef = useRef(0);
  const isSaved = screen.kind !== "own_page";
  const safePage = !isSaved ? safePluginPageUrl(screen.url) : null;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      screenGenRef.current += 1;
    };
  }, []);

  useEffect(() => {
    screenGenRef.current += 1;
    setHtmlDoc(null);
    setLoadErr(null);
    setAskStatus(null);
  }, [screen.kit_id, screen.name, screen.kind, screen.url]);

  useEffect(() => {
    if (!isSaved) return;
    let alive = true;
    setLoadErr(null);
    void (async () => {
      try {
        const res = await get<{ html?: string; csp?: string }>(
          `/plugins/${encodeURIComponent(screen.kit_id)}/screen?name=${encodeURIComponent(screen.name)}&format=json`,
        );
        if (!alive || !mountedRef.current) return;
        const cspMeta = res?.csp
          ? `<meta http-equiv="Content-Security-Policy" content="${escapeHtmlAttr(res.csp)}">`
          : `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; form-action 'none';">`;
        setLoadErr(null);
        setHtmlDoc(`${cspMeta}${res?.html ?? ""}`);
      } catch (err) {
        if (!alive || !mountedRef.current) return;
        setLoadErr(err instanceof Error ? err.message : "Could not load screen.");
      }
    })();
    return () => {
      alive = false;
    };
  }, [isSaved, screen.kit_id, screen.name, daemonEpoch, retryNonce]);

  const expectedOrigin = safePage?.origin ?? "";

  useEffect(() => {
    function onMessage(ev: MessageEvent) {
      const frameWin = iframeRef.current?.contentWindow;
      if (!frameWin || ev.source !== frameWin) return;
      if (isSaved) {
        // Sandboxed srcDoc iframes have opaque origin "null" in real browsers
        // (and empty "" in jsdom's default MessageEvent constructor); reject real origins.
        if (ev.origin !== "null" && ev.origin !== "") return;
      } else {
        if (!expectedOrigin || ev.origin !== expectedOrigin) return;
      }
      const msg = ev.data;
      if (!msg || typeof msg !== "object" || msg.type !== "jarvis:ask") return;
      const tool = typeof msg.tool === "string" ? msg.tool : "";
      const args = msg.args && typeof msg.args === "object" ? msg.args : {};
      const reqId = typeof msg.id === "string" || typeof msg.id === "number" ? msg.id : undefined;
      if (!tool) return;
      const gen = screenGenRef.current;
      const kitId = screen.kit_id;
      const replyOrigin = isSaved ? "*" : expectedOrigin;
      void (async () => {
        try {
          const res = await post<{ ok: boolean; output?: string; error?: string; data?: unknown }>(
            `/plugins/${encodeURIComponent(kitId)}/screen-ask`,
            { tool, args },
          );
          if (!mountedRef.current || gen !== screenGenRef.current || iframeRef.current?.contentWindow !== frameWin) return;
          setAskStatus(res.ok ? `Ran ${tool}` : res.error || `${tool} was refused`);
          frameWin.postMessage(
            {
              type: "jarvis:answer",
              id: reqId,
              ok: Boolean(res.ok),
              output: res.output ?? "",
              error: res.error ?? "",
              data: res.data ?? null,
            },
            replyOrigin,
          );
        } catch (err) {
          if (!mountedRef.current || gen !== screenGenRef.current || iframeRef.current?.contentWindow !== frameWin) return;
          const errMsg = err instanceof Error ? err.message : "Action could not run";
          setAskStatus(errMsg);
          frameWin.postMessage(
            {
              type: "jarvis:answer",
              id: reqId,
              ok: false,
              output: "",
              error: errMsg,
              data: null,
            },
            replyOrigin,
          );
        }
      })();
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [isSaved, expectedOrigin, screen.kit_id, screen.name, screen.kind]);

  return (
    <Modal
      label={screen.name}
      onClose={onClose}
      testId="plugin-screen-dialog"
      className="h-[80vh] w-full max-w-4xl"
      z={50}
    >
      <div className="flex min-h-0 flex-1 flex-col">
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
                  : safePage
                    ? `Plug-in page · Allowed to reach ${safePage.url}`
                    : "Plug-in page · Blocked address"}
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
          <div role="alert" className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-sm text-rose-400">
            <span>{loadErr}</span>
            <button
              type="button"
              data-testid="plugin-screen-retry"
              onClick={() => setRetryNonce((n) => n + 1)}
              className="btn-ghost btn-sm"
            >
              Try again
            </button>
          </div>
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
        ) : safePage ? (
          <iframe
            ref={iframeRef}
            title={screen.name}
            src={safePage.url}
            sandbox="allow-scripts allow-forms allow-same-origin"
            referrerPolicy="no-referrer"
            className="h-full w-full flex-1 bg-zinc-950"
            data-testid="plugin-screen-iframe"
          />
        ) : (
          <div
            role="alert"
            data-testid="plugin-screen-blocked"
            className="flex flex-1 flex-col items-center justify-center gap-2 p-6 text-center text-sm text-rose-400"
          >
            <span>This plug-in page address is not allowed. Only local pages on another port can open here.</span>
          </div>
        )}

        {askStatus && (
          <div className="border-t border-white/[0.08] px-4 py-2 text-xs text-zinc-400" role="status">
            {askStatus}
          </div>
        )}
      </div>
    </Modal>
  );
}
