"use client";

import { useId, useRef, useState } from "react";
import {
  Webhook as WebhookIcon,
  ArrowDownLeft,
  ArrowUpRight,
  Play,
  Plus,
  X,
} from "lucide-react";
import { useApi } from "@/lib/useApi";
import { API_BASE, post, del, ApiError } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import type { Webhook, WebhookLastDelivery } from "@/lib/types";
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
  ConfirmButton,
  Code,
} from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import Link from "next/link";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { CopyIconButton } from "@/components/CopyIconButton";

function eventTypes(w: Webhook): string[] {
  const raw = w.event_types_json ?? (w as Record<string, unknown>).event_types;
  if (Array.isArray(raw)) return raw.map(String);
  if (typeof raw === "string" && raw.trim()) {
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed.map(String);
    } catch {
      return raw.split(",").map((s) => s.trim()).filter(Boolean);
    }
  }
  return [];
}

type Direction = "inbound" | "outbound";

function isLoopbackBase(base: string): boolean {
  try {
    const host = new URL(base).hostname.replace(/^\[|\]$/g, "").toLowerCase();
    return host === "127.0.0.1" || host === "localhost" || host === "::1";
  } catch {
    return false;
  }
}

function webhookExamples(loopback: boolean): string[] {
  const inbound = loopback
    ? ["A script or app on this PC tells Iron Jarvis something happened (a rule decides what to do)"]
    : [
        "A web form tells Iron Jarvis when someone fills it in (a rule decides what to do)",
        "GitHub tells Iron Jarvis when code is pushed",
      ];
  return [...inbound, "Iron Jarvis tells Zapier when a task finishes"];
}

const EVENT_CHIPS: { event: string; label: string }[] = [
  { event: "session.completed", label: "A task finishes" },
  { event: "workflow.completed", label: "A workflow finishes" },
];

export interface WebhooksPanelProps {
  embedded?: boolean;
  onOpenRules?: () => void;
}

interface WebhookTestFeedback {
  ok: boolean;
  text: string;
}

function readLastDelivery(w: Webhook): WebhookLastDelivery | null {
  const raw = w.last_delivery;
  if (!raw || typeof raw !== "object") return null;
  return raw as WebhookLastDelivery;
}

export function WebhooksPanel({ embedded = false, onOpenRules }: WebhooksPanelProps = {}) {
  const { data, error, loading, reload } = useApi<{ webhooks: Webhook[] }>("/webhooks");
  const offline = error && error.status === 0;
  const webhooks = data?.webhooks ?? [];
  const loopback = isLoopbackBase(API_BASE);
  const fid = useId();

  const [open, setOpen] = useState(false);
  const [slug, setSlug] = useState("");
  const [direction, setDirection] = useState<Direction>("inbound");
  const [targetUrl, setTargetUrl] = useState("");
  const [events, setEvents] = useState("");
  const [secretName, setSecretName] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [testingSlugs, setTestingSlugs] = useState<ReadonlySet<string>>(() => new Set());
  const testingSlugsRef = useRef<Set<string>>(new Set());
  const removingRef = useRef<Set<string>>(new Set());
  const [testFeedback, setTestFeedback] = useState<Record<string, WebhookTestFeedback>>({});

  const EMPTY_EVENTS_HINT =
    "Pick at least one event type for an outbound webhook, for example session.completed. With none listed, nothing would ever be sent.";

  async function remove(slugToRemove: string) {
    if (removingRef.current.has(slugToRemove)) return;
    removingRef.current.add(slugToRemove);
    setListError(null);
    try {
      await del(`/webhooks/${encodeURIComponent(slugToRemove)}`);
      reload();
    } catch (err) {
      setListError(err instanceof ApiError ? err.message : String(err));
    } finally {
      removingRef.current.delete(slugToRemove);
    }
  }

  async function testWebhook(w: Webhook) {
    if (testingSlugsRef.current.has(w.slug)) return;
    testingSlugsRef.current.add(w.slug);
    setTestingSlugs(new Set(testingSlugsRef.current));
    setListError(null);
    try {
      const res = await post<{
        ok?: boolean;
        direction?: string;
        signed?: boolean;
        blocked?: boolean;
        status_code?: number | null;
        error?: string;
        handler_active?: boolean;
        has_secret?: boolean;
        secret_missing?: boolean;
      }>(`/webhooks/${encodeURIComponent(w.slug)}/test`, {});
      const dir = (res?.direction || w.direction || "").toLowerCase();
      if (dir === "outbound") {
        const statusPart = typeof res?.status_code === "number" ? ` (HTTP ${res.status_code})` : "";
        const text = res?.ok
          ? `Test delivered${statusPart}${res.signed ? " · signed" : ""}.`
          : res?.blocked
            ? `Blocked${res.error ? `: ${res.error}` : "."}`
            : res?.error
              ? `Test failed${statusPart}: ${res.error}`
              : `Test failed${statusPart}.`;
        setTestFeedback((prev) => ({ ...prev, [w.slug]: { ok: Boolean(res?.ok), text } }));
        reload();
      } else {
        const ready = res?.handler_active !== false;
        const secretMissing = Boolean(res?.secret_missing);
        const failed = !res?.ok || secretMissing;
        const text = failed
          ? res?.error?.trim() ||
            (secretMissing
              ? "Stored signing secret was not found in Vault."
              : !ready
                ? "Listener inactive."
                : "Webhook check failed.")
          : !ready
            ? "Listener inactive."
            : res?.has_secret
              ? "Ready (signing secret set)."
              : "Ready (no signing secret; add one when app sign-in or remote access is on).";
        setTestFeedback((prev) => ({
          ...prev,
          [w.slug]: { ok: Boolean(res?.ok) && ready && !secretMissing, text },
        }));
      }
    } catch (err) {
      setTestFeedback((prev) => ({
        ...prev,
        [w.slug]: { ok: false, text: err instanceof ApiError ? err.message : String(err) },
      }));
    } finally {
      testingSlugsRef.current.delete(w.slug);
      setTestingSlugs(new Set(testingSlugsRef.current));
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busyRef.current || busy) return;
    if (!slug.trim()) return;
    if (direction === "outbound" && !targetUrl.trim()) {
      setFormError("Outbound webhooks need a target URL.");
      return;
    }
    const event_types = events
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (direction === "outbound" && event_types.length === 0) {
      setFormError(EMPTY_EVENTS_HINT);
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setFormError(null);
    setOk(null);
    try {
      await post("/webhooks", {
        slug: slug.trim(),
        direction,
        target_url: direction === "outbound" ? targetUrl.trim() : "",
        event_types,
        secret_name: secretName.trim(),
      });
      setOk(
        direction === "inbound"
          ? `Ready. Other apps can now send events to ${API_BASE}/webhooks/${slug.trim()}`
          : `Webhook "${slug.trim()}" added. Iron Jarvis will tell that app when those events happen.`,
      );
      setSlug("");
      setTargetUrl("");
      setEvents("");
      setSecretName("");
      setDirection("inbound");
      reload();
    } catch (err) {
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  const addButton = (
    <button
      type="button"
      onClick={() => setOpen((v) => !v)}
      className="btn-accent"
    >
      <Plus size={14} /> Add webhook
    </button>
  );

  const body = (
    <>
      {embedded && (
        <div className="flex flex-wrap items-center justify-between gap-2" data-testid="webhooks-panel-bar">
          <p className="text-sm text-zinc-400">
            Let other apps tell Iron Jarvis something happened (a rule decides what to do), or tell other apps when work finishes.
          </p>
          {addButton}
        </div>
      )}

      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      {open && (
        <Reveal>
          <Card title="Add webhook" icon={<Plus size={15} />}>
            <form onSubmit={submit} className="space-y-3.5">
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor={`${fid}-slug`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Name (used in the address)
                  </label>
                  <input
                    id={`${fid}-slug`}
                    value={slug}
                    onChange={(e) => setSlug(e.target.value)}
                    placeholder="github-push"
                    className="field font-mono"
                  />
                </div>
                <div>
                  <label htmlFor={`${fid}-direction`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Direction
                  </label>
                  <select
                    id={`${fid}-direction`}
                    aria-label="Direction"
                    value={direction}
                    onChange={(e) => setDirection(e.target.value as Direction)}
                    className="field"
                  >
                    <option value="inbound">Receive: another app tells Iron Jarvis something happened</option>
                    <option value="outbound">Send: tell another app when something finishes</option>
                  </select>
                </div>
              </div>

              {direction === "outbound" && (
                <div>
                  <label htmlFor={`${fid}-target`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Target URL
                  </label>
                  <input
                    id={`${fid}-target`}
                    value={targetUrl}
                    onChange={(e) => setTargetUrl(e.target.value)}
                    placeholder="https://example.com/hook"
                    className="field font-mono"
                  />
                </div>
              )}

              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor={`${fid}-events`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Event types
                  </label>
                  <input
                    id={`${fid}-events`}
                    value={events}
                    onChange={(e) => setEvents(e.target.value)}
                    placeholder="session.completed, workflow.completed"
                    className="field font-mono"
                  />
                  {direction === "outbound" && (
                    <div className="mt-1.5 flex flex-wrap gap-1.5">
                      {EVENT_CHIPS.map((c) => {
                        const listed = events
                          .split(",")
                          .map((x) => x.trim())
                          .includes(c.event);
                        return (
                          <button
                            key={c.event}
                            type="button"
                            disabled={listed}
                            title={c.event}
                            onClick={() =>
                              setEvents((v) => {
                                const t = v.trim().replace(/,$/, "");
                                return t ? `${t}, ${c.event}` : c.event;
                              })
                            }
                            className="rounded-full border border-white/10 px-2 py-0.5 text-[11px] text-zinc-300 transition-colors hover:border-accent/40 hover:text-accent-soft disabled:opacity-40"
                          >
                            + {c.label}
                          </button>
                        );
                      })}
                    </div>
                  )}
                  <div className="mt-1 text-[11px] text-zinc-600">
                    {direction === "outbound"
                      ? "Comma-separated. A sending webhook only sends the event types listed here, so pick at least one."
                      : "Comma-separated. Not needed when another app sends events here."}
                  </div>
                </div>
                <div>
                  <label htmlFor={`${fid}-secret`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    {direction === "inbound"
                      ? "Secret name (required when sign-in or remote access is on)"
                      : "Secret name (optional)"}
                  </label>
                  <input
                    id={`${fid}-secret`}
                    value={secretName}
                    onChange={(e) => setSecretName(e.target.value)}
                    placeholder="name of a stored secret"
                    className="field"
                  />
                  <div data-testid="webhooks-signing-hint" className="mt-1 text-[11px] text-zinc-500">
                    {direction === "inbound" ? (
                      <>
                        Unsigned requests are rejected when app sign-in is on or another computer sends them. Send{" "}
                        <code className="code-inline text-[10px]">X-IronJarvis-Signature</code> and{" "}
                        <code className="code-inline text-[10px]">X-IronJarvis-Timestamp</code>.
                      </>
                    ) : (
                      <>
                        When set, Iron Jarvis signs outgoing deliveries with{" "}
                        <code className="code-inline text-[10px]">X-IronJarvis-Signature</code>{" "}
                        (HMAC-SHA256 of the canonical JSON body).
                      </>
                    )}
                  </div>
                </div>
              </div>

              {direction === "inbound" && slug.trim() && (
                <div className="text-[11px] text-zinc-500">
                  The other app sends to:{" "}
                  <Code className="text-accent-soft">
                    {API_BASE}/webhooks/{slug.trim()}
                  </Code>
                </div>
              )}

              <div className="flex items-center gap-2">
                <button
                  type="submit"
                  disabled={busy || !slug.trim()}
                  className="btn-accent"
                >
                  {busy ? <LoaderInline label="Adding…" /> : <><Plus size={14} /> Add webhook</>}
                </button>
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 px-3 py-2 text-sm text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-200"
                >
                  <X size={14} /> Cancel
                </button>
              </div>
              {ok && <SuccessNote>{ok}</SuccessNote>}
              {formError && <ErrorNote>{formError}</ErrorNote>}
            </form>
          </Card>
        </Reveal>
      )}

      <Reveal>
        <Card>
          <div className="space-y-2 text-sm text-zinc-400">
            {webhooks.length > 0 && (
              <p>
                {loopback
                  ? "A webhook is an address other apps on this computer can call to tell Iron Jarvis something happened"
                  : "A webhook is an address other apps (a form, Zapier, GitHub) can call to tell Iron Jarvis something happened"}
                , or one Iron Jarvis calls to tell another app when work finishes.
              </p>
            )}
            <p className="text-[12px] text-zinc-500">
              Other apps send events (as a POST request) to{" "}
              <Code className="text-accent-soft">{API_BASE}/webhooks/&lt;name&gt;</Code>.
              {loopback && " Only programs on this computer can reach this address."}
            </p>
            <p className="text-[12px] text-zinc-500">
              To decide what happens when one arrives,{" "}
              {onOpenRules ? (
                <button
                  type="button"
                  onClick={onOpenRules}
                  className="text-accent-soft underline-offset-2 hover:underline"
                >
                  add a rule →
                </button>
              ) : (
                <Link href="/reflex" className="text-accent-soft underline-offset-2 hover:underline">
                  add a rule →
                </Link>
              )}
            </p>
          </div>
        </Card>
      </Reveal>

      <Reveal>
        <Card title={`Your webhooks${webhooks.length ? ` · ${webhooks.length}` : ""}`} icon={<WebhookIcon size={15} />}>
          {listError && <ErrorNote>{listError}</ErrorNote>}
          {loading && !data ? (
            <SkeletonRows rows={4} />
          ) : error && !data ? (
            <LoadFailedLine thing="Your webhooks" error={error} onRetry={reload} />
          ) : webhooks.length === 0 ? (
            <Empty
              icon={<WebhookIcon size={24} />}
              title="Connect another app"
              examples={webhookExamples(loopback)}
              action={{ label: "Add your first webhook", onClick: () => setOpen(true) }}
              secondary={
                onOpenRules
                  ? { label: "Most people want Rules instead →", onClick: onOpenRules }
                  : { label: "Most people want Rules instead →", href: "/reflex" }
              }
            >
              A webhook lets another app tell Iron Jarvis something happened (a rule decides what
              to do about it), or lets Iron Jarvis tell another app when work finishes.
            </Empty>
          ) : (
            <div className="-mx-1 overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b hairline text-[12px] font-medium text-zinc-400">
                    <th className="px-2 py-2.5 font-medium">Name</th>
                    <th className="px-2 py-2.5 font-medium">Direction</th>
                    <th className="px-2 py-2.5 font-medium">Address</th>
                    <th className="px-2 py-2.5 font-medium">Event types</th>
                    <th className="px-2 py-2.5 font-medium">Enabled</th>
                    <th className="px-2 py-2.5 font-medium"></th>
                  </tr>
                </thead>
                <tbody>
                  {webhooks.map((w) => {
                    const inbound = (w.direction ?? "").toLowerCase() === "inbound";
                    const evs = eventTypes(w);
                    const delivery = readLastDelivery(w);
                    const feedback = testFeedback[w.slug];
                    return (
                      <tr
                        key={w.slug}
                        className="border-b border-white/[0.04] align-top last:border-0 hover:bg-white/[0.02]"
                      >
                        <td className="px-2 py-2.5 font-mono text-zinc-100">
                          <div>{w.slug}</div>
                          {delivery && (
                            <div
                              data-testid={`webhook-last-delivery-${w.slug}`}
                              className={`mt-1 font-sans text-[11px] ${
                                delivery.ok ? "text-tone-success" : "text-tone-warn"
                              }`}
                              title={delivery.error || delivery.at || undefined}
                            >
                              {delivery.ok
                                ? `Last delivery: OK${typeof delivery.status_code === "number" ? ` (${delivery.status_code})` : ""}`
                                : delivery.blocked
                                  ? `Last delivery: Blocked${delivery.error ? `: ${delivery.error}` : ""}`
                                  : `Last delivery: Failed${typeof delivery.status_code === "number" ? ` (${delivery.status_code})` : ""}${delivery.error ? `: ${delivery.error}` : ""}`}
                              {delivery.at && (
                                <span className="ml-1 text-zinc-500" title={delivery.at}>
                                  · {timeAgo(delivery.at)}
                                </span>
                              )}
                            </div>
                          )}
                          {feedback && (
                            <div
                              role="status"
                              data-testid={`webhook-test-result-${w.slug}`}
                              className={`mt-1 font-sans text-[11px] ${
                                feedback.ok ? "text-tone-success" : "text-tone-warn"
                              }`}
                            >
                              {feedback.text}
                            </div>
                          )}
                        </td>
                        <td className="px-2 py-2.5">
                          <span className="inline-flex items-center gap-1.5">
                            {inbound ? (
                              <ArrowDownLeft size={13} className="text-accent-soft" />
                            ) : (
                              <ArrowUpRight size={13} className="text-violet-300" />
                            )}
                            <Badge value={w.direction || "—"} tone={inbound ? "cyan" : "violet"} />
                          </span>
                        </td>
                        <td className="max-w-xs px-2 py-2.5">
                          {inbound ? (
                            <span className="inline-flex max-w-full items-center gap-1">
                              <code
                                className="truncate font-mono text-[11px] text-zinc-400"
                                title={`POST ${API_BASE}/webhooks/${w.slug}`}
                              >
                                {API_BASE}/webhooks/{w.slug}
                              </code>
                              <CopyIconButton
                                text={`${API_BASE}/webhooks/${w.slug}`}
                                title="Copy address"
                              />
                            </span>
                          ) : (
                            <span className="block truncate font-mono text-[11px] text-zinc-400" title={w.target_url ?? ""}>
                              {w.target_url || "—"}
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-2.5">
                          {evs.length === 0 ? (
                            <span
                              className={inbound ? "text-zinc-600" : "text-amber-300/80"}
                              title={inbound ? undefined : "Remove it and add it again with at least one event type."}
                            >
                              {inbound ? "—" : "none: nothing is sent"}
                            </span>
                          ) : (
                            <div className="flex flex-wrap gap-1">
                              {evs.map((ev) => (
                                <span
                                  key={ev}
                                  className="rounded-md border border-white/10 bg-white/[0.03] px-1.5 py-0.5 font-mono text-[10px] text-zinc-300"
                                >
                                  {ev}
                                </span>
                              ))}
                            </div>
                          )}
                        </td>
                        <td className="px-2 py-2.5">
                          <Dot on={!!w.enabled} />
                        </td>
                        <td className="px-2 py-2.5 text-right">
                          <div className="inline-flex items-center gap-1.5">
                            <button
                              type="button"
                              disabled={testingSlugs.has(w.slug)}
                              onClick={() => void testWebhook(w)}
                              data-testid={`webhook-test-${w.slug}`}
                              title={`Test webhook ${w.slug}`}
                              className="btn-ghost btn-sm inline-flex items-center gap-1"
                            >
                              <Play size={11} aria-hidden />
                              {testingSlugs.has(w.slug) ? "Testing…" : "Test"}
                            </button>
                            <ConfirmButton
                              label="Remove"
                              onConfirm={() => remove(w.slug)}
                              title={`Remove webhook ${w.slug}`}
                            />
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </Reveal>
    </>
  );

  if (embedded) {
    return <div className="space-y-5" data-testid="webhooks-panel">{body}</div>;
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Webhooks"
          subtitle="Let other apps tell Iron Jarvis something happened (a rule decides what to do), or let Iron Jarvis tell other apps when work finishes."
          actions={addButton}
        />
      </Reveal>
      {body}
    </PageShell>
  );
}

export default WebhooksPanel;
