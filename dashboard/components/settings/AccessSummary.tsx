"use client";

/**
 * WHAT JARVIS CAN REACH (v1.352.0, G27) — the calm block at the top of
 * Settings › Permissions & ledger.
 *
 * Nowhere used to say that chat and agents read any file on this PC (except
 * the folders holding the app's keys and records) WITHOUT ASKING, at every
 * approval level, "Ask first" included. This block says it, and the rest of
 * what Jarvis can reach, in one place. It is READ-ONLY and changes nothing:
 * every fact comes from data the app already holds, and each "Change" press
 * opens the place that setting really lives.
 *
 *   Reading files    GET /settings/access (core/fs_policy: the protected
 *                    folders, the "Folders Jarvis may read" setting (v1.356.0,
 *                    G81 — `chosen`, with a press to the row that changes
 *                    it), and an install's own limit when it sets one);
 *                    READS_LINE is lib/permissionLevels' sentence
 *   Saving files     the file tools' confinement (the chat's or project's
 *                    folder); the chat folder from the same route
 *   Connected apps   GET /connectors (green only when it works: the
 *                    Directory's own `connected && status === "connected"`)
 *   Your browser /   the saved settings values SettingsHome already read,
 *   Agent browser    worded by the ONE schema's labels and options
 *   Approval level   the level new chats start in on this window, read the
 *                    way the chat page reads it (lib/permissionLevels);
 *                    v1.360.0: its reading sentence comes from the SAME
 *                    `reads` facts as the Reading files row
 *                    (`readsLevelLine`), so the two rows never disagree, and
 *                    those facts are handed to the chat's chip
 *                    (lib/readFacts.noteReadFacts)
 *   Standing grants  GET /grants (live ones)
 *   Sending outside  GET /settings/access `sends` (fourth fix plan, group 32,
 *   this PC          C-PG-1): every live place outside this PC it sends to
 *                    (webhooks, destinations, model servers, web services,
 *                    extensions, memory bases, the speech server, apps using
 *                    Iron Jarvis), by host only, how each is asked, and a
 *                    link to the page that changes it. The words come from
 *                    the daemon (daemon/routes/access_summary.py)
 *
 * A fact that cannot be read says so; it never reads as "nothing".
 */

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { put } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { useRecordChanged } from "@/lib/recordChanged";
import {
  READS_LINE,
  permissionLevel,
  permissionToneText,
  readChatPermissionMode,
  readScope,
  readsLevelLine,
  type PermissionMode,
  type ReadFacts,
} from "@/lib/permissionLevels";
import { noteReadFacts } from "@/lib/readFacts";
import type { SchemaSetting } from "@/components/settings/SettingRow";
import { ToolPermissionsDrawer, type ToolPermissionsFacts } from "@/components/settings/ToolPermissionsDrawer";

/** GET /settings/access (daemon/routes/access_summary.py). `chosen` (v1.356.0,
 *  G81) = the folders the user listed in "Folders Jarvis may read", as typed;
 *  `install` = the installation's own limit is on. An older daemon sends
 *  neither. */
export interface AccessFacts {
  reads?: ReadFacts;
  writes?: { chat_files_dir?: string };
  /** C-PG-1: where it sends outside this PC. An older Iron Jarvis sends none. */
  sends?: SendFacts;
  /** Per-tool permission map, defaults, and overrides for the Permissions Hub. */
  tool_permissions?: ToolPermissionsFacts;
}

/** One live place outside this PC (daemon/routes/access_summary.py `_row`).
 *  `where` is a host or a service's name, never a full address. */
export interface SendPlace {
  kind: string;
  kind_label?: string;
  name?: string;
  where?: string;
  ask?: string;
  asked?: string;
  href?: string;
}

/** `places` = the live places; `unread` = the kinds that could not be read. */
export interface SendFacts {
  places?: SendPlace[];
  unread?: string[];
}

/** The plural words for a kind that could not be read. */
const UNREAD_WORDS: Record<string, string> = {
  webhook: "webhooks",
  destination: "destinations",
  model_server: "model servers",
  web_service: "web services",
  extension: "extensions",
  memory_base: "memory bases",
  speech_server: "the speech-to-text server",
  backup_copy: "the backup copy folder",
  app: "apps using Iron Jarvis",
};

/** What the row never lists: the AI services that answer chats. */
export const SENDS_MODELS_LINE = "The AI services that answer your chats are under Models.";
export const SENDS_NONE = "None set up.";
export const SENDS_UNREADABLE = "Couldn’t read where it sends.";
export const SENDS_TOO_OLD = "Not available on this version.";

/** "Couldn't read: webhooks, extensions." — a kind that could not be read is
 *  said, never shown as nothing. "" when every kind was read. */
export function unreadSentence(sends: SendFacts | undefined): string {
  const kinds = (sends?.unread ?? []).filter((k) => typeof k === "string" && k);
  if (kinds.length === 0) return "";
  return `Couldn’t read: ${kinds.map((k) => UNREAD_WORDS[k] ?? k.replace(/_/g, " ")).join(", ")}.`;
}

/** The settings row that changes what Jarvis may read (SettingRow's id). */
export const READ_FOLDERS_ROW = "setting-readable_folders";

/** The fields of a GET /connectors row this block reads. */
interface ConnectorRow {
  id: string;
  name?: string;
  category?: string;
  connected?: boolean;
  status?: string;
}

/** The protected folders, in words (fs_policy's protected roots: the key
 *  folders, the undo journal and the database). */
export const NEVER_READ_LINE = "The folders that hold its keys and its own records are never read.";

/** "Reading files": what fs_policy enforces, in words. `facts` null = the
 *  route could not be read (an older daemon): the desktop default, said with
 *  its one exception. */
export function readsSentence(facts: AccessFacts | null): string {
  // v1.360.0: one decision (lib/permissionLevels readScope) for this row AND
  // the reading sentence every approval level carries.
  const scope = readScope(facts?.reads);
  switch (scope.kind) {
    case "unknown":
      return `${READS_LINE}, at every approval level, unless this install limits it to chosen folders. ${NEVER_READ_LINE}`;
    case "chosen": {
      // v1.356.0 (G81): the user's own folders, named as they typed them.
      const where = scope.install ? " (where this install allows)" : "";
      return `Reads files only in the folders you chose${where}, without asking: ${scope.folders.join(", ")}, and in its own working folders. ${NEVER_READ_LINE}`;
    }
    case "nothing":
      return "This install limits reading to a list of folders, and none of them could be found, so it reads no files.";
    case "install":
      return `Reads files only in the folders this install allows, without asking: ${scope.folders.join(", ")}. ${NEVER_READ_LINE}`;
    default:
      return `${READS_LINE}, at every approval level. ${NEVER_READ_LINE}`;
  }
}

/** "Saving files": the file tools' confinement, and where a chat outside a
 *  project keeps its folder when the daemon says. */
export function writesSentence(facts: AccessFacts | null): string {
  const dir = (facts?.writes?.chat_files_dir ?? "").trim();
  const where = dir ? ` A chat outside a project keeps its folder in ${dir}.` : "";
  return (
    "Saves and changes files only in the folder it was given to work in: the chat's own folder or the project's folder." +
    where +
    " A command it runs is not held to those folders, which is why it asks before running one unless the level is Don't ask."
  );
}

/** The connected apps, by name (the Memory sources are not apps). A saved
 *  connection that does not work is named as such; one the user switched off
 *  (v1.356.0, G78) says "off", never "not working". */
export function connectedApps(rows: ConnectorRow[] | null | undefined): string[] {
  return (rows ?? [])
    .filter((r) => r && r.connected === true && r.category !== "Memory")
    .map((r) => {
      const name = (r.name || r.id || "").trim();
      if (r.status === "off") return `${name} (off)`;
      return r.status === "connected" ? name : `${name} (not working)`;
    })
    .filter(Boolean);
}

function optionLabel(def: SchemaSetting | undefined, value: unknown): string | null {
  const hit = def?.options?.find((o) => o.value === value);
  return hit ? hit.label : null;
}

function Row({ label, children, testId }: { label: string; children: ReactNode; testId: string }) {
  return (
    <div data-testid={testId} className="grid grid-cols-[minmax(0,1fr)] gap-1 px-3 py-3 sm:grid-cols-[10rem_minmax(0,1fr)] sm:gap-6">
      <dt className="text-[13px] font-medium text-zinc-100">{label}</dt>
      <dd className="min-w-0 text-[12px] leading-relaxed text-zinc-400">{children}</dd>
    </div>
  );
}

function Go({ onPress, children }: { onPress?: () => void; children: ReactNode }) {
  if (!onPress) return null;
  return (
    <button
      type="button"
      onClick={onPress}
      className="ml-1 rounded text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
    >
      {children}
    </button>
  );
}

/** "Sending outside this PC" (C-PG-1): each live place, how it is asked, and
 *  a link to its page. `facts` undefined = still reading; null = the route
 *  could not be read; no `sends` = an older Iron Jarvis. */
function SendsList({ facts }: { facts: AccessFacts | null | undefined }) {
  if (facts === undefined) return <>Checking…</>;
  if (facts === null) return <>{SENDS_UNREADABLE}</>;
  const sends = facts.sends;
  if (!sends || typeof sends !== "object") return <>{SENDS_TOO_OLD}</>;
  const places = (Array.isArray(sends.places) ? sends.places : []).filter((p) => p && typeof p === "object");
  const unread = unreadSentence(sends);
  return (
    <>
      {places.length === 0 ? (
        !unread && `${SENDS_NONE} `
      ) : (
        <ul className="mb-1 space-y-1.5" data-testid="access-sends-list">
          {places.map((p, i) => {
            const label = p.kind_label || p.kind;
            const name = (p.name ?? "").trim();
            const where = (p.where ?? "").trim();
            return (
              <li key={`${p.kind}-${name}-${i}`} data-testid={`access-send-${p.kind}`}>
                <span className="text-zinc-200">
                  {label}
                  {name ? ` ${name}` : ""}
                </span>
                {where && where !== name ? ` (${where})` : ""}
                {p.asked ? `. ${p.asked}` : "."}
                {p.href && (
                  <Link
                    href={p.href}
                    aria-label={`Change ${label}${name ? ` ${name}` : ""}`}
                    className="ml-1 rounded text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                  >
                    Change
                  </Link>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {unread && <span data-testid="access-sends-unread">{unread} </span>}
      {SENDS_MODELS_LINE}
    </>
  );
}

export function AccessSummary({
  values,
  defs,
  onGo,
  onRefresh,
  refreshKey = 0,
}: {
  /** The SAVED settings values (what is in force), as SettingsHome read them. */
  values: Record<string, unknown>;
  /** The schema rows, for the settings' own labels and option words. */
  defs: SchemaSetting[];
  /** Open a settings group (and one of its sections). */
  onGo?: (group: string, sub?: string) => void;
  /** Refresh parent settings state after an inline edit. */
  onRefresh?: () => void | Promise<void>;
  /** Incremented on ledger Undo or external setting refresh. */
  refreshKey?: number;
}) {
  const headingId = useId();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [sandboxOpen, setSandboxOpen] = useState(false);
  const [sandboxBusy, setSandboxBusy] = useState("");
  const sandboxBusyRef = useRef(false);
  const [sandboxError, setSandboxError] = useState("");
  const [sandboxLocal, setSandboxLocal] = useState<Record<string, unknown>>({});
  const [accessTick, setAccessTick] = useState(0);

  // Clear optimistic sandbox overrides whenever saved values refresh (e.g. Undo / chat).
  useEffect(() => {
    setSandboxLocal({});
  }, [values]);

  useRecordChanged("setting", () => {
    setAccessTick((t) => t + 1);
  });

  // v1.356.0 review (G81): re-read what the gate enforces when the SAVED
  // folders change — a Save on the row below must not leave this block
  // saying "reads anywhere" above a limit that is already in force.
  const readKey = JSON.stringify(values.readable_folders ?? null);
  const access = useApi<AccessFacts>("/settings/access", [readKey, accessTick, refreshKey]);
  const connectors = useApi<{ connectors?: ConnectorRow[] }>("/connectors");
  const grants = useApi<{ grants?: unknown[] }>("/grants");

  const def = (key: string) => defs.find((d) => d.key === key);
  const sandboxDefs = defs.filter((d) => d.key.startsWith("sandbox."));

  async function saveSandbox(key: string, nextVal: unknown) {
    if (sandboxBusyRef.current || sandboxBusy) return;
    sandboxBusyRef.current = true;
    setSandboxBusy(key);
    setSandboxError("");
    try {
      await put("/settings/values", { values: { [key]: nextVal } });
      setSandboxLocal((m) => ({ ...m, [key]: nextVal }));
      if (onRefresh) {
        await onRefresh();
        setSandboxLocal((m) => {
          const rest = { ...m };
          delete rest[key];
          return rest;
        });
      }
    } catch (e) {
      setSandboxError((e as { message?: string })?.message || "Couldn't update that limit.");
    } finally {
      sandboxBusyRef.current = false;
      setSandboxBusy("");
    }
  }

  // Reading / saving: the route's facts; any failure reads as "unknown".
  const facts = access.data ?? (access.error ? null : undefined);
  // v1.360.0: the chat's chip says the same reading sentence; hand it what
  // this block just read (it re-reads when the folders setting is saved).
  useEffect(() => {
    if (access.data) noteReadFacts(access.data.reads);
  }, [access.data]);

  // Apps.
  const apps = connectedApps(connectors.data?.connectors);
  const autoApps = values.mcp_auto_approve === true;
  const autoLabel = def("mcp_auto_approve")?.label ?? "Run app tools without asking";

  // Browser and agent browser, in the schema's own words.
  const browserDef = def("browser_access");
  const browserValue = values.browser_access;
  const browserWords = optionLabel(browserDef, browserValue);
  const agentDef = def("agent_browser_enabled");
  const agentOn = values.agent_browser_enabled;

  // The level new chats start in, on this window. v1.360.0: its reading
  // sentence follows the facts the Reading files row shows.
  const mode: PermissionMode = readChatPermissionMode();
  const level = permissionLevel(mode, readsLevelLine(facts?.reads));

  // Standing grants.
  const grantCount = grants.data?.grants?.length ?? null;

  return (
    <section
      aria-labelledby={headingId}
      data-testid="access-summary"
      className="rounded-2xl border border-white/[0.06] bg-white/[0.015]"
    >
      <h3 id={headingId} className="px-3 pt-3 text-[12px] font-semibold uppercase tracking-wide text-zinc-500">
        What Jarvis can reach
      </h3>
      <dl className="divide-y divide-white/[0.04]">
        <Row label="Reading files" testId="access-reads">
          {facts === undefined ? "Checking…" : readsSentence(facts)}
          {/* v1.356.0 (G81): the row that changes it, right below. */}
          {facts && def("readable_folders") && (
            <Go onPress={onGo ? () => onGo("permissions", READ_FOLDERS_ROW) : undefined}>
              {(facts.reads?.chosen ?? []).some((f) => typeof f === "string" && f.trim())
                ? "Change folders"
                : "Choose folders"}
            </Go>
          )}
        </Row>
        <Row label="Saving files" testId="access-writes">
          {facts === undefined ? "Checking…" : writesSentence(facts)}
        </Row>
        <Row label="Connected apps" testId="access-apps">
          {connectors.data ? (
            <>
              {apps.length > 0 ? `${apps.join(", ")}.` : "None yet."}
              {apps.length > 0 && autoApps && ` Their tools run without asking (${autoLabel} is on).`}
            </>
          ) : connectors.error ? (
            "Couldn’t read the list of apps."
          ) : (
            "Checking…"
          )}
          <Go onPress={onGo ? () => onGo("connections", "connections-apps") : undefined}>Manage apps</Go>
        </Row>
        <Row label="Sending outside this PC" testId="access-sends">
          <SendsList facts={facts} />
        </Row>
        {browserWords && (
          <Row label={browserDef?.label ?? "Your browser"} testId="access-browser">
            {browserValue === "off"
              ? `${browserWords}. Jarvis can't see or use your own browser.`
              : browserValue === "read_only"
                ? `${browserWords}: it can read the pages open in your own browser.`
                : `${browserWords}: it can read and act in your own browser.`}
            <Go onPress={onGo ? () => onGo("connections", "connections-browser") : undefined}>Change</Go>
          </Row>
        )}
        {typeof agentOn === "boolean" && (
          <Row label={agentDef?.label ?? "Agent browser"} testId="access-agent-browser">
            {agentOn
              ? `On. ${agentDef?.help ?? "Agents can drive their own separate browser."}`
              : "Off. Agents can't drive a browser of their own."}
          </Row>
        )}
        <Row label="Approval level" testId="access-level">
          <span className={`font-medium ${permissionToneText(level.tone) || "text-zinc-200"}`} data-mode={mode}>
            {level.label}
          </span>
          {". "}New chats in this window start here; each chat can change it from the composer. {level.description}.
        </Row>
        <Row label="Standing grants" testId="access-grants">
          {grantCount != null ? (
            grantCount === 0 ? (
              "None. Every ask follows the approval level."
            ) : (
              `${grantCount} approval${grantCount === 1 ? "" : "s"} you gave stay${grantCount === 1 ? "s" : ""} in place and skip${grantCount === 1 ? "s" : ""} the ask for exactly that action.`
            )
          ) : grants.error ? (
            grants.error.status === 503 ? "Not available on this version." : "Couldn’t read them."
          ) : (
            "Checking…"
          )}
          {grantCount != null && grantCount > 0 && (
            <Go onPress={onGo ? () => onGo("permissions", "permissions-grants") : undefined}>Review</Go>
          )}
        </Row>
        {facts?.tool_permissions && (
          <Row label="Per-tool rules" testId="access-tool-overrides">
            {facts.tool_permissions.overrides.length > 0
              ? `${facts.tool_permissions.overrides.length} customized rule${facts.tool_permissions.overrides.length === 1 ? "" : "s"} out of ${facts.tool_permissions.total} tools.`
              : `All ${facts.tool_permissions.total} tools at defaults.`}
            <button
              type="button"
              data-testid="access-tool-rules-btn"
              onClick={() => setDrawerOpen((o) => !o)}
              className="ml-1.5 rounded text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
            >
              {drawerOpen ? "Hide tool rules" : "Review tool rules"}
            </button>
            {drawerOpen && (
              <ToolPermissionsDrawer
                facts={facts.tool_permissions}
                onClose={() => setDrawerOpen(false)}
                onSaved={() => {
                  setAccessTick((t) => t + 1);
                  onRefresh?.();
                }}
              />
            )}
          </Row>
        )}
        {sandboxDefs.length > 0 && (
          <Row label="Command limits" testId="access-sandbox">
            {(() => {
              const changedCount = sandboxDefs.filter((sd) => {
                const cur = sd.key in sandboxLocal ? sandboxLocal[sd.key] : values[sd.key];
                return cur !== undefined && sd.default !== undefined && cur !== sd.default;
              }).length;
              return changedCount > 0
                ? `${changedCount} of ${sandboxDefs.length} command limit${changedCount === 1 ? "" : "s"} customized.`
                : `All ${sandboxDefs.length} command limits at defaults.`;
            })()}
            <button
              type="button"
              data-testid="access-sandbox-toggle"
              onClick={() => setSandboxOpen((o) => !o)}
              className="ml-1.5 rounded text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
            >
              {sandboxOpen ? "Hide limits" : "Edit limits"}
            </button>
            {sandboxOpen && (
              <div className="mt-2 space-y-2 rounded-xl border border-white/[0.08] bg-white/[0.02] p-3" data-testid="access-sandbox-panel">
                {sandboxError && <p role="alert" className="text-[11.5px] text-tone-danger">{sandboxError}</p>}
                {sandboxDefs.map((sd) => {
                  const cur = sd.key in sandboxLocal ? sandboxLocal[sd.key] : values[sd.key];
                  return (
                    <div
                      key={sd.key}
                      data-testid={`access-sandbox-${sd.key}`}
                      className="flex flex-wrap items-center justify-between gap-2"
                    >
                      <span className="text-[12px] text-zinc-200">{sd.label}</span>
                      <select
                        aria-label={sd.label}
                        value={cur === null || cur === undefined ? "" : String(cur)}
                        disabled={sandboxBusy === sd.key}
                        onChange={(e) => void saveSandbox(sd.key, e.target.value)}
                        className="field w-52 py-1 text-[12px]"
                      >
                        {(sd.options ?? []).map((opt) => (
                          <option key={String(opt.value)} value={String(opt.value)} className="bg-ink-900">
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  );
                })}
              </div>
            )}
          </Row>
        )}
        {(facts?.tool_permissions || sandboxDefs.length > 0) && (
          <Row label="Connected surfaces" testId="access-hub-links">
            <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <Link
                href="/plugins"
                data-testid="access-link-extensions"
                className="rounded text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
              >
                Connected apps &amp; extensions
              </Link>
              {onGo && (
                <>
                  <button
                    type="button"
                    onClick={() => onGo("permissions", "permissions-tools")}
                    className="rounded text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                  >
                    Tools &amp; extensions
                  </button>
                  <button
                    type="button"
                    onClick={() => onGo("permissions", "permissions-grants")}
                    className="rounded text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                  >
                    Standing grants
                  </button>
                  <button
                    type="button"
                    onClick={() => onGo("connections", "connections-browser")}
                    className="rounded text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                  >
                    Browser boundaries
                  </button>
                </>
              )}
            </span>
          </Row>
        )}
      </dl>
    </section>
  );
}

export default AccessSummary;
