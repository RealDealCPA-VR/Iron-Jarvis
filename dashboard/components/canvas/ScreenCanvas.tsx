"use client";

/**
 * SEALED MICRO-APP CANVAS (Option B): an on-demand interactive screen rendered
 * beside the chat inside an opaque `srcDoc` iframe with `sandbox="allow-scripts"`
 * (NO `allow-same-origin`, NO sign-in token, NO network access).
 *
 * Trust boundaries:
 * - Reads (`jarvis:read`) go through `POST /microapps/{id}/read` with the
 *   host-held HMAC `scope_token` (never exposed to the iframe).
 * - Writes (`jarvis:propose`) NEVER execute directly: the host creates a
 *   pending request via `POST /microapps/{id}/propose` and renders an Approval
 *   Card strictly OUTSIDE the iframe (below it, inside the host shell) with
 *   Allow once / Decline buttons calling `POST /microapps/{id}/proposals/{pid}/decide`.
 * - State (`jarvis:state:get` / `jarvis:state:set`) persists via `PUT /microapps/{id}/state`.
 * - `jarvis:sendToChat` hands plain text to the chat composer (or offers Copy).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  Check,
  ChevronDown,
  Copy,
  History,
  Loader2,
  Lock,
  Maximize2,
  MessageSquarePlus,
  Minimize2,
  Pin,
  ShieldAlert,
  X,
} from "lucide-react";
import { get, post, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import { ErrorNote, LoaderInline } from "@/components/ui";

export const MICROAPP_PREFIX = "microapp://";

export function isMicroappPath(path: string): boolean {
  return path.startsWith(MICROAPP_PREFIX) && microappIdFromPath(path).length > 0;
}

export function microappIdFromPath(path: string): string {
  if (!path.startsWith(MICROAPP_PREFIX)) return "";
  const raw = path.slice(MICROAPP_PREFIX.length).trim();
  if (!raw || raw.includes("/") || raw.includes("\\") || raw.includes("..")) return "";
  return raw;
}

export type MicroAppMeta = {
  id: string;
  thread_id?: string;
  title: string;
  version: number;
  project_id?: string | null;
  workspace?: string | null;
  local_only?: boolean;
  pinned_kit_id?: string | null;
  created_at?: string;
  updated_at?: string;
};

export type MicroAppVersionInfo = {
  version: number;
  title?: string;
  updated_at?: string;
};

export type MicroAppEnvelope = {
  microapp: MicroAppMeta;
  srcdoc: string;
  scope_token: string;
  versions: MicroAppVersionInfo[];
  state: Record<string, unknown>;
};

type PendingApproval = {
  pid: string;
  reqId?: string | number;
  frameWin: Window;
  tool: string;
  args: Record<string, unknown>;
  summary: string;
  reversible?: boolean;
  expiresAt?: string;
  busy?: boolean;
};

type PinReceipt = {
  kitId: string;
  scope: "project" | "global";
  undoId?: string;
};

type ChatHandoff = {
  text: string;
  copied: boolean;
};

const MICROAPP_EVENTS: readonly string[] = Object.freeze(["microapp.updated"]);

const FALLBACK_CSP_META =
  `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none';">`;

function ensureSealedSrcdoc(raw: string): string {
  if (!raw) return FALLBACK_CSP_META;
  if (/http-equiv\s*=\s*["']?Content-Security-Policy["']?/i.test(raw)) return raw;
  return `${FALLBACK_CSP_META}${raw}`;
}

function errMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

function formatArgsPreview(args: Record<string, unknown>): string {
  try {
    const json = JSON.stringify(args, null, 2);
    if (!json || json === "{}") return "";
    return json.length > 600 ? `${json.slice(0, 600)}\n…` : json;
  } catch {
    return "";
  }
}

export interface ScreenCanvasProps {
  path: string;
  onClose: () => void;
  onSendToChat?: (text: string) => void;
  wide?: boolean;
  onToggleWide?: () => void;
}

export function ScreenCanvas({ path, onClose, onSendToChat, wide = false, onToggleWide }: ScreenCanvasProps) {
  const microappId = microappIdFromPath(path);
  const [meta, setMeta] = useState<MicroAppMeta | null>(null);
  const [srcdoc, setSrcdoc] = useState<string | null>(null);
  const [versions, setVersions] = useState<MicroAppVersionInfo[]>([]);
  const [selectedVersion, setSelectedVersion] = useState<number>(1);
  const [frameNonce, setFrameNonce] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [statusNote, setStatusNote] = useState("");
  const [pendingApprovals, setPendingApprovals] = useState<PendingApproval[]>([]);
  const [rollingBack, setRollingBack] = useState(false);
  const [pinMenuOpen, setPinMenuOpen] = useState(false);
  const [pinning, setPinning] = useState(false);
  const [pinReceipt, setPinReceipt] = useState<PinReceipt | null>(null);
  const [undoingPin, setUndoingPin] = useState(false);
  const [handoff, setHandoff] = useState<ChatHandoff | null>(null);

  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const pinMenuRef = useRef<HTMLDivElement | null>(null);
  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const scopeTokenRef = useRef("");
  const stateRef = useRef<Record<string, unknown>>({});
  const onSendToChatRef = useRef(onSendToChat);
  onSendToChatRef.current = onSendToChat;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  const applyEnvelope = useCallback((env: MicroAppEnvelope, bumpFrame = false) => {
    const vList = Array.isArray(env.versions) && env.versions.length > 0
      ? env.versions
      : [{ version: env.microapp.version, title: env.microapp.title, updated_at: env.microapp.updated_at }];
    scopeTokenRef.current = env.scope_token || "";
    stateRef.current = env.state && typeof env.state === "object" ? env.state : {};
    setMeta(env.microapp);
    setSrcdoc(ensureSealedSrcdoc(env.srcdoc || ""));
    setVersions(vList);
    setSelectedVersion(env.microapp.version);
    setPendingApprovals([]);
    setError("");
    if (env.microapp.pinned_kit_id) {
      setPinReceipt((cur) =>
        cur && cur.kitId === env.microapp.pinned_kit_id
          ? cur
          : { kitId: env.microapp.pinned_kit_id as string, scope: env.microapp.project_id ? "project" : "global" },
      );
    } else {
      setPinReceipt(null);
    }
    if (bumpFrame) setFrameNonce((n) => n + 1);
  }, []);

  const load = useCallback(async (bumpFrame = false) => {
    if (!microappId) {
      setLoading(false);
      setError("Interactive view address is not valid.");
      return;
    }
    const seq = ++seqRef.current;
    const gen = genRef.current;
    setError("");
    setLoading(true);
    try {
      const env = await get<MicroAppEnvelope>(`/microapps/${encodeURIComponent(microappId)}?theme=dark`);
      if (!mountedRef.current || seq !== seqRef.current || gen !== genRef.current) return;
      applyEnvelope(env, bumpFrame);
      setLoading(false);
    } catch (err) {
      if (!mountedRef.current || seq !== seqRef.current || gen !== genRef.current) return;
      setLoading(false);
      setError(errMessage(err, "Interactive view could not be loaded."));
    }
  }, [microappId, applyEnvelope]);

  // Reset cleanly whenever switching to another micro-app.
  useEffect(() => {
    genRef.current += 1;
    seqRef.current += 1;
    busyRef.current = false;
    scopeTokenRef.current = "";
    stateRef.current = {};
    setMeta(null);
    setSrcdoc(null);
    setVersions([]);
    setPendingApprovals([]);
    setStatusNote("");
    setPinMenuOpen(false);
    setPinReceipt(null);
    setHandoff(null);
    void load(false);
  }, [microappId, load]);

  // Retry automatically if Iron Jarvis reconnects after an initial load failure.
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const hasMetaRef = useRef(false);
  hasMetaRef.current = meta !== null;
  const errorRef = useRef("");
  errorRef.current = error;
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!hasMetaRef.current && errorRef.current) void load(false);
  }, [epoch, load]);

  // Reload live when this micro-app is updated by a follow-up turn.
  const { events } = useEvents(5, { types: MICROAPP_EVENTS });
  const newest = events[0];
  const seenEventRef = useRef<string | null>(null);
  useEffect(() => {
    if (!newest || newest.id === seenEventRef.current) return;
    seenEventRef.current = newest.id;
    const p = (newest.payload ?? {}) as { microapp_id?: unknown };
    if (newest.type === "microapp.updated" && p.microapp_id === microappId) {
      void load(true);
    }
  }, [newest, microappId, load]);

  // Close the Pin dropdown on click-outside or Escape.
  useEffect(() => {
    if (!pinMenuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (!pinMenuRef.current?.contains(e.target as Node)) setPinMenuOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setPinMenuOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [pinMenuOpen]);

  // Host-side message bridge for the opaque sandboxed iframe.
  useEffect(() => {
    function reply(frameWin: Window, payload: Record<string, unknown>) {
      if (!mountedRef.current || iframeRef.current?.contentWindow !== frameWin) return;
      frameWin.postMessage(payload, "*");
    }

    function onMessage(ev: MessageEvent) {
      const frameWin = iframeRef.current?.contentWindow;
      if (!frameWin || ev.source !== frameWin) return;
      // Sandboxed srcDoc iframes have opaque origin "null" in real browsers
      // (and empty "" in jsdom's default MessageEvent constructor); reject real origins.
      if (ev.origin !== "null" && ev.origin !== "") return;
      const msg = ev.data;
      if (!msg || typeof msg !== "object" || typeof msg.type !== "string") return;

      const reqId = typeof msg.id === "string" || typeof msg.id === "number" ? msg.id : undefined;
      const gen = genRef.current;
      const id = microappId;
      if (!id) return;

      if (msg.type === "jarvis:state:get") {
        reply(frameWin, {
          type: "jarvis:answer",
          id: reqId,
          ok: true,
          state: stateRef.current,
          data: stateRef.current,
        });
        return;
      }

      if (msg.type === "jarvis:state:set") {
        const rawPatch = msg.patch && typeof msg.patch === "object"
          ? (msg.patch as Record<string, unknown>)
          : msg.state && typeof msg.state === "object"
            ? (msg.state as Record<string, unknown>)
            : null;
        if (!rawPatch) {
          reply(frameWin, {
            type: "jarvis:answer",
            id: reqId,
            ok: false,
            error: "Invalid state update.",
          });
          return;
        }
        const token = scopeTokenRef.current;
        void (async () => {
          try {
            const res = await put<{ ok?: boolean; state?: Record<string, unknown>; error?: string }>(
              `/microapps/${encodeURIComponent(id)}/state`,
              { scope_token: token, patch: rawPatch },
            );
            if (!mountedRef.current || gen !== genRef.current) return;
            const nextState = res.state && typeof res.state === "object"
              ? res.state
              : { ...stateRef.current, ...rawPatch };
            stateRef.current = nextState;
            reply(frameWin, {
              type: "jarvis:answer",
              id: reqId,
              ok: res.ok !== false,
              state: nextState,
              data: nextState,
              error: res.error ?? "",
            });
          } catch (err) {
            if (!mountedRef.current || gen !== genRef.current) return;
            reply(frameWin, {
              type: "jarvis:answer",
              id: reqId,
              ok: false,
              error: errMessage(err, "State could not be saved."),
            });
          }
        })();
        return;
      }

      if (msg.type === "jarvis:read") {
        const tool = typeof msg.tool === "string" ? msg.tool.trim() : "";
        const args = msg.args && typeof msg.args === "object" ? (msg.args as Record<string, unknown>) : {};
        if (!tool) return;
        const token = scopeTokenRef.current;
        void (async () => {
          try {
            const res = await post<{ ok?: boolean; output?: string; error?: string; data?: unknown }>(
              `/microapps/${encodeURIComponent(id)}/read`,
              { scope_token: token, tool, args },
            );
            if (!mountedRef.current || gen !== genRef.current) return;
            reply(frameWin, {
              type: "jarvis:answer",
              id: reqId,
              ok: Boolean(res.ok),
              output: res.output ?? "",
              error: res.error ?? "",
              data: res.data ?? null,
            });
          } catch (err) {
            if (!mountedRef.current || gen !== genRef.current) return;
            reply(frameWin, {
              type: "jarvis:answer",
              id: reqId,
              ok: false,
              output: "",
              error: errMessage(err, "Read action could not run."),
              data: null,
            });
          }
        })();
        return;
      }

      if (msg.type === "jarvis:propose") {
        const tool = typeof msg.tool === "string" ? msg.tool.trim() : "";
        const args = msg.args && typeof msg.args === "object" ? (msg.args as Record<string, unknown>) : {};
        const summary = typeof msg.summary === "string" && msg.summary.trim()
          ? msg.summary.trim()
          : `Run ${tool}`;
        if (!tool) return;
        const token = scopeTokenRef.current;
        void (async () => {
          try {
            const res = await post<{
              ok?: boolean;
              proposal_id?: string;
              tool?: string;
              args?: Record<string, unknown>;
              summary?: string;
              reversible?: boolean | string;
              expires_at?: string;
              error?: string;
            }>(`/microapps/${encodeURIComponent(id)}/propose`, {
              scope_token: token,
              tool,
              args,
              summary,
            });
            if (!mountedRef.current || gen !== genRef.current) return;
            if (!res.ok || !res.proposal_id) {
              const reason = res.error || `${tool} was not allowed.`;
              setStatusNote(reason);
              reply(frameWin, {
                type: "jarvis:answer",
                id: reqId,
                ok: false,
                output: "",
                error: reason,
                data: null,
              });
              return;
            }
            const isIrreversible =
              res.reversible === false || res.reversible === "irreversible";
            const nextItem: PendingApproval = {
              pid: res.proposal_id,
              reqId,
              frameWin,
              tool: res.tool || tool,
              args: res.args && typeof res.args === "object" ? res.args : args,
              summary: res.summary || summary,
              reversible: isIrreversible ? false : res.reversible !== undefined ? true : undefined,
              expiresAt: res.expires_at,
            };
            setPendingApprovals((prev) =>
              prev.some((p) => p.pid === nextItem.pid) ? prev : [...prev, nextItem],
            );
          } catch (err) {
            if (!mountedRef.current || gen !== genRef.current) return;
            const reason = errMessage(err, "Action request could not be created.");
            setStatusNote(reason);
            reply(frameWin, {
              type: "jarvis:answer",
              id: reqId,
              ok: false,
              output: "",
              error: reason,
              data: null,
            });
          }
        })();
        return;
      }

      if (msg.type === "jarvis:sendToChat") {
        const rawSummary = typeof msg.summary === "string"
          ? msg.summary.trim()
          : typeof msg.text === "string"
            ? msg.text.trim()
            : "";
        let dataSnippet = "";
        if (msg.data !== undefined && msg.data !== null) {
          try {
            const s = typeof msg.data === "string" ? msg.data : JSON.stringify(msg.data);
            if (s && s !== "{}" && s !== "[]") dataSnippet = s.slice(0, 1200);
          } catch {
            /* ignore unserializable data */
          }
        }
        const text = rawSummary && dataSnippet
          ? `${rawSummary}\n${dataSnippet}`
          : rawSummary || dataSnippet;
        if (!text) return;
        if (onSendToChatRef.current) {
          onSendToChatRef.current(text);
          setStatusNote("Sent to chat composer.");
          setHandoff(null);
        } else {
          setHandoff({ text, copied: false });
          setStatusNote("Ready to copy into chat.");
        }
        if (reqId !== undefined) {
          reply(frameWin, { type: "jarvis:answer", id: reqId, ok: true });
        }
      }
    }

    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [microappId]);

  async function decideApproval(item: PendingApproval, decision: "approve" | "decline") {
    if (busyRef.current || item.busy) return;
    const gen = genRef.current;
    busyRef.current = true;
    setPendingApprovals((prev) =>
      prev.map((p) => (p.pid === item.pid ? { ...p, busy: true } : p)),
    );
    try {
      const res = await post<{
        ok?: boolean;
        proposal_id?: string;
        decision?: string;
        executed?: boolean;
        output?: string;
        error?: string;
        data?: unknown;
      }>(
        `/microapps/${encodeURIComponent(microappId)}/proposals/${encodeURIComponent(item.pid)}/decide`,
        { decision },
      );
      if (!mountedRef.current || gen !== genRef.current) return;
      setPendingApprovals((prev) => prev.filter((p) => p.pid !== item.pid));
      const approvedOk = decision === "approve" && Boolean(res.ok) && res.executed !== false;
      if (iframeRef.current?.contentWindow === item.frameWin) {
        item.frameWin.postMessage(
          {
            type: "jarvis:answer",
            id: item.reqId,
            ok: approvedOk,
            decision: res.decision ?? decision,
            output: res.output ?? "",
            error: res.error ?? "",
            data: res.data ?? null,
          },
          "*",
        );
      }
      if (decision === "decline") {
        setStatusNote(`Declined: ${item.tool} did not run.`);
      } else if (approvedOk) {
        setStatusNote(`Allowed once: ${item.tool} finished.`);
      } else {
        setStatusNote(`Allowed once: ${item.tool} did not finish (${res.error || "failed"}).`);
      }
    } catch (err) {
      if (!mountedRef.current || gen !== genRef.current) return;
      const reason = errMessage(err, "Decision could not be sent.");
      setPendingApprovals((prev) =>
        prev.map((p) => (p.pid === item.pid ? { ...p, busy: false } : p)),
      );
      setStatusNote(reason);
    } finally {
      if (gen === genRef.current) busyRef.current = false;
    }
  }

  async function handleRollback() {
    if (!meta || busyRef.current || rollingBack) return;
    const sorted = [...versions].sort((a, b) => a.version - b.version);
    const prevVersion = [...sorted].reverse().find((v) => v.version < meta.version)?.version;
    const target = selectedVersion !== meta.version ? selectedVersion : prevVersion;
    if (!target || target === meta.version) return;
    const seq = ++seqRef.current;
    const gen = genRef.current;
    busyRef.current = true;
    setRollingBack(true);
    setError("");
    try {
      const env = await post<MicroAppEnvelope>(
        `/microapps/${encodeURIComponent(microappId)}/rollback`,
        { version: target },
      );
      if (!mountedRef.current || seq !== seqRef.current || gen !== genRef.current) return;
      applyEnvelope(env, true);
      setStatusNote(`Restored v${target}.`);
    } catch (err) {
      if (!mountedRef.current || seq !== seqRef.current || gen !== genRef.current) return;
      setError(errMessage(err, "Version could not be restored."));
    } finally {
      if (gen === genRef.current) {
        busyRef.current = false;
        if (mountedRef.current) setRollingBack(false);
      }
    }
  }

  async function handlePin(scope: "project" | "global") {
    if (!meta || busyRef.current || pinning) return;
    const gen = genRef.current;
    busyRef.current = true;
    setPinning(true);
    setPinMenuOpen(false);
    setError("");
    try {
      const res = await post<{
        ok?: boolean;
        kit_id?: string;
        pinned_kit_id?: string;
        scope?: "project" | "global";
        undo_id?: string;
      }>(`/microapps/${encodeURIComponent(microappId)}/pin`, { scope });
      if (!mountedRef.current || gen !== genRef.current) return;
      const kitId = res.pinned_kit_id || res.kit_id || microappId;
      const finalScope = res.scope === "project" || res.scope === "global" ? res.scope : scope;
      const hasUndo = typeof res.undo_id === "string" && res.undo_id.length > 0;
      setMeta((cur) => (cur ? { ...cur, pinned_kit_id: kitId } : cur));
      setPinReceipt({ kitId, scope: finalScope, undoId: hasUndo ? res.undo_id : undefined });
      setStatusNote(
        finalScope === "project"
          ? hasUndo
            ? "Pinned to this project. You can undo this change anytime."
            : "Pinned to this project. You can remove it anytime in Apps."
          : hasUndo
            ? "Pinned everywhere. You can undo this change anytime."
            : "Pinned everywhere. You can remove it anytime in Apps.",
      );
    } catch (err) {
      if (!mountedRef.current || gen !== genRef.current) return;
      setError(errMessage(err, "Could not pin this view."));
    } finally {
      if (gen === genRef.current) {
        busyRef.current = false;
        if (mountedRef.current) setPinning(false);
      }
    }
  }

  async function handleUndoPin() {
    if (!pinReceipt?.undoId || busyRef.current || undoingPin) return;
    const gen = genRef.current;
    busyRef.current = true;
    setUndoingPin(true);
    try {
      await post(`/undo/${encodeURIComponent(pinReceipt.undoId)}`, {});
      if (!mountedRef.current || gen !== genRef.current) return;
      setMeta((cur) => (cur ? { ...cur, pinned_kit_id: null } : cur));
      setPinReceipt(null);
      setStatusNote("Pin undone.");
    } catch (err) {
      if (!mountedRef.current || gen !== genRef.current) return;
      setError(errMessage(err, "Could not undo the pin."));
    } finally {
      if (gen === genRef.current) {
        busyRef.current = false;
        if (mountedRef.current) setUndoingPin(false);
      }
    }
  }

  async function copyHandoff() {
    if (!handoff) return;
    try {
      await navigator.clipboard.writeText(handoff.text);
      if (mountedRef.current) setHandoff({ text: handoff.text, copied: true });
    } catch {
      /* text stays visible for manual copy */
    }
  }

  const title = meta?.title?.trim() || "Interactive view";
  const sortedVersions = [...versions].sort((a, b) => a.version - b.version);
  const canRollback =
    !!meta &&
    sortedVersions.length > 1 &&
    (selectedVersion !== meta.version || sortedVersions.some((v) => v.version < meta.version));
  const rollbackTarget = meta
    ? selectedVersion !== meta.version
      ? selectedVersion
      : [...sortedVersions].reverse().find((v) => v.version < meta.version)?.version
    : undefined;

  return (
    <div className="flex h-full min-h-0 flex-col gap-2" data-testid="screen-canvas">
      {/* Calm native header matching DocCanvas / SheetCanvas */}
      <div className="flex shrink-0 flex-wrap items-center gap-2 rounded-xl border border-white/[0.06] bg-ink-850/60 px-3 py-2">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <span
            className="inline-flex shrink-0 items-center gap-1 text-emerald-400"
            title="Sealed frame with no internet access"
          >
            <span className="h-2 w-2 rounded-full bg-emerald-400" aria-hidden="true" />
            <Lock size={12} aria-hidden="true" />
          </span>
          <span className="min-w-0 truncate text-[12px] font-medium text-zinc-200" title={title}>
            {title}
          </span>
          <span
            data-testid="screen-canvas-sealed-pill"
            className="shrink-0 rounded-full border border-emerald-500/20 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300"
          >
            Sealed · No internet
          </span>
        </div>

        <div className="ml-auto flex shrink-0 flex-wrap items-center gap-1.5">
          {sortedVersions.length > 0 && (
            <div className="flex items-center gap-1">
              <select
                aria-label="Version"
                data-testid="screen-canvas-version-select"
                value={selectedVersion}
                disabled={rollingBack}
                onChange={(e) => setSelectedVersion(Number(e.target.value))}
                className="h-6 rounded-md border border-white/[0.08] bg-ink-900 px-1.5 text-[11px] text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
              >
                {sortedVersions.map((v) => (
                  <option key={v.version} value={v.version}>
                    {`v${v.version}`}
                  </option>
                ))}
              </select>
              {canRollback && (
                <button
                  type="button"
                  data-testid="screen-canvas-rollback"
                  disabled={rollingBack}
                  onClick={() => void handleRollback()}
                  title={rollbackTarget ? `Restore v${rollbackTarget}` : "Rollback"}
                  className="inline-flex h-6 items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.04] px-2 text-[11px] text-zinc-300 transition-colors hover:bg-white/[0.08] hover:text-zinc-100 disabled:opacity-50"
                >
                  {rollingBack ? <Loader2 size={11} className="animate-spin" /> : <History size={11} />}
                  Rollback
                </button>
              )}
            </div>
          )}

          {pinReceipt ? (
            <span
              data-testid="screen-canvas-pinned-badge"
              className="inline-flex h-6 items-center gap-1 rounded-md border border-emerald-500/20 bg-emerald-500/10 px-2 text-[11px] text-emerald-300"
            >
              <Check size={11} aria-hidden="true" />
              Pinned
            </span>
          ) : (
            <div ref={pinMenuRef} className="relative">
              <button
                type="button"
                data-testid="screen-canvas-pin-trigger"
                aria-expanded={pinMenuOpen}
                aria-haspopup="menu"
                disabled={pinning || !meta}
                onClick={() => setPinMenuOpen((o) => !o)}
                className="inline-flex h-6 items-center gap-1 rounded-md px-2 text-[11px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
              >
                {pinning ? <Loader2 size={11} className="animate-spin" /> : <Pin size={11} />}
                Pin
                <ChevronDown size={11} aria-hidden="true" />
              </button>
              {pinMenuOpen && (
                <div
                  role="menu"
                  data-testid="screen-canvas-pin-menu"
                  className="absolute right-0 top-7 z-30 w-44 rounded-lg border border-white/[0.1] bg-ink-900 p-1 shadow-xl"
                >
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="screen-canvas-pin-project"
                    onClick={() => void handlePin("project")}
                    className="flex w-full items-center rounded-md px-2.5 py-1.5 text-left text-[12px] text-zinc-200 hover:bg-white/[0.08]"
                  >
                    Pin to this project
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="screen-canvas-pin-global"
                    onClick={() => void handlePin("global")}
                    className="flex w-full items-center rounded-md px-2.5 py-1.5 text-left text-[12px] text-zinc-200 hover:bg-white/[0.08]"
                  >
                    Pin everywhere
                  </button>
                </div>
              )}
            </div>
          )}

          {onToggleWide && (
            <button
              type="button"
              data-testid="screen-canvas-wide-toggle"
              onClick={onToggleWide}
              aria-label={wide ? "Compact interactive view" : "Expand interactive view"}
              aria-pressed={wide}
              title={wide ? "Compact width" : "Expand width"}
              className="grid h-6 w-6 place-items-center rounded-md text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100"
            >
              {wide ? <Minimize2 size={13} aria-hidden="true" /> : <Maximize2 size={13} aria-hidden="true" />}
            </button>
          )}

          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            title="Close"
            className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200"
          >
            <X size={14} />
          </button>
        </div>
      </div>

      {/* Clear Undo note once pinned */}
      {pinReceipt && (
        <div
          data-testid="screen-canvas-pin-note"
          role="status"
          className="flex shrink-0 flex-wrap items-center gap-2 rounded-lg border border-emerald-500/20 bg-emerald-500/[0.06] px-3 py-1.5 text-[11px] text-zinc-300"
        >
          <span>
            {pinReceipt.scope === "project"
              ? pinReceipt.undoId
                ? "Pinned to this project. You can undo or remove it anytime."
                : "Pinned to this project. You can remove it anytime in Apps."
              : pinReceipt.undoId
                ? "Pinned everywhere. You can undo or remove it anytime."
                : "Pinned everywhere. You can remove it anytime in Apps."}
          </span>
          <div className="ml-auto flex items-center gap-2">
            {pinReceipt.undoId && (
              <button
                type="button"
                data-testid="screen-canvas-pin-undo"
                disabled={undoingPin}
                onClick={() => void handleUndoPin()}
                className="font-medium text-emerald-300 underline underline-offset-2 hover:text-emerald-200 disabled:opacity-50"
              >
                {undoingPin ? "Undoing…" : "Undo"}
              </button>
            )}
            <Link
              href="/plugins"
              className="text-zinc-400 underline underline-offset-2 hover:text-zinc-200"
            >
              Open in Apps
            </Link>
          </div>
        </div>
      )}

      {error && (
        <ErrorNote>
          {!meta ? (
            <span className="flex flex-wrap items-center gap-2">
              <span>{error}</span>
              <button
                type="button"
                onClick={() => void load(false)}
                className="underline underline-offset-2 hover:text-zinc-100"
              >
                Try again
              </button>
            </span>
          ) : (
            error
          )}
        </ErrorNote>
      )}

      {/* Opaque sealed iframe body */}
      <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-white/[0.06] bg-zinc-950">
        {loading && !srcdoc ? (
          <div className="p-4 text-zinc-400">
            <LoaderInline label="Loading interactive view…" />
          </div>
        ) : srcdoc !== null ? (
          <iframe
            ref={iframeRef}
            key={`${microappId}:v${meta?.version ?? 0}:${frameNonce}`}
            title={title}
            srcDoc={srcdoc}
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            className="h-full w-full flex-1 border-0 bg-zinc-950"
            data-testid="screen-canvas-iframe"
          />
        ) : null}
      </div>

      {/* Host-side Approval Card rendered strictly OUTSIDE the iframe */}
      {pendingApprovals.length > 0 && (
        <div className="flex shrink-0 flex-col gap-2" data-testid="screen-canvas-approvals">
          {pendingApprovals.map((item) => {
            const preview = formatArgsPreview(item.args);
            return (
              <section
                key={item.pid}
                data-testid={`screen-canvas-approval-${item.pid}`}
                aria-label="Approval needed"
                className="rounded-xl border border-amber-400/25 bg-amber-500/[0.07] px-3 py-2.5 text-[12px] text-zinc-200"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 font-medium text-amber-200">
                    <ShieldAlert size={14} aria-hidden="true" />
                    <span>Approval needed</span>
                  </div>
                  <code className="rounded bg-black/30 px-1.5 py-0.5 font-mono text-[11px] text-zinc-300">
                    {item.tool}
                  </code>
                </div>
                <p className="mt-1 text-[12px] leading-relaxed text-zinc-200">{item.summary}</p>
                {item.reversible === false && (
                  <p className="mt-1 text-[11px] text-amber-300/90">This change can&apos;t be undone.</p>
                )}
                {preview && (
                  <pre className="mt-1.5 max-h-28 overflow-auto rounded-lg border border-white/[0.06] bg-black/30 p-2 font-mono text-[11px] text-zinc-300">
                    {preview}
                  </pre>
                )}
                <div className="mt-2.5 flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    data-testid="screen-canvas-allow-once"
                    disabled={item.busy}
                    onClick={() => void decideApproval(item, "approve")}
                    className="inline-flex items-center gap-1 rounded-md bg-accent px-2.5 py-1 text-[12px] font-medium text-ink-950 transition-opacity hover:opacity-90 disabled:opacity-50"
                  >
                    {item.busy && <Loader2 size={11} className="animate-spin" />}
                    Allow once
                  </button>
                  <button
                    type="button"
                    data-testid="screen-canvas-decline"
                    disabled={item.busy}
                    onClick={() => void decideApproval(item, "decline")}
                    className="rounded-md border border-white/[0.1] bg-white/[0.04] px-2.5 py-1 text-[12px] text-zinc-300 hover:bg-white/[0.08] hover:text-zinc-100 disabled:opacity-50"
                  >
                    Decline
                  </button>
                </div>
              </section>
            );
          })}
        </div>
      )}

      {/* Calm fallback copy handoff when no composer callback was provided */}
      {handoff && (
        <div
          data-testid="screen-canvas-handoff"
          className="flex shrink-0 items-center justify-between gap-2 rounded-xl border border-white/[0.08] bg-ink-850/70 px-3 py-2 text-[12px] text-zinc-300"
        >
          <span className="min-w-0 truncate">{handoff.text}</span>
          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={() => void copyHandoff()}
              className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] px-2 py-0.5 text-[11px] text-zinc-200 hover:bg-white/[0.06]"
            >
              <Copy size={11} aria-hidden="true" />
              {handoff.copied ? "Copied" : "Copy for chat"}
            </button>
            <button
              type="button"
              onClick={() => setHandoff(null)}
              aria-label="Dismiss"
              className="rounded-md p-0.5 text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200"
            >
              <X size={12} />
            </button>
          </div>
        </div>
      )}

      {/* Calm receipt / status line and quick Chat edit handoff */}
      {(statusNote || onSendToChat) && (
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 px-1">
          {statusNote ? (
            <div
              role="status"
              data-testid="screen-canvas-status"
              className="text-[11px] text-zinc-400"
            >
              {statusNote}
            </div>
          ) : (
            <span />
          )}
          {onSendToChat && (
            <button
              type="button"
              data-testid="screen-canvas-ask-edit"
              onClick={() => onSendToChat("Update this interactive view: ")}
              className="btn-ghost btn-sm"
            >
              <MessageSquarePlus size={12} aria-hidden="true" />
              Ask Chat to edit
            </button>
          )}
        </div>
      )}
    </div>
  );
}
