"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import {
  Plug,
  FlaskConical,
  Settings2,
  Power,
  CheckCircle2,
  Plus,
  Save,
} from "lucide-react";
import { post, ApiError } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import type { Integration, IntegrationTestResult } from "@/lib/types";
import {
  Card,
  Badge,
  Dot,
  OfflineHint,
  Empty,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  LoaderInline,
} from "@/components/ui";
import { CALM_ACTION } from "@/components/connections/endpointChip";
import { fillInFirst } from "@/lib/whyDisabled";
import { DisabledNote } from "@/components/DisabledNote";

/* -------------------------------------------------------------------------- */

function IntegrationCard({
  integ,
  onChanged,
}: {
  integ: Integration;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState<"enable" | "configure" | "test" | null>(null);
  const busyRef = useRef(false);
  const [showConfig, setShowConfig] = useState(false);
  // v1.459.0: the box opens on what is SAVED (it opened on "{}", and a Save
  // then dropped the address and how the key is sent). The daemon also keeps
  // the sign-in settings a save does not name (routes/comm
  // ``merged_integration_config``).
  const [config, setConfig] = useState(() => savedConfigText(integ.config));
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [test, setTest] = useState<IntegrationTestResult | null>(null);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevIdRef = useRef(integ.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevIdRef.current === integ.id) return;
    prevIdRef.current = integ.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(null);
    setShowConfig(false);
    setConfig(savedConfigText(integ.config));
    setError(null);
    setNote(null);
    setTest(null);
  }, [integ.id, integ.config]);

  const requiredSecrets = Array.isArray(integ.required_secrets) ? integ.required_secrets : [];

  async function toggleEnable() {
    if (busyRef.current || busy !== null) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy("enable");
    setError(null);
    try {
      await post(`/integrations/${encodeURIComponent(integ.id)}/enable`, {
        enabled: !integ.enabled,
      });
      if (!mountedRef.current || genRef.current !== mine) return;
      onChanged();
    } catch (err) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(null);
      }
    }
  }

  async function saveConfig() {
    if (busyRef.current || busy !== null) return;
    setError(null);
    setNote(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(config || "{}");
    } catch {
      setError("Config must be valid JSON.");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setError("Config must be a JSON object.");
      return;
    }
    busyRef.current = true;
    const mine = genRef.current;
    setBusy("configure");
    try {
      await post(`/integrations/${encodeURIComponent(integ.id)}/configure`, { config: parsed });
      if (!mountedRef.current || genRef.current !== mine) return;
      setNote("Configuration saved.");
      setShowConfig(false);
      onChanged();
    } catch (err) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(null);
      }
    }
  }

  async function runTest() {
    if (busyRef.current || busy !== null) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy("test");
    setError(null);
    setTest(null);
    try {
      const res = await post<IntegrationTestResult>(
        `/integrations/${encodeURIComponent(integ.id)}/test`,
      );
      if (!mountedRef.current || genRef.current !== mine) return;
      setTest(res);
    } catch (err) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(null);
      }
    }
  }

  return (
    <Card hover>
      <div className="flex items-start justify-between gap-3">
        {/* v1.314.0 (UX wave 2): the integration id (and its kind) are a
            record, not a heading — they moved into this title. */}
        <div className="min-w-0" title={`Connection id: ${integ.id} · kind: ${integ.kind}`}>
          <div className="flex items-center gap-2">
            <Dot on={integ.enabled && integ.configured} />
            <h3 className="truncate text-sm font-semibold text-zinc-100">
              {integ.display_name}
            </h3>
          </div>
        </div>{" "}
        {/* v1.314.0: ONE plain state where the kind pill was. "Disabled" + an
            amber "Unconfigured" made a never-touched default read as an
            error. (The space above keeps the name and the state two words
            for anything reading the text.) */}
        {integ.configured ? (
          integ.enabled ? (
            <Badge variant="calm" value="Ready" tone="green" />
          ) : (
            <Badge variant="calm" value="Off" tone="slate" />
          )
        ) : (
          <Badge variant="calm" value="Not set up yet" tone="slate" keepCase />
        )}
      </div>
      {!integ.configured && (
        <p className="mt-2 text-[11px] text-zinc-500">Press Configure to set it up.</p>
      )}

      {requiredSecrets.length > 0 && (
        <div className="mt-3">
          <div className="text-[12px] font-medium text-zinc-400">
            Required secrets
          </div>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {requiredSecrets.map((s) => (
              <span
                key={s}
                className="rounded-md border border-white/10 bg-white/[0.03] px-2 py-0.5 font-mono text-[11px] text-zinc-300"
              >
                {s}
              </span>
            ))}
          </div>
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" onClick={toggleEnable} disabled={busy !== null} className={CALM_ACTION}>
          {busy === "enable" ? (
            <LoaderInline />
          ) : (
            <>
              <Power size={13} /> {integ.enabled ? "Disable" : "Enable"}
            </>
          )}
        </button>
        <button
          type="button"
          onClick={() => {
            if (!showConfig) setConfig(savedConfigText(integ.config));
            setShowConfig((v) => !v);
          }}
          disabled={busy !== null}
          className={CALM_ACTION}
        >
          <Settings2 size={13} /> Configure
        </button>
        <button type="button" onClick={runTest} disabled={busy !== null} className={CALM_ACTION}>
          {busy === "test" ? (
            <LoaderInline />
          ) : (
            <>
              <FlaskConical size={13} /> Test
            </>
          )}
        </button>
      </div>

      {showConfig && (
        <div className="mt-3 space-y-2">
          <label className="block text-[12px] font-medium text-zinc-400">
            Config (JSON)
          </label>
          <textarea
            aria-label="Config (JSON)"
            value={config}
            onChange={(e) => setConfig(e.target.value)}
            rows={5}
            spellCheck={false}
            className="field resize-y font-mono text-xs"
          />
          <p data-testid={`integ-config-kept-${integ.id}`} className="text-[11px] leading-relaxed text-zinc-500">
            {CONFIG_KEPT_WORDS}
          </p>
          <button type="button" onClick={saveConfig} disabled={busy === "configure"} className="btn-accent px-3 py-1.5 text-xs">
            {busy === "configure" ? <LoaderInline label="Saving…" /> : "Save config"}
          </button>
        </div>
      )}

      {test && (
        <div className="mt-3">
          {test.ok ? (
            <SuccessNote>
              <span className="inline-flex items-center gap-1.5">
                <CheckCircle2 size={14} /> {test.detail || "Connection OK."}
              </span>
            </SuccessNote>
          ) : (
            <ErrorNote>{test.detail || "Test failed."}</ErrorNote>
          )}
        </div>
      )}
      {note && (
        <div className="mt-3">
          <SuccessNote>{note}</SuccessNote>
        </div>
      )}
      {error && (
        <div className="mt-3">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}
    </Card>
  );
}

/** v1.459.0: what the Config box says under it. */
export const CONFIG_KEPT_WORDS =
  "The key and how it is sent are kept unless you change them here; set one to null to remove it.";

/** The saved config as the box's starting text (empty braces when nothing is saved). */
export function savedConfigText(config: Record<string, unknown> | undefined): string {
  if (!config || typeof config !== "object" || Array.isArray(config) || Object.keys(config).length === 0) {
    return "{\n  \n}";
  }
  try {
    return JSON.stringify(config, null, 2);
  } catch {
    return "{\n  \n}";
  }
}

/* -------------------------------------------------------------------------- */
/*  Add a custom REST integration                                              */
/* -------------------------------------------------------------------------- */

/** v1.455.0 (Wave H item 31): the daemon's `integrations/builtin.AUTH_KINDS`
 *  (pinned equal by tests/test_wave_h_connections_v1455.py). */
export type KeyIn = "bearer" | "header" | "basic";
export const KEY_IN_CHOICES: ReadonlyArray<{ value: KeyIn; label: string }> = [
  { value: "bearer", label: "As a bearer token" },
  { value: "header", label: "In a header the service names" },
  { value: "basic", label: "As a username and password" },
];

function AddIntegrationForm({
  onCancel,
  onAdded,
}: {
  onCancel: () => void;
  onAdded: (name: string) => void;
}) {
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [description, setDescription] = useState("");
  const [token, setToken] = useState("");
  // v1.455.0 (readiness Wave H item 31): how calls carry the key — a bearer
  // token (the default, and every service saved before), a header the
  // service names, or a username and password sign-in.
  const [keyIn, setKeyIn] = useState<KeyIn>("bearer");
  const [header, setHeader] = useState("");
  const [user, setUser] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      busyRef.current = false;
    };
  }, []);

  const canSubmit = name.trim() !== "" && baseUrl.trim() !== "" && !busy;
  // v1.450.0 (Wave D, item 38): a greyed Add names the boxes it waits for.
  const addWhy = busy
    ? null
    : fillInFirst(
        [name.trim() ? "" : "Name", baseUrl.trim() ? "" : "Base URL"],
        "add the service",
      );

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busyRef.current || busy) return;
    if (!name.trim() || !baseUrl.trim()) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const body: {
        name: string;
        base_url: string;
        description?: string;
        auth_token?: string;
        auth_kind?: KeyIn;
        auth_header?: string;
        auth_user?: string;
      } = { name: name.trim(), base_url: baseUrl.trim() };
      if (description.trim()) body.description = description.trim();
      if (token.trim()) {
        body.auth_token = token.trim();
        // The way only rides with a key (no key = nothing travels); bearer is
        // the daemon's default, so an unchanged form sends what it always did.
        if (keyIn === "header") {
          body.auth_kind = "header";
          body.auth_header = header.trim();
        } else if (keyIn === "basic") {
          body.auth_kind = "basic";
          body.auth_user = user.trim();
        }
      }
      await post("/integrations", body);
      if (!mountedRef.current) return;
      // Success: hand the name up so the page can note it, reload and close.
      onAdded(name.trim());
    } catch (err) {
      if (!mountedRef.current) return;
      // Keep the form (and its values) open so the user can fix and retry.
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <Card>
      <form onSubmit={submit} className="space-y-4">
        <div className="flex items-center gap-2 text-sm font-semibold text-zinc-100">
          <Plug size={15} className="text-accent-soft" /> New web service
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label
              htmlFor="add-integ-name"
              className="block text-[12px] font-medium text-zinc-400"
            >
              Name
            </label>
            <input
              id="add-integ-name"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Acme CRM"
              autoComplete="off"
              autoFocus
              className="field text-sm"
            />
          </div>
          <div className="space-y-1.5">
            <label
              htmlFor="add-integ-url"
              className="block text-[12px] font-medium text-zinc-400"
            >
              Base URL
            </label>
            <input
              id="add-integ-url"
              type="text"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="https://api.example.com"
              autoComplete="off"
              className="field font-mono text-sm"
            />
          </div>
        </div>

        <div className="space-y-1.5">
          <label
            htmlFor="add-integ-desc"
            className="block text-[12px] font-medium text-zinc-400"
          >
            Description <span className="text-zinc-600">(optional)</span>
          </label>
          <input
            id="add-integ-desc"
            type="text"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="What this connection is for"
            autoComplete="off"
            className="field text-sm"
          />
        </div>

        <div className="space-y-1.5">
          <label
            htmlFor="add-integ-token"
            className="block text-[12px] font-medium text-zinc-400"
          >
            API key <span className="text-zinc-600">(optional)</span>
          </label>
          <input
            id="add-integ-token"
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="••••••••"
            autoComplete="off"
            className="field font-mono text-sm"
          />
          <p className="text-[11px] leading-relaxed text-zinc-500">
            Kept encrypted on this PC and never shown again; leave blank for public APIs.
          </p>
        </div>

        {token.trim() !== "" && (
          <div data-testid="add-integ-key-in" className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label htmlFor="add-integ-key-in" className="block text-[12px] font-medium text-zinc-400">
                How the key is sent
              </label>
              <select
                id="add-integ-key-in"
                value={keyIn}
                onChange={(e) => setKeyIn(e.target.value as KeyIn)}
                className="field text-sm"
              >
                {KEY_IN_CHOICES.map((c) => (
                  <option key={c.value} value={c.value}>
                    {c.label}
                  </option>
                ))}
              </select>
            </div>
            {keyIn === "header" && (
              <div className="space-y-1.5">
                <label htmlFor="add-integ-header" className="block text-[12px] font-medium text-zinc-400">
                  Header name
                </label>
                <input
                  id="add-integ-header"
                  type="text"
                  value={header}
                  onChange={(e) => setHeader(e.target.value)}
                  placeholder="X-API-Key"
                  autoComplete="off"
                  spellCheck={false}
                  className="field font-mono text-sm"
                />
              </div>
            )}
            {keyIn === "basic" && (
              <div className="space-y-1.5">
                <label htmlFor="add-integ-user" className="block text-[12px] font-medium text-zinc-400">
                  Username
                </label>
                <input
                  id="add-integ-user"
                  type="text"
                  value={user}
                  onChange={(e) => setUser(e.target.value)}
                  autoComplete="off"
                  spellCheck={false}
                  className="field text-sm"
                />
                <p className="text-[11px] leading-relaxed text-zinc-500">The key above is the password.</p>
              </div>
            )}
          </div>
        )}

        {error && <ErrorNote>{error}</ErrorNote>}

        <div className="flex items-center gap-2">
          <button type="submit" disabled={!canSubmit} title={addWhy ?? undefined} className="btn-accent px-3 py-1.5 text-xs">
            {busy ? (
              <LoaderInline label="Adding…" />
            ) : (
              <>
                <Save size={14} /> Add service
              </>
            )}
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
        <DisabledNote why={addWhy} testId="add-integ-why" />
      </form>
    </Card>
  );
}

/**
 * Direct REST hookups — the one thing the old Integrations page actually owned
 * (v1.100.0).
 *
 * Integrations and Connections were two sidebar entries for the same job, and
 * the directory half duplicated the sidebar. They are now ONE hub: this section
 * is rendered inside Connections, and /integrations redirects there. Kept as a
 * component rather than inlined so the Connections page doesn't grow past 1,900
 * lines — the same reason chat/page.tsx is hard to work in.
 *
 * v1.354.0 (G48): a hookup was a CONNECTION CHECK only. No tool could call
 * one, so the old "Connect any service that has an HTTP API" promised what
 * nothing delivered, and Test then said healthy. The page keeps it inside its
 * closed "More ways to connect (advanced)" fold.
 *
 * v1.357.0 (G84): Jarvis CAN call one now: `integrations/tools.RestCallTool`
 * (`rest_call`, ask tier) makes one call to a path under a saved service's
 * own address, armed in the streaming chat when a message names the service.
 * A read is an ordinary approval card; a write (POST/PUT/PATCH/DELETE) asks
 * every time. So the card is "Your web services" and its note says how to use
 * one from chat (never the word "hookup": the v13540 pin scans for it).
 */
export function RestHookups() {
  const { data, error, loading, reload } = useApi<{ integrations: Integration[] }>(
    "/integrations",
  );
  const offline = error && error.status === 0;
  const integrations = (Array.isArray(data?.integrations) ? data.integrations : []).filter(
    (integ) => integ && integ.id.toLowerCase() !== "mock" && integ.kind.toLowerCase() !== "mock",
  );
  const [showAdd, setShowAdd] = useState(false);
  const [added, setAdded] = useState<string | null>(null);

  if (offline) return null; // the page already shows one offline banner

  return (
    <Card
      title="Your web services"
      icon={<Plug size={15} />}
      right={
        <button
          type="button"
          onClick={() => {
            setShowAdd((v) => !v);
            setAdded(null);
          }}
          className={CALM_ACTION}
        >
          <Plus size={13} /> Add a service
        </button>
      }
    >
      <p
        data-testid="rest-hookups-note"
        className="mb-3 text-xs leading-relaxed text-zinc-500"
      >
        Save a web service&apos;s address, and its key if it needs one, then press Test
        to see that it answers. Jarvis can then use it from chat: name it in a message
        (like &ldquo;get contact 42 from Acme CRM&rdquo;) and it asks before it calls the
        service, and every time before it changes anything there. For a new ability of
        another kind, use{" "}
        <Link href="/tools?focus=add" className="font-medium text-accent-soft hover:text-accent">
          Add a tool
        </Link>
        .
      </p>

      {showAdd && (
        <div className="mb-4">
          <AddIntegrationForm
            onAdded={(name) => {
              setAdded(name);
              setShowAdd(false);
              reload();
            }}
            onCancel={() => setShowAdd(false)}
          />
        </div>
      )}
      {added && (
        <p className="mb-3 text-xs text-tone-success">Added {added}.</p>
      )}

      {loading && !data ? (
        <SkeletonRows rows={3} />
      ) : error && !data ? (
        <LoadFailedLine thing="Other connections" error={error} onRetry={reload} />
      ) : integrations.length === 0 ? (
        <Empty icon={<Plug size={22} />}>
          Nothing here yet. Most people never need this, because the tiles above cover the
          usual connections.
        </Empty>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {integrations.map((integ) => (
            <IntegrationCard key={integ.id} integ={integ} onChanged={reload} />
          ))}
        </div>
      )}
    </Card>
  );
}
