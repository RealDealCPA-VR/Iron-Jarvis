"use client";

/**
 * The Plug-ins page's list (plug-in plan P1a, docs/PACKS-PLAN-2026-12-19.md): the left
 * pane's fourth row. Everything the user added from OUTSIDE Iron Jarvis, one
 * row each — extensions, web services, memory bases, programs on this PC —
 * from ONE read (`GET /plugins`, daemon/routes/plugins.py over
 * kits/inventory.collect). The skills from another tool's folder are one
 * quiet line with a link to Skills, never a row each. What the user made here
 * (agents, workflows, custom tools, their own skills) is not listed.
 *
 * IT DECIDES NOTHING. A row's switch is the switch its kind ALREADY has, and
 * presses that kind's own door: an extension's `PATCH /mcp/servers/{name}`
 * (the Tools page's switch, with its words) and a web service's `POST
 * /integrations/{id}/enable` (the Connections page's). A memory base (always
 * searched) and a program (No, Read only, Read and act) have no on/off door,
 * so their rows say how they are in words and link to the page where they
 * are managed: never a control that does nothing. Whatever a door refuses
 * (a locked extension's, for one) is said in its own words.
 *
 * A store that could not be read is said so by name and never shown as
 * empty; the empty state shows only when every store was read and nothing
 * was added. Reads once when shown and after each press, a refused press
 * too (the door may have applied it). A press's note shows only once the
 * list after it was read; a re-read that fails says so, with Try again,
 * instead of a note over switches that may be out of date. Never on a clock.
 *
 * A PRESS NEVER MOVES A ROW. The note after a press and the failed-re-read
 * line are drawn BELOW the list (after the "more" line, before the skills
 * line), so switching several things off in a row lands each press on the
 * switch that was there; a line above the list pushed every row down by one
 * or two lines after the first press. A note out of the window is brought
 * into view only as far as needed (`scrollIntoView({ block: "nearest" })`:
 * a visible one moves nothing). The could-not-be-read sentences stay above
 * the list: they are there from the first paint, never added by a press.
 *
 * A program's row says its answer in the Programs page's own words
 * (`accessWords`); a program's path (its `id`, what its door takes) is never
 * written into the page.
 */

import dynamic from "next/dynamic";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Download,
  FolderKanban,
  Lock,
  Monitor,
  Plug,
  Plus,
  RefreshCw,
  RotateCcw,
  Shield,
  Trash2,
  Undo2,
  X,
} from "lucide-react";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { Modal } from "@/components/Modal";
const FilePickerModal = dynamic(
  () => import("@/components/FilePickerModal").then((m) => ({ default: m.FilePickerModal })),
  { ssr: false },
);
const SourcesDoor = dynamic(
  () => import("@/components/tools/AddPack").then((m) => ({ default: m.SourcesDoor })),
  { ssr: false },
);
import { Empty, SkeletonRows } from "@/components/ui";
import { PackSwitch } from "@/components/tools/PackSwitch";
import { PopularPlugins, type PopularPluginItem } from "@/components/plugins/PopularPlugins";
import { PluginAddBox } from "@/components/plugins/PluginAddBox";
import { PluginsExtras } from "@/components/plugins/PluginsExtras";
import type { PluginScreenInfo } from "@/components/plugins/PluginScreenFrame";
const PluginScreenFrame = dynamic(
  () => import("@/components/plugins/PluginScreenFrame").then((m) => ({ default: m.PluginScreenFrame })),
  { ssr: false },
);
import { ApiError, get, patch, post } from "@/lib/api";
import { safeInternalHref } from "@/lib/safeExternalUrl";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { notifyCustomToolsReloaded } from "@/lib/v1806Client";
import { packSwitchLabel, packSwitchTitle, switchedNote, type SwitchAnswer } from "@/lib/extensionWords";
import { accessWords } from "@/lib/programWords";
import {
  CHECK_UPDATES_BUTTON,
  EMPTY_BODY,
  EMPTY_TITLE,
  EXPORT_BUNDLE_BUTTON,
  EXTENSION_PAGE,
  KIND_WORDS,
  LOAD_THING,
  MEMORY_BASE_STATE,
  MORE_WORDS,
  OPEN_SCREEN_BUTTON,
  PLACE_WORDS,
  PLUGIN_KINDS,
  PLUGINS_PATH,
  REACH_LABELS,
  REFRESH_THING,
  REMOVE_BUTTON,
  ROLLBACK_BUTTON,
  SCOPE_ALL_PROJECTS,
  SCOPE_MEMORY_GLOBAL,
  SCOPE_PROGRAM_GLOBAL,
  SCOPE_PROJECT_LABEL,
  SKILLS_LINK,
  UNDO_REMOVE_BUTTON,
  originWords,
  placeLinkName,
  skillsLine,
  unreadableWords,
  webServiceSwitchTitle,
  webServiceSwitchedWords,
  type PluginKind,
} from "@/lib/pluginWords";

/** One row of the read. */
export interface PluginRow {
  kind: PluginKind;
  id: string;
  name: string;
  origin: string;
  on: boolean;
  global_on?: boolean;
  scoped?: boolean;
  /** A program's answer ("off" | "read" | "act"); null for every other kind. */
  access?: string | null;
  /** True only where the kind already has an on/off door. */
  switch: boolean;
  /** The page where it is managed. */
  place: string;
  reach?: string | null;
  reach_hosts?: string[];
  /** Optional MCP extension runtime status/reason surfaced inline on /plugins (P1-13). */
  state?: string | null;
  reason?: string | null;
  last_error?: string | null;
  needs_sign_in?: boolean;
}

export interface InstalledKitRow {
  id: string;
  name: string;
  version: string;
  description: string;
  enabled: boolean;
  units: { kind: string; name: string; path: string }[];
  reach: string;
  reach_hosts?: string[];
  has_previous_version?: boolean;
  can_check_updates?: boolean;
}

interface ReachModalState {
  kind: "kit" | "extension" | "web_service";
  id: string;
  name: string;
  currentLevel: string;
  level: "sealed" | "may_reach" | "this_pc";
  hostsInput: string;
  needsApproval: boolean;
  reason: string;
}

interface UpdateCheckState {
  kitId: string;
  has_update: boolean;
  available_version: string;
  changed_count: number;
  notice: string;
}

export interface PluginNoticeRow {
  kind: string;
  id: string;
  message: string;
  created_at: string;
}

export interface PluginSuggestionRow {
  id: string;
  catalog_id: string;
  name: string;
  maker?: string;
  blurb?: string;
  topic?: string;
}

/** `GET /plugins`. */
export interface PluginsRead {
  plugins: PluginRow[];
  kinds: { kind: string; more: boolean }[];
  skills_elsewhere: number;
  skills_place: string;
  unreadable: { kind: string; reason: string }[];
  popular?: PopularPluginItem[];
  projects?: { id: string; name: string }[];
  project?: string;
  kits?: InstalledKitRow[];
  screens?: PluginScreenInfo[];
  notices?: PluginNoticeRow[];
  suggestions?: PluginSuggestionRow[];
}

const rowKey = (r: PluginRow) => `${r.kind}:${r.id}`;

export function PluginsList() {
  const epoch = useDaemonEpoch();
  const [data, setData] = useState<PluginsRead | null>(null);
  const [error, setError] = useState<FailureLike | null>(null);
  /** Selected project id for per-project switches ("" = Everywhere). */
  const [project, setProject] = useState<string>("");
  /** The rows whose press is still on its way: a press on another row never
   *  frees one of these. */
  const [busy, setBusy] = useState<ReadonlySet<string>>(() => new Set());
  const busyKeysRef = useRef<Set<string>>(new Set());
  /** C7-D13: per-kit action lock so double-clicks cannot fire duplicate mutations. */
  const [kitBusy, setKitBusy] = useState<ReadonlySet<string>>(() => new Set());
  const kitBusyRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);
  const dataRef = useRef<PluginsRead | null>(data);
  dataRef.current = data;
  const errorRef = useRef<FailureLike | null>(error);
  errorRef.current = error;
  const [note, setNote] = useState<{ text: string; warn: boolean } | null>(null);
  const [undoBanner, setUndoBanner] = useState<{ undoId: string; name: string } | null>(null);
  const [undoBusy, setUndoBusy] = useState(false);
  const undoBusyRef = useRef(false);
  const dismissBusyRef = useRef<Set<string>>(new Set());
  const [openScreen, setOpenScreen] = useState<PluginScreenInfo | null>(null);
  const [reachModal, setReachModal] = useState<ReachModalState | null>(null);
  const reachModalRef = useRef<ReachModalState | null>(reachModal);
  reachModalRef.current = reachModal;
  const [reachBusy, setReachBusy] = useState(false);
  const reachBusyRef = useRef(false);
  const [reachErr, setReachErr] = useState<string | null>(null);
  const [updateChecks, setUpdateChecks] = useState<Record<string, UpdateCheckState>>({});
  const [exportOpen, setExportOpen] = useState(false);
  const [exportName, setExportName] = useState("");
  const [exportDesc, setExportDesc] = useState("");
  const [exportDir, setExportDir] = useState("");
  const [exportSkills, setExportSkills] = useState("");
  const [exportWorkflows, setExportWorkflows] = useState("");
  const [exportExtensions, setExportExtensions] = useState("");
  const [exportBusy, setExportBusy] = useState(false);
  const exportBusyRef = useRef(false);
  const [exportErr, setExportErr] = useState<string | null>(null);
  const [openCatalogId, setOpenCatalogId] = useState<string | null>(null);
  const [prefillTarget, setPrefillTarget] = useState<string>("");
  const [autoInspectSeq, setAutoInspectSeq] = useState(0);
  const [exportPickerOpen, setExportPickerOpen] = useState(false);
  const [retryingExt, setRetryingExt] = useState<ReadonlySet<string>>(() => new Set());
  const retryingExtRef = useRef<Set<string>>(new Set());
  const [importOpen, setImportOpen] = useState(false);
  /** The lines a press adds, under the list. */
  const saidRef = useRef<HTMLDivElement | null>(null);
  /** Monotonic load sequence so slow responses from an older project scope never overwrite a newer one. */
  const loadSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadSeqRef.current += 1;
      busyKeysRef.current.clear();
      retryingExtRef.current.clear();
      dismissBusyRef.current.clear();
      reachBusyRef.current = false;
      undoBusyRef.current = false;
      exportBusyRef.current = false;
    };
  }, []);

  // A press's line out of the window comes into view as far as needed; one
  // already visible moves nothing (and a row never moves: it is under them).
  useEffect(() => {
    const el = saidRef.current;
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "nearest" });
  }, [note, error]);

  /** True when the list was read. */
  const load = useCallback(async (proj?: string): Promise<boolean> => {
    const seq = ++loadSeqRef.current;
    const targetProject = proj !== undefined ? proj : project;
    const url = targetProject
      ? `${PLUGINS_PATH}?project=${encodeURIComponent(targetProject)}`
      : PLUGINS_PATH;
    try {
      const got = await get<PluginsRead>(url);
      if (!mountedRef.current || seq !== loadSeqRef.current) return false;
      setData(got);
      setError(null);
      return true;
    } catch (err) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return false;
      setError(failureOf(err));
      return false;
    }
  }, [project]);

  useEffect(() => {
    void load();
  }, [load]);

  // C7-D13: auto-recover when the daemon comes back or token updates.
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (errorRef.current || !dataRef.current) {
      void load();
    }
  }, [epoch, load]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      if (errorRef.current || !dataRef.current) {
        void load();
      }
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, [load]);

  async function runKitAction(kitId: string, action: () => Promise<void>) {
    if (kitBusyRef.current.has(kitId)) return;
    kitBusyRef.current.add(kitId);
    setKitBusy(new Set(kitBusyRef.current));
    try {
      await action();
    } finally {
      kitBusyRef.current.delete(kitId);
      if (mountedRef.current) setKitBusy(new Set(kitBusyRef.current));
    }
  }

  /** The kind's OWN door (or per-project scope when a project is selected). */
  async function flip(row: PluginRow, next: boolean) {
    const key = rowKey(row);
    if (busyKeysRef.current.has(key)) return;
    busyKeysRef.current.add(key);
    setBusy(new Set(busyKeysRef.current));
    setNote(null);
    let said: { text: string; warn: boolean } | null = null;
    try {
      if (project) {
        await patch("/plugins/scope", {
          kind: row.kind,
          id: row.id,
          scope: project,
          enabled: next,
        });
        said = {
          text: `"${row.name}" is ${next ? "on" : "off"} for this project.`,
          warn: false,
        };
      } else if (row.kind === "extension") {
        const res = await patch<SwitchAnswer>(`/mcp/servers/${encodeURIComponent(row.id)}`, { enabled: next });
        said = switchedNote(row.name, next, res, EXTENSION_PAGE);
      } else if (row.kind === "web_service") {
        await post(`/integrations/${encodeURIComponent(row.id)}/enable`, { enabled: next });
        said = { text: webServiceSwitchedWords(row.name, next), warn: false };
      }
    } catch (err) {
      // A refusal is said in the door's own words; the list is still read
      // again below (the door may have applied it).
      if (mountedRef.current) {
        setNote({ text: err instanceof ApiError ? err.message : String(err), warn: true });
      }
    }
    try {
      // Only a list read after the press may carry its note: a failed
      // re-read is said by the refresh line instead.
      if (mountedRef.current && (await load()) && mountedRef.current && said) setNote(said);
    } finally {
      busyKeysRef.current.delete(key);
      if (mountedRef.current) setBusy(new Set(busyKeysRef.current));
    }
  }

  async function removeInstalledKit(kit: InstalledKitRow) {
    await runKitAction(kit.id, async () => {
      setNote(null);
      try {
        const res = await post<{ undo_id?: string }>(`/plugins/${encodeURIComponent(kit.id)}/remove`, {});
        if (!mountedRef.current) return;
        if (res?.undo_id) {
          setUndoBanner({ undoId: res.undo_id, name: kit.name });
        }
        notifyCustomToolsReloaded();
        await load();
      } catch (err) {
        if (mountedRef.current) {
          setNote({ text: err instanceof ApiError ? err.message : "Could not remove plug-in.", warn: true });
        }
      }
    });
  }

  async function undoRemovedKit() {
    const banner = undoBanner;
    if (!banner || undoBusyRef.current) return;
    undoBusyRef.current = true;
    setUndoBusy(true);
    try {
      await post(`/plugins/undo/${encodeURIComponent(banner.undoId)}`, {});
      if (!mountedRef.current) return;
      setUndoBanner(null);
      notifyCustomToolsReloaded();
      await load();
      if (!mountedRef.current) return;
      setNote({ text: `Put "${banner.name}" back.`, warn: false });
    } catch (err) {
      if (mountedRef.current) {
        setNote({ text: err instanceof ApiError ? err.message : "Could not undo removal.", warn: true });
      }
    } finally {
      undoBusyRef.current = false;
      if (mountedRef.current) setUndoBusy(false);
    }
  }

  async function rollbackInstalledKit(kit: InstalledKitRow) {
    await runKitAction(kit.id, async () => {
      try {
        const res = await post<{ version?: string }>(`/plugins/${encodeURIComponent(kit.id)}/rollback`, {});
        if (!mountedRef.current) return;
        notifyCustomToolsReloaded();
        await load();
        if (!mountedRef.current) return;
        setNote({ text: `Put "${kit.name}" back to version ${res?.version || "before"}.`, warn: false });
      } catch (err) {
        if (mountedRef.current) {
          setNote({ text: err instanceof ApiError ? err.message : "Could not restore previous version.", warn: true });
        }
      }
    });
  }

  async function dismissNotice(n: PluginNoticeRow) {
    const key = `notice:${n.kind}:${n.id}`;
    if (dismissBusyRef.current.has(key)) return;
    dismissBusyRef.current.add(key);
    setNote(null);
    try {
      await post("/plugins/notices/dismiss", { kind: n.kind, id: n.id });
      if (!mountedRef.current) return;
      await load();
    } catch (err) {
      if (mountedRef.current) {
        setNote({
          text: err instanceof ApiError ? err.message : "Could not dismiss notice.",
          warn: true,
        });
      }
    } finally {
      dismissBusyRef.current.delete(key);
    }
  }

  async function dismissSuggestion(s: PluginSuggestionRow) {
    const key = `suggestion:${s.id}`;
    if (dismissBusyRef.current.has(key)) return;
    dismissBusyRef.current.add(key);
    setNote(null);
    try {
      await post("/plugins/suggestions/dismiss", { id: s.id });
      if (!mountedRef.current) return;
      await load();
    } catch (err) {
      if (mountedRef.current) {
        setNote({
          text: err instanceof ApiError ? err.message : "Could not dismiss suggestion.",
          warn: true,
        });
      }
    } finally {
      dismissBusyRef.current.delete(key);
    }
  }

  async function resetRowScope(row: PluginRow) {
    if (!project) return;
    const key = rowKey(row);
    if (busyKeysRef.current.has(key)) return;
    busyKeysRef.current.add(key);
    setBusy(new Set(busyKeysRef.current));
    setNote(null);
    try {
      await patch("/plugins/scope", { kind: row.kind, id: row.id, scope: project, enabled: null });
      if (!mountedRef.current) return;
      if ((await load()) && mountedRef.current) {
        setNote({ text: `"${row.name}" now follows your global setting in this project.`, warn: false });
      }
    } catch (err) {
      if (mountedRef.current) {
        setNote({ text: err instanceof ApiError ? err.message : String(err), warn: true });
      }
    } finally {
      busyKeysRef.current.delete(key);
      if (mountedRef.current) setBusy(new Set(busyKeysRef.current));
    }
  }

  async function submitReachChange(
    kind: "kit" | "extension" | "web_service",
    id: string,
    name: string,
    currentLevel: string,
    nextLevel: "sealed" | "may_reach" | "this_pc",
    hosts: string[],
    approved: boolean,
  ) {
    if (reachBusyRef.current) return;
    reachBusyRef.current = true;
    setNote(null);
    setReachErr(null);
    setReachBusy(true);
    try {
      const res = await patch<{ needs_approval?: boolean; reason?: string; changed?: boolean }>(
        `/plugins/${encodeURIComponent(kind)}/${encodeURIComponent(id)}/reach`,
        {
          level: nextLevel,
          hosts: nextLevel === "may_reach" ? hosts : [],
          approved,
        },
      );
      if (!mountedRef.current) return;
      if (res?.needs_approval) {
        setReachModal({
          kind,
          id,
          name,
          currentLevel,
          level: nextLevel,
          hostsInput: hosts.join(", "),
          needsApproval: true,
          reason: res.reason || "Widening what this plug-in may reach requires your approval.",
        });
        return;
      }
      setReachModal(null);
      if ((await load()) && mountedRef.current) {
        setNote({ text: `"${name}" reach updated to ${REACH_LABELS[nextLevel] ?? nextLevel}.`, warn: false });
      }
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = err instanceof ApiError ? err.message : "Could not change reach.";
      if (reachModalRef.current) {
        setReachErr(msg);
      } else {
        setNote({ text: msg, warn: true });
      }
    } finally {
      reachBusyRef.current = false;
      if (mountedRef.current) setReachBusy(false);
    }
  }

  function requestReachChange(
    kind: "kit" | "extension" | "web_service",
    id: string,
    name: string,
    currentLevel: string,
    currentHosts: string[],
    rawLevel: string,
  ) {
    const level: "sealed" | "may_reach" | "this_pc" =
      rawLevel === "may_reach" || rawLevel === "this_pc" ? rawLevel : "sealed";
    if (level === "may_reach") {
      setReachErr(null);
      setReachModal({
        kind,
        id,
        name,
        currentLevel,
        level,
        hostsInput: currentHosts.join(", "),
        needsApproval: true,
        reason: "Name the exact hostnames this plug-in may reach (never wildcards).",
      });
      return;
    }
    void submitReachChange(kind, id, name, currentLevel, level, [], false);
  }

  async function checkKitUpdates(kit: InstalledKitRow) {
    await runKitAction(kit.id, async () => {
      setNote(null);
      try {
        const res = await post<{
          has_update?: boolean;
          available_version?: string;
          changed_count?: number;
          notice?: string;
        }>(`/plugins/${encodeURIComponent(kit.id)}/check-update`, {});
        if (!mountedRef.current) return;
        if (res?.has_update) {
          setUpdateChecks((prev) => ({
            ...prev,
            [kit.id]: {
              kitId: kit.id,
              has_update: true,
              available_version: res.available_version || kit.version,
              changed_count: Number(res.changed_count || 0),
              notice: res.notice || `Update available (${res.available_version || "newer"}).`,
            },
          }));
        } else {
          setUpdateChecks((prev) => {
            const next = { ...prev };
            delete next[kit.id];
            return next;
          });
          setNote({ text: `"${kit.name}" is already up to date.`, warn: false });
        }
      } catch (err) {
        if (mountedRef.current) {
          setNote({ text: err instanceof ApiError ? err.message : "Could not check for updates.", warn: true });
        }
      }
    });
  }

  async function applyKitUpdate(kit: InstalledKitRow) {
    await runKitAction(kit.id, async () => {
      setNote(null);
      try {
        const res = await post<{ version?: string }>(`/plugins/${encodeURIComponent(kit.id)}/update`, {
          approved: true,
        });
        if (!mountedRef.current) return;
        notifyCustomToolsReloaded();
        setUpdateChecks((prev) => {
          const next = { ...prev };
          delete next[kit.id];
          return next;
        });
        if ((await load()) && mountedRef.current) {
          setNote({ text: `Updated "${kit.name}" to version ${res?.version || "latest"}.`, warn: false });
        }
      } catch (err) {
        if (mountedRef.current) {
          setNote({ text: err instanceof ApiError ? err.message : "Could not apply update.", warn: true });
        }
      }
    });
  }

  async function muteKitUpdates(kit: InstalledKitRow) {
    await runKitAction(kit.id, async () => {
      try {
        await post(`/plugins/${encodeURIComponent(kit.id)}/mute-updates`, { muted: true });
        if (!mountedRef.current) return;
        setUpdateChecks((prev) => {
          const next = { ...prev };
          delete next[kit.id];
          return next;
        });
        setNote({ text: `Muted update notices for "${kit.name}".`, warn: false });
      } catch (err) {
        if (mountedRef.current) {
          setNote({ text: err instanceof ApiError ? err.message : "Could not save update preference.", warn: true });
        }
      }
    });
  }

  async function retryExtension(row: PluginRow) {
    if (retryingExtRef.current.has(row.id)) return;
    retryingExtRef.current.add(row.id);
    setRetryingExt(new Set(retryingExtRef.current));
    setNote(null);
    try {
      const res = await post<{ ok?: boolean; tools_loaded?: number; last_error?: string; reason?: string; fix?: string }>(
        `/mcp/servers/${encodeURIComponent(row.id)}/reload?detail=1`,
        {},
      );
      if (!mountedRef.current) return;
      if ((await load()) && mountedRef.current) {
        if (res && res.ok === false) {
          const detail = (res.reason || res.last_error || "").trim();
          const fix = (res.fix || "").trim();
          const base = detail
            ? `Could not reconnect "${row.name}": ${detail}`
            : `Could not reconnect "${row.name}".`;
          const text = fix && !base.includes(fix) ? `${base.replace(/\.?$/, ".")} ${fix}` : base;
          setNote({ text, warn: true });
        } else {
          setNote({ text: `Retried "${row.name}".`, warn: false });
        }
      }
    } catch (err) {
      if (mountedRef.current) {
        setNote({ text: err instanceof ApiError ? err.message : `Could not retry "${row.name}".`, warn: true });
      }
    } finally {
      retryingExtRef.current.delete(row.id);
      if (mountedRef.current) setRetryingExt(new Set(retryingExtRef.current));
    }
  }

  function toggleCsvChip(current: string, item: string, setter: (v: string) => void) {
    const parts = current
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const next = parts.includes(item) ? parts.filter((s) => s !== item) : [...parts, item];
    setter(next.join(", "));
  }

  async function submitExportBundle(e: React.FormEvent) {
    e.preventDefault();
    if (exportBusyRef.current || exportBusy) return;
    exportBusyRef.current = true;
    const splitCsv = (raw: string) =>
      raw
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
    setExportBusy(true);
    setExportErr(null);
    try {
      const res = await post<{
        folder?: string;
        units?: number;
        scrubbed?: { secrets?: number; clients?: number; paths?: number };
      }>("/plugins/export", {
        name: exportName.trim(),
        description: exportDesc.trim(),
        out_dir: exportDir.trim(),
        skills: splitCsv(exportSkills),
        workflows: splitCsv(exportWorkflows),
        extensions: splitCsv(exportExtensions),
      });
      if (!mountedRef.current) return;
      setExportOpen(false);
      setExportName("");
      setExportDesc("");
      setExportDir("");
      setExportSkills("");
      setExportWorkflows("");
      setExportExtensions("");
      const sc = res?.scrubbed;
      const scrubSummary = sc
        ? ` Scrubbed ${sc.secrets ?? 0} secret(s), ${sc.clients ?? 0} client name(s), and ${sc.paths ?? 0} path(s).`
        : "";
      setNote({
        text: `Exported ${res?.units ?? 0} item(s) to ${res?.folder || "your folder"}.${scrubSummary}`,
        warn: false,
      });
    } catch (err) {
      if (mountedRef.current) {
        setExportErr(err instanceof ApiError ? err.message : "Could not export bundle.");
      }
    } finally {
      exportBusyRef.current = false;
      if (mountedRef.current) setExportBusy(false);
    }
  }

  if (!data) {
    return error ? (
      <LoadFailedLine thing={LOAD_THING} error={error} onRetry={() => void load()} testId="plugins-load-failed" />
    ) : (
      <div data-testid="plugins-loading" aria-busy="true" aria-label="Loading plug-ins">
        <SkeletonRows rows={4} />
      </div>
    );
  }

  const unreadable = data.unreadable;
  const cut = new Set(data.kinds.filter((k) => k.more).map((k) => k.kind));
  const rows = [...data.plugins].sort((a, b) => PLUGIN_KINDS.indexOf(a.kind) - PLUGIN_KINDS.indexOf(b.kind));
  const nothing = rows.length === 0 && unreadable.length === 0;

  const projects = data.projects ?? [];
  const kits = data.kits ?? [];
  const screens = data.screens ?? [];
  const notices = data.notices ?? [];
  const suggestions = data.suggestions ?? [];

  return (
    <div className="space-y-5" data-testid="plugins-page">
      <div className="flex flex-wrap items-center justify-between gap-2" data-testid="plugins-actions">
        <div className="flex items-center gap-2">
          {projects.length > 0 && (
            <label className="inline-flex items-center gap-2 rounded-lg border border-white/[0.1] bg-white/[0.03] px-2.5 py-1 text-xs text-zinc-300">
              <FolderKanban size={13} className="text-zinc-400" aria-hidden />
              <span>{SCOPE_PROJECT_LABEL}</span>
              <select
                value={project}
                onChange={(e) => {
                  // setProject updates `load`'s dep and triggers the effect once —
                  // calling load(nextProj) here too issued a duplicate GET.
                  setProject(e.target.value);
                }}
                aria-label="Project scope"
                data-testid="plugins-project-select"
                className="bg-transparent text-zinc-100 focus:outline-none"
              >
                <option value="" className="bg-zinc-900 text-zinc-100">
                  {SCOPE_ALL_PROJECTS}
                </option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id} className="bg-zinc-900 text-zinc-100">
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            onClick={() => {
              setExportErr(null);
              setExportOpen(true);
            }}
            data-testid="plugins-export-open"
            className="btn-ghost btn-sm inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            <Download size={13} aria-hidden />
            {EXPORT_BUNDLE_BUTTON}
          </button>
          <Link
            href="/skills"
            data-testid="plugins-open-skills"
            className="btn-ghost btn-sm inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            Skills
          </Link>
          <Link
            href="/tools"
            data-testid="plugins-open-tools"
            className="btn-ghost btn-sm inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            Tools
          </Link>
          <Link
            href="/marketplace"
            data-testid="plugins-add"
            className="btn-accent btn-sm inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            <Plus size={14} aria-hidden />
            Add plug-in
          </Link>
        </div>
      </div>

      <PluginAddBox
        onAdded={() => void load()}
        onOpenCatalogApp={(cid) => setOpenCatalogId(cid)}
        prefillTarget={prefillTarget}
        autoInspectSeq={autoInspectSeq}
      />

      {notices.length > 0 && (
        <div className="space-y-2" data-testid="plugins-notices">
          {notices.map((n, idx) => (
            <div
              key={`${n.kind}:${n.id}:${idx}`}
              className="flex items-center justify-between gap-3 rounded-xl border border-amber-400/20 bg-amber-400/10 px-3.5 py-2.5 text-xs text-amber-200"
            >
              <span className="flex items-center gap-2">
                <AlertTriangle size={14} className="shrink-0" aria-hidden />
                <span>{n.message}</span>
              </span>
              <button
                type="button"
                onClick={() => void dismissNotice(n)}
                className="shrink-0 text-amber-300/80 hover:text-amber-100 hover:underline"
              >
                Dismiss
              </button>
            </div>
          ))}
        </div>
      )}

      {suggestions.length > 0 && (
        <div className="space-y-2" data-testid="plugins-suggestions">
          {suggestions.map((s) => {
            const inPopular = (data.popular ?? []).some((p) => p.id === s.catalog_id);
            return (
              <div
                key={s.id}
                className="flex items-center justify-between gap-3 rounded-xl border border-white/[0.1] bg-white/[0.03] px-3.5 py-2.5 text-xs text-zinc-300"
              >
                <span className="min-w-0 truncate">
                  <span className="font-medium text-zinc-100">{s.name}</span>
                  {s.blurb ? `: ${s.blurb}` : ""}
                </span>
                <div className="flex shrink-0 items-center gap-2.5">
                  <button
                    type="button"
                    onClick={() => {
                      if (inPopular) setOpenCatalogId(s.catalog_id);
                      else setPrefillTarget(s.name);
                    }}
                    data-testid={`plugin-suggestion-add-${s.id}`}
                    className="font-medium text-accent-soft hover:underline"
                  >
                    {inPopular ? "Connect" : "Inspect"}
                  </button>
                  <button
                    type="button"
                    onClick={() => void dismissSuggestion(s)}
                    data-testid={`plugin-suggestion-dismiss-${s.id}`}
                    className="text-zinc-400 hover:text-zinc-100 hover:underline"
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {undoBanner && (
        <div
          role="status"
          data-testid="plugins-undo-banner"
          className="flex items-center justify-between gap-3 rounded-xl border border-white/[0.12] bg-white/[0.04] px-3.5 py-2.5 text-xs text-zinc-200"
        >
          <span>Removed &ldquo;{undoBanner.name}&rdquo;.</span>
          <button
            type="button"
            disabled={undoBusy}
            onClick={() => void undoRemovedKit()}
            data-testid="plugins-undo-btn"
            className="inline-flex items-center gap-1 font-medium text-accent-soft hover:underline disabled:opacity-50"
          >
            <Undo2 size={13} aria-hidden />
            {UNDO_REMOVE_BUTTON}
          </button>
        </div>
      )}
      {unreadable.map((u) => (
        <p key={u.kind} className="text-sm text-amber-300/90" data-testid={`plugins-unreadable-${u.kind}`}>
          {unreadableWords(u.kind)}
        </p>
      ))}
      {nothing && data.skills_elsewhere === 0 ? (
        <Empty icon={<Plug size={22} />} title={EMPTY_TITLE}>
          {EMPTY_BODY}
        </Empty>
      ) : null}
      {nothing && data.skills_elsewhere > 0 ? (
        <p className="text-sm text-zinc-400" data-testid="plugins-empty-line">
          {EMPTY_TITLE}. {EMPTY_BODY}
        </p>
      ) : null}
      {rows.length > 0 && (
        <ul className="divide-y divide-white/5 rounded-lg border border-white/10" data-testid="plugins-list">
          {rows.map((r) => (
            <li
              key={rowKey(r)}
              className="flex flex-wrap items-center justify-between gap-4 px-4 py-3"
              data-testid={`plugin-row-${r.kind}`}
              data-plugin={r.kind === "program" ? r.name : r.id}
            >
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="truncate text-sm font-medium text-zinc-100">{r.name}</span>
                  {project && r.scoped && (
                    <span
                      data-testid={`plugin-scoped-badge-${r.id}`}
                      className="inline-flex items-center gap-1 rounded-md border border-white/[0.1] bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-zinc-300"
                    >
                      Overridden
                      <button
                        type="button"
                        onClick={() => void resetRowScope(r)}
                        disabled={busy.has(rowKey(r))}
                        data-testid={`plugin-scope-reset-${r.id}`}
                        className="ml-1 text-accent-soft hover:underline"
                      >
                        Reset
                      </button>
                    </span>
                  )}
                </div>
                <div className="text-xs text-zinc-500">
                  {KIND_WORDS[r.kind]} · {originWords(r.origin)}
                </div>
                {r.kind === "extension" && (() => {
                  const st = (r.state || "").trim().toLowerCase();
                  const reasonText = (r.reason || r.last_error || "").trim();
                  const needsAuth =
                    r.needs_sign_in === true || st === "needs_auth" || st === "needs_sign_in" || st === "auth";
                  const hasIssue =
                    needsAuth ||
                    st === "failed" ||
                    st === "failing" ||
                    st === "error" ||
                    st === "degraded" ||
                    st === "offline" ||
                    st === "disconnected" ||
                    Boolean(reasonText);
                  if (!hasIssue) return null;
                  const stateLabel = needsAuth
                    ? "Needs sign-in"
                    : st === "failed" || st === "failing" || st === "error"
                      ? "Not connected"
                      : st === "degraded"
                        ? "Degraded"
                        : st
                          ? st.replace(/_/g, " ")
                          : "Attention";
                  return (
                    <div
                      data-testid={`plugin-ext-status-${r.id}`}
                      className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-tone-warn"
                    >
                      <span className="font-medium">{stateLabel}</span>
                      {reasonText && <span className="text-zinc-400">· {reasonText}</span>}
                      <button
                        type="button"
                        disabled={retryingExt.has(r.id)}
                        onClick={() => void retryExtension(r)}
                        data-testid={`plugin-ext-retry-${r.id}`}
                        className="text-accent-soft underline-offset-2 hover:underline disabled:opacity-50"
                      >
                        {retryingExt.has(r.id) ? "Retrying…" : "Retry"}
                      </button>
                      {needsAuth && (
                        <Link
                          href={`/tools?server=${encodeURIComponent(r.id)}`}
                          data-testid={`plugin-ext-signin-${r.id}`}
                          className="text-accent-soft underline-offset-2 hover:underline"
                        >
                          Sign in
                        </Link>
                      )}
                    </div>
                  );
                })()}
              </div>
              <div className="flex max-w-full flex-wrap items-center gap-3">
                {r.switch && (r.kind === "extension" || r.kind === "web_service") && (
                  <button
                    type="button"
                    onClick={() => {
                      const cur = (r.reach === "may_reach" || r.reach === "this_pc" ? r.reach : "sealed") as
                        | "sealed"
                        | "may_reach"
                        | "this_pc";
                      setReachErr(null);
                      setReachModal({
                        kind: r.kind as "extension" | "web_service",
                        id: r.id,
                        name: r.name,
                        currentLevel: r.reach || "default",
                        level: cur,
                        hostsInput: (r.reach_hosts ?? []).join(", "),
                        needsApproval: false,
                        reason: "Choose how far this plug-in may reach.",
                      });
                    }}
                    data-testid={`plugin-row-reach-${r.kind}-${r.id}`}
                    title="Change reach"
                    className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 py-0.5 text-[10px] text-zinc-400 hover:border-white/20 hover:text-zinc-200"
                  >
                    {r.reach === "sealed" ? <Lock size={10} aria-hidden /> : <Shield size={10} aria-hidden />}
                    <span>{r.reach ? (REACH_LABELS[r.reach] ?? r.reach) : "Reach"}</span>
                  </button>
                )}
                {r.switch ? (
                  <PackSwitch
                    on={r.on}
                    label={packSwitchLabel(r.name)}
                    title={r.kind === "extension" ? packSwitchTitle(r.on) : webServiceSwitchTitle(r.on)}
                    busy={busy.has(rowKey(r))}
                    onChange={(next) => void flip(r, next)}
                    testId={`plugin-switch-${r.kind}`}
                  />
                ) : (
                  <span className="text-xs text-zinc-400" data-testid={`plugin-state-${r.kind}`}>
                    {r.kind === "program"
                      ? project
                        ? `${accessWords(r.access ?? "off")} · ${SCOPE_PROGRAM_GLOBAL}`
                        : accessWords(r.access ?? "off")
                      : project
                        ? SCOPE_MEMORY_GLOBAL
                        : MEMORY_BASE_STATE}
                  </span>
                )}
                {(() => {
                  const placeHref = safeInternalHref(r.place);
                  return placeHref ? (
                    <Link
                      href={placeHref}
                      aria-label={placeLinkName(r.kind, r.name)}
                      className="text-xs text-accent-soft hover:underline"
                      data-testid="plugin-place"
                    >
                      {PLACE_WORDS[r.kind]}
                    </Link>
                  ) : null;
                })()}
              </div>
            </li>
          ))}
        </ul>
      )}
      {PLUGIN_KINDS.filter((k) => cut.has(k)).length > 0 && (
        <p className="text-xs text-zinc-500" data-testid="plugins-more">
          {MORE_WORDS}
        </p>
      )}
      {(error || note) && (
        <div ref={saidRef} className="space-y-2" data-testid="plugins-said">
          {error && (
            <LoadFailedLine
              thing={REFRESH_THING}
              error={error}
              onRetry={() => void load()}
              testId="plugins-refresh-failed"
            />
          )}
          {note && (
            <p
              role="status"
              className={note.warn ? "text-sm text-amber-300/90" : "text-sm text-zinc-400"}
              data-testid="plugins-note"
            >
              {note.text}
            </p>
          )}
        </div>
      )}
      {data.skills_elsewhere > 0 && (
        <p className="text-sm text-zinc-400" data-testid="plugins-skills-line">
          {skillsLine(data.skills_elsewhere)}{" "}
          <Link href={safeInternalHref(data.skills_place) || "/skills"} className="text-accent-soft hover:underline">
            {SKILLS_LINK}
          </Link>
        </p>
      )}
      {kits.length > 0 && (
        <section className="space-y-2.5 pt-2" data-testid="plugins-kits-section">
          <h2 className="text-sm font-semibold text-zinc-200">Installed bundles &amp; screens</h2>
          <ul className="divide-y divide-white/5 rounded-xl border border-white/10">
            {kits.map((kit) => {
              const kitScreen = screens.find((s) => s.kit_id === kit.id);
              const upd = updateChecks[kit.id];
              return (
                <li
                  key={kit.id}
                  data-testid={`plugin-kit-${kit.id}`}
                  className="space-y-2 px-4 py-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="truncate text-sm font-medium text-zinc-100">{kit.name}</span>
                        <span className="text-[11px] text-zinc-500">v{kit.version}</span>
                        <label className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 py-0.5 text-[10px] text-zinc-400">
                          {kit.reach === "sealed" ? <Lock size={10} aria-hidden /> : <Shield size={10} aria-hidden />}
                          <select
                            value={kit.reach === "may_reach" || kit.reach === "this_pc" ? kit.reach : "sealed"}
                            aria-label={`Reach for ${kit.name}`}
                            data-testid={`plugin-reach-select-${kit.id}`}
                            onChange={(e) =>
                              requestReachChange(
                                "kit",
                                kit.id,
                                kit.name,
                                kit.reach,
                                kit.reach_hosts ?? [],
                                e.target.value,
                              )
                            }
                            className="bg-transparent text-zinc-300 focus:outline-none"
                          >
                            <option value="sealed" className="bg-zinc-900 text-zinc-100">
                              {REACH_LABELS.sealed}
                            </option>
                            <option value="may_reach" className="bg-zinc-900 text-zinc-100">
                              {REACH_LABELS.may_reach}
                            </option>
                            <option value="this_pc" className="bg-zinc-900 text-zinc-100">
                              {REACH_LABELS.this_pc}
                            </option>
                          </select>
                        </label>
                      </div>
                      <p className="mt-0.5 truncate text-xs text-zinc-400">{kit.description}</p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {kitScreen && (
                        <button
                          type="button"
                          onClick={() => setOpenScreen(kitScreen)}
                          data-testid={`plugin-open-screen-${kit.id}`}
                          className="btn-ghost btn-sm inline-flex items-center gap-1 text-xs"
                        >
                          <Monitor size={13} aria-hidden />
                          {OPEN_SCREEN_BUTTON}
                        </button>
                      )}
                      {kit.can_check_updates && (
                        <button
                          type="button"
                          onClick={() => void checkKitUpdates(kit)}
                          disabled={kitBusy.has(kit.id)}
                          data-testid={`plugin-check-update-${kit.id}`}
                          className="btn-ghost btn-sm inline-flex items-center gap-1 text-xs disabled:opacity-50"
                        >
                          <RefreshCw size={12} aria-hidden />
                          {CHECK_UPDATES_BUTTON}
                        </button>
                      )}
                      {kit.has_previous_version && (
                        <button
                          type="button"
                          onClick={() => void rollbackInstalledKit(kit)}
                          disabled={kitBusy.has(kit.id)}
                          data-testid={`plugin-rollback-${kit.id}`}
                          className="btn-ghost btn-sm inline-flex items-center gap-1 text-xs disabled:opacity-50"
                        >
                          <RotateCcw size={12} aria-hidden />
                          {ROLLBACK_BUTTON}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => void removeInstalledKit(kit)}
                        disabled={kitBusy.has(kit.id)}
                        data-testid={`plugin-remove-${kit.id}`}
                        className="btn-ghost btn-sm inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-rose-400 disabled:opacity-50"
                      >
                        <Trash2 size={12} aria-hidden />
                        {REMOVE_BUTTON}
                      </button>
                    </div>
                  </div>
                  {upd?.has_update && (
                    <div
                      data-testid={`plugin-update-banner-${kit.id}`}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-white/[0.1] bg-white/[0.03] px-3 py-2 text-xs text-zinc-300"
                    >
                      <span>{upd.notice}</span>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => void muteKitUpdates(kit)}
                          disabled={kitBusy.has(kit.id)}
                          className="text-zinc-400 hover:text-zinc-200 hover:underline disabled:opacity-50"
                        >
                          Stop notices
                        </button>
                        <button
                          type="button"
                          onClick={() => void applyKitUpdate(kit)}
                          disabled={kitBusy.has(kit.id)}
                          data-testid={`plugin-apply-update-${kit.id}`}
                          className="btn-accent btn-sm text-xs disabled:opacity-50"
                        >
                          Apply update
                        </button>
                      </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {data.popular && data.popular.length > 0 && (
        <PopularPlugins
          items={data.popular}
          onConnected={() => void load()}
          openCatalogId={openCatalogId}
          onOpenedCatalog={() => setOpenCatalogId(null)}
        />
      )}
      <details
        open={importOpen}
        onToggle={(e) => setImportOpen(e.currentTarget.open)}
        data-testid="plugins-import-drawer"
        className="rounded-xl border border-white/[0.08] bg-white/[0.02] px-4 py-3"
      >
        <summary className="cursor-pointer select-none text-xs font-medium text-zinc-400 transition-colors hover:text-zinc-200">
          Import tools from Claude Desktop, Cursor &amp; other apps
        </summary>
        {importOpen && (
          <div className="mt-3">
            <SourcesDoor onAdded={() => void load()} />
          </div>
        )}
      </details>
      <PluginsExtras
        onInspectTarget={(folder) => {
          setPrefillTarget(folder);
          setAutoInspectSeq((n) => n + 1);
          if (typeof window !== "undefined") window.scrollTo?.({ top: 0, behavior: "smooth" });
        }}
      />
      {openScreen && (
        <PluginScreenFrame screen={openScreen} onClose={() => setOpenScreen(null)} />
      )}
      {reachModal && (
        <Modal
          label={`Reach for ${reachModal.name}`}
          onClose={() => !reachBusy && setReachModal(null)}
          busy={reachBusy}
          testId="plugin-reach-dialog"
          className="w-full max-w-md"
        >
          <div className="space-y-4 overflow-y-auto p-5">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h3 id="plugin-reach-title" className="text-sm font-semibold text-zinc-100">
                  Reach for {reachModal.name}
                </h3>
                <p className="mt-1 text-xs text-zinc-400">{reachModal.reason}</p>
              </div>
              <button
                type="button"
                onClick={() => !reachBusy && setReachModal(null)}
                aria-label="Close reach dialog"
                className="rounded-lg p-1 text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-100"
              >
                <X size={15} aria-hidden />
              </button>
            </div>
            <div className="space-y-3">
              <label className="block space-y-1">
                <span className="text-xs font-medium text-zinc-200">Reach level</span>
                <select
                  value={reachModal.level}
                  onChange={(e) =>
                    setReachModal((prev) =>
                      prev
                        ? {
                            ...prev,
                            level: (e.target.value === "may_reach" || e.target.value === "this_pc"
                              ? e.target.value
                              : "sealed") as "sealed" | "may_reach" | "this_pc",
                          }
                        : null,
                    )
                  }
                  data-testid="plugin-reach-modal-level"
                  className="w-full rounded-lg border border-white/[0.12] bg-ink-900 px-3 py-2 text-sm text-zinc-100 focus:border-accent/60 focus:outline-none"
                >
                  <option value="sealed">{REACH_LABELS.sealed}</option>
                  <option value="may_reach">{REACH_LABELS.may_reach}</option>
                  <option value="this_pc">{REACH_LABELS.this_pc}</option>
                </select>
              </label>
              {reachModal.level === "may_reach" && (
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-zinc-200">Allowed hostnames</span>
                  <input
                    type="text"
                    value={reachModal.hostsInput}
                    onChange={(e) =>
                      setReachModal((prev) => (prev ? { ...prev, hostsInput: e.target.value } : null))
                    }
                    placeholder="api.example.com"
                    data-testid="plugin-reach-modal-hosts"
                    className="w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
                  />
                  <span className="block text-[11px] text-zinc-500">
                    Comma-separated exact domains (no wildcards).
                  </span>
                </label>
              )}
              {reachModal.level === "sealed" && (
                <p
                  data-testid="plugin-reach-sealed-note"
                  className="rounded-lg border border-white/[0.1] bg-white/[0.04] px-3 py-2 text-xs text-zinc-300"
                >
                  Sealed runs scripts inside a sealed room with access only to the approved folder and no internet. If no sealed room is ready on this PC, sealed scripts refuse to run instead of running open.
                </p>
              )}
              {reachModal.level === "this_pc" && (
                <p
                  data-testid="plugin-reach-this-pc-note"
                  className="rounded-lg border border-tone-warn/30 bg-tone-warn/10 px-3 py-2 text-xs text-tone-warn"
                >
                  This PC means the plug-in is not shut in and may interact with desktop programs on this computer (such as Excel or Word).
                </p>
              )}
              {reachErr && (
                <p role="alert" className="text-xs text-tone-danger" data-testid="plugin-reach-error">
                  {reachErr}
                </p>
              )}
            </div>
            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setReachModal(null)}
                disabled={reachBusy}
                className="btn-ghost btn-sm"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={reachBusy}
                data-testid="plugin-reach-approve"
                onClick={() => {
                  const hosts = reachModal.hostsInput
                    .split(",")
                    .map((h) => h.trim())
                    .filter(Boolean);
                  void submitReachChange(
                    reachModal.kind,
                    reachModal.id,
                    reachModal.name,
                    reachModal.currentLevel,
                    reachModal.level,
                    hosts,
                    true,
                  );
                }}
                className="btn-accent btn-sm"
              >
                {reachBusy ? "Saving…" : "Approve reach change"}
              </button>
            </div>
          </div>
        </Modal>
      )}
      {exportOpen && (
        <Modal
          label={EXPORT_BUNDLE_BUTTON}
          onClose={() => !exportBusy && !exportPickerOpen && setExportOpen(false)}
          busy={exportBusy || exportPickerOpen}
          testId="plugins-export-dialog"
          className="w-full max-w-md"
        >
          <div className="space-y-4 overflow-y-auto p-5">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h3 id="plugin-export-title" className="text-sm font-semibold text-zinc-100">
                  {EXPORT_BUNDLE_BUTTON}
                </h3>
                <p className="mt-1 text-xs text-zinc-400">
                  Exports selected skills, workflows, and extensions into one folder with secrets, client names, and local paths scrubbed out.
                </p>
              </div>
              <button
                type="button"
                onClick={() => !exportBusy && !exportPickerOpen && setExportOpen(false)}
                aria-label="Close export dialog"
                className="rounded-lg p-1 text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-100"
              >
                <X size={15} aria-hidden />
              </button>
            </div>
            <form onSubmit={(e) => void submitExportBundle(e)} className="space-y-3">
              <label className="block space-y-1">
                <span className="text-xs font-medium text-zinc-200">Bundle name</span>
                <input
                  type="text"
                  required
                  value={exportName}
                  onChange={(e) => setExportName(e.target.value)}
                  placeholder="Month-end setup"
                  data-testid="plugins-export-name"
                  className="w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
                />
              </label>
              <div className="space-y-1">
                <label htmlFor="plugins-export-dir-input" className="block text-xs font-medium text-zinc-200">
                  Destination folder
                </label>
                <div className="flex items-center gap-2">
                  <input
                    id="plugins-export-dir-input"
                    type="text"
                    required
                    value={exportDir}
                    onChange={(e) => setExportDir(e.target.value)}
                    placeholder="C:\Users\You\Documents\month-end-bundle"
                    data-testid="plugins-export-dir"
                    className="w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
                  />
                  <button
                    type="button"
                    onClick={() => setExportPickerOpen(true)}
                    data-testid="plugins-export-dir-choose"
                    className="btn-ghost btn-sm shrink-0"
                  >
                    Choose…
                  </button>
                </div>
              </div>
              <label className="block space-y-1">
                <span className="text-xs font-medium text-zinc-200">Description (optional)</span>
                <input
                  type="text"
                  value={exportDesc}
                  onChange={(e) => setExportDesc(e.target.value)}
                  placeholder="Reusable workflow and skills"
                  className="w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
                />
              </label>
              <label className="block space-y-1">
                <span className="text-xs font-medium text-zinc-200">Skills (comma-separated)</span>
                <input
                  type="text"
                  value={exportSkills}
                  onChange={(e) => setExportSkills(e.target.value)}
                  placeholder="month-end, reconcile"
                  data-testid="plugins-export-skills"
                  className="w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
                />
              </label>
              <label className="block space-y-1">
                <span className="text-xs font-medium text-zinc-200">Workflows (comma-separated)</span>
                <input
                  type="text"
                  value={exportWorkflows}
                  onChange={(e) => setExportWorkflows(e.target.value)}
                  placeholder="close-books"
                  data-testid="plugins-export-workflows"
                  className="w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
                />
              </label>
              <div className="space-y-1.5">
                <label htmlFor="plugins-export-ext-input" className="block text-xs font-medium text-zinc-200">
                  Extensions (comma-separated)
                </label>
                <input
                  id="plugins-export-ext-input"
                  type="text"
                  value={exportExtensions}
                  onChange={(e) => setExportExtensions(e.target.value)}
                  placeholder="ledger"
                  data-testid="plugins-export-extensions"
                  className="w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
                />
                {rows.some((r) => r.kind === "extension") && (
                  <div className="flex flex-wrap gap-1" data-testid="plugins-export-ext-chips">
                    {rows
                      .filter((r) => r.kind === "extension")
                      .map((ext) => {
                        const selected = exportExtensions
                          .split(",")
                          .map((s) => s.trim())
                          .includes(ext.id);
                        return (
                          <button
                            key={ext.id}
                            type="button"
                            onClick={() => toggleCsvChip(exportExtensions, ext.id, setExportExtensions)}
                            className={`rounded-md border px-2 py-0.5 text-[11px] transition-colors ${
                              selected
                                ? "border-accent/40 bg-accent/15 text-accent-soft"
                                : "border-white/10 bg-white/[0.03] text-zinc-400 hover:text-zinc-200"
                            }`}
                          >
                            {ext.name}
                          </button>
                        );
                      })}
                  </div>
                )}
              </div>
              {exportErr && (
                <p role="alert" className="text-xs text-tone-danger" data-testid="plugins-export-error">
                  {exportErr}
                </p>
              )}
              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setExportOpen(false)}
                  disabled={exportBusy}
                  className="btn-ghost btn-sm"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={exportBusy}
                  data-testid="plugins-export-submit"
                  className="btn-accent btn-sm"
                >
                  {exportBusy ? "Exporting…" : EXPORT_BUNDLE_BUTTON}
                </button>
              </div>
            </form>
          </div>
        </Modal>
      )}
      <FilePickerModal
        open={exportPickerOpen}
        onClose={() => setExportPickerOpen(false)}
        onPick={(picked) => {
          setExportDir(picked);
          setExportPickerOpen(false);
        }}
        pickFolders
        title="Choose destination folder"
        start={exportDir.trim() || undefined}
      />
    </div>
  );
}
