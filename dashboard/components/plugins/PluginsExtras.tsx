"use client";

/**
 * Collapsed-by-default disclosures at the foot of the Plug-ins page
 * (v1.806.0 / v1.807.0):
 *
 *  1. **Custom script tools** — directory path with Copy + Open folder, loaded
 *     script tools with safe inline Test preview, Create starter, Reload, and
 *     "Turn a local folder into a plug-in" (scaffold with folder picker,
 *     detected units & warnings, and 1-click "Inspect & add").
 *  2. **Build › Code extensions** — opt-in toggle to share enabled extensions
 *     with Build › Code tools (`mcp_passthrough_to_harnesses`), honest read
 *     error state (disables checkbox when unread), and optional preview of
 *     included/skipped extensions.
 *  3. **Local tool keys** — keys for other tools on this PC, explicit
 *     `Local only` toggle, optional expiry, plain-English scope labels,
 *     real `last_used_at`, Rotate, ConfirmButton Revoke, and copy-once secret
 *     banner with server address & tabbed client config snippets (still cleared
 *     on Done, disclosure collapse, revoke, and unmount).
 *
 * Zero network fetches on initial mount: every disclosure loads only when
 * expanded. Semantic design tokens only (no raw pale hues).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  Copy,
  FolderOpen,
  FolderPlus,
  KeyRound,
  Play,
  Plus,
  RefreshCw,
  RotateCw,
  Share2,
  Wrench,
} from "lucide-react";
import { ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { apiBase } from "@/lib/phoneDoor";
import { ConfirmButton } from "@/components/ui";
import { FilePickerModal } from "@/components/FilePickerModal";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import {
  CUSTOM_TOOLS_RELOADED_EVENT,
  EXTERNAL_TOKEN_SCOPES,
  createCustomToolStarter,
  createExternalToken,
  formatExternalScopeLabel,
  getMcpPassthroughPreview,
  getMcpPassthroughSetting,
  listCustomScriptTools,
  listExternalTokens,
  notifyCustomToolsReloaded,
  openLocalFolder,
  reloadCustomScriptTools,
  revokeExternalToken,
  rotateExternalToken,
  scaffoldProjectPlugin,
  setMcpPassthroughSetting,
  testCustomScriptTool,
  type CustomScriptToolError,
  type CustomScriptToolSummary,
  type CustomToolTestResponse,
  type ExternalTokenScope,
  type ExternalTokenSummary,
  type McpPassthroughPreviewResponse,
  type RotateExternalTokenOptions,
  type ScaffoldPluginResponse,
} from "@/lib/v1806Client";

function errorWords(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

function shortDate(iso: string | null | undefined, emptyLabel = "Never used"): string {
  if (!iso) return emptyLabel;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

type SnippetClient = "claude" | "cursor" | "vscode" | "codex" | "curl";

const SNIPPET_TABS: readonly { id: SnippetClient; label: string }[] = [
  { id: "claude", label: "Claude Desktop" },
  { id: "cursor", label: "Cursor" },
  { id: "vscode", label: "VS Code" },
  { id: "codex", label: "Codex" },
  { id: "curl", label: "curl" },
];
const SNIPPET_TAB_IDS: readonly SnippetClient[] = SNIPPET_TABS.map((t) => t.id);

export interface ClientSnippetMeta {
  bridgePath?: string;
  bridgeCommand?: string;
  bridgeArgs?: string[];
  launchArgv?: string[];
}

export function buildClientSnippet(
  client: SnippetClient,
  serverUrl: string,
  meta?: ClientSnippetMeta,
): string {
  if (client === "claude") {
    let command = "ironjarvis-bridge";
    let args: string[] = [serverUrl];
    if (meta?.bridgeCommand && meta.bridgeCommand.trim()) {
      command = meta.bridgeCommand.trim();
      args = Array.isArray(meta.bridgeArgs) && meta.bridgeArgs.length > 0 ? meta.bridgeArgs : [serverUrl];
    } else if (Array.isArray(meta?.launchArgv) && meta.launchArgv.length > 0) {
      command = String(meta.launchArgv[0]);
      args = meta.launchArgv.slice(1).map(String);
    } else if (meta?.bridgePath && meta.bridgePath.trim()) {
      command = meta.bridgePath.trim();
      args = [serverUrl];
    }
    return JSON.stringify(
      {
        mcpServers: {
          "iron-jarvis": {
            command,
            args,
            env: {
              IRONJARVIS_MCP_TOKEN: "PASTE_YOUR_KEY_HERE",
            },
          },
        },
      },
      null,
      2,
    );
  }
  if (client === "cursor") {
    return JSON.stringify(
      {
        mcpServers: {
          "iron-jarvis": {
            url: serverUrl,
            headers: { Authorization: "Bearer ${env:IRONJARVIS_LOCAL_KEY}" },
          },
        },
      },
      null,
      2,
    );
  }
  if (client === "vscode") {
    return JSON.stringify(
      {
        servers: {
          "iron-jarvis": {
            type: "http",
            url: serverUrl,
            headers: { Authorization: "Bearer ${env:IRONJARVIS_LOCAL_KEY}" },
          },
        },
      },
      null,
      2,
    );
  }
  if (client === "codex") {
    return [
      "[mcp_servers.iron_jarvis]",
      `url = "${serverUrl}"`,
      'bearer_token_env_var = "IRONJARVIS_LOCAL_KEY"',
    ].join("\n");
  }
  const initBody = JSON.stringify({
    jsonrpc: "2.0",
    id: 1,
    method: "initialize",
    params: {
      protocolVersion: "2025-03-26",
      capabilities: {},
      clientInfo: { name: "curl", version: "1.0" },
    },
  });
  return [
    `curl -X POST "${serverUrl}" \\`,
    '  -H "Authorization: Bearer $IRONJARVIS_LOCAL_KEY" \\',
    '  -H "Content-Type: application/json" \\',
    '  -H "Accept: application/json, text/event-stream" \\',
    `  -d '${initBody}'`,
  ].join("\n");
}

async function copyText(value: string): Promise<boolean> {
  try {
    const { copyPlain } = await import("@/components/settings/MaintenanceTools");
    const outcome = await copyPlain(value);
    if (outcome === "copied") return true;
  } catch {
    // fall back below
  }
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    // ignore
  }
  return false;
}

function detectedUnitsOf(res: ScaffoldPluginResponse | null): { kind: string; name: string; path: string }[] {
  if (!res) return [];
  if (Array.isArray(res.units)) return res.units;
  const manifestUnits = (res.manifest as { units?: unknown } | undefined)?.units;
  if (Array.isArray(manifestUnits)) {
    return manifestUnits.filter(
      (u): u is { kind: string; name: string; path: string } =>
        Boolean(u && typeof u === "object" && "name" in u),
    );
  }
  return [];
}

export interface PluginsExtrasProps {
  /** Called when the user clicks "Inspect & add" after scaffolding a folder. */
  onInspectTarget?: (folder: string) => void;
}

export function PluginsExtras({ onInspectTarget }: PluginsExtrasProps = {}) {
  // --- Disclosure 1: Custom script tools -----------------------------------
  const [scriptsOpen, setScriptsOpen] = useState(false);
  const [scriptsLoaded, setScriptsLoaded] = useState(false);
  const [scriptsBusy, setScriptsBusy] = useState(false);
  const [scriptsError, setScriptsError] = useState<string | null>(null);
  const [scriptDir, setScriptDir] = useState("");
  const [copiedDir, setCopiedDir] = useState(false);
  const [scripts, setScripts] = useState<CustomScriptToolSummary[]>([]);
  const [scriptErrors, setScriptErrors] = useState<CustomScriptToolError[]>([]);
  const [scriptNote, setScriptNote] = useState<{ text: string; tone: "ok" | "warn" } | null>(null);
  const [testingTools, setTestingTools] = useState<ReadonlySet<string>>(() => new Set());
  const [testArgsText, setTestArgsText] = useState<Record<string, string>>({});
  const [testResults, setTestResults] = useState<Record<string, CustomToolTestResponse>>({});

  const [scaffoldFolder, setScaffoldFolder] = useState("");
  const [scaffoldName, setScaffoldName] = useState("");
  const [scaffoldPickerOpen, setScaffoldPickerOpen] = useState(false);
  const [scaffoldBusy, setScaffoldBusy] = useState(false);
  const [scaffoldResult, setScaffoldResult] = useState<ScaffoldPluginResponse | null>(null);
  const [scaffoldErr, setScaffoldErr] = useState<string | null>(null);

  const daemonEpoch = useDaemonEpoch();
  const mountedRef = useRef(true);
  const scriptsOpenRef = useRef(scriptsOpen);
  scriptsOpenRef.current = scriptsOpen;
  const scriptsLoadedRef = useRef(scriptsLoaded);
  scriptsLoadedRef.current = scriptsLoaded;
  const scriptsErrorRef = useRef(scriptsError);
  scriptsErrorRef.current = scriptsError;
  const scriptsBusyRef = useRef(false);
  const scriptsSeqRef = useRef(0);
  const testingToolsRef = useRef<Set<string>>(new Set());
  const scaffoldBusyRef = useRef(false);
  const dirTimerRef = useRef<number | null>(null);
  const snippetTimerRef = useRef<number | null>(null);
  const selfReloadingRef = useRef(false);

  const emitCustomToolsReloaded = useCallback(() => {
    selfReloadingRef.current = true;
    try {
      notifyCustomToolsReloaded();
    } finally {
      selfReloadingRef.current = false;
    }
  }, []);

  const loadScripts = useCallback(async () => {
    if (scriptsBusyRef.current) return;
    const seq = ++scriptsSeqRef.current;
    setScriptsBusy(true);
    setScriptsError(null);
    try {
      const res = await listCustomScriptTools();
      if (!mountedRef.current || seq !== scriptsSeqRef.current) return;
      setScriptDir(typeof res?.directory === "string" ? res.directory : "");
      setScripts(Array.isArray(res?.tools) ? res.tools : []);
      setScriptErrors(Array.isArray(res?.errors) ? res.errors : []);
      setScriptsLoaded(true);
      setScriptsError(null);
    } catch (err) {
      if (!mountedRef.current || seq !== scriptsSeqRef.current) return;
      setScriptsError(errorWords(err, "Could not read custom script tools."));
    } finally {
      if (mountedRef.current && seq === scriptsSeqRef.current) {
        setScriptsBusy(false);
      }
    }
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onReloaded = () => {
      if (selfReloadingRef.current) return;
      if (scriptsOpenRef.current) {
        if (!scriptsBusyRef.current) void loadScripts();
      } else {
        setScriptsLoaded(false);
      }
    };
    window.addEventListener(CUSTOM_TOOLS_RELOADED_EVENT, onReloaded);
    return () => window.removeEventListener(CUSTOM_TOOLS_RELOADED_EVENT, onReloaded);
  }, [loadScripts]);

  async function handleReloadScripts() {
    if (scriptsBusyRef.current) return;
    scriptsBusyRef.current = true;
    const seq = ++scriptsSeqRef.current;
    setScriptsBusy(true);
    setScriptNote(null);
    try {
      const res = await reloadCustomScriptTools();
      if (!mountedRef.current || seq !== scriptsSeqRef.current) return;
      const errs = Array.isArray(res?.errors) ? res.errors : [];
      setScriptErrors(errs);
      const active = typeof res?.total === "number" ? res.total : 0;
      setScriptNote({
        text:
          errs.length > 0
            ? `Reloaded: ${active} active, ${errs.length} warning${errs.length === 1 ? "" : "s"}.`
            : `Reloaded: ${active} active.`,
        tone: errs.length > 0 ? "warn" : "ok",
      });
      const fresh = await listCustomScriptTools();
      if (!mountedRef.current || seq !== scriptsSeqRef.current) return;
      setScriptDir(typeof fresh?.directory === "string" ? fresh.directory : "");
      setScripts(Array.isArray(fresh?.tools) ? fresh.tools : []);
      if (Array.isArray(fresh?.errors) && fresh.errors.length > 0) {
        setScriptErrors(fresh.errors);
      }
      setScriptsLoaded(true);
      setScriptsError(null);
      emitCustomToolsReloaded();
    } catch (err) {
      if (mountedRef.current && seq === scriptsSeqRef.current) {
        setScriptNote({ text: errorWords(err, "Could not reload custom script tools."), tone: "warn" });
      }
    } finally {
      if (seq === scriptsSeqRef.current) {
        scriptsBusyRef.current = false;
        if (mountedRef.current) setScriptsBusy(false);
      }
    }
  }

  async function handleCopyScriptDir() {
    if (!scriptDir) return;
    const ok = await copyText(scriptDir);
    if (!mountedRef.current) return;
    if (ok) {
      setCopiedDir(true);
      if (dirTimerRef.current !== null) window.clearTimeout(dirTimerRef.current);
      dirTimerRef.current = window.setTimeout(() => {
        dirTimerRef.current = null;
        if (mountedRef.current) setCopiedDir(false);
      }, 2000);
    } else {
      setScriptNote({ text: "Could not copy the folder path. Select and copy it above.", tone: "warn" });
    }
  }

  async function handleOpenScriptDir() {
    if (!scriptDir) return;
    setScriptNote(null);
    try {
      await openLocalFolder(scriptDir);
    } catch (err) {
      if (mountedRef.current) {
        setScriptNote({ text: errorWords(err, "Could not open that folder."), tone: "warn" });
      }
    }
  }

  async function handleCreateStarter() {
    if (scriptsBusyRef.current) return;
    scriptsBusyRef.current = true;
    const seq = ++scriptsSeqRef.current;
    setScriptsBusy(true);
    setScriptNote(null);
    try {
      const res = await createCustomToolStarter();
      if (!mountedRef.current || seq !== scriptsSeqRef.current) return;
      setScriptNote({
        text:
          res?.message ||
          (res?.path
            ? `Starter script ready at ${res.path}.`
            : "Starter script created and loaded."),
        tone: "ok",
      });
      const fresh = await listCustomScriptTools();
      if (!mountedRef.current || seq !== scriptsSeqRef.current) return;
      setScriptDir(typeof fresh?.directory === "string" ? fresh.directory : scriptDir);
      setScripts(Array.isArray(fresh?.tools) ? fresh.tools : []);
      setScriptErrors(Array.isArray(fresh?.errors) ? fresh.errors : []);
      setScriptsLoaded(true);
      setScriptsError(null);
      emitCustomToolsReloaded();
    } catch (err) {
      if (mountedRef.current && seq === scriptsSeqRef.current) {
        setScriptNote({ text: errorWords(err, "Could not create a starter script."), tone: "warn" });
      }
    } finally {
      if (seq === scriptsSeqRef.current) {
        scriptsBusyRef.current = false;
        if (mountedRef.current) setScriptsBusy(false);
      }
    }
  }

  async function handleTestTool(tool: CustomScriptToolSummary) {
    if (testingToolsRef.current.has(tool.name)) return;
    const rawArgs = (testArgsText[tool.name] ?? "").trim();
    let parsedArgs: Record<string, unknown> = {};
    if (rawArgs) {
      try {
        const val = JSON.parse(rawArgs) as unknown;
        if (!val || typeof val !== "object" || Array.isArray(val)) {
          setTestResults((prev) => ({
            ...prev,
            [tool.name]: {
              ok: false,
              error: 'Arguments must be a JSON object, for example {"text": "Hello"}.',
            },
          }));
          return;
        }
        parsedArgs = val as Record<string, unknown>;
      } catch (err) {
        setTestResults((prev) => ({
          ...prev,
          [tool.name]: {
            ok: false,
            error: `Invalid JSON arguments: ${err instanceof Error ? err.message : "check syntax"}.`,
          },
        }));
        return;
      }
    }
    testingToolsRef.current.add(tool.name);
    setTestingTools(new Set(testingToolsRef.current));
    try {
      const res = await testCustomScriptTool(tool.name, parsedArgs);
      if (mountedRef.current) {
        setTestResults((prev) => ({ ...prev, [tool.name]: res }));
      }
    } catch (err) {
      if (mountedRef.current) {
        setTestResults((prev) => ({
          ...prev,
          [tool.name]: { ok: false, error: errorWords(err, "Test failed.") },
        }));
      }
    } finally {
      testingToolsRef.current.delete(tool.name);
      if (mountedRef.current) {
        setTestingTools(new Set(testingToolsRef.current));
      }
    }
  }

  async function handleScaffold(write: boolean) {
    const folder = scaffoldFolder.trim();
    if (!folder || scaffoldBusyRef.current) return;
    scaffoldBusyRef.current = true;
    setScaffoldBusy(true);
    setScaffoldErr(null);
    setScaffoldResult(null);
    try {
      const res = await scaffoldProjectPlugin({
        folder,
        name: scaffoldName.trim() || undefined,
        write,
        overwrite: false,
      });
      if (mountedRef.current) setScaffoldResult(res);
    } catch (err) {
      if (mountedRef.current) {
        setScaffoldErr(errorWords(err, "Could not prepare a plug-in file for that folder."));
      }
    } finally {
      scaffoldBusyRef.current = false;
      if (mountedRef.current) setScaffoldBusy(false);
    }
  }

  // --- Disclosure 2: Build › Code extensions passthrough -------------------
  const [passthroughOpen, setPassthroughOpen] = useState(false);
  const [passthroughLoaded, setPassthroughLoaded] = useState(false);
  const [passthroughOn, setPassthroughOn] = useState(false);
  const [passthroughReadable, setPassthroughReadable] = useState(false);
  const [passthroughBusy, setPassthroughBusy] = useState(false);
  const [passthroughError, setPassthroughError] = useState<string | null>(null);
  const [passthroughNote, setPassthroughNote] = useState<{ text: string; tone: "ok" | "warn" } | null>(null);
  const [passthroughPreview, setPassthroughPreview] = useState<McpPassthroughPreviewResponse | null>(null);

  const passthroughOpenRef = useRef(passthroughOpen);
  passthroughOpenRef.current = passthroughOpen;
  const passthroughLoadedRef = useRef(passthroughLoaded);
  passthroughLoadedRef.current = passthroughLoaded;
  const passthroughErrorRef = useRef(passthroughError);
  passthroughErrorRef.current = passthroughError;
  const passthroughBusyRef = useRef(false);
  const passthroughSeqRef = useRef(0);

  const loadPassthrough = useCallback(async () => {
    if (passthroughBusyRef.current) return;
    const seq = ++passthroughSeqRef.current;
    setPassthroughBusy(true);
    setPassthroughError(null);
    try {
      const [settingRes, previewRes] = await Promise.allSettled([
        getMcpPassthroughSetting(),
        getMcpPassthroughPreview(),
      ]);
      if (!mountedRef.current || seq !== passthroughSeqRef.current) return;
      if (settingRes.status === "fulfilled") {
        setPassthroughOn(Boolean(settingRes.value));
        setPassthroughReadable(true);
        setPassthroughLoaded(true);
      } else {
        setPassthroughReadable(false);
        setPassthroughLoaded(false);
        setPassthroughError(
          errorWords(settingRes.reason, "Could not read the Build › Code sharing setting."),
        );
      }
      if (previewRes.status === "fulfilled" && previewRes.value && typeof previewRes.value === "object") {
        setPassthroughPreview({
          enabled: previewRes.value.enabled,
          included: Array.isArray(previewRes.value.included) ? previewRes.value.included : [],
          skipped: Array.isArray(previewRes.value.skipped) ? previewRes.value.skipped : [],
        });
      } else {
        setPassthroughPreview(null);
      }
    } finally {
      if (mountedRef.current && seq === passthroughSeqRef.current) {
        setPassthroughBusy(false);
      }
    }
  }, []);

  async function handleTogglePassthrough(next: boolean) {
    if (!passthroughReadable || passthroughBusyRef.current) return;
    passthroughBusyRef.current = true;
    const seq = ++passthroughSeqRef.current;
    setPassthroughBusy(true);
    setPassthroughNote(null);
    setPassthroughError(null);
    try {
      await setMcpPassthroughSetting(next);
      if (!mountedRef.current || seq !== passthroughSeqRef.current) return;
      setPassthroughOn(next);
      setPassthroughNote({
        text: next
          ? "Enabled extensions will be shared with Build › Code tools."
          : "Stopped sharing extensions with Build › Code tools.",
        tone: "ok",
      });
      try {
        const preview = await getMcpPassthroughPreview();
        if (mountedRef.current && seq === passthroughSeqRef.current && preview && typeof preview === "object") {
          setPassthroughPreview({
            enabled: preview.enabled,
            included: Array.isArray(preview.included) ? preview.included : [],
            skipped: Array.isArray(preview.skipped) ? preview.skipped : [],
          });
        }
      } catch {
        /* preview optional */
      }
    } catch (err) {
      if (mountedRef.current && seq === passthroughSeqRef.current) {
        setPassthroughNote({ text: errorWords(err, "Could not update that setting."), tone: "warn" });
      }
    } finally {
      if (seq === passthroughSeqRef.current) {
        passthroughBusyRef.current = false;
        if (mountedRef.current) setPassthroughBusy(false);
      }
    }
  }

  // --- Disclosure 3: Local tool keys ---------------------------------------
  const [keysOpen, setKeysOpen] = useState(false);
  const [keysLoaded, setKeysLoaded] = useState(false);
  const [keysBusy, setKeysBusy] = useState(false);
  const [keysLoadError, setKeysLoadError] = useState<string | null>(null);
  const [tokens, setTokens] = useState<ExternalTokenSummary[]>([]);
  const [serverUrl, setServerUrl] = useState("");
  const [bridgeMeta, setBridgeMeta] = useState<ClientSnippetMeta>({});
  const [keysNote, setKeysNote] = useState<{ text: string; tone: "ok" | "warn" } | null>(null);
  const [rotatingExpiredId, setRotatingExpiredId] = useState<string | null>(null);
  const [rotateExpiryChoice, setRotateExpiryChoice] = useState<"30" | "90" | "never">("30");

  const [newLabel, setNewLabel] = useState("");
  const [selectedScopes, setSelectedScopes] = useState<ReadonlySet<ExternalTokenScope>>(
    () => new Set<ExternalTokenScope>(["memory", "office"]),
  );
  const [keyLocalOnly, setKeyLocalOnly] = useState(true);
  const [expiryDays, setExpiryDays] = useState<string>("");
  const [mintedSecret, setMintedSecret] = useState<{
    id: string;
    label: string;
    token: string;
    endpointUrl?: string;
  } | null>(null);
  const [copiedSecret, setCopiedSecret] = useState(false);
  const [snippetTab, setSnippetTab] = useState<SnippetClient>("claude");
  const [copiedSnippet, setCopiedSnippet] = useState(false);

  const keysOpenRef = useRef(keysOpen);
  keysOpenRef.current = keysOpen;
  const keysDrawerGenRef = useRef(0);
  const keysLoadedRef = useRef(keysLoaded);
  keysLoadedRef.current = keysLoaded;
  const keysLoadErrorRef = useRef(keysLoadError);
  keysLoadErrorRef.current = keysLoadError;
  const keysBusyRef = useRef(false);
  const keysSeqRef = useRef(0);

  // Never keep a copy-once secret in memory across unmount.
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      scriptsSeqRef.current += 1;
      passthroughSeqRef.current += 1;
      keysSeqRef.current += 1;
      keysDrawerGenRef.current += 1;
      scriptsBusyRef.current = false;
      passthroughBusyRef.current = false;
      keysBusyRef.current = false;
      if (dirTimerRef.current !== null) {
        window.clearTimeout(dirTimerRef.current);
        dirTimerRef.current = null;
      }
      if (snippetTimerRef.current !== null) {
        window.clearTimeout(snippetTimerRef.current);
        snippetTimerRef.current = null;
      }
      setMintedSecret(null);
      setCopiedSecret(false);
    };
  }, []);

  const applyBridgeMeta = useCallback(
    (res: {
      bridge_path?: string;
      bridge_command?: string;
      bridge_args?: string[];
      launch_argv?: string[];
    } | null | undefined) => {
      if (!res) return;
      const next: ClientSnippetMeta = {};
      if (typeof res.bridge_path === "string" && res.bridge_path.trim()) {
        next.bridgePath = res.bridge_path.trim();
      }
      if (typeof res.bridge_command === "string" && res.bridge_command.trim()) {
        next.bridgeCommand = res.bridge_command.trim();
      }
      if (Array.isArray(res.bridge_args) && res.bridge_args.length > 0) {
        next.bridgeArgs = res.bridge_args.map(String);
      }
      if (Array.isArray(res.launch_argv) && res.launch_argv.length > 0) {
        next.launchArgv = res.launch_argv.map(String);
      }
      if (Object.keys(next).length > 0) {
        setBridgeMeta((prev) => ({ ...prev, ...next }));
      }
    },
    [],
  );

  const loadKeys = useCallback(async () => {
    if (keysBusyRef.current) return;
    const seq = ++keysSeqRef.current;
    setKeysBusy(true);
    setKeysLoadError(null);
    try {
      const tokRes = await listExternalTokens();
      if (!mountedRef.current || seq !== keysSeqRef.current) return;
      setTokens(Array.isArray(tokRes?.tokens) ? tokRes.tokens : []);
      if (typeof tokRes?.endpoint_url === "string" && tokRes.endpoint_url.trim()) {
        setServerUrl(tokRes.endpoint_url.trim());
      }
      applyBridgeMeta(tokRes);
      setKeysLoaded(true);
    } catch (err) {
      if (!mountedRef.current || seq !== keysSeqRef.current) return;
      setKeysLoadError(errorWords(err, "Could not load local tool keys."));
    } finally {
      if (mountedRef.current && seq === keysSeqRef.current) {
        setKeysBusy(false);
      }
    }
  }, [applyBridgeMeta]);

  const prevEpochRef = useRef(daemonEpoch);
  useEffect(() => {
    if (prevEpochRef.current === daemonEpoch) return;
    prevEpochRef.current = daemonEpoch;
    if (scriptsOpenRef.current && !scriptsBusyRef.current && (!scriptsLoadedRef.current || scriptsErrorRef.current)) {
      void loadScripts();
    }
    if (
      passthroughOpenRef.current &&
      !passthroughBusyRef.current &&
      (!passthroughLoadedRef.current || passthroughErrorRef.current)
    ) {
      void loadPassthrough();
    }
    if (keysOpenRef.current && !keysBusyRef.current && (!keysLoadedRef.current || keysLoadErrorRef.current)) {
      void loadKeys();
    }
  }, [daemonEpoch, loadScripts, loadPassthrough, loadKeys]);

  function toggleScope(scope: ExternalTokenScope) {
    setSelectedScopes((prev) => {
      const next = new Set(prev);
      if (next.has(scope)) next.delete(scope);
      else next.add(scope);
      return next;
    });
  }

  async function handleCreateKey(e: React.FormEvent) {
    e.preventDefault();
    if (keysBusyRef.current) return;
    const label = newLabel.trim();
    const caps = Array.from(selectedScopes);
    if (!label || caps.length === 0) {
      setKeysNote({ text: "Enter a label and pick at least one scope.", tone: "warn" });
      return;
    }
    keysBusyRef.current = true;
    const seq = ++keysSeqRef.current;
    const drawerGen = keysDrawerGenRef.current;
    setKeysBusy(true);
    setKeysNote(null);
    setMintedSecret(null);
    setCopiedSecret(false);
    try {
      const parsedDays = expiryDays ? Number(expiryDays) : undefined;
      const body: {
        label: string;
        capabilities: string[];
        local_only?: boolean;
        expires_in_days?: number;
      } = {
        label,
        capabilities: caps,
        local_only: keyLocalOnly,
      };
      if (parsedDays && Number.isFinite(parsedDays) && parsedDays > 0) {
        body.expires_in_days = parsedDays;
      }
      const created = await createExternalToken(body);
      if (!mountedRef.current || seq !== keysSeqRef.current) return;
      if (keysOpenRef.current && keysDrawerGenRef.current === drawerGen) {
        setMintedSecret({
          id: created.id,
          label: created.label,
          token: created.token,
          endpointUrl: created.endpoint_url,
        });
      }
      if (created.endpoint_url) setServerUrl(created.endpoint_url);
      applyBridgeMeta(created);
      setNewLabel("");
      setKeysLoadError(null);
      try {
        const fresh = await listExternalTokens();
        if (!mountedRef.current || seq !== keysSeqRef.current) return;
        setTokens(Array.isArray(fresh?.tokens) ? fresh.tokens : []);
        applyBridgeMeta(fresh);
        setKeysLoaded(true);
      } catch {
        if (!mountedRef.current || seq !== keysSeqRef.current) return;
        setKeysLoaded(false);
        setKeysNote({
          text: "Key created, but the saved list could not be refreshed right now.",
          tone: "warn",
        });
      }
    } catch (err) {
      if (mountedRef.current && seq === keysSeqRef.current) {
        setKeysNote({ text: errorWords(err, "Could not create that local tool key."), tone: "warn" });
      }
    } finally {
      if (seq === keysSeqRef.current) {
        keysBusyRef.current = false;
        if (mountedRef.current) setKeysBusy(false);
      }
    }
  }

  async function handleRotateKey(tok: ExternalTokenSummary, opts?: RotateExternalTokenOptions) {
    if (keysBusyRef.current) return;
    keysBusyRef.current = true;
    const seq = ++keysSeqRef.current;
    const drawerGen = keysDrawerGenRef.current;
    setKeysBusy(true);
    setKeysNote(null);
    setMintedSecret(null);
    setCopiedSecret(false);
    try {
      const rotated = await rotateExternalToken(tok.id, opts);
      if (!mountedRef.current || seq !== keysSeqRef.current) return;
      if (keysOpenRef.current && keysDrawerGenRef.current === drawerGen) {
        setMintedSecret({
          id: rotated.id || tok.id,
          label: rotated.label || tok.label,
          token: rotated.token,
          endpointUrl: rotated.endpoint_url,
        });
      }
      if (rotated.endpoint_url) setServerUrl(rotated.endpoint_url);
      applyBridgeMeta(rotated);
      setRotatingExpiredId(null);
      setKeysLoadError(null);
      try {
        const fresh = await listExternalTokens();
        if (!mountedRef.current || seq !== keysSeqRef.current) return;
        setTokens(Array.isArray(fresh?.tokens) ? fresh.tokens : []);
        applyBridgeMeta(fresh);
        setKeysLoaded(true);
      } catch {
        if (!mountedRef.current || seq !== keysSeqRef.current) return;
        setKeysLoaded(false);
        setKeysNote({
          text: "Key rotated, but the saved list could not be refreshed right now.",
          tone: "warn",
        });
      }
    } catch (err) {
      if (mountedRef.current && seq === keysSeqRef.current) {
        setKeysNote({ text: errorWords(err, "Could not rotate that key."), tone: "warn" });
      }
    } finally {
      if (seq === keysSeqRef.current) {
        keysBusyRef.current = false;
        if (mountedRef.current) setKeysBusy(false);
      }
    }
  }

  async function handleCopyMintedSecret() {
    if (!mintedSecret) return;
    const drawerGen = keysDrawerGenRef.current;
    if (await copyText(mintedSecret.token)) {
      if (mountedRef.current && keysOpenRef.current && keysDrawerGenRef.current === drawerGen) {
        setCopiedSecret(true);
      }
      return;
    }
    if (mountedRef.current && keysOpenRef.current && keysDrawerGenRef.current === drawerGen) {
      setKeysNote({
        text: "Your clipboard could not be reached. Select the key above and copy it by hand.",
        tone: "warn",
      });
    }
  }

  async function handleRevokeKey(tok: ExternalTokenSummary) {
    if (keysBusyRef.current) return;
    keysBusyRef.current = true;
    const seq = ++keysSeqRef.current;
    setKeysBusy(true);
    setKeysNote(null);
    try {
      await revokeExternalToken(tok.id);
      if (!mountedRef.current || seq !== keysSeqRef.current) return;
      setTokens((prev) => prev.filter((item) => item.id !== tok.id));
      setRotatingExpiredId((prev) => (prev === tok.id ? null : prev));
      setMintedSecret((prev) => {
        if (prev && prev.id === tok.id) {
          setCopiedSecret(false);
          return null;
        }
        return prev;
      });
      setKeysNote({ text: `Revoked "${tok.label}".`, tone: "ok" });
    } catch (err) {
      if (mountedRef.current && seq === keysSeqRef.current) {
        setKeysNote({ text: errorWords(err, "Could not revoke that key."), tone: "warn" });
      }
    } finally {
      if (seq === keysSeqRef.current) {
        keysBusyRef.current = false;
        if (mountedRef.current) setKeysBusy(false);
      }
    }
  }

  const resolvedServerUrl =
    mintedSecret?.endpointUrl || serverUrl || `${apiBase().replace(/\/$/, "") || "http://127.0.0.1:8787"}/mcp`;
  const activeSnippet = useMemo(
    () => buildClientSnippet(snippetTab, resolvedServerUrl, bridgeMeta),
    [snippetTab, resolvedServerUrl, bridgeMeta],
  );
  const renderSnippetsBlock = () => (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-zinc-300">
        <span className="font-medium text-zinc-200">Address:</span>
        <code data-testid="plugins-key-endpoint-url" className="code-inline break-all text-[11px]">
          {resolvedServerUrl}
        </code>
      </div>
      <div
        role="tablist"
        aria-label="Client setup snippets"
        data-testid="plugins-key-snippet-tabs"
        className="flex flex-wrap items-center gap-1"
      >
        {SNIPPET_TABS.map((t) => {
          const active = snippetTab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`plugins-key-snippet-tab-${t.id}`}
              aria-selected={active}
              aria-controls={`plugins-key-snippet-panel-${t.id}`}
              tabIndex={active ? 0 : -1}
              data-testid={`plugins-key-snippet-tab-${t.id}`}
              onClick={() => {
                setSnippetTab(t.id);
                if (snippetTimerRef.current !== null) {
                  window.clearTimeout(snippetTimerRef.current);
                  snippetTimerRef.current = null;
                }
                setCopiedSnippet(false);
              }}
              onKeyDown={(e) =>
                onTabListKeyDown(e, SNIPPET_TAB_IDS, snippetTab, (next) => {
                  setSnippetTab(next);
                  if (snippetTimerRef.current !== null) {
                    window.clearTimeout(snippetTimerRef.current);
                    snippetTimerRef.current = null;
                  }
                  setCopiedSnippet(false);
                })
              }
              className={`rounded-md px-2 py-0.5 text-[11px] transition-colors ${
                active
                  ? "bg-white/15 font-medium text-zinc-100"
                  : "text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
              }`}
            >
              {t.label}
            </button>
          );
        })}
      </div>
      <div
        id={`plugins-key-snippet-panel-${snippetTab}`}
        role="tabpanel"
        aria-labelledby={`plugins-key-snippet-tab-${snippetTab}`}
        data-testid="plugins-key-snippet-panel"
        className="space-y-1.5"
      >
        {snippetTab === "claude" && (
          <p data-testid="plugins-key-claude-note" className="text-[11px] text-zinc-400">
            Claude Desktop does not expand environment variables here. Paste the literal key value in place of{" "}
            <code className="code-inline text-[10px]">PASTE_YOUR_KEY_HERE</code>.
          </p>
        )}
        <div className="relative">
          <pre
            data-testid="plugins-key-snippet-code"
            className="overflow-x-auto rounded-lg border border-white/10 bg-ink-950/70 p-2.5 font-mono text-[11px] leading-relaxed text-zinc-200"
          >
            {activeSnippet}
          </pre>
          <button
            type="button"
            data-testid="plugins-key-snippet-copy"
            onClick={async () => {
              if (await copyText(activeSnippet)) {
                if (!mountedRef.current) return;
                setCopiedSnippet(true);
                if (snippetTimerRef.current !== null) window.clearTimeout(snippetTimerRef.current);
                snippetTimerRef.current = window.setTimeout(() => {
                  snippetTimerRef.current = null;
                  if (mountedRef.current) setCopiedSnippet(false);
                }, 2000);
              }
            }}
            className="btn-ghost btn-sm mt-1.5 inline-flex items-center gap-1"
          >
            {copiedSnippet ? <Check size={11} aria-hidden /> : <Copy size={11} aria-hidden />}
            {copiedSnippet ? "Copied snippet" : "Copy snippet"}
          </button>
        </div>
      </div>
    </div>
  );
  const scaffoldUnits = useMemo(() => detectedUnitsOf(scaffoldResult), [scaffoldResult]);
  const scaffoldWarnings = Array.isArray(scaffoldResult?.warnings) ? scaffoldResult.warnings : [];

  return (
    <div className="space-y-3" data-testid="plugins-extras">
      {/* Disclosure 1: Custom script tools */}
      <details
        open={scriptsOpen}
        onToggle={(e) => {
          const isOpen = e.currentTarget.open;
          scriptsOpenRef.current = isOpen;
          setScriptsOpen(isOpen);
          if (isOpen && !scriptsLoaded && !scriptsBusy && !scriptsBusyRef.current) void loadScripts();
        }}
        data-testid="plugins-custom-tools-drawer"
        className="rounded-xl border border-white/[0.08] bg-white/[0.02] px-4 py-3"
      >
        <summary className="flex cursor-pointer select-none items-center gap-2 text-xs font-medium text-zinc-400 transition-colors hover:text-zinc-200">
          <Wrench size={13} aria-hidden />
          <span>Custom script tools</span>
        </summary>
        {scriptsOpen && (
          <div className="mt-3 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs text-zinc-400">
                Drop Python scripts with <code className="code-inline text-[11px]">@jarvis_tool</code> in your custom-tools folder, then click Reload.
              </p>
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  disabled={scriptsBusy}
                  onClick={() => void handleCreateStarter()}
                  data-testid="plugins-custom-tools-starter"
                  className="btn-ghost btn-sm inline-flex items-center gap-1"
                >
                  <Plus size={12} aria-hidden />
                  Create starter
                </button>
                <button
                  type="button"
                  disabled={scriptsBusy}
                  onClick={() => void handleReloadScripts()}
                  data-testid="plugins-custom-tools-reload"
                  className="btn-ghost btn-sm inline-flex items-center gap-1.5"
                >
                  <RefreshCw size={12} className={scriptsBusy ? "animate-spin" : ""} aria-hidden />
                  Reload
                </button>
              </div>
            </div>

            {scriptDir && (
              <div
                data-testid="plugins-custom-tools-dir"
                className="flex flex-wrap items-center gap-2 rounded-lg border border-white/[0.06] bg-white/[0.02] px-3 py-2 text-xs"
              >
                <span className="text-zinc-500">Folder:</span>
                <code className="code-inline min-w-0 flex-1 break-all text-[11px]">{scriptDir}</code>
                <button
                  type="button"
                  onClick={() => void handleCopyScriptDir()}
                  data-testid="plugins-custom-tools-copy-dir"
                  className="btn-ghost btn-sm inline-flex items-center gap-1"
                >
                  {copiedDir ? <Check size={12} aria-hidden /> : <Copy size={12} aria-hidden />}
                  {copiedDir ? "Copied" : "Copy path"}
                </button>
                <button
                  type="button"
                  onClick={() => void handleOpenScriptDir()}
                  data-testid="plugins-custom-tools-open-dir"
                  className="btn-ghost btn-sm inline-flex items-center gap-1"
                >
                  <FolderOpen size={12} aria-hidden />
                  Open folder
                </button>
              </div>
            )}

            {scriptsError && (
              <div
                role="alert"
                data-testid="plugins-custom-tools-error"
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-tone-warn/30 bg-tone-warn/10 px-3 py-2 text-xs text-tone-warn"
              >
                <span>{scriptsError}</span>
                <button
                  type="button"
                  onClick={() => void loadScripts()}
                  disabled={scriptsBusy}
                  data-testid="plugins-custom-tools-retry"
                  className="btn-ghost btn-sm"
                >
                  Retry
                </button>
              </div>
            )}

            {scriptNote && (
              <p
                role="status"
                data-testid="plugins-custom-tools-note"
                className={`text-xs ${scriptNote.tone === "warn" ? "text-tone-warn" : "text-tone-success"}`}
              >
                {scriptNote.text}
              </p>
            )}

            {scripts.length > 0 ? (
              <ul
                className="divide-y divide-white/[0.06] rounded-lg border border-white/[0.06]"
                data-testid="plugins-custom-tools-list"
              >
                {scripts.map((t) => {
                  const testRes = testResults[t.name];
                  return (
                    <li key={t.id || t.name} className="space-y-1.5 px-3 py-2 text-xs">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="font-medium text-zinc-100">{t.name}</div>
                          {t.description && <p className="mt-0.5 text-zinc-400">{t.description}</p>}
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-[11px] text-zinc-500">
                            {t.script_file} · {t.runtime}
                          </span>
                          <input
                            type="text"
                            value={testArgsText[t.name] ?? ""}
                            onChange={(e) =>
                              setTestArgsText((prev) => ({ ...prev, [t.name]: e.target.value }))
                            }
                            placeholder='{} (optional JSON)'
                            aria-label={`Test arguments (JSON) for ${t.name}`}
                            data-testid={`plugins-custom-tool-args-${t.name}`}
                            className="field w-40 py-1 font-mono text-[11px]"
                          />
                          <button
                            type="button"
                            disabled={testingTools.has(t.name)}
                            onClick={() => void handleTestTool(t)}
                            data-testid={`plugins-custom-tool-test-${t.name}`}
                            className="btn-ghost btn-sm inline-flex items-center gap-1"
                          >
                            <Play size={11} aria-hidden />
                            {testingTools.has(t.name) ? "Testing…" : "Test"}
                          </button>
                        </div>
                      </div>
                      {testRes && (
                        <div
                          role="status"
                          data-testid={`plugins-custom-tool-test-result-${t.name}`}
                          className={`rounded-md border px-2.5 py-1.5 font-mono text-[11px] ${
                            testRes.ok
                              ? "border-tone-success/30 bg-tone-success/10 text-tone-success"
                              : "border-tone-warn/30 bg-tone-warn/10 text-tone-warn"
                          }`}
                        >
                          {testRes.ok ? (
                            <div className="space-y-1">
                              <div>{testRes.output || "Passed."}</div>
                              {testRes.stdout && (
                                <pre className="whitespace-pre-wrap break-words text-zinc-300">{testRes.stdout}</pre>
                              )}
                            </div>
                          ) : (
                            <div className="space-y-1">
                              <div>{testRes.error || "Test did not pass."}</div>
                              {testRes.traceback && (
                                <pre className="whitespace-pre-wrap break-words text-zinc-300">
                                  {testRes.traceback}
                                </pre>
                              )}
                            </div>
                          )}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : scriptsLoaded && !scriptsBusy && !scriptsError ? (
              <p className="text-xs text-zinc-500" data-testid="plugins-custom-tools-empty">
                No custom script tools loaded yet. Click Create starter to add a ready-to-edit example.
              </p>
            ) : null}

            {scriptErrors.length > 0 && (
              <div
                role="alert"
                data-testid="plugins-custom-tools-warnings"
                className="space-y-1 rounded-lg border border-tone-warn/30 bg-tone-warn/10 px-3 py-2 text-xs text-tone-warn"
              >
                <div className="font-medium">Load warnings</div>
                <ul className="list-disc space-y-0.5 pl-4">
                  {scriptErrors.map((err, idx) => (
                    <li key={`${err.file}-${idx}`}>
                      <span className="font-medium">{err.file}:</span> {err.refusals.join("; ")}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div className="space-y-2 border-t border-white/[0.06] pt-3" data-testid="plugins-scaffold-form">
              <div className="flex items-center gap-1.5 text-xs font-medium text-zinc-300">
                <FolderPlus size={12} aria-hidden />
                <span>Turn a local folder into a plug-in</span>
              </div>
              <p className="text-[11px] text-zinc-500">
                Inspects a project folder and writes a <code className="code-inline text-[11px]">plugin.json</code> file so you can add it above.
              </p>
              <div className="grid gap-2 sm:grid-cols-[1fr_auto_12rem]">
                <input
                  type="text"
                  value={scaffoldFolder}
                  onChange={(e) => setScaffoldFolder(e.target.value)}
                  placeholder="C:\path\to\your-project"
                  aria-label="Local folder path"
                  data-testid="plugins-scaffold-folder"
                  className="field py-1.5 text-xs"
                />
                <button
                  type="button"
                  onClick={() => setScaffoldPickerOpen(true)}
                  data-testid="plugins-scaffold-choose"
                  className="btn-ghost btn-sm"
                >
                  Choose…
                </button>
                <input
                  type="text"
                  value={scaffoldName}
                  onChange={(e) => setScaffoldName(e.target.value)}
                  placeholder="Optional name"
                  aria-label="Plug-in name (optional)"
                  data-testid="plugins-scaffold-name"
                  className="field py-1.5 text-xs"
                />
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={scaffoldBusy || !scaffoldFolder.trim()}
                  onClick={() => void handleScaffold(false)}
                  data-testid="plugins-scaffold-preview"
                  className="btn-ghost btn-sm"
                >
                  Preview
                </button>
                <button
                  type="button"
                  disabled={scaffoldBusy || !scaffoldFolder.trim()}
                  onClick={() => void handleScaffold(true)}
                  data-testid="plugins-scaffold-write"
                  className="btn-accent btn-sm"
                >
                  {scaffoldBusy ? "Working…" : "Save plug-in file"}
                </button>
              </div>
              {scaffoldErr && (
                <p role="alert" data-testid="plugins-scaffold-error" className="text-xs text-tone-danger">
                  {scaffoldErr}
                </p>
              )}
              {scaffoldResult && (
                <div className="space-y-2 rounded-lg border border-white/[0.08] bg-white/[0.02] p-2.5 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p role="status" data-testid="plugins-scaffold-result" className="text-tone-success">
                      {scaffoldResult.written
                        ? `Wrote ${scaffoldResult.manifest_path || "plugin.json"}.`
                        : `Preview ready for "${scaffoldResult.name}": ${scaffoldUnits.length} part${scaffoldUnits.length === 1 ? "" : "s"} found.`}
                    </p>
                    {onInspectTarget && (scaffoldResult.folder || scaffoldFolder.trim()) && (
                      <button
                        type="button"
                        data-testid="plugins-scaffold-inspect-add"
                        onClick={() => onInspectTarget(scaffoldResult.folder || scaffoldFolder.trim())}
                        className="btn-accent btn-sm"
                      >
                        Inspect &amp; add
                      </button>
                    )}
                  </div>
                  {scaffoldUnits.length > 0 && (
                    <ul
                      data-testid="plugins-scaffold-units"
                      className="space-y-0.5 pl-4 list-disc text-[11px] text-zinc-300"
                    >
                      {scaffoldUnits.map((u, idx) => (
                        <li key={`${u.kind}:${u.name}:${idx}`}>
                          <span className="font-medium text-zinc-200">{u.name}</span>{" "}
                          <span className="text-zinc-500">
                            ({u.kind}{u.path ? ` · ${u.path}` : ""})
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                  {scaffoldWarnings.length > 0 && (
                    <ul
                      data-testid="plugins-scaffold-warnings"
                      className="space-y-0.5 pl-4 list-disc text-[11px] text-tone-warn"
                    >
                      {scaffoldWarnings.map((w, idx) => (
                        <li key={idx}>{w}</li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
              <FilePickerModal
                open={scaffoldPickerOpen}
                onClose={() => setScaffoldPickerOpen(false)}
                onPick={(picked) => {
                  setScaffoldFolder(picked);
                  setScaffoldPickerOpen(false);
                }}
                pickFolders
                title="Choose a local project folder"
                start={scaffoldFolder.trim() || undefined}
              />
            </div>
          </div>
        )}
      </details>

      {/* Disclosure 2: Build › Code extensions passthrough (moved out of Local tool keys) */}
      <details
        open={passthroughOpen}
        onToggle={(e) => {
          const isOpen = e.currentTarget.open;
          passthroughOpenRef.current = isOpen;
          setPassthroughOpen(isOpen);
          if (isOpen && !passthroughLoaded && !passthroughBusy && !passthroughBusyRef.current) {
            void loadPassthrough();
          }
        }}
        data-testid="plugins-passthrough-drawer"
        className="rounded-xl border border-white/[0.08] bg-white/[0.02] px-4 py-3"
      >
        <summary className="flex cursor-pointer select-none items-center gap-2 text-xs font-medium text-zinc-400 transition-colors hover:text-zinc-200">
          <Share2 size={13} aria-hidden />
          <span>Share enabled extensions with Build › Code tools</span>
        </summary>
        {passthroughOpen && (
          <div className="mt-3 space-y-3">
            {passthroughError && (
              <div
                role="alert"
                data-testid="plugins-passthrough-error"
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-tone-warn/30 bg-tone-warn/10 px-3 py-2 text-xs text-tone-warn"
              >
                <span>{passthroughError}</span>
                <button
                  type="button"
                  onClick={() => void loadPassthrough()}
                  disabled={passthroughBusy}
                  className="btn-ghost btn-sm"
                >
                  Retry
                </button>
              </div>
            )}

            <label className="flex cursor-pointer select-none items-start gap-2.5 text-xs text-zinc-300">
              <input
                type="checkbox"
                checked={passthroughOn}
                disabled={passthroughBusy || !passthroughReadable}
                onChange={(e) => void handleTogglePassthrough(e.target.checked)}
                data-testid="plugins-mcp-passthrough-toggle"
                className="mt-0.5 rounded border-white/20"
              />
              <span>
                <span className="font-medium text-zinc-200">
                  Share enabled extensions with Build › Code tools
                </span>
                <span className="mt-0.5 block text-[11px] text-zinc-500">
                  Off by default. Shares enabled extensions with Claude Code, Codex, and other Build › Code tools without copying saved keys or breaching Local only.
                </span>
              </span>
            </label>

            {passthroughNote && (
              <p
                role="status"
                data-testid="plugins-passthrough-note"
                className={`text-xs ${passthroughNote.tone === "warn" ? "text-tone-warn" : "text-tone-success"}`}
              >
                {passthroughNote.text}
              </p>
            )}

            {passthroughPreview && (passthroughPreview.included.length > 0 || passthroughPreview.skipped.length > 0) && (
              <div
                data-testid="plugins-passthrough-preview"
                className="space-y-1.5 rounded-lg border border-white/[0.06] bg-white/[0.02] px-3 py-2 text-[11px]"
              >
                {passthroughPreview.included.length > 0 && (
                  <p className="text-zinc-300">
                    <span className="font-medium text-zinc-200">Shared: </span>
                    {passthroughPreview.included
                      .map((item) => {
                        const kind = (item.type ?? item.transport ?? "").trim();
                        return kind ? `${item.name} (${kind})` : item.name;
                      })
                      .join(", ")}
                  </p>
                )}
                {passthroughPreview.skipped.length > 0 && (
                  <div className="space-y-0.5 text-zinc-400">
                    <span className="font-medium text-zinc-300">Kept private (skipped):</span>
                    <ul className="list-disc pl-4 space-y-0.5">
                      {passthroughPreview.skipped.map((item, idx) => (
                        <li key={`${item.name}-${idx}`}>
                          <span className="text-zinc-200">{item.name}</span>: {item.reason}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </details>

      {/* Disclosure 3: Local tool keys */}
      <details
        open={keysOpen}
        onToggle={(e) => {
          const isOpen = e.currentTarget.open;
          keysOpenRef.current = isOpen;
          setKeysOpen(isOpen);
          if (!isOpen) {
            keysDrawerGenRef.current += 1;
            setMintedSecret(null);
            setCopiedSecret(false);
            setRotatingExpiredId(null);
          } else if (!keysLoaded && !keysBusy && !keysBusyRef.current) {
            void loadKeys();
          }
        }}
        data-testid="plugins-local-keys-drawer"
        className="rounded-xl border border-white/[0.08] bg-white/[0.02] px-4 py-3"
      >
        <summary className="flex cursor-pointer select-none items-center gap-2 text-xs font-medium text-zinc-400 transition-colors hover:text-zinc-200">
          <KeyRound size={13} aria-hidden />
          <span>Local tool keys</span>
        </summary>
        {keysOpen && (
          <div className="mt-3 space-y-4">
            <p className="text-xs text-zinc-400">
              Keys that let other apps on this PC use the parts of Iron Jarvis you choose. You can rotate or revoke any key at any time.
            </p>

            {keysLoadError && (
              <div
                role="alert"
                data-testid="plugins-keys-error"
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-tone-warn/30 bg-tone-warn/10 px-3 py-2 text-xs text-tone-warn"
              >
                <span>{keysLoadError}</span>
                <button
                  type="button"
                  onClick={() => void loadKeys()}
                  disabled={keysBusy}
                  data-testid="plugins-keys-retry"
                  className="btn-ghost btn-sm"
                >
                  Retry
                </button>
              </div>
            )}

            {keysNote && (
              <p
                role="status"
                data-testid="plugins-keys-note"
                className={`text-xs ${keysNote.tone === "warn" ? "text-tone-warn" : "text-tone-success"}`}
              >
                {keysNote.text}
              </p>
            )}

            {mintedSecret && (
              <div
                role="status"
                data-testid="plugins-key-once-banner"
                className="space-y-3 rounded-lg border border-tone-success/30 bg-tone-success/10 p-3 text-xs"
              >
                <div className="font-medium text-tone-success">
                  Key ready for &ldquo;{mintedSecret.label}&rdquo;. Copy it now (shown once).
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <code className="code-inline break-all text-[11px]" data-testid="plugins-key-once-value">
                    {mintedSecret.token}
                  </code>
                  <button
                    type="button"
                    onClick={() => void handleCopyMintedSecret()}
                    data-testid="plugins-key-copy"
                    className="btn-ghost btn-sm inline-flex items-center gap-1"
                  >
                    {copiedSecret ? <Check size={12} aria-hidden /> : <Copy size={12} aria-hidden />}
                    {copiedSecret ? "Copied" : "Copy"}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setMintedSecret(null);
                      setCopiedSecret(false);
                    }}
                    data-testid="plugins-key-dismiss"
                    className="btn-ghost btn-sm"
                  >
                    Done
                  </button>
                </div>

                <div className="border-t border-tone-success/20 pt-2">
                  {renderSnippetsBlock()}
                </div>
              </div>
            )}

            {!mintedSecret && tokens.length > 0 && (
              <details
                data-testid="plugins-key-snippets-disclosure"
                className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-3 py-2 text-xs"
              >
                <summary className="cursor-pointer select-none text-[11px] font-medium text-zinc-400 transition-colors hover:text-zinc-200">
                  Address and client setup snippets
                </summary>
                <div className="mt-2.5">{renderSnippetsBlock()}</div>
              </details>
            )}

            {tokens.length > 0 ? (
              <ul
                className="divide-y divide-white/[0.06] rounded-lg border border-white/[0.06]"
                data-testid="plugins-keys-list"
              >
                {tokens.map((tok) => {
                  const scopesText = tok.capabilities.map(formatExternalScopeLabel).join(", ");
                  const showExpiredChoice = Boolean(tok.expired) && rotatingExpiredId === tok.id;
                  return (
                    <li key={tok.id} className="space-y-2 px-3 py-2 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-medium text-zinc-100">{tok.label}</span>
                            {tok.local_only && (
                              <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-zinc-400">
                                Local only
                              </span>
                            )}
                            {tok.expired && (
                              <span className="rounded bg-tone-warn/15 px-1.5 py-0.5 text-[10px] text-tone-warn">
                                Expired
                              </span>
                            )}
                          </div>
                          <div className="mt-0.5 text-[11px] text-zinc-500">
                            Access: {scopesText} · Created {shortDate(tok.created_at, "Unknown")} · Last used{" "}
                            {shortDate(tok.last_used_at)}
                            {typeof tok.use_count === "number" && tok.use_count > 0 ? ` (${tok.use_count})` : ""}
                            {tok.expires_at ? ` · Expires ${shortDate(tok.expires_at, "")}` : ""}
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          <button
                            type="button"
                            disabled={keysBusy}
                            onClick={() => {
                              if (tok.expired) {
                                setRotateExpiryChoice("30");
                                setRotatingExpiredId((prev) => (prev === tok.id ? null : tok.id));
                              } else {
                                void handleRotateKey(tok);
                              }
                            }}
                            data-testid={`plugins-key-rotate-${tok.id}`}
                            className="btn-ghost btn-sm inline-flex items-center gap-1 text-zinc-400 hover:text-zinc-100"
                          >
                            <RotateCw size={12} aria-hidden />
                            Rotate
                          </button>
                          <ConfirmButton
                            variant="calm"
                            label="Revoke"
                            confirmLabel="Confirm?"
                            disabled={keysBusy}
                            onConfirm={() => handleRevokeKey(tok)}
                            testId={`plugins-key-revoke-${tok.id}`}
                          />
                        </div>
                      </div>
                      {showExpiredChoice && (
                        <div
                          data-testid={`plugins-key-rotate-expiry-${tok.id}`}
                          className="flex flex-wrap items-center gap-2 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 py-2 text-[11px]"
                        >
                          <span className="text-zinc-300">New expiry:</span>
                          <select
                            value={rotateExpiryChoice}
                            onChange={(e) =>
                              setRotateExpiryChoice(e.target.value as "30" | "90" | "never")
                            }
                            aria-label={`New expiry for ${tok.label}`}
                            data-testid={`plugins-key-rotate-expiry-select-${tok.id}`}
                            className="field w-auto py-1 text-[11px]"
                          >
                            <option value="30">30 days</option>
                            <option value="90">90 days</option>
                            <option value="never">Never expires</option>
                          </select>
                          <button
                            type="button"
                            disabled={keysBusy}
                            onClick={() => {
                              const opts: RotateExternalTokenOptions =
                                rotateExpiryChoice === "never"
                                  ? { clear_expiry: true }
                                  : { expires_in_days: Number(rotateExpiryChoice) };
                              void handleRotateKey(tok, opts);
                            }}
                            data-testid={`plugins-key-rotate-confirm-${tok.id}`}
                            className="btn-accent btn-sm"
                          >
                            Rotate key
                          </button>
                          <button
                            type="button"
                            disabled={keysBusy}
                            onClick={() => setRotatingExpiredId(null)}
                            data-testid={`plugins-key-rotate-cancel-${tok.id}`}
                            className="btn-ghost btn-sm"
                          >
                            Cancel
                          </button>
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : keysLoaded && !keysLoadError ? (
              <p className="text-xs text-zinc-500" data-testid="plugins-keys-empty">
                No local tool keys yet.
              </p>
            ) : null}

            <form
              onSubmit={(e) => void handleCreateKey(e)}
              data-testid="plugins-key-create-form"
              className="space-y-2.5 border-t border-white/[0.06] pt-3"
            >
              <div className="text-xs font-medium text-zinc-300">Create a local tool key</div>
              <div className="grid gap-2 sm:grid-cols-[1fr_10rem]">
                <input
                  type="text"
                  value={newLabel}
                  onChange={(e) => setNewLabel(e.target.value)}
                  placeholder="Key label (e.g. Local script client)"
                  aria-label="Key label"
                  data-testid="plugins-key-label-input"
                  className="field py-1.5 text-xs"
                />
                <select
                  value={expiryDays}
                  onChange={(e) => setExpiryDays(e.target.value)}
                  aria-label="Key expiry"
                  data-testid="plugins-key-expiry"
                  className="field py-1.5 text-xs"
                >
                  <option value="">Never expires</option>
                  <option value="7">Expires in 7 days</option>
                  <option value="30">Expires in 30 days</option>
                  <option value="90">Expires in 90 days</option>
                </select>
              </div>
              <fieldset className="flex flex-wrap items-center gap-3 text-xs text-zinc-300">
                <legend className="sr-only">Key scopes</legend>
                {EXTERNAL_TOKEN_SCOPES.map((s) => (
                  <label key={s.id} className="inline-flex cursor-pointer select-none items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={selectedScopes.has(s.id)}
                      onChange={() => toggleScope(s.id)}
                      data-testid={`plugins-key-scope-${s.id}`}
                      className="rounded border-white/20"
                    />
                    <span>{s.label}</span>
                  </label>
                ))}
              </fieldset>
              <label className="flex cursor-pointer select-none items-start gap-2 text-xs text-zinc-300">
                <input
                  type="checkbox"
                  checked={keyLocalOnly}
                  onChange={(e) => setKeyLocalOnly(e.target.checked)}
                  data-testid="plugins-key-local-only"
                  className="mt-0.5 rounded border-white/20"
                />
                <span>
                  <span className="font-medium text-zinc-200">Local only</span>
                  <span className="block text-[11px] text-zinc-500">
                    Keeps requests on this PC or your own network. Turn this off if this key uses Browser tools on websites.
                  </span>
                </span>
              </label>
              <button
                type="submit"
                disabled={keysBusy || !newLabel.trim() || selectedScopes.size === 0}
                data-testid="plugins-key-create-submit"
                className="btn-accent btn-sm"
              >
                {keysBusy ? "Creating…" : "Create key"}
              </button>
            </form>
          </div>
        )}
      </details>
    </div>
  );
}

export default PluginsExtras;
