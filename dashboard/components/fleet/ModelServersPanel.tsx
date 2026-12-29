"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Boxes, ChevronRight, Pencil, Plug, Plus } from "lucide-react";
import { del, get, patch, post, ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import {
  EndpointModelPicker,
  EndpointProtocolChoice,
  PROTOCOL_BY_HAND,
  PROTOCOL_LABELS,
  type EndpointProtocol,
} from "@/components/connections/EndpointModelPicker";
import { LocalServerChips, useFetchModelsSoon } from "@/components/connections/LocalServerChips";
import { LocalServerRows } from "@/components/connections/LocalServerRows";
import { EnvelopeRowControls } from "@/components/connections/EnvelopeCard";
import { CALM_ACTION, ENDPOINT_CHIP, ENDPOINT_CHIP_BUTTON } from "@/components/connections/endpointChip";
import { DefaultImpactLine, defaultReplacedWords, fetchDefaultImpact, type DefaultImpact } from "@/components/connections/DefaultImpact";
import { Card, ConfirmButton, ErrorNote, LoaderInline, SuccessNote, WarnNote } from "@/components/ui";
import type { LocalServerPreset } from "@/lib/localServerPresets";
import { capabilityOf, saveCheckWords, toolsChip, visionChip, type CapView } from "@/lib/modelCapability";
import {
  answeredWithErrorNote,
  HIDE_SERVERS,
  modelServersCountLine,
  readModelServersOpen,
  SHOW_SERVERS,
  unreachableNote,
  writeModelServersOpen,
} from "@/lib/modelServers";
import { LOCATION_CHANGE_EVENT } from "@/lib/relocated";
import { SETTINGS_OPEN_EVENT, type SettingsTarget } from "@/lib/settingsOpen";
import type { ConnectionTestResult } from "@/lib/types";

const ROW_BREAK = "h-0 basis-full";
const ROW_ACTIONS_BREAK = `order-1 ${ROW_BREAK}`;
const ROW_ACTION = "order-2";
const ROW_NOTE = "order-3";
const ROW_REPORT = "order-4";

export interface EndpointRow {
  id: string;
  label: string;
  seeded: boolean;
  base_url: string;
  default_model: string;
  api_key_name: string;
  tool_use: boolean | null;
  vision: boolean | null;
  caps: CapView;
  protocol: EndpointProtocol;
  max_streams: number | null;
}

export interface EndpointNodeDump {
  id: string;
  label?: string;
  base_url?: string;
  source?: string;
  routable?: boolean;
  default_model?: string;
  api_key_name?: string;
  tool_use?: boolean | null;
  vision?: boolean | null;
  protocol?: string;
  max_streams?: number | null;
  model_streams?: Record<string, number> | null;
}

const MAX_STREAMS_MIN = 1;
const MAX_STREAMS_MAX = 128;
const MAX_STREAMS_ERROR = "Max parallel streams must be a whole number from 1 to 128.";

function parseOptionalMaxStreams(raw: string): { ok: true; value: number | null } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (!trimmed) return { ok: true, value: null };
  if (!/^\d+$/.test(trimmed)) return { ok: false, error: MAX_STREAMS_ERROR };
  const n = Number(trimmed);
  if (!Number.isInteger(n) || n < MAX_STREAMS_MIN || n > MAX_STREAMS_MAX) {
    return { ok: false, error: MAX_STREAMS_ERROR };
  }
  return { ok: true, value: n };
}

interface EndpointFleetRow {
  node?: EndpointNodeDump;
  model_capabilities?: Record<string, CapView> | null;
}

interface VerifyResult {
  tool_use: boolean | null;
  vision?: boolean | null;
  model?: string;
  error?: string;
  answered?: boolean;
}

export interface CloudServerPreset {
  id: "deepseek" | "glm";
  label: string;
  name: string;
  baseUrl: string;
  protocol: "openai";
}

/** Hosted OpenAI-compatible cloud API quick-fills (kept strictly separate from
 *  `LOCAL_SERVER_PRESETS` / "on this PC" chips, and never auto-fetching `/models`
 *  before the user enters an API key). */
export const CLOUD_SERVER_PRESETS: readonly CloudServerPreset[] = [
  {
    id: "deepseek",
    label: "DeepSeek",
    name: "DeepSeek",
    baseUrl: "https://api.deepseek.com/v1",
    protocol: "openai",
  },
  {
    id: "glm",
    label: "GLM (Zhipu)",
    name: "GLM",
    baseUrl: "https://open.bigmodel.cn/api/paas/v4",
    protocol: "openai",
  },
];

export interface ModelServerSaveFeedback {
  test?: ConnectionTestResult | null;
  warn?: string | null;
  error?: string | null;
}

/**
 * The ONE add form for model servers, shared by Settings › Connections and
 * Model servers (`/fleet`): local server chips, address, protocol detection,
 * model picker, optional encrypted key (vaulted + patched + re-detected), and
 * live tool verification.
 */
export function ModelServerAddForm({
  onSaved,
  onCancel,
  onFeedback,
}: {
  onSaved: () => Promise<void> | void;
  onCancel?: () => void;
  onFeedback?: (fb: ModelServerSaveFeedback) => void;
}) {
  const [epName, setEpName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [key, setKey] = useState("");
  const [maxStreams, setMaxStreams] = useState("");
  const [protocol, setProtocol] = useState<EndpointProtocol>("openai");
  const [protocolTold, setProtocolTold] = useState<boolean | null>(null);
  const [protocolOpen, setProtocolOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const submitBusyRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      submitBusyRef.current = false;
    };
  }, []);

  const formRef = useRef<HTMLFormElement>(null);
  const fetchModelsSoon = useFetchModelsSoon(formRef);

  function pickLocalServer(preset: LocalServerPreset) {
    setBaseUrl(preset.baseUrl);
    setProtocol(preset.protocol);
    setEpName((typed) => (typed.trim() ? typed : preset.name));
    setLocalError(null);
    onFeedback?.({ error: null });
    fetchModelsSoon();
  }

  function pickCloudServer(preset: CloudServerPreset) {
    setBaseUrl(preset.baseUrl);
    setProtocol(preset.protocol);
    setEpName((typed) => (typed.trim() ? typed : preset.name));
    setLocalError(null);
    onFeedback?.({ error: null });
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!baseUrl.trim() || busy || submitBusyRef.current) return;
    const parsedStreams = parseOptionalMaxStreams(maxStreams);
    if (!parsedStreams.ok) {
      setLocalError(parsedStreams.error);
      onFeedback?.({ error: parsedStreams.error });
      return;
    }
    submitBusyRef.current = true;
    setBusy(true);
    setLocalError(null);
    onFeedback?.({ test: null, warn: null, error: null });
    try {
      const address = baseUrl.trim();
      const postBody: Record<string, unknown> = {
        base_url: address,
        label: epName.trim(),
        routable: true,
        default_model: model.trim(),
        protocol,
      };
      if (parsedStreams.value !== null) {
        postBody.max_streams = parsedStreams.value;
      }
      const created = await post<{ node?: { id?: string; label?: string } }>("/fleet/nodes", postBody);
      const nodeId = created.node?.id ?? "";
      if (key.trim() && nodeId) {
        const secretName = `endpoint_${nodeId}_key`;
        let secretSaved = false;
        try {
          await post("/secrets", {
            name: secretName,
            value: key.trim(),
            kind: "api_key",
            description: `API key for model server ${epName.trim() || address}`,
          });
          secretSaved = true;
          await patch(`/fleet/nodes/${encodeURIComponent(nodeId)}`, {
            api_key_name: secretName,
          });
        } catch (keyErr) {
          // C7-D7: roll back the newly created node (and secret if written) so
          // a failed key save/patch never leaves an orphaned keyless server.
          await del(`/fleet/nodes/${encodeURIComponent(nodeId)}`).catch(() => {});
          if (secretSaved) {
            await del(`/secrets/${encodeURIComponent(secretName)}`).catch(() => {});
          }
          throw keyErr;
        }
        // Re-detect after the key is attached so a keyed server is classified accurately.
        await post(`/fleet/nodes/${encodeURIComponent(nodeId)}/detect`, {}).catch(() => {});
      }
      if (!mountedRef.current) return;
      const shown = epName.trim() || created.node?.label || nodeId || "it";
      let verifyNote = "";
      let unreachable: string | null = null;
      let answeredError: string | null = null;
      if (nodeId) {
        try {
          const v = await post<VerifyResult>(
            `/fleet/nodes/${encodeURIComponent(nodeId)}/verify`,
            { model: model.trim() },
          );
          if (v.tool_use === null && v.error) {
            if (v.answered === true) answeredError = v.error;
            else unreachable = v.error;
          } else {
            verifyNote = saveCheckWords(v.tool_use, model.trim() || v.model || "");
          }
        } catch (verr) {
          unreachable = verr instanceof ApiError ? verr.message : String(verr);
        }
      }
      if (!mountedRef.current) return;
      if (answeredError !== null) {
        onFeedback?.({ warn: answeredWithErrorNote(address, answeredError) });
      } else if (unreachable !== null) {
        onFeedback?.({ warn: unreachableNote(address, unreachable) });
      } else {
        onFeedback?.({
          test: {
            ok: true,
            detail: `Model server saved. Pick "${shown}" in any model picker.${verifyNote}`,
          },
        });
      }
      setEpName("");
      setBaseUrl("");
      setModel("");
      setKey("");
      setMaxStreams("");
      setProtocol("openai");
      setProtocolOpen(false);
      await onSaved();
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = err instanceof ApiError ? err.message : String(err);
      setLocalError(msg);
      onFeedback?.({ error: msg });
    } finally {
      submitBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <form ref={formRef} noValidate onSubmit={(e) => void submit(e)} className="space-y-2.5" data-testid="model-server-add-form">
      <LocalServerChips onPick={pickLocalServer} />
      <div
        role="group"
        aria-label="Fill in a cloud model server"
        data-testid="cloud-server-chips"
        className="flex flex-wrap items-center gap-1.5"
      >
        <span className="text-[11px] text-zinc-500">Cloud model server:</span>
        {CLOUD_SERVER_PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            data-testid={`cloud-server-${p.id}`}
            onClick={() => pickCloudServer(p)}
            title={`Fill in ${p.baseUrl} (enter your API key below before fetching models)`}
            className={CALM_ACTION}
          >
            {p.label}
          </button>
        ))}
      </div>
      <label className="block space-y-1">
        <span className="text-[11px] font-medium text-zinc-400">
          Name <span className="font-normal text-zinc-600">(how it shows in pickers)</span>
        </span>
        <input
          type="text"
          value={epName}
          onChange={(e) => setEpName(e.target.value)}
          placeholder="e.g. vLLM box / Ollama Cloud"
          autoComplete="off"
          className="field text-xs"
        />
      </label>
      <label className="block space-y-1">
        <span className="text-[11px] font-medium text-zinc-400">Server address</span>
        <input
          type="text"
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
          placeholder="http://localhost:1234/v1"
          autoComplete="off"
          autoFocus
          className="field font-mono text-xs"
        />
      </label>
      {protocolTold === false && (
        <EndpointProtocolChoice value={protocol} onChange={setProtocol} />
      )}
      {protocolTold !== false &&
        (protocolOpen || (protocolTold === null && protocol !== "openai")) && (
          <EndpointProtocolChoice
            value={protocol}
            onChange={setProtocol}
            legend={PROTOCOL_BY_HAND}
          />
        )}
      {protocolTold === true && !protocolOpen && (
        <button
          type="button"
          data-testid="endpoint-protocol-change"
          onClick={() => setProtocolOpen(true)}
          className="text-[11px] text-zinc-500 underline-offset-2 hover:text-zinc-300 hover:underline"
        >
          Talks to it as {PROTOCOL_LABELS[protocol]}. Change
        </button>
      )}
      <EndpointModelPicker
        baseUrl={baseUrl}
        apiKey={key}
        value={model}
        onChange={setModel}
        protocol={protocol}
        onProtocol={setProtocol}
        onTold={setProtocolTold}
      />
      <input
        type="password"
        value={key}
        onChange={(e) => setKey(e.target.value)}
        placeholder="Paste your API key"
        aria-label="API key (optional)"
        data-testid="model-server-add-key"
        autoComplete="off"
        className="field font-mono text-xs"
      />
      <p className="text-[11px] leading-relaxed text-zinc-500">
        The key is optional. Local servers usually don&apos;t need one. If you set it, it is stored encrypted.
      </p>
      <label className="block space-y-1">
        <span className="text-[11px] font-medium text-zinc-400">
          Max parallel streams <span className="font-normal text-zinc-600">(optional, 1–128)</span>
        </span>
        <input
          type="number"
          min={MAX_STREAMS_MIN}
          max={MAX_STREAMS_MAX}
          step={1}
          inputMode="numeric"
          value={maxStreams}
          onChange={(e) => setMaxStreams(e.target.value)}
          placeholder="Auto"
          aria-label="Max parallel streams"
          data-testid="model-server-add-max-streams"
          className="field font-mono text-xs"
        />
        <span className="block text-[11px] text-zinc-500">
          How many Swarm workers or parallel requests this model server handles at once. Leave blank for Auto.
        </span>
      </label>
      {localError && !onFeedback && <ErrorNote>{localError}</ErrorNote>}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="submit"
          disabled={busy || !baseUrl.trim()}
          className="btn-accent flex-1 whitespace-nowrap py-1.5 text-xs"
        >
          {busy ? (
            <LoaderInline label="Saving…" />
          ) : (
            <>
              <Plug size={14} /> Save model server
            </>
          )}
        </button>
        {onCancel && (
          <button
            type="button"
            onClick={() => {
              setKey("");
              setLocalError(null);
              onFeedback?.({ error: null });
              onCancel();
            }}
            className={CALM_ACTION}
          >
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}

/**
 * Inline editor for a saved model server's name, address (`base_url`), and
 * optional replacement API key. Shared by Connections' saved rows and the
 * Model servers (`/fleet`) card actions.
 */
export function ModelServerEditForm({
  nodeId,
  initialLabel,
  initialBaseUrl,
  existingKeyName = "",
  initialMaxStreams = null,
  detectedStreams = null,
  initialModelStreams = null,
  modelNames = [],
  onSaved,
  onCancel,
  compact = false,
}: {
  nodeId: string;
  initialLabel: string;
  initialBaseUrl: string;
  existingKeyName?: string;
  initialMaxStreams?: number | null;
  detectedStreams?: number | null;
  initialModelStreams?: Record<string, number> | null;
  modelNames?: string[];
  onSaved: () => Promise<void> | void;
  onCancel: () => void;
  compact?: boolean;
}) {
  const initialStreamsText = initialMaxStreams != null ? String(initialMaxStreams) : "";
  const [label, setLabel] = useState(initialLabel);
  const [baseUrl, setBaseUrl] = useState(initialBaseUrl);
  const [apiKey, setApiKey] = useState("");
  const [maxStreams, setMaxStreams] = useState(initialStreamsText);
  const [modelStreamsDraft, setModelStreamsDraft] = useState<Record<string, string>>(() => {
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(initialModelStreams ?? {})) {
      if (typeof v === "number" && Number.isFinite(v)) out[k] = String(v);
    }
    return out;
  });
  const [newModelKey, setNewModelKey] = useState("");
  const [newModelLimit, setNewModelLimit] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const editMountedRef = useRef(true);
  const saveBusyRef = useRef(false);
  const editGenRef = useRef(0);
  const prevNodeIdRef = useRef(nodeId);

  useEffect(() => {
    editMountedRef.current = true;
    return () => {
      editMountedRef.current = false;
      editGenRef.current += 1;
      saveBusyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevNodeIdRef.current === nodeId) return;
    prevNodeIdRef.current = nodeId;
    editGenRef.current += 1;
    saveBusyRef.current = false;
    setBusy(false);
    setLabel(initialLabel);
    setBaseUrl(initialBaseUrl);
    setApiKey("");
    setMaxStreams(initialMaxStreams != null ? String(initialMaxStreams) : "");
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(initialModelStreams ?? {})) {
      if (typeof v === "number" && Number.isFinite(v)) out[k] = String(v);
    }
    setModelStreamsDraft(out);
    setNewModelKey("");
    setNewModelLimit("");
    setErr(null);
    // Reset draft/error when switching edited servers, never on background poll ticks.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodeId]);

  const streamsPlaceholder =
    detectedStreams != null && detectedStreams > 0
      ? `Auto (${detectedStreams} detected)`
      : "Auto";

  const knownModelKeys = Array.from(
    new Set([...modelNames, ...Object.keys(initialModelStreams ?? {}), ...Object.keys(modelStreamsDraft)]),
  ).filter(Boolean);

  async function save(e?: React.FormEvent) {
    e?.preventDefault();
    if (busy || saveBusyRef.current) return;
    const nextLabel = label.trim();
    const nextUrl = baseUrl.trim();
    const nextKey = apiKey.trim();
    const nextStreamsText = maxStreams.trim();
    if (!nextUrl) {
      setErr("Server address is required.");
      return;
    }
    const labelChanged = Boolean(nextLabel) && nextLabel !== initialLabel;
    const urlChanged = nextUrl !== initialBaseUrl;
    const streamsChanged = nextStreamsText !== initialStreamsText;
    let parsedStreams: number | null = null;
    if (streamsChanged) {
      const parsed = parseOptionalMaxStreams(nextStreamsText);
      if (!parsed.ok) {
        setErr(parsed.error);
        return;
      }
      parsedStreams = parsed.value;
    }

    // Parse optional per-model stream overrides cleanly.
    const nextModelStreams: Record<string, number> = {};
    for (const [mk, rawVal] of Object.entries(modelStreamsDraft)) {
      const trimmedKey = mk.trim();
      const trimmedVal = (rawVal ?? "").trim();
      if (!trimmedKey || !trimmedVal) continue;
      const parsed = parseOptionalMaxStreams(trimmedVal);
      if (!parsed.ok || parsed.value == null) {
        setErr(`${trimmedKey}: ${parsed.ok ? "enter 1–128" : parsed.error}`);
        return;
      }
      nextModelStreams[trimmedKey] = parsed.value;
    }
    if (newModelKey.trim() && newModelLimit.trim()) {
      const parsed = parseOptionalMaxStreams(newModelLimit.trim());
      if (!parsed.ok || parsed.value == null) {
        setErr(`${newModelKey.trim()}: ${parsed.ok ? "enter 1–128" : parsed.error}`);
        return;
      }
      nextModelStreams[newModelKey.trim()] = parsed.value;
    }
    const normMap = (m: Record<string, number> | null | undefined) =>
      JSON.stringify(
        Object.fromEntries(
          Object.entries(m ?? {})
            .filter(([, v]) => typeof v === "number" && Number.isFinite(v))
            .sort(([a], [b]) => a.localeCompare(b)),
        ),
      );
    const modelStreamsChanged = normMap(nextModelStreams) !== normMap(initialModelStreams);

    if (!labelChanged && !urlChanged && !nextKey && !streamsChanged && !modelStreamsChanged) {
      onCancel();
      return;
    }
    if (busy || saveBusyRef.current) return;
    const gen = editGenRef.current;
    saveBusyRef.current = true;
    setBusy(true);
    setErr(null);
    try {
      const body: Record<string, string | number | null | Record<string, number>> = {};
      if (labelChanged) body.label = nextLabel;
      if (urlChanged) body.base_url = nextUrl;
      if (streamsChanged) body.max_streams = parsedStreams;
      if (modelStreamsChanged) body.model_streams = nextModelStreams;
      const secretName = nextKey ? existingKeyName || `endpoint_${nodeId}_key` : "";
      const keyNameChanged = Boolean(secretName) && secretName !== existingKeyName;
      if (secretName) {
        body.api_key_name = secretName;
      }
      // Validate & persist the node edit FIRST so an invalid URL, unencrypted
      // keyed HTTP address, or 409 child refusal never mutates the vault.
      if (Object.keys(body).length > 0) {
        await patch(`/fleet/nodes/${encodeURIComponent(nodeId)}`, body);
      }
      if (nextKey) {
        try {
          await post("/secrets", {
            name: secretName,
            value: nextKey,
            kind: "api_key",
            description: `API key for model server ${nextLabel || nextUrl}`,
          });
        } catch (secretErr) {
          if (keyNameChanged) {
            await patch(`/fleet/nodes/${encodeURIComponent(nodeId)}`, {
              api_key_name: existingKeyName,
            }).catch(() => {});
          }
          throw secretErr;
        }
      }
      if (urlChanged || nextKey) {
        await post(`/fleet/nodes/${encodeURIComponent(nodeId)}/detect`, {}).catch(() => {});
      }
      if (!editMountedRef.current || gen !== editGenRef.current) return;
      await onSaved();
      if (!editMountedRef.current || gen !== editGenRef.current) return;
      onCancel();
    } catch (caught) {
      if (editMountedRef.current && gen === editGenRef.current) {
        setErr(caught instanceof ApiError ? caught.message : String(caught));
      }
    } finally {
      if (gen === editGenRef.current) {
        saveBusyRef.current = false;
        if (editMountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <form
      noValidate
      onSubmit={(e) => void save(e)}
      data-testid={`model-server-edit-form-${nodeId}`}
      className={
        compact
          ? "flex flex-wrap items-center gap-1.5"
          : "w-full basis-full space-y-2 rounded-lg border border-white/[0.08] bg-white/[0.02] p-2.5"
      }
    >
      <input
        autoFocus
        value={label}
        onChange={(e) => setLabel(e.target.value)}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing || e.keyCode === 229) return;
          if (e.key === "Escape") onCancel();
        }}
        disabled={busy}
        aria-label="Server name"
        placeholder="Server name"
        className={
          compact
            ? "w-36 rounded-md border border-white/10 bg-ink-950 px-2 py-1 text-xs text-zinc-200 outline-none focus:border-accent/40"
            : "field text-xs"
        }
      />
      <input
        value={baseUrl}
        onChange={(e) => setBaseUrl(e.target.value)}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing || e.keyCode === 229) return;
          if (e.key === "Escape") onCancel();
        }}
        disabled={busy}
        aria-label="Server address"
        placeholder="http://localhost:1234/v1"
        className={
          compact
            ? "w-48 rounded-md border border-white/10 bg-ink-950 px-2 py-1 font-mono text-xs text-zinc-200 outline-none focus:border-accent/40"
            : "field font-mono text-xs"
        }
      />
      <input
        type="password"
        value={apiKey}
        onChange={(e) => setApiKey(e.target.value)}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing || e.keyCode === 229) return;
          if (e.key === "Escape") onCancel();
        }}
        disabled={busy}
        autoComplete="off"
        aria-label="New API key (optional)"
        placeholder="New API key (optional)"
        className={
          compact
            ? "w-40 rounded-md border border-white/10 bg-ink-950 px-2 py-1 font-mono text-xs text-zinc-200 outline-none focus:border-accent/40"
            : "field font-mono text-xs"
        }
      />
      {compact ? (
        <input
          type="number"
          min={MAX_STREAMS_MIN}
          max={MAX_STREAMS_MAX}
          step={1}
          inputMode="numeric"
          value={maxStreams}
          onChange={(e) => setMaxStreams(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Escape") onCancel();
          }}
          disabled={busy}
          aria-label="Max parallel streams"
          placeholder={streamsPlaceholder}
          title="Max parallel streams for Swarm & parallel tasks (1–128, leave blank for Auto)"
          data-testid={`model-server-edit-max-streams-${nodeId}`}
          className="w-36 rounded-md border border-white/10 bg-ink-950 px-2 py-1 font-mono text-xs text-zinc-200 outline-none focus:border-accent/40"
        />
      ) : (
        <label className="block space-y-1">
          <span className="text-[11px] font-medium text-zinc-400">
            Max parallel streams <span className="font-normal text-zinc-600">(blank = {streamsPlaceholder})</span>
          </span>
          <input
            type="number"
            min={MAX_STREAMS_MIN}
            max={MAX_STREAMS_MAX}
            step={1}
            inputMode="numeric"
            value={maxStreams}
            onChange={(e) => setMaxStreams(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Escape") onCancel();
            }}
            disabled={busy}
            aria-label="Max parallel streams"
            placeholder={streamsPlaceholder}
            data-testid={`model-server-edit-max-streams-${nodeId}`}
            className="field font-mono text-xs"
          />
          <span className="block text-[11px] text-zinc-500">
            Controls how many Swarm workers or parallel tasks this server runs at once.
          </span>
        </label>
      )}
      <details
        data-testid={`model-server-model-streams-${nodeId}`}
        className="w-full basis-full rounded-lg border border-white/[0.06] bg-white/[0.015] px-2.5 py-1.5 text-[11px]"
      >
        <summary className="cursor-pointer select-none font-medium text-zinc-400 hover:text-zinc-200">
          Per-model parallel stream overrides
        </summary>
        <div className="mt-2 space-y-1.5">
          <p className="text-zinc-500">
            Optional per-model concurrency limits (1–128) used by Swarm and parallel runs. Leave blank to inherit the server default.
          </p>
          {knownModelKeys.map((mk) => (
            <div key={mk} className="flex flex-wrap items-center gap-2">
              <span className="min-w-0 flex-1 truncate font-mono text-zinc-300" title={mk}>
                {mk}
              </span>
              <input
                type="number"
                min={MAX_STREAMS_MIN}
                max={MAX_STREAMS_MAX}
                step={1}
                inputMode="numeric"
                disabled={busy}
                value={modelStreamsDraft[mk] ?? ""}
                onChange={(e) =>
                  setModelStreamsDraft((prev) => ({ ...prev, [mk]: e.target.value }))
                }
                placeholder="Inherit"
                aria-label={`Parallel streams for ${mk}`}
                data-testid={`model-server-model-stream-${nodeId}-${mk}`}
                className="w-24 rounded-md border border-white/10 bg-ink-950 px-2 py-0.5 font-mono text-xs text-zinc-200 outline-none focus:border-accent/40"
              />
            </div>
          ))}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <input
              type="text"
              disabled={busy}
              value={newModelKey}
              onChange={(e) => setNewModelKey(e.target.value)}
              placeholder="Model id (e.g. qwen3:32b)"
              aria-label="Add per-model stream override model name"
              data-testid={`model-server-model-stream-new-name-${nodeId}`}
              className="min-w-[10rem] flex-1 rounded-md border border-white/10 bg-ink-950 px-2 py-0.5 font-mono text-xs text-zinc-200 outline-none focus:border-accent/40"
            />
            <input
              type="number"
              min={MAX_STREAMS_MIN}
              max={MAX_STREAMS_MAX}
              step={1}
              inputMode="numeric"
              disabled={busy}
              value={newModelLimit}
              onChange={(e) => setNewModelLimit(e.target.value)}
              placeholder="1–128"
              aria-label="Add per-model stream override limit"
              data-testid={`model-server-model-stream-new-limit-${nodeId}`}
              className="w-24 rounded-md border border-white/10 bg-ink-950 px-2 py-0.5 font-mono text-xs text-zinc-200 outline-none focus:border-accent/40"
            />
          </div>
        </div>
      </details>
      <div className="flex items-center gap-1.5">
        <button
          type="submit"
          disabled={busy}
          data-testid={`model-server-edit-save-${nodeId}`}
          className="btn-soft min-h-7 px-2.5 py-1 text-xs"
        >
          {busy ? "…" : "Save"}
        </button>
        <button
          type="button"
          onClick={onCancel}
          disabled={busy}
          className={CALM_ACTION}
        >
          Cancel
        </button>
      </div>
      {err && (
        <span role="alert" className="w-full text-[11px] text-tone-danger">
          {err}
        </span>
      )}
    </form>
  );
}

export interface ModelServersPanelConnectionsProps {
  variant: "connections";
  provider: string;
  defaultProvider: string;
  suppressRowImpact: boolean;
  onChanged: () => void;
  refreshDaemon: () => void;
  onFeedback: (fb: ModelServerSaveFeedback) => void;
  renderReportLine?: (ep: EndpointRow) => ReactNode;
  refreshKey?: number;
}

export interface ModelServersPanelFleetProps {
  variant: "fleet";
  onChanged: () => void;
  onOpenModels?: () => void;
  addOpen?: boolean;
  onAddOpenChange?: (open: boolean) => void;
  footer?: ReactNode;
}

export type ModelServersPanelProps =
  | ModelServersPanelConnectionsProps
  | ModelServersPanelFleetProps;

/**
 * Unified Model Servers CRUD panel used on both `Settings › Connections`
 * (compact folded list + add/edit/verify/delete) and `/fleet` (inline add
 * form + lazy local auto-detect + link to Models library).
 */
export function ModelServersPanel(props: ModelServersPanelProps) {
  if (props.variant === "fleet") {
    return <FleetAddPanel {...props} />;
  }
  return <ConnectionsServersPanel {...props} />;
}

function FleetAddPanel({
  onChanged,
  onOpenModels,
  addOpen,
  onAddOpenChange,
  footer,
}: ModelServersPanelFleetProps) {
  const [internalOpen, setInternalOpen] = useState(false);
  const open = addOpen !== undefined ? addOpen : internalOpen;
  const setOpen = (next: boolean) => {
    if (addOpen === undefined) setInternalOpen(next);
    onAddOpenChange?.(next);
  };
  const [detectOpen, setDetectOpen] = useState(false);
  const [feedback, setFeedback] = useState<ModelServerSaveFeedback>({});

  return (
    <Card title="Add a model server" icon={<Plus size={15} />}>
      <div id="fleet-add-server" data-testid="model-servers-panel" className="space-y-3 text-xs leading-relaxed text-zinc-400">
        {!open ? (
          <div className="space-y-2.5">
            <p>
              Connect Ollama, LM Studio, llama.cpp, vLLM, or any OpenAI or Anthropic compatible server on this PC or
              your network. Iron Jarvis reads its models, stores any key encrypted, and checks that it answers.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                data-testid="fleet-add-toggle"
                onClick={() => {
                  setFeedback({});
                  setOpen(true);
                }}
                className="btn-soft inline-flex w-fit items-center gap-1.5 py-1.5 text-xs"
              >
                <Plus size={13} aria-hidden /> Add a model server
              </button>
              {onOpenModels && (
                <button
                  type="button"
                  data-testid="fleet-open-models"
                  onClick={onOpenModels}
                  className={CALM_ACTION}
                >
                  <Boxes size={13} aria-hidden /> Download or manage models
                </button>
              )}
            </div>
          </div>
        ) : (
          <ModelServerAddForm
            onSaved={() => {
              setOpen(false);
              onChanged();
            }}
            onCancel={() => setOpen(false)}
            onFeedback={setFeedback}
          />
        )}

        {feedback.test?.ok && <SuccessNote>{feedback.test.detail}</SuccessNote>}
        {feedback.warn && <WarnNote>{feedback.warn}</WarnNote>}
        {feedback.error && <ErrorNote>{feedback.error}</ErrorNote>}

        <details
          open={detectOpen}
          onToggle={(e) => setDetectOpen(e.currentTarget.open)}
          data-testid="fleet-auto-detect"
          className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2"
        >
          <summary className="cursor-pointer select-none text-[11px] font-medium text-zinc-400 transition-colors hover:text-zinc-200">
            Auto-detect local servers on this PC
          </summary>
          {detectOpen && (
            <div className="mt-2.5">
              <LocalServerRows onChanged={onChanged} showEmptyState />
            </div>
          )}
        </details>

        {footer && <div>{footer}</div>}
      </div>
    </Card>
  );
}

function ConnectionsServersPanel({
  provider,
  defaultProvider,
  suppressRowImpact,
  onChanged,
  refreshDaemon,
  onFeedback,
  renderReportLine,
  refreshKey,
}: ModelServersPanelConnectionsProps) {
  const [endpoints, setEndpoints] = useState<EndpointRow[]>([]);
  const [epBusy, setEpBusy] = useState<ReadonlySet<string>>(() => new Set());
  const epBusyRef = useRef<Set<string>>(new Set());
  const [epError, setEpError] = useState<string | null>(null);
  const [epNote, setEpNote] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [serversOpen, setServersOpen] = useState(false);
  const [epImpact, setEpImpact] = useState<{ id: string; impact: DefaultImpact } | null>(null);

  useEffect(() => {
    const focusEndpoints =
      typeof window !== "undefined"
        ? new URLSearchParams(window.location.search).get("focus") === "endpoints"
        : false;
    setServersOpen(focusEndpoints || readModelServersOpen());
    if (typeof window === "undefined") return;
    const onOpen = (e: Event) => {
      if ((e as CustomEvent<SettingsTarget>).detail?.focus === "endpoints") setServersOpen(true);
    };
    const onLoc = () => {
      if (new URLSearchParams(window.location.search).get("focus") === "endpoints") setServersOpen(true);
    };
    window.addEventListener(SETTINGS_OPEN_EVENT, onOpen);
    window.addEventListener(LOCATION_CHANGE_EVENT, onLoc);
    return () => {
      window.removeEventListener(SETTINGS_OPEN_EVENT, onOpen);
      window.removeEventListener(LOCATION_CHANGE_EVENT, onLoc);
    };
  }, []);

  function toggleServers() {
    const next = !serversOpen;
    setServersOpen(next);
    writeModelServersOpen(next);
  }

  const epoch = useDaemonEpoch();
  const [listError, setListError] = useState<FailureLike | null>(null);
  const mountedRef = useRef(true);
  const listSeqRef = useRef(0);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      listSeqRef.current += 1;
    };
  }, []);

  const reloadEndpoints = useCallback(async () => {
    const seq = ++listSeqRef.current;
    try {
      const f = await get<{ nodes?: EndpointFleetRow[] }>("/fleet");
      if (!mountedRef.current || seq !== listSeqRef.current) return;
      const capsById = new Map<string, EndpointFleetRow>();
      for (const row of f.nodes ?? []) if (row.node?.id) capsById.set(row.node.id, row);
      setListError(null);
      setEndpoints(
        (f.nodes ?? [])
          .map((row) => row.node)
          .filter(
            (n): n is EndpointNodeDump =>
              Boolean(n && n.id && (n.source === "user" || n.source === "config") && n.routable),
          )
          .map((n) => {
            const caps = capabilityOf(capsById.get(n.id), n.default_model || "", n);
            return {
              id: n.id,
              seeded: n.source === "config",
              label: n.label || n.id,
              base_url: n.base_url || "",
              default_model: n.default_model || "",
              api_key_name: n.api_key_name || "",
              tool_use: caps.tool_use ?? null,
              vision: caps.vision ?? null,
              caps,
              protocol: (n.protocol === "anthropic" ? "anthropic" : "openai") as EndpointProtocol,
              max_streams: typeof n.max_streams === "number" ? n.max_streams : null,
            };
          }),
      );
    } catch (e) {
      if (!mountedRef.current || seq !== listSeqRef.current) return;
      setListError(failureOf(e));
    }
  }, []);

  useEffect(() => {
    void reloadEndpoints();
  }, [refreshKey, reloadEndpoints]);

  // C7-D7: auto-recover the saved model server list on daemon reconnect / token refresh.
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    void reloadEndpoints();
  }, [epoch, reloadEndpoints]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      void reloadEndpoints();
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, [reloadEndpoints]);

  const defaultEp =
    endpoints.find((ep) => defaultProvider === (ep.seeded ? ep.id : `fleet-${ep.id}`)) ?? null;
  const defaultEpId = defaultEp?.id ?? "";
  useEffect(() => {
    let live = true;
    if (!defaultEpId) {
      setEpImpact(null);
      return;
    }
    void fetchDefaultImpact([defaultEpId]).then((r) => {
      if (live) setEpImpact(r ? { id: defaultEpId, impact: r } : null);
    });
    return () => {
      live = false;
    };
  }, [defaultEpId]);

  async function verifyEndpoint(ep: EndpointRow) {
    if (epBusyRef.current.has(ep.id)) return;
    epBusyRef.current.add(ep.id);
    setEpBusy(new Set(epBusyRef.current));
    setEpError(null);
    onFeedback({ warn: null });
    try {
      const v = await post<VerifyResult>(
        `/fleet/nodes/${encodeURIComponent(ep.id)}/verify`,
        { model: ep.default_model },
      );
      if (!mountedRef.current) return;
      if (v.tool_use === null && v.error) setEpError(`verify: ${v.error}`);
      void reloadEndpoints();
    } catch (err) {
      if (mountedRef.current) setEpError(err instanceof ApiError ? err.message : String(err));
    } finally {
      epBusyRef.current.delete(ep.id);
      if (mountedRef.current) setEpBusy(new Set(epBusyRef.current));
    }
  }

  async function removeEndpoint(ep: EndpointRow) {
    if (epBusyRef.current.has(ep.id)) return;
    epBusyRef.current.add(ep.id);
    setEpBusy(new Set(epBusyRef.current));
    setEpError(null);
    setEpNote(null);
    try {
      const res = await del<unknown>(`/fleet/nodes/${encodeURIComponent(ep.id)}`);
      if (!mountedRef.current) return;
      const moved = defaultReplacedWords(res);
      if (moved) {
        setEpNote(moved);
        refreshDaemon();
      }
      if (ep.api_key_name) {
        try {
          await del(`/secrets/${encodeURIComponent(ep.api_key_name)}`);
        } catch {
          /* key may already be gone */
        }
      }
      if (!mountedRef.current) return;
      void reloadEndpoints();
    } catch (err) {
      if (mountedRef.current) setEpError(err instanceof ApiError ? err.message : String(err));
    } finally {
      epBusyRef.current.delete(ep.id);
      if (mountedRef.current) setEpBusy(new Set(epBusyRef.current));
    }
  }

  async function removeLegacy(ep: EndpointRow) {
    if (epBusyRef.current.has(ep.id)) return;
    epBusyRef.current.add(ep.id);
    setEpBusy(new Set(epBusyRef.current));
    setEpError(null);
    setEpNote(null);
    try {
      const res = await del<unknown>(`/fleet/nodes/${encodeURIComponent(ep.id)}`);
      if (!mountedRef.current) return;
      const moved = defaultReplacedWords(res);
      if (moved) setEpNote(moved);
      if (ep.id === "custom") {
        try {
          await del(`/connections/${encodeURIComponent(ep.id)}`);
        } catch {
          /* no stored key */
        }
      }
      if (!mountedRef.current) return;
      void reloadEndpoints();
      onChanged();
      refreshDaemon();
    } catch (err) {
      if (mountedRef.current) setEpError(err instanceof ApiError ? err.message : String(err));
    } finally {
      epBusyRef.current.delete(ep.id);
      if (mountedRef.current) setEpBusy(new Set(epBusyRef.current));
    }
  }

  return (
    <div className="space-y-2.5">
      {listError && (
        <LoadFailedLine
          thing="Saved model servers"
          error={listError}
          onRetry={() => void reloadEndpoints()}
          testId="model-servers-load-error"
        />
      )}
      {endpoints.length > 0 && (
        <div className="space-y-1.5">
          <button
            type="button"
            onClick={toggleServers}
            aria-expanded={serversOpen}
            aria-controls={`model-servers-list-${provider}`}
            data-testid="model-servers-toggle"
            className="flex min-h-7 w-full min-w-0 items-center gap-1.5 rounded-lg px-1 text-left text-[11px] text-zinc-400 transition-colors hover:bg-white/[0.04] hover:text-zinc-200"
          >
            <ChevronRight
              size={14}
              aria-hidden
              className={`shrink-0 transition-transform ${serversOpen ? "rotate-90" : ""}`}
            />
            <span data-testid="model-servers-count" className="font-medium">
              {modelServersCountLine(endpoints.length)}
            </span>
            <span className="ml-auto shrink-0 text-zinc-500">
              {serversOpen ? HIDE_SERVERS : SHOW_SERVERS}
            </span>
          </button>
          {serversOpen && (
            <div
              id={`model-servers-list-${provider}`}
              data-testid="model-servers-list"
              className="space-y-1.5"
            >
              {endpoints.map((ep) => {
                const reportNode = renderReportLine?.(ep);
                return (
                  <div
                    key={ep.id}
                    data-testid="endpoint-row"
                    className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2"
                  >
                    <button
                      type="button"
                      data-testid={`endpoint-row-edit-${ep.id}`}
                      onClick={() => setEditingId(editingId === ep.id ? null : ep.id)}
                      title={`${ep.label} (click to edit name, address or key)`}
                      className="group/rn flex max-w-[9rem] shrink-0 items-center gap-1 truncate rounded px-1 py-0.5 text-[11px] font-medium text-zinc-300 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                    >
                      <span className="truncate">{ep.label}</span>
                      <Pencil
                        size={10}
                        className="shrink-0 text-zinc-600 opacity-0 transition-opacity group-hover/rn:opacity-100 group-focus-visible/rn:opacity-100 [@media(hover:none)]:opacity-100"
                      />
                    </button>
                    <span
                      className="min-w-0 flex-1 basis-24 truncate font-mono text-[11px] text-zinc-500"
                      title={ep.base_url}
                    >
                      {ep.base_url}
                    </span>
                    <span aria-hidden data-testid="endpoint-row-tags-break" className={ROW_BREAK} />
                    {ep.protocol === "anthropic" && (
                      <span
                        data-testid="endpoint-row-protocol"
                        className={ENDPOINT_CHIP}
                        title="Replies use the Anthropic Messages API."
                      >
                        Anthropic
                      </span>
                    )}
                    {ep.default_model && (
                      <span data-testid="endpoint-row-model" className={`${ENDPOINT_CHIP} font-mono`}>
                        {ep.default_model}
                      </span>
                    )}
                    {ep.max_streams != null && (
                      <span
                        data-testid="endpoint-row-streams"
                        className={ENDPOINT_CHIP}
                        title={`Up to ${ep.max_streams} parallel ${ep.max_streams === 1 ? "stream" : "streams"}`}
                      >
                        {ep.max_streams} {ep.max_streams === 1 ? "stream" : "streams"}
                      </span>
                    )}
                    {ep.vision !== null && (
                      <span
                        data-testid="endpoint-row-vision"
                        className={ENDPOINT_CHIP}
                        title={visionChip(ep.caps, ep.default_model).title}
                      >
                        {ep.vision ? (
                          <>
                            vision <span aria-hidden className="text-tone-success">✓</span>
                          </>
                        ) : (
                          "no vision"
                        )}
                      </span>
                    )}
                    {ep.tool_use === true ? (
                      <span
                        data-testid="endpoint-row-tools"
                        className={ENDPOINT_CHIP}
                        title={toolsChip(ep.caps, ep.default_model).title}
                      >
                        tools <span aria-hidden className="text-tone-success">✓</span>
                      </span>
                    ) : ep.tool_use === false ? (
                      <span
                        data-testid="endpoint-row-tools"
                        className={ENDPOINT_CHIP}
                        title={toolsChip(ep.caps, ep.default_model).title}
                      >
                        <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-tone-warn" />
                        no tools
                      </span>
                    ) : (
                      <button
                        type="button"
                        data-testid="endpoint-row-verify"
                        onClick={() => void verifyEndpoint(ep)}
                        disabled={epBusy.has(ep.id)}
                        className={`${ENDPOINT_CHIP_BUTTON} ${ROW_ACTION}`}
                        title={`${toolsChip(ep.caps, ep.default_model).title} Press to check it.`}
                      >
                        {epBusy.has(ep.id) ? "…" : "Verify tools"}
                      </button>
                    )}
                    {ep.default_model && (
                      <EnvelopeRowControls
                        provider={ep.seeded ? ep.id : `fleet-${ep.id}`}
                        model={ep.default_model}
                        actionClassName={ROW_ACTION}
                        noteClassName={ROW_NOTE}
                      />
                    )}
                    <span aria-hidden data-testid="endpoint-row-actions-break" className={ROW_ACTIONS_BREAK} />
                    {epImpact?.id === ep.id && !suppressRowImpact && (
                      <span className="basis-full">
                        <DefaultImpactLine
                          impact={epImpact.impact}
                          testId={`endpoint-default-impact-${ep.id}`}
                        />
                      </span>
                    )}
                    <ConfirmButton
                      variant="calm"
                      className={`${ROW_ACTION} ml-auto shrink-0`}
                      disabled={epBusy.has(ep.id)}
                      onConfirm={() => (ep.seeded ? removeLegacy(ep) : removeEndpoint(ep))}
                      label={epBusy.has(ep.id) ? "…" : "Delete"}
                      confirmLabel={epImpact?.id === ep.id ? "Delete the default?" : "Delete?"}
                      title={`Remove "${ep.label}". It disappears from every model picker and the saved key is cleaned up.`}
                    />
                    {editingId === ep.id && (
                      <div className={`w-full basis-full ${ROW_REPORT}`}>
                        <ModelServerEditForm
                          key={ep.id}
                          nodeId={ep.id}
                          initialLabel={ep.label}
                          initialBaseUrl={ep.base_url}
                          existingKeyName={ep.api_key_name}
                          initialMaxStreams={ep.max_streams}
                          onSaved={async () => {
                            await reloadEndpoints();
                            onChanged();
                          }}
                          onCancel={() => setEditingId(null)}
                        />
                      </div>
                    )}
                    {reportNode && <div className={`w-full basis-full ${ROW_REPORT}`}>{reportNode}</div>}
                  </div>
                );
              })}
              {epError && <ErrorNote>{epError}</ErrorNote>}
              {epNote && (
                <p role="status" data-testid="endpoint-default-moved" className="text-[11px] text-tone-warn">
                  {epNote}
                </p>
              )}
              <p className="text-[10px] leading-relaxed text-zinc-600">
                Each model server is listed on its own in every model picker.
              </p>
            </div>
          )}
        </div>
      )}

      {(endpoints.length === 0 || serversOpen) &&
        (!addOpen ? (
          <button
            type="button"
            onClick={() => setAddOpen(true)}
            className="btn-soft w-full py-1.5 text-xs sm:w-auto"
          >
            <Plus size={14} />{" "}
            {endpoints.length > 0 ? "Add another model server" : "Add a model server"}
          </button>
        ) : (
          <ModelServerAddForm
            onSaved={async () => {
              setAddOpen(false);
              await reloadEndpoints();
              onChanged();
            }}
            onCancel={() => setAddOpen(false)}
            onFeedback={onFeedback}
          />
        ))}
    </div>
  );
}
