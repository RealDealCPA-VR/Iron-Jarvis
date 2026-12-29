"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowRight, BadgeCheck, ExternalLink, FolderOpen, Info, ShieldCheck, X } from "lucide-react";
import { BrandBadge } from "@/components/BrandGlyph";
import { Modal } from "@/components/Modal";
import { ChoiceField, type FieldOption } from "@/components/connections/AppSignIn";
import { OAuthAppForm } from "@/components/connections/OAuthAppForm";
import { ApiError, post } from "@/lib/api";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
import {
  POPULAR_CONNECT_BTN,
  POPULAR_OPEN_DIRECTORY,
  POPULAR_SIGNIN_BTN,
} from "@/lib/pluginWords";

export type ConnectorSetupFieldOption = FieldOption;

export interface ConnectorSetupField {
  name: string;
  label: string;
  help?: string;
  kind: "secret" | "env" | "arg";
  optional?: boolean;
  options?: ConnectorSetupFieldOption[];
}

export interface ConnectorSetupItem {
  id: string;
  name: string;
  category: string;
  group: "popular" | "practice" | string;
  glyph: string;
  blurb: string;
  unlocks: string;
  maker: string;
  kind_label: string;
  verified: boolean;
  verified_note: string;
  connect_via: string;
  hosted: boolean;
  hosted_url: string;
  connected: boolean;
  fields: ConnectorSetupField[];
  needs: string;
  scopes: string[];
  provider: string;
  docs_url: string;
  locked?: boolean;
  has_signin?: boolean;
  synced_folders?: { label: string; path: string }[];
}

/**
 * Shared field inputs used by both `<ConnectorSetupModal />` and the inline
 * Directory setup card — handles single API-key apps, choice radios
 * (`ChoiceField`), and typed secret/env/arg fields without duplicating logic.
 */
export function ConnectorFieldInputs({
  connectVia,
  appName,
  fields,
  values,
  onChange,
  idPrefix = "setup-field",
  compact = false,
}: {
  connectVia: string;
  appName: string;
  fields: readonly ConnectorSetupField[];
  values: Record<string, string>;
  onChange: (name: string, value: string) => void;
  idPrefix?: string;
  compact?: boolean;
}) {
  if (connectVia === "api_key" && (compact || fields.length === 0)) {
    return (
      <label className="block space-y-1">
        <span className={compact ? "text-[11px] font-medium text-zinc-400" : "block text-xs font-medium text-zinc-200"}>
          API key
        </span>
        <input
          type="password"
          value={values.key ?? ""}
          onChange={(e) => onChange("key", e.target.value)}
          placeholder="Paste your API key"
          aria-label={`${appName} API key`}
          autoComplete="off"
          autoFocus={compact}
          required={!compact}
          className={
            compact
              ? "field font-mono text-xs"
              : "w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
          }
        />
        <span className="block text-[11px] leading-relaxed text-zinc-500">
          Stored encrypted. Never shown again.
        </span>
      </label>
    );
  }

  return (
    <>
      {fields.map((f, i) =>
        f.options && f.options.length > 0 ? (
          <ChoiceField
            key={f.name}
            name={f.name}
            label={f.label}
            help={f.help}
            options={f.options}
            optional={f.optional}
            value={values[f.name] ?? ""}
            autoFocus={compact && i === 0}
            onChange={(v) => onChange(f.name, v)}
          />
        ) : (
          <div key={f.name} className="space-y-1">
            <label
              htmlFor={`${idPrefix}-${f.name}`}
              className={
                compact
                  ? "block text-[11px] font-medium text-zinc-400"
                  : "block text-xs font-medium text-zinc-200"
              }
            >
              {f.label}
              {compact && !f.optional ? <span className="ml-0.5 text-rose-300">*</span> : null}
              {f.optional ? <span className="ml-1 text-zinc-500">(optional)</span> : null}
            </label>
            <input
              id={`${idPrefix}-${f.name}`}
              type={f.kind === "secret" ? "password" : "text"}
              autoComplete="off"
              autoFocus={compact && i === 0}
              required={!compact && !f.optional}
              aria-label={f.label}
              value={values[f.name] ?? ""}
              onChange={(e) => onChange(f.name, e.target.value)}
              placeholder={compact ? (f.kind === "secret" ? "••••••••" : f.label) : f.help || f.label}
              className={
                compact
                  ? "field font-mono text-xs"
                  : "w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
              }
            />
            {f.help && (
              <p className={compact ? "text-[11px] leading-relaxed text-zinc-500" : "text-[11px] text-zinc-500"}>
                {f.help}
              </p>
            )}
          </div>
        ),
      )}
    </>
  );
}

/**
 * Shared OAuth credential setup prompt + inline `<OAuthAppForm />`.
 * Used by both `<ConnectorSetupModal />` and `DirectoryPage` so OAuth apps
 * with missing client credentials can be configured in place without bouncing
 * to another page.
 */
export function OAuthNeedsBlock({
  message,
  provider,
  appName,
  fallbackHref,
  fallbackLabel,
  testId,
  onSaved,
}: {
  message: string;
  provider?: string;
  appName: string;
  fallbackHref: string;
  fallbackLabel: string;
  testId: string;
  onSaved: () => void;
}) {
  return (
    <div className="rounded-xl border border-amber-500/25 bg-amber-500/[0.07] px-3 py-2.5 text-[12px] leading-relaxed text-amber-100/90">
      <div className="flex items-start gap-2.5">
        <Info size={16} className="mt-0.5 shrink-0 text-amber-300" aria-hidden="true" />
        <span>{message}</span>
      </div>
      {provider ? (
        <div className="mt-2">
          <OAuthAppForm
            provider={provider}
            appName={appName}
            testId={testId}
            onSaved={onSaved}
          />
        </div>
      ) : (
        <Link
          href={fallbackHref}
          className="mt-2 inline-flex items-center gap-1 font-medium text-accent-soft underline underline-offset-2 hover:text-accent"
        >
          {fallbackLabel} <ArrowRight size={12} aria-hidden="true" />
        </Link>
      )}
    </div>
  );
}

export interface ConnectorSetupModalProps {
  item: ConnectorSetupItem;
  onClose: () => void;
  onConnected: (message?: string) => Promise<void> | void;
}

/**
 * Unified setup modal for Plug-ins & Apps: handles hosted MCP sign-in,
 * `POST /connectors/{id}/connect`, local synced folders (`POST /ltm/sources`),
 * field radio/inputs, and inline OAuth app registration (`<OAuthAppForm />`).
 */
export function ConnectorSetupModal({ item, onClose, onConnected }: ConnectorSetupModalProps) {
  const [values, setValues] = useState<Record<string, string>>(() => {
    const initial: Record<string, string> = {};
    for (const f of item.fields ?? []) {
      initial[f.name] = f.options && f.options.length > 0 ? f.options[0].value : "";
    }
    return initial;
  });
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);
  const opGenRef = useRef(0);
  const activeItemIdRef = useRef(item.id);
  activeItemIdRef.current = item.id;
  const prevItemIdRef = useRef(item.id);
  const [err, setErr] = useState<string | null>(null);
  const [needsApp, setNeedsApp] = useState<string | null>(
    item.connect_via === "oauth" && item.needs ? item.needs : null,
  );
  const [oauthSaved, setOauthSaved] = useState(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      opGenRef.current += 1;
      submittingRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevItemIdRef.current === item.id) return;
    prevItemIdRef.current = item.id;
    const initial: Record<string, string> = {};
    for (const f of item.fields ?? []) {
      initial[f.name] = f.options && f.options.length > 0 ? f.options[0].value : "";
    }
    opGenRef.current += 1;
    submittingRef.current = false;
    setSubmitting(false);
    setValues(initial);
    setErr(null);
    setNeedsApp(item.connect_via === "oauth" && item.needs ? item.needs : null);
    setOauthSaved(false);
    // Reset only when switching to a different plug-in, never on parent polls/re-renders.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item.id]);

  async function connectSyncedFolder(folder: { label: string; path: string }) {
    if (submittingRef.current || submitting) return;
    const startedId = item.id;
    const opGen = ++opGenRef.current;
    submittingRef.current = true;
    setSubmitting(true);
    setErr(null);
    try {
      const slug =
        folder.label
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, "_")
          .replace(/^_+|_+$/g, "") || startedId;
      await post("/ltm/sources", {
        name: slug,
        kind: "markdown",
        path: folder.path,
      });
      if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
      await onConnected(
        `Added local folder "${folder.label}" as a private memory base (no sign-in needed).`,
      );
      if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
      onClose();
    } catch (caught) {
      if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
      const msg =
        caught instanceof ApiError
          ? caught.message
          : caught instanceof Error
            ? caught.message
            : "Could not add that local folder just now.";
      setErr(msg);
    } finally {
      if (opGenRef.current === opGen && activeItemIdRef.current === startedId) {
        submittingRef.current = false;
        if (mountedRef.current) setSubmitting(false);
      }
    }
  }

  async function submitConnect(e: React.FormEvent) {
    e.preventDefault();
    if (submittingRef.current || submitting) return;
    const startedId = item.id;
    const startedName = item.name;
    const startedConnectVia = item.connect_via;
    const opGen = ++opGenRef.current;
    submittingRef.current = true;
    setSubmitting(true);
    setErr(null);
    try {
      let note: string;
      if (item.hosted && item.hosted_url) {
        await post("/mcp/servers", {
          name: startedId,
          transport: "http",
          url: item.hosted_url,
        });
        if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
        try {
          const sign = await post<{ address?: string; company?: string }>(
            `/mcp/servers/${encodeURIComponent(startedId)}/sign-in`,
            {},
          );
          if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
          if (sign?.address) {
            const safeSignUrl = safeExternalUrl(sign.address);
            if (!safeSignUrl) {
              setErr("Sign-in link was not a valid web address.");
              return;
            }
            if (typeof window !== "undefined") {
              window.open(safeSignUrl, "_blank", "noopener,noreferrer");
            }
          }
          note = `Added ${startedName}. Complete sign-in in the browser window that opened.`;
        } catch {
          if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
          note = `Added ${startedName}. Open Tools to finish signing in.`;
        }
      } else {
        const payload: Record<string, string> = {};
        for (const [k, v] of Object.entries(values)) {
          const trimmed = typeof v === "string" ? v.trim() : "";
          if (trimmed) payload[k] = trimmed;
        }
        const res = await post<{
          auth_url?: string;
          url?: string;
          oauth?: { authorization_url?: string };
          detail?: string;
          note?: string;
          test?: { ok?: boolean; detail?: string };
        }>(`/connectors/${encodeURIComponent(startedId)}/connect`, { values: payload });
        if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
        const authUrl = res?.auth_url || res?.url || res?.oauth?.authorization_url;
        if (authUrl) {
          const safeAuthUrl = safeExternalUrl(authUrl);
          if (!safeAuthUrl) {
            setErr("Sign-in link was not a valid web address.");
            return;
          }
          if (typeof window !== "undefined") {
            window.open(safeAuthUrl, "_blank", "noopener,noreferrer");
          }
          note = `Started sign-in for ${startedName} in your browser.`;
        } else if (res?.test?.ok === false && res.test.detail) {
          note = res.test.detail;
        } else if (res?.note) {
          note = res.note;
        } else {
          note = `${startedName} is connected.`;
        }
      }
      await onConnected(note);
      if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
      onClose();
    } catch (caught) {
      if (!mountedRef.current || opGenRef.current !== opGen || activeItemIdRef.current !== startedId) return;
      if (
        startedConnectVia === "oauth" &&
        caught instanceof ApiError &&
        (caught.status === 422 || caught.status === 400)
      ) {
        setNeedsApp(caught.message);
      } else {
        const msg =
          caught instanceof ApiError
            ? caught.message
            : caught instanceof Error
              ? caught.message
              : "Could not add this plug-in just now.";
        setErr(msg);
      }
    } finally {
      if (opGenRef.current === opGen && activeItemIdRef.current === startedId) {
        submittingRef.current = false;
        if (mountedRef.current) setSubmitting(false);
      }
    }
  }

  const safeDocsUrl = safeExternalUrl(item.docs_url);

  const showOauthNeeds = item.connect_via === "oauth" && !!needsApp;

  return (
    <Modal
      label={item.name}
      onClose={onClose}
      busy={submitting}
      testId="popular-connect-dialog"
      className="w-full max-w-md"
      z={50}
    >
      <div className="overflow-y-auto p-5 space-y-4">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <BrandBadge id={item.id} name={item.name} />
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <h3
                  id="popular-connect-title"
                  className="truncate text-base font-semibold text-zinc-100"
                >
                  {item.name}
                </h3>
                {item.verified && (
                  <BadgeCheck
                    size={15}
                    className="shrink-0 text-emerald-400"
                    aria-hidden
                  />
                )}
              </div>
              <p className="text-xs text-zinc-400">
                {item.kind_label}
                {item.maker ? ` · By ${item.maker}` : ""}
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={submitting}
            onClick={() => {
              if (!submitting) onClose();
            }}
            aria-label="Close"
            className="rounded-lg p-1 text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-100 disabled:opacity-50"
          >
            <X size={16} aria-hidden />
          </button>
        </div>

        <p className="text-sm text-zinc-300 leading-relaxed">{item.unlocks || item.blurb}</p>

        {item.verified && item.verified_note && (
          <div className="flex items-center gap-2 rounded-lg border border-emerald-400/25 bg-emerald-400/[0.06] px-3 py-2 text-xs text-emerald-300">
            <ShieldCheck size={14} className="shrink-0" aria-hidden />
            <span>{item.verified_note}</span>
          </div>
        )}

        {item.scopes.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {item.scopes.map((s) => (
              <span
                key={s}
                className="rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 text-[11px] text-zinc-400"
              >
                {s}
              </span>
            ))}
          </div>
        )}

        {item.synced_folders && item.synced_folders.length > 0 && (
          <div
            data-testid="popular-synced-folders"
            className="rounded-xl border border-emerald-400/25 bg-emerald-500/10 p-3 space-y-2"
          >
            <div className="flex items-center gap-1.5 text-xs font-medium text-emerald-300">
              <FolderOpen size={14} className="shrink-0" aria-hidden />
              <span>Local synced folder found on this PC (zero sign-in, 100% local)</span>
            </div>
            <div className="space-y-1.5">
              {item.synced_folders.slice(0, 2).map((folder) => (
                <div
                  key={folder.path}
                  className="flex items-center justify-between gap-2 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 py-1.5"
                >
                  <div className="min-w-0">
                    <div className="truncate text-xs font-medium text-zinc-100">{folder.label}</div>
                    <div className="truncate text-[11px] text-zinc-400">{folder.path}</div>
                  </div>
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={() => void connectSyncedFolder(folder)}
                    data-testid={`popular-use-local-${item.id}`}
                    className="btn-ghost btn-sm shrink-0 text-xs text-emerald-300"
                  >
                    Use local folder
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}

        {showOauthNeeds ? (
          <OAuthNeedsBlock
            message={needsApp!}
            provider={item.provider}
            appName={item.name}
            fallbackHref={`/settings?section=connections-apps&connect=${encodeURIComponent(item.id)}`}
            fallbackLabel={POPULAR_OPEN_DIRECTORY}
            testId={`oauth-app-modal-${item.id}`}
            onSaved={() => {
              if (!mountedRef.current) return;
              setNeedsApp(null);
              setOauthSaved(true);
              void onConnected();
            }}
          />
        ) : item.connect_via === "oauth" && oauthSaved ? (
          <p
            role="status"
            data-testid="popular-oauth-saved-note"
            className="rounded-lg border border-emerald-400/25 bg-emerald-400/[0.06] px-3 py-2 text-xs text-emerald-300"
          >
            Saved. Press Connect to sign in.
          </p>
        ) : item.needs ? (
          <p className="rounded-lg border border-amber-400/20 bg-amber-400/10 px-3 py-2 text-xs text-amber-200/90">
            {item.needs}
          </p>
        ) : null}

        <form onSubmit={(e) => void submitConnect(e)} className="space-y-3">
          {!showOauthNeeds && (
            <ConnectorFieldInputs
              connectVia={item.connect_via}
              appName={item.name}
              fields={item.fields ?? []}
              values={values}
              onChange={(name, value) => setValues((prev) => ({ ...prev, [name]: value }))}
              idPrefix="popular-field"
            />
          )}

          {err && (
            <p role="alert" className="text-xs text-rose-400" data-testid="popular-connect-error">
              {err}
            </p>
          )}

          <div className="flex items-center justify-between gap-2 pt-2">
            {safeDocsUrl ? (
              <a
                href={safeDocsUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-200"
              >
                <span>Docs</span>
                <ExternalLink size={12} aria-hidden />
              </a>
            ) : (
              <span />
            )}

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="btn-ghost btn-sm"
                disabled={submitting}
              >
                Cancel
              </button>
              {showOauthNeeds && !item.provider ? (
                <Link
                  href={`/settings?section=connections-apps&connect=${encodeURIComponent(item.id)}`}
                  className="btn-accent btn-sm"
                >
                  {POPULAR_OPEN_DIRECTORY}
                </Link>
              ) : !showOauthNeeds ? (
                <button
                  type="submit"
                  disabled={submitting}
                  data-testid="popular-connect-submit"
                  className="btn-accent btn-sm"
                >
                  {submitting
                    ? "Adding…"
                    : item.hosted
                      ? POPULAR_SIGNIN_BTN
                      : POPULAR_CONNECT_BTN}
                </button>
              ) : null}
            </div>
          </div>
        </form>
      </div>
    </Modal>
  );
}
