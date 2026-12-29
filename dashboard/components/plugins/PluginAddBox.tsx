"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { AlertTriangle, CheckCircle2, Lock, Plus, Search, Shield, X } from "lucide-react";
import { ApiError, post } from "@/lib/api";
import { notifyCustomToolsReloaded } from "@/lib/v1806Client";
import { FilePickerModal } from "@/components/FilePickerModal";
import {
  ADD_BOX_BUTTON,
  ADD_BOX_PLACEHOLDER,
  ADD_CONFIRM_BUTTON,
  REACH_LABELS,
} from "@/lib/pluginWords";

export interface InspectionReport {
  target: string;
  detected_kind: string;
  supported: boolean;
  id: string;
  name: string;
  what_it_is: string;
  gives: string[];
  needs: string[];
  installs_packages: number;
  reach: { level: string; hosts?: string[] };
  logins: string;
  warnings: string[];
  refusal_reason?: string;
}

interface PluginAddBoxProps {
  onAdded: () => Promise<void> | void;
  onOpenCatalogApp?: (catalogId: string) => void;
  prefillTarget?: string;
  /** Incremented by the caller (e.g. Scaffold "Inspect & add") to auto-run inspect. */
  autoInspectSeq?: number;
}

/**
 * The one box that reads first, shows one plain-English card, and adds only
 * after your yes (plug-in plan P1c + P1d, docs/PACKS-PLAN-2026-12-19.md).
 */
export function PluginAddBox({
  onAdded,
  onOpenCatalogApp,
  prefillTarget,
  autoInspectSeq = 0,
}: PluginAddBoxProps) {
  const [target, setTarget] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [report, setReport] = useState<InspectionReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [addedMsg, setAddedMsg] = useState<string | null>(null);
  const [signInServerId, setSignInServerId] = useState<string | null>(null);

  const inspectSeqRef = useRef(0);
  const addingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      inspectSeqRef.current += 1;
      addingRef.current = false;
    };
  }, []);

  const runInspect = useCallback(async (raw: string) => {
    const trimmed = raw.trim();
    if (!trimmed || addingRef.current) return;
    const seq = ++inspectSeqRef.current;
    setBusy(true);
    setError(null);
    setAddedMsg(null);
    setSignInServerId(null);
    try {
      const res = await post<InspectionReport>("/plugins/inspect", { target: trimmed });
      if (!mountedRef.current || seq !== inspectSeqRef.current) return;
      setReport(res);
    } catch (caught) {
      if (!mountedRef.current || seq !== inspectSeqRef.current) return;
      setError(caught instanceof ApiError ? caught.message : "Could not inspect that right now.");
      setReport(null);
    } finally {
      if (seq === inspectSeqRef.current && mountedRef.current) {
        setBusy(false);
      }
    }
  }, []);

  useEffect(() => {
    if (prefillTarget && prefillTarget.trim()) {
      const cleaned = prefillTarget.trim();
      setTarget(cleaned);
      if (autoInspectSeq > 0) {
        void runInspect(cleaned);
      }
    }
  }, [prefillTarget, autoInspectSeq, runInspect]);

  async function inspect(e: React.FormEvent) {
    e.preventDefault();
    if (addingRef.current) return;
    await runInspect(target);
  }

  async function confirmAdd() {
    if (!report || addingRef.current) return;
    inspectSeqRef.current += 1;
    setBusy(false);
    addingRef.current = true;
    setAdding(true);
    setError(null);
    setSignInServerId(null);
    try {
      const res = await post<{
        added?: boolean;
        id?: string;
        kind?: string;
        name?: string;
        needs_connect_card?: boolean;
        needs_sign_in?: boolean;
        catalog_id?: string;
      }>("/plugins/add", { target: report.target, approved: true });
      if (!mountedRef.current) return;
      if (res?.needs_connect_card) {
        if (res.catalog_id && onOpenCatalogApp) {
          onOpenCatalogApp(res.catalog_id);
        }
        setSignInServerId(null);
        setAddedMsg(`Open ${report.name} in Popular plug-ins below or the Directory to enter its settings.`);
      } else if (res?.needs_sign_in) {
        setSignInServerId(res.id ?? "");
        setAddedMsg(`${res?.name || report.name} was added. Sign in on Tools to finish connecting.`);
      } else {
        setSignInServerId(null);
        setAddedMsg(`${res?.name || report.name} was added.`);
      }
      notifyCustomToolsReloaded();
      setReport(null);
      setTarget("");
      if (mountedRef.current) await onAdded();
    } catch (caught) {
      if (!mountedRef.current) return;
      setError(caught instanceof ApiError ? caught.message : "Could not add this plug-in.");
    } finally {
      addingRef.current = false;
      if (mountedRef.current) setAdding(false);
    }
  }

  const reachLevel = typeof report?.reach?.level === "string" ? report.reach.level : "sealed";
  const reachHosts = Array.isArray(report?.reach?.hosts) ? report.reach.hosts : [];
  const reportGives = Array.isArray(report?.gives) ? report.gives : [];
  const reportNeeds = Array.isArray(report?.needs) ? report.needs : [];
  const reportWarnings = Array.isArray(report?.warnings) ? report.warnings : [];
  const installsPackages =
    typeof report?.installs_packages === "number" && Number.isFinite(report.installs_packages)
      ? report.installs_packages
      : 0;

  return (
    <div className="space-y-3" data-testid="plugin-add-box">
      <form
        onSubmit={(e) => void inspect(e)}
        className="flex flex-wrap sm:flex-nowrap items-center gap-2 rounded-xl border border-white/[0.1] bg-white/[0.025] px-3 py-2 focus-within:border-accent/50 transition-colors"
      >
        <Search size={15} className="shrink-0 text-zinc-500" aria-hidden />
        <input
          type="text"
          value={target}
          onChange={(e) => setTarget(e.target.value)}
          placeholder={ADD_BOX_PLACEHOLDER}
          aria-label="Plug in an app, repo, folder, or file"
          data-testid="plugin-inspect-input"
          className="min-w-0 flex-1 bg-transparent text-sm text-zinc-100 placeholder:text-zinc-500 focus:outline-none"
        />
        <button
          type="button"
          onClick={() => setPickerOpen(true)}
          disabled={adding}
          data-testid="plugin-inspect-choose"
          className="btn-ghost btn-sm shrink-0"
        >
          Choose…
        </button>
        <button
          type="submit"
          disabled={busy || adding || !target.trim()}
          data-testid="plugin-inspect-submit"
          className="btn-ghost btn-sm shrink-0"
        >
          {busy ? "Reading…" : ADD_BOX_BUTTON}
        </button>
      </form>
      <FilePickerModal
        open={pickerOpen}
        onClose={() => setPickerOpen(false)}
        onPick={(picked) => {
          setTarget(picked);
          setPickerOpen(false);
        }}
        pickFolders
        title="Choose a local folder to inspect"
      />

      {error && (
        <p role="alert" className="text-xs text-rose-400" data-testid="plugin-inspect-error">
          {error}
        </p>
      )}

      {addedMsg && (
        <p
          role="status"
          className={`flex flex-wrap items-center gap-1.5 text-xs ${
            signInServerId !== null ? "text-tone-warn" : "text-emerald-400"
          }`}
          data-testid="plugin-added-msg"
        >
          {signInServerId !== null ? (
            <AlertTriangle size={14} aria-hidden />
          ) : (
            <CheckCircle2 size={14} aria-hidden />
          )}
          <span>{addedMsg}</span>
          {signInServerId !== null && (
            <Link
              href={`/tools?server=${encodeURIComponent(signInServerId)}`}
              data-testid="plugin-added-signin-link"
              className="font-medium underline underline-offset-2 hover:text-zinc-100"
            >
              Sign in on Tools
            </Link>
          )}
        </p>
      )}

      {report && (
        <div
          data-testid="plugin-inspect-card"
          className="rounded-xl border border-white/[0.12] bg-white/[0.03] p-4 space-y-3"
        >
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h3 className="truncate text-sm font-semibold text-zinc-100">{report.name || report.target}</h3>
                <span className="inline-flex items-center gap-1 rounded-md border border-white/[0.1] bg-white/[0.04] px-2 py-0.5 text-[11px] text-zinc-300">
                  {reachLevel === "sealed" ? <Lock size={11} aria-hidden /> : <Shield size={11} aria-hidden />}
                  {REACH_LABELS[reachLevel] ?? reachLevel}
                  {reachHosts.length > 0 ? `: ${reachHosts.slice(0, 2).join(", ")}` : ""}
                </span>
              </div>
              <p className="mt-1 text-xs text-zinc-300">{report.what_it_is}</p>
            </div>
            <button
              type="button"
              onClick={() => {
                if (addingRef.current) return;
                inspectSeqRef.current += 1;
                setBusy(false);
                setReport(null);
              }}
              disabled={adding}
              aria-label="Dismiss preview"
              className="rounded-md p-1 text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-100 disabled:opacity-40"
            >
              <X size={14} aria-hidden />
            </button>
          </div>

          {reportGives.length > 0 && (
            <div className="text-xs text-zinc-400">
              <span className="font-medium text-zinc-200">Gives Jarvis: </span>
              {reportGives.join(" · ")}
            </div>
          )}

          {reportNeeds.length > 0 && (
            <div className="text-xs text-zinc-400">
              <span className="font-medium text-zinc-200">Needs: </span>
              {reportNeeds.join(" · ")}
              {installsPackages > 0 ? ` · Installs ${installsPackages} packages` : ""}
            </div>
          )}

          {reportWarnings.length > 0 && (
            <ul className="space-y-1">
              {reportWarnings.map((w, idx) => (
                <li
                  key={idx}
                  className="flex items-start gap-1.5 text-xs text-amber-300/90"
                >
                  <AlertTriangle size={13} className="mt-0.5 shrink-0" aria-hidden />
                  <span>{w}</span>
                </li>
              ))}
            </ul>
          )}

          {!report.supported && report.refusal_reason && (
            <p className="text-xs text-amber-300" data-testid="plugin-inspect-refusal">
              {report.refusal_reason}
            </p>
          )}

          <div className="flex items-center justify-between gap-2 pt-1 border-t border-white/[0.07]">
            <span className="text-[11px] text-zinc-500">
              Nothing has been installed or run yet.
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  if (addingRef.current) return;
                  inspectSeqRef.current += 1;
                  setBusy(false);
                  setReport(null);
                }}
                className="btn-ghost btn-sm"
                disabled={adding}
              >
                Cancel
              </button>
              {report.supported && (
                <button
                  type="button"
                  onClick={() => void confirmAdd()}
                  disabled={adding}
                  data-testid="plugin-confirm-add"
                  className="btn-accent btn-sm inline-flex items-center gap-1"
                >
                  <Plus size={13} aria-hidden />
                  {adding ? "Adding…" : ADD_CONFIRM_BUTTON}
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
