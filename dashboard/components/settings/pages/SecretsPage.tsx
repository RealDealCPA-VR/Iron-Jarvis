"use client";

import { useEffect, useRef, useState } from "react";
import { KeyRound, Plus, ShieldCheck, EyeOff } from "lucide-react";
import { post, del, ApiError } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import type { SecretMeta } from "@/lib/types";
import {
  Card,
  Badge,
  OfflineHint,
  Empty,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  LoaderInline,
  ConfirmButton,
} from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { PageGrid } from "@/components/PageGrid";
import { timeAgo } from "@/lib/format";
import { secretDescription, secretWords, type SecretApp } from "@/lib/secretLabels";

const KINDS = ["api_key", "oauth", "token", "password", "generic"];

/** v1.314.0 (UX wave 2): the words a user reads for each kind. The VALUE
 *  posted to /secrets stays the token in KINDS; a stored row keeps the raw
 *  kind in its title. An unknown kind shows as itself. */
const KIND_LABELS: Record<string, string> = {
  api_key: "API key",
  oauth: "OAuth token",
  token: "Access token",
  password: "Password",
  generic: "Other",
};
const kindLabel = (k: string) => KIND_LABELS[k] ?? k;

export default function SecretsPage() {
  const { data, error, loading, reload } = useApi<{ secrets: SecretMeta[] }>("/secrets");
  const offline = error && error.status === 0;
  const secrets = data?.secrets ?? [];
  // v1.358.0 (lane 8D): an app's key reads "<App>: <field label>" — the
  // names and labels from the Directory's own rows (one read; a failed one
  // leaves the rows as stored, never blank).
  const appsRead = useApi<{ connectors?: SecretApp[] }>("/connectors");
  const apps: SecretApp[] = Array.isArray(appsRead.data?.connectors) ? appsRead.data!.connectors! : [];

  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [kind, setKind] = useState("generic");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const deletingIdsRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);
  const [formError, setFormError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      deletingIdsRef.current.clear();
    };
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || busyRef.current) return;
    if (!name.trim() || !value.trim()) return;
    busyRef.current = true;
    setBusy(true);
    setFormError(null);
    setOk(null);
    try {
      await post("/secrets", {
        name: name.trim(),
        value,
        kind,
        description: description.trim(),
      });
      if (!mountedRef.current) return;
      setOk(`Secret "${name.trim()}" stored.`);
      setName("");
      setValue("");
      setDescription("");
      setKind("generic");
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  async function remove(secretName: string) {
    if (deletingIdsRef.current.has(secretName)) return;
    deletingIdsRef.current.add(secretName);
    setOk(null);
    try {
      await del(`/secrets/${encodeURIComponent(secretName)}`);
      if (!mountedRef.current) return;
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      deletingIdsRef.current.delete(secretName);
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Secrets"
          subtitle="Encrypted credential store. Values are write-only: they are never returned by the API or shown here."
        />
      </Reveal>
      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      <Reveal>
        <PageGrid cols={3}>
          <div className="lg:col-span-1">
            <Card title="Add secret" icon={<Plus size={15} />}>
              <form onSubmit={submit} className="space-y-3.5">
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Name
                  </label>
                  <input
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="openai_api_key"
                    className="field font-mono"
                  />
                </div>
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Value <span className="text-zinc-600">(write-only)</span>
                  </label>
                  <input
                    type="password"
                    value={value}
                    onChange={(e) => setValue(e.target.value)}
                    // v1.314.0: a row of dots read as "a value is already here".
                    placeholder="Paste the key or token"
                    className="field font-mono"
                    autoComplete="off"
                  />
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Kind
                    </label>
                    <select
                      aria-label="Secret kind"
                      value={kind}
                      onChange={(e) => setKind(e.target.value)}
                      className="field"
                    >
                      {KINDS.map((k) => (
                        <option key={k} value={k}>
                          {kindLabel(k)}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Description
                    </label>
                    <input
                      value={description}
                      onChange={(e) => setDescription(e.target.value)}
                      placeholder="optional"
                      className="field"
                    />
                  </div>
                </div>
                <button
                  type="submit"
                  disabled={busy || !name.trim() || !value.trim()}
                  className="btn-accent w-full"
                >
                  {busy ? <LoaderInline label="Storing…" /> : <><ShieldCheck size={14} /> Store secret</>}
                </button>
                {ok && <SuccessNote>{ok}</SuccessNote>}
                {formError && <ErrorNote>{formError}</ErrorNote>}
              </form>
            </Card>
          </div>

          <div className="lg:col-span-2">
            <Card
              title={`Stored secrets${secrets.length ? ` · ${secrets.length}` : ""}`}
              icon={<KeyRound size={15} />}
              right={
                <span className="flex items-center gap-1.5 text-[11px] text-zinc-500">
                  <EyeOff size={13} /> values never shown
                </span>
              }
            >
              {loading && !data ? (
                <SkeletonRows rows={5} />
              ) : error && !data ? (
                <LoadFailedLine thing="Stored secrets" error={error} onRetry={reload} />
              ) : secrets.length === 0 ? (
                <Empty
                  icon={<KeyRound size={24} />}
                  action={{ label: "Connect a model", href: "/connections" }}
                >
                  No secrets stored yet. Most people start by connecting a model.
                </Empty>
              ) : (
                <div className="-mx-1 overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b hairline text-[12px] font-medium text-zinc-400">
                        <th className="px-2 py-2.5 font-medium">Name</th>
                        <th className="px-2 py-2.5 font-medium">Kind</th>
                        <th className="px-2 py-2.5 font-medium">Description</th>
                        <th className="px-2 py-2.5 font-medium">Updated</th>
                        <th className="px-2 py-2.5 font-medium" />
                      </tr>
                    </thead>
                    <tbody>
                      {secrets.map((s) => {
                        // v1.358.0 (lane 8D): plain words for an app's key;
                        // the stored name (unchanged on disk) is its tooltip.
                        const words = secretWords(s.name, apps);
                        const description = secretDescription(s.description ?? "", words);
                        return (
                          <tr
                            key={s.name}
                            data-testid={`secret-row-${s.name}`}
                            className="border-b border-white/[0.04] align-middle last:border-0 hover:bg-white/[0.02]"
                          >
                            {words ? (
                              <td className="px-2 py-2.5 text-zinc-100" title={s.name}>
                                {words.label}
                              </td>
                            ) : (
                              <td className="px-2 py-2.5 font-mono text-zinc-100">{s.name}</td>
                            )}
                            <td className="px-2 py-2.5">
                              <span title={`Kind: ${s.kind}`}>
                                <Badge value={kindLabel(s.kind)} tone="cyan" keepCase />
                              </span>
                            </td>
                            <td className="max-w-xs truncate px-2 py-2.5 text-zinc-400">
                              {description || <span className="text-zinc-600">—</span>}
                            </td>
                            <td className="px-2 py-2.5 text-zinc-500">
                              {s.updated_at ? timeAgo(s.updated_at) : "—"}
                            </td>
                            <td className="px-2 py-2.5 text-right">
                              <ConfirmButton
                                onConfirm={() => remove(s.name)}
                                label="Delete"
                                title={`Delete secret "${words ? words.label : s.name}". This cannot be undone.`}
                              />
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </div>
        </PageGrid>
      </Reveal>
    </PageShell>
  );
}
