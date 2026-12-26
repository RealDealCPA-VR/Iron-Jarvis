"use client";

/**
 * Two collapsed-by-default disclosures at the foot of the Plug-ins page
 * (v1.806.0):
 *
 *  1. **Custom script tools** — loaded script tools + warnings, a Reload
 *     button (`POST /plugins/custom-tools/reload`), and a compact form to
 *     scaffold a `plugin.json` for a local folder (`POST /plugins/scaffold`).
 *  2. **Local tool keys** — revocable localhost-only keys (`GET`/`POST`/
 *     `DELETE /mcpserver/tokens`), showing a newly minted secret ONCE with a
 *     Copy button, plus a quiet opt-in toggle to share enabled plug-in tools
 *     with Build › Code tools (`mcp_passthrough_to_harnesses`, off by default).
 *
 * Zero network fetches on initial mount: each disclosure loads only when
 * expanded. Semantic design tokens only (no raw pale hues).
 */

import { useCallback, useEffect, useState } from "react";
import { Check, Copy, FolderPlus, KeyRound, RefreshCw, Trash2, Wrench } from "lucide-react";
import { ApiError } from "@/lib/api";
import {
  EXTERNAL_TOKEN_SCOPES,
  createExternalToken,
  getMcpPassthroughSetting,
  listCustomScriptTools,
  listExternalTokens,
  reloadCustomScriptTools,
  revokeExternalToken,
  scaffoldProjectPlugin,
  setMcpPassthroughSetting,
  type CustomScriptToolError,
  type CustomScriptToolSummary,
  type ExternalTokenScope,
  type ExternalTokenSummary,
  type ScaffoldPluginResponse,
} from "@/lib/v1806Client";

function errorWords(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

function shortDate(iso: string | null | undefined): string {
  if (!iso) return "Never used";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

export function PluginsExtras() {
  // --- Disclosure 1: Custom script tools -----------------------------------
  const [scriptsOpen, setScriptsOpen] = useState(false);
  const [scriptsLoaded, setScriptsLoaded] = useState(false);
  const [scriptsBusy, setScriptsBusy] = useState(false);
  const [scripts, setScripts] = useState<CustomScriptToolSummary[]>([]);
  const [scriptErrors, setScriptErrors] = useState<CustomScriptToolError[]>([]);
  const [scriptNote, setScriptNote] = useState<{ text: string; tone: "ok" | "warn" } | null>(null);

  const [scaffoldFolder, setScaffoldFolder] = useState("");
  const [scaffoldName, setScaffoldName] = useState("");
  const [scaffoldBusy, setScaffoldBusy] = useState(false);
  const [scaffoldResult, setScaffoldResult] = useState<ScaffoldPluginResponse | null>(null);
  const [scaffoldErr, setScaffoldErr] = useState<string | null>(null);

  const loadScripts = useCallback(async () => {
    setScriptsBusy(true);
    try {
      const res = await listCustomScriptTools();
      setScripts(Array.isArray(res?.tools) ? res.tools : []);
      setScriptErrors(Array.isArray(res?.errors) ? res.errors : []);
      setScriptsLoaded(true);
    } catch (err) {
      setScriptNote({ text: errorWords(err, "Could not read custom script tools."), tone: "warn" });
    } finally {
      setScriptsBusy(false);
    }
  }, []);

  async function handleReloadScripts() {
    setScriptsBusy(true);
    setScriptNote(null);
    try {
      const res = await reloadCustomScriptTools();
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
      setScripts(Array.isArray(fresh?.tools) ? fresh.tools : []);
      if (Array.isArray(fresh?.errors) && fresh.errors.length > 0) {
        setScriptErrors(fresh.errors);
      }
      setScriptsLoaded(true);
    } catch (err) {
      setScriptNote({ text: errorWords(err, "Could not reload custom script tools."), tone: "warn" });
    } finally {
      setScriptsBusy(false);
    }
  }

  async function handleScaffold(write: boolean) {
    const folder = scaffoldFolder.trim();
    if (!folder) return;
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
      setScaffoldResult(res);
    } catch (err) {
      setScaffoldErr(errorWords(err, "Could not scaffold plugin.json for that folder."));
    } finally {
      setScaffoldBusy(false);
    }
  }

  // --- Disclosure 2: Local tool keys ---------------------------------------
  const [keysOpen, setKeysOpen] = useState(false);
  const [keysLoaded, setKeysLoaded] = useState(false);
  const [keysBusy, setKeysBusy] = useState(false);
  const [tokens, setTokens] = useState<ExternalTokenSummary[]>([]);
  const [keysNote, setKeysNote] = useState<{ text: string; tone: "ok" | "warn" } | null>(null);

  const [newLabel, setNewLabel] = useState("");
  const [selectedScopes, setSelectedScopes] = useState<ReadonlySet<ExternalTokenScope>>(
    () => new Set<ExternalTokenScope>(["memory", "office"]),
  );
  const [mintedSecret, setMintedSecret] = useState<{ id: string; label: string; token: string } | null>(null);
  const [copiedSecret, setCopiedSecret] = useState(false);

  // Never keep a copy-once secret in memory across unmount.
  useEffect(() => {
    return () => {
      setMintedSecret(null);
      setCopiedSecret(false);
    };
  }, []);

  const [passthroughOn, setPassthroughOn] = useState(false);
  const [passthroughBusy, setPassthroughBusy] = useState(false);

  const loadKeysAndPassthrough = useCallback(async () => {
    setKeysBusy(true);
    try {
      const [tokRes, passRes] = await Promise.allSettled([
        listExternalTokens(),
        getMcpPassthroughSetting(),
      ]);
      if (tokRes.status === "fulfilled") {
        setTokens(Array.isArray(tokRes.value?.tokens) ? tokRes.value.tokens : []);
      } else {
        setKeysNote({ text: errorWords(tokRes.reason, "Could not load local tool keys."), tone: "warn" });
      }
      if (passRes.status === "fulfilled") {
        setPassthroughOn(Boolean(passRes.value));
      }
      setKeysLoaded(true);
    } finally {
      setKeysBusy(false);
    }
  }, []);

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
    const label = newLabel.trim();
    const caps = Array.from(selectedScopes);
    if (!label || caps.length === 0) {
      setKeysNote({ text: "Enter a label and pick at least one scope.", tone: "warn" });
      return;
    }
    setKeysBusy(true);
    setKeysNote(null);
    setMintedSecret(null);
    setCopiedSecret(false);
    try {
      const created = await createExternalToken({
        label,
        capabilities: caps,
        local_only: true,
      });
      setMintedSecret({ id: created.id, label: created.label, token: created.token });
      setNewLabel("");
      const fresh = await listExternalTokens();
      setTokens(Array.isArray(fresh?.tokens) ? fresh.tokens : []);
    } catch (err) {
      setKeysNote({ text: errorWords(err, "Could not create that local tool key."), tone: "warn" });
    } finally {
      setKeysBusy(false);
    }
  }

  async function handleCopyMintedSecret() {
    if (!mintedSecret) return;
    try {
      const { copyPlain } = await import("@/components/settings/MaintenanceTools");
      const outcome = await copyPlain(mintedSecret.token);
      if (outcome === "copied") {
        setCopiedSecret(true);
        return;
      }
    } catch {
      // fall back to navigator.clipboard below
    }
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(mintedSecret.token);
        setCopiedSecret(true);
        return;
      }
    } catch {
      // ignore and show honest status
    }
    setKeysNote({
      text: "Your clipboard could not be reached. Select the key above and copy it by hand.",
      tone: "warn",
    });
  }

  async function handleRevokeKey(tok: ExternalTokenSummary) {
    setKeysBusy(true);
    setKeysNote(null);
    try {
      await revokeExternalToken(tok.id);
      setTokens((prev) => prev.filter((item) => item.id !== tok.id));
      setMintedSecret((prev) => {
        if (prev && prev.id === tok.id) {
          setCopiedSecret(false);
          return null;
        }
        return prev;
      });
      setKeysNote({ text: `Revoked "${tok.label}".`, tone: "ok" });
    } catch (err) {
      setKeysNote({ text: errorWords(err, "Could not revoke that key."), tone: "warn" });
    } finally {
      setKeysBusy(false);
    }
  }

  async function handleTogglePassthrough(next: boolean) {
    setPassthroughBusy(true);
    setKeysNote(null);
    try {
      await setMcpPassthroughSetting(next);
      setPassthroughOn(next);
      setKeysNote({
        text: next
          ? "Enabled plug-in tools will be shared with Build › Code tools."
          : "Stopped sharing plug-in tools with Build › Code tools.",
        tone: "ok",
      });
    } catch (err) {
      setKeysNote({ text: errorWords(err, "Could not update that setting."), tone: "warn" });
    } finally {
      setPassthroughBusy(false);
    }
  }

  return (
    <div className="space-y-3" data-testid="plugins-extras">
      {/* Disclosure 1: Custom script tools */}
      <details
        open={scriptsOpen}
        onToggle={(e) => {
          const isOpen = e.currentTarget.open;
          setScriptsOpen(isOpen);
          if (isOpen && !scriptsLoaded) void loadScripts();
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
                Local script tools discovered from your custom-tools folder.
              </p>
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
              <ul className="divide-y divide-white/[0.06] rounded-lg border border-white/[0.06]" data-testid="plugins-custom-tools-list">
                {scripts.map((t) => (
                  <li key={t.id || t.name} className="flex flex-wrap items-start justify-between gap-2 px-3 py-2 text-xs">
                    <div className="min-w-0">
                      <div className="font-medium text-zinc-100">{t.name}</div>
                      {t.description && <p className="mt-0.5 text-zinc-400">{t.description}</p>}
                    </div>
                    <div className="shrink-0 text-[11px] text-zinc-500">
                      {t.script_file} · {t.runtime}
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-zinc-500" data-testid="plugins-custom-tools-empty">
                No custom script tools loaded yet.
              </p>
            )}

            {scriptErrors.length > 0 && (
              <div
                role="alert"
                data-testid="plugins-custom-tools-warnings"
                className="rounded-lg border border-tone-warn/30 bg-tone-warn/10 px-3 py-2 text-xs text-tone-warn space-y-1"
              >
                <div className="font-medium">Load warnings</div>
                <ul className="list-disc pl-4 space-y-0.5">
                  {scriptErrors.map((err, idx) => (
                    <li key={`${err.file}-${idx}`}>
                      <span className="font-medium">{err.file}:</span> {err.refusals.join("; ")}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div className="border-t border-white/[0.06] pt-3 space-y-2" data-testid="plugins-scaffold-form">
              <div className="flex items-center gap-1.5 text-xs font-medium text-zinc-300">
                <FolderPlus size={12} aria-hidden />
                <span>Create plugin.json for a local folder</span>
              </div>
              <div className="grid gap-2 sm:grid-cols-[1fr_12rem]">
                <input
                  type="text"
                  value={scaffoldFolder}
                  onChange={(e) => setScaffoldFolder(e.target.value)}
                  placeholder="C:\path\to\your-project"
                  aria-label="Local folder path"
                  data-testid="plugins-scaffold-folder"
                  className="field py-1.5 text-xs"
                />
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
                  {scaffoldBusy ? "Working…" : "Write plugin.json"}
                </button>
              </div>
              {scaffoldErr && (
                <p role="alert" data-testid="plugins-scaffold-error" className="text-xs text-tone-danger">
                  {scaffoldErr}
                </p>
              )}
              {scaffoldResult && (
                <p role="status" data-testid="plugins-scaffold-result" className="text-xs text-tone-success">
                  {scaffoldResult.written
                    ? `Wrote ${scaffoldResult.manifest_path || "plugin.json"}.`
                    : `Preview ready for "${scaffoldResult.name}": ${(scaffoldResult.units ?? []).length} part${(scaffoldResult.units ?? []).length === 1 ? "" : "s"} found.`}
                </p>
              )}
            </div>
          </div>
        )}
      </details>

      {/* Disclosure 2: Local tool keys */}
      <details
        open={keysOpen}
        onToggle={(e) => {
          const isOpen = e.currentTarget.open;
          setKeysOpen(isOpen);
          if (!isOpen) {
            setMintedSecret(null);
            setCopiedSecret(false);
          } else if (!keysLoaded) {
            void loadKeysAndPassthrough();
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
              Scoped, revocable keys for external tool connections on this PC.
            </p>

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
                className="rounded-lg border border-tone-success/30 bg-tone-success/10 p-3 space-y-2 text-xs"
              >
                <div className="font-medium text-tone-success">
                  Key created for &ldquo;{mintedSecret.label}&rdquo; — copy it now (shown once).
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
              </div>
            )}

            {tokens.length > 0 ? (
              <ul className="divide-y divide-white/[0.06] rounded-lg border border-white/[0.06]" data-testid="plugins-keys-list">
                {tokens.map((tok) => (
                  <li key={tok.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs">
                    <div className="min-w-0">
                      <div className="font-medium text-zinc-100">{tok.label}</div>
                      <div className="mt-0.5 text-[11px] text-zinc-500">
                        Scopes: {tok.capabilities.join(", ")} · Created {shortDate(tok.created_at)} · Last used{" "}
                        {shortDate(tok.last_used_at)}
                      </div>
                    </div>
                    <button
                      type="button"
                      disabled={keysBusy}
                      onClick={() => void handleRevokeKey(tok)}
                      data-testid={`plugins-key-revoke-${tok.id}`}
                      className="btn-ghost btn-sm inline-flex items-center gap-1 text-zinc-400 hover:text-tone-danger"
                    >
                      <Trash2 size={12} aria-hidden />
                      Revoke
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-zinc-500" data-testid="plugins-keys-empty">
                No local tool keys yet.
              </p>
            )}

            <form
              onSubmit={(e) => void handleCreateKey(e)}
              data-testid="plugins-key-create-form"
              className="border-t border-white/[0.06] pt-3 space-y-2.5"
            >
              <div className="text-xs font-medium text-zinc-300">Create a local tool key</div>
              <input
                type="text"
                value={newLabel}
                onChange={(e) => setNewLabel(e.target.value)}
                placeholder="Key label (e.g. Local script client)"
                aria-label="Key label"
                data-testid="plugins-key-label-input"
                className="field py-1.5 text-xs"
              />
              <fieldset className="flex flex-wrap items-center gap-3 text-xs text-zinc-300">
                <legend className="sr-only">Key scopes</legend>
                {EXTERNAL_TOKEN_SCOPES.map((s) => (
                  <label key={s.id} className="inline-flex items-center gap-1.5 cursor-pointer select-none">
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
              <button
                type="submit"
                disabled={keysBusy || !newLabel.trim() || selectedScopes.size === 0}
                data-testid="plugins-key-create-submit"
                className="btn-accent btn-sm"
              >
                {keysBusy ? "Creating…" : "Create key"}
              </button>
            </form>

            <div className="border-t border-white/[0.06] pt-3">
              <label className="flex items-start gap-2.5 cursor-pointer select-none text-xs text-zinc-300">
                <input
                  type="checkbox"
                  checked={passthroughOn}
                  disabled={passthroughBusy}
                  onChange={(e) => void handleTogglePassthrough(e.target.checked)}
                  data-testid="plugins-mcp-passthrough-toggle"
                  className="mt-0.5 rounded border-white/20"
                />
                <span>
                  <span className="font-medium text-zinc-200">
                    Share enabled plug-in tools with Build › Code tools
                  </span>
                  <span className="mt-0.5 block text-[11px] text-zinc-500">
                    Off by default. Shares enabled, project-scoped tools without copying saved keys or breaching Local only.
                  </span>
                </span>
              </label>
            </div>
          </div>
        )}
      </details>
    </div>
  );
}

export default PluginsExtras;
