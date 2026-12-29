"use client";

/**
 * Interactive per-tool approval drawer for Settings › Permissions & ledger.
 *
 * Shows non-default overrides first, provides search across every registered
 * tool rule, enforces DENY_FLOOR_TOOLS (no "Run without asking") and
 * WEB_READER_TOOLS (no "Ask first"), and saves each edit through the one
 * settings writer (`PUT /settings/values` with `permissions.<tool>`) so
 * every change is journaled with Undo.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { RotateCcw, Search, ShieldAlert, X } from "lucide-react";
import { put } from "@/lib/api";
import { hasOpenModal } from "@/components/Modal";
import { ErrorNote, SuccessNote } from "@/components/ui";

export interface ToolPermissionRow {
  tool: string;
  mode: string;
  default: string;
  deny_floor: boolean;
  web_reader: boolean;
}

export interface ToolPermissionsFacts {
  total: number;
  overrides: ToolPermissionRow[];
  all: ToolPermissionRow[];
}

const MODE_LABELS: Record<string, string> = {
  allow: "Run without asking",
  ask: "Ask first",
  deny: "Never run",
};

export function allowedModesFor(row: ToolPermissionRow): readonly string[] {
  if (row.web_reader) return ["allow", "deny"];
  if (row.deny_floor) return ["ask", "deny"];
  return ["allow", "ask", "deny"];
}

export function ToolPermissionsDrawer({
  facts,
  onClose,
  onSaved,
}: {
  facts: ToolPermissionsFacts;
  onClose: () => void;
  onSaved: () => void;
}) {
  const allRows = useMemo(
    () => (Array.isArray(facts?.all) ? facts.all : []),
    [facts?.all],
  );
  const overrideRows = Array.isArray(facts?.overrides) ? facts.overrides : [];
  const totalCount =
    typeof facts?.total === "number" && Number.isFinite(facts.total)
      ? facts.total
      : allRows.length;
  const [tab, setTab] = useState<"overrides" | "all">(
    overrideRows.length > 0 ? "overrides" : "all",
  );
  const [query, setQuery] = useState("");
  const [busyTools, setBusyTools] = useState<ReadonlySet<string>>(() => new Set());
  const busyToolsRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);
  const prevFactsRef = useRef(facts);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [localModes, setLocalModes] = useState<Record<string, string>>({});
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const anyBusy = busyTools.size > 0;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      busyToolsRef.current.clear();
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing) return;
      if (hasOpenModal() || busyToolsRef.current.size > 0) return;
      e.preventDefault();
      e.stopPropagation();
      onCloseRef.current();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  // Reconcile settled optimistic edits whenever live facts refresh (e.g. Undo
  // or chat edit), preserving entries whose PUT is still in flight and never
  // wiping an early edit on React 19 initial mount.
  useEffect(() => {
    if (prevFactsRef.current === facts) return;
    prevFactsRef.current = facts;
    setLocalModes((prev) => {
      const kept: Record<string, string> = {};
      for (const tool of busyToolsRef.current) {
        if (tool in prev) kept[tool] = prev[tool];
      }
      return kept;
    });
  }, [facts]);

  const rows = useMemo(() => {
    const merged = allRows.map((r) =>
      r.tool in localModes ? { ...r, mode: localModes[r.tool] } : r,
    );
    const base = tab === "overrides" ? merged.filter((r) => r.mode !== r.default) : merged;
    const q = query.trim().toLowerCase();
    const filtered = q ? base.filter((r) => r.tool.toLowerCase().includes(q)) : base;
    // Always show customized tools first inside "All tools".
    return [...filtered].sort((a, b) => {
      const aDiff = a.mode !== a.default ? 0 : 1;
      const bDiff = b.mode !== b.default ? 0 : 1;
      if (aDiff !== bDiff) return aDiff - bDiff;
      return a.tool.localeCompare(b.tool);
    });
  }, [allRows, localModes, tab, query]);

  const overrideCount = useMemo(
    () =>
      allRows.filter((r) => {
        const cur = r.tool in localModes ? localModes[r.tool] : r.mode;
        return cur !== r.default;
      }).length,
    [allRows, localModes],
  );

  async function updateTool(row: ToolPermissionRow, nextMode: string | null) {
    if (busyToolsRef.current.has(row.tool)) return;
    busyToolsRef.current.add(row.tool);
    setBusyTools(new Set(busyToolsRef.current));
    setError("");
    setNotice("");
    try {
      await put("/settings/values", {
        values: { [`permissions.${row.tool}`]: nextMode },
      });
      if (!mountedRef.current) return;
      const resolved = nextMode === null ? row.default : nextMode;
      setLocalModes((m) => ({ ...m, [row.tool]: resolved }));
      setNotice(
        nextMode === null
          ? `Reset ${row.tool} to default (${MODE_LABELS[row.default] ?? row.default}).`
          : `Saved ${row.tool}: ${MODE_LABELS[resolved] ?? resolved}.`,
      );
      onSaved();
    } catch (e) {
      if (!mountedRef.current) return;
      setError((e as { message?: string })?.message || "Couldn't update that rule.");
    } finally {
      busyToolsRef.current.delete(row.tool);
      if (mountedRef.current) setBusyTools(new Set(busyToolsRef.current));
    }
  }

  return (
    <div
      role="dialog"
      aria-label="Per-tool approval rules"
      data-testid="tool-permissions-drawer"
      className="mt-2 rounded-2xl border border-white/10 bg-ink-900/95 p-4 shadow-xl"
    >
      <div className="flex items-start justify-between gap-3">
        <div>
          <h4 className="text-[14px] font-semibold text-zinc-100">Per-tool approval rules</h4>
          <p className="mt-0.5 text-[12px] text-zinc-400">
            Choose whether each tool runs without asking, asks first, or never runs. Changes apply at once and can be undone in the ledger.
          </p>
        </div>
        <button
          type="button"
          disabled={anyBusy}
          onClick={() => {
            if (busyToolsRef.current.size === 0) onClose();
          }}
          aria-label="Close tool rules"
          className="rounded-lg p-1 text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
        >
          <X size={15} />
        </button>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <div className="inline-flex rounded-lg border border-white/10 bg-white/[0.02] p-0.5 text-[12px]">
          <button
            type="button"
            data-testid="tool-perms-tab-overrides"
            aria-pressed={tab === "overrides"}
            onClick={() => setTab("overrides")}
            className={`rounded-md px-2.5 py-1 ${
              tab === "overrides" ? "bg-accent/20 text-accent-soft" : "text-zinc-400 hover:text-zinc-200"
            }`}
          >
            Customized ({overrideCount})
          </button>
          <button
            type="button"
            data-testid="tool-perms-tab-all"
            aria-pressed={tab === "all"}
            onClick={() => setTab("all")}
            className={`rounded-md px-2.5 py-1 ${
              tab === "all" ? "bg-accent/20 text-accent-soft" : "text-zinc-400 hover:text-zinc-200"
            }`}
          >
            All tools ({totalCount})
          </button>
        </div>
        <div className="relative min-w-[12rem] flex-1">
          <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-500" aria-hidden />
          <input
            type="text"
            data-testid="tool-perms-search"
            aria-label="Search tool rules"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter tools…"
            className="field w-full py-1 pl-7 text-[12px]"
          />
        </div>
      </div>

      {error && (
        <div className="mt-2">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}
      {notice && (
        <div className="mt-2">
          <SuccessNote>{notice}</SuccessNote>
        </div>
      )}

      <div className="mt-3 max-h-80 divide-y divide-white/[0.05] overflow-y-auto rounded-xl border border-white/[0.06]">
        {rows.length === 0 ? (
          <p className="px-3 py-4 text-[12px] text-zinc-500">
            {tab === "overrides" && !query.trim()
              ? "All tools are at their defaults. Switch to All tools to customize one."
              : "No tools match that filter."}
          </p>
        ) : (
          rows.slice(0, 120).map((row) => {
            const isCustom = row.mode !== row.default;
            const choices = allowedModesFor(row);
            return (
              <div
                key={row.tool}
                data-testid={`tool-perm-row-${row.tool}`}
                className="flex flex-wrap items-center gap-2 px-3 py-2 text-[12px]"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-mono text-zinc-200">{row.tool}</span>
                    {row.deny_floor && (
                      <span
                        title="Touches this PC directly: cannot run without asking"
                        className="inline-flex items-center gap-0.5 rounded-full border border-white/10 px-1.5 py-px text-[10px] text-zinc-400"
                      >
                        <ShieldAlert size={9} aria-hidden /> asks or off
                      </span>
                    )}
                    {isCustom && (
                      <span className="rounded-full bg-accent/15 px-1.5 py-px text-[10px] text-accent-soft">
                        custom
                      </span>
                    )}
                  </div>
                  <p className="text-[11px] text-zinc-500">
                    Default: {MODE_LABELS[row.default] ?? row.default}
                  </p>
                </div>
                <select
                  aria-label={`Approval for ${row.tool}`}
                  data-testid={`tool-perm-select-${row.tool}`}
                  value={row.mode}
                  disabled={busyTools.has(row.tool)}
                  onChange={(e) => void updateTool(row, e.target.value)}
                  className="field w-40 py-1 text-[12px]"
                >
                  {choices.map((m) => (
                    <option key={m} value={m} className="bg-ink-900">
                      {MODE_LABELS[m] ?? m}
                    </option>
                  ))}
                </select>
                {isCustom && (
                  <button
                    type="button"
                    data-testid={`tool-perm-reset-${row.tool}`}
                    disabled={busyTools.has(row.tool)}
                    onClick={() => void updateTool(row, null)}
                    title={`Reset ${row.tool} to default`}
                    className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
                  >
                    <RotateCcw size={11} aria-hidden /> Reset
                  </button>
                )}
              </div>
            );
          })
        )}
      </div>
      {rows.length > 120 && (
        <p className="mt-1.5 text-[11px] text-zinc-500">
          Showing the first 120 of {rows.length} tools. Type in the filter box to narrow the list.
        </p>
      )}
    </div>
  );
}
