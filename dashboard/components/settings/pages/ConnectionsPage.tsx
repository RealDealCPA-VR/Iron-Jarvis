"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Blocks,
  Bot,
  Check,
  CheckCircle2,
  ChevronRight,
  Cloud,
  Compass,
  Cpu,
  ExternalLink,
  Gauge,
  Globe,
  HardDrive,
  KeyRound,
  Loader2,
  MessagesSquare,
  MoonStar,
  Pencil,
  Plug,
  PlugZap,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Star,
  Terminal,
  Wrench,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { LOCATION_CHANGE_EVENT } from "@/lib/relocated";
import { SETTINGS_OPEN_EVENT, type SettingsTarget } from "@/lib/settingsOpen";
import { get, post, put, patch, del, ApiError } from "@/lib/api";
import {
  EndpointModelPicker,
  EndpointProtocolChoice,
  PROTOCOL_BY_HAND,
  PROTOCOL_LABELS,
  type EndpointProtocol,
} from "@/components/connections/EndpointModelPicker";
import { LocalServerChips, useFetchModelsSoon } from "@/components/connections/LocalServerChips";
import { AntigravityRow } from "@/components/connections/AntigravityRow";
import { LocalServerRows } from "@/components/connections/LocalServerRows";
import type { LocalServerPreset } from "@/lib/localServerPresets";
import { useApi } from "@/lib/useApi";
import { useFocusRef } from "@/lib/useFocusRef";
import { useDaemon } from "@/lib/daemon";
import { OLLAMA_LOCAL_URL, isDemoDefault, providerDisplay, type HealthRow, type KeySaveAnswer } from "@/lib/onboarding";

/** v1.449.0 (item 25): what the card says under a key that failed its
 *  pre-save check (the chat door's own sentence). */
export const KEY_NOT_SAVED_NOTE = "Nothing was saved, and what answers you didn't change. Fix the key and press Connect again.";
import { subscriptionCliFor } from "@/lib/cliSignIn";
import { CliSignInPress } from "@/components/connections/CliSignInPress";
import { CliInstallPress, OllamaStarterPress, hasInstallJob } from "@/components/connections/InstallPresses";
import {
  OWN_ENDPOINT_LABEL,
  connectionTitle,
  isOwnEndpoint,
  unreachableNote,
  answeredWithErrorNote,
  modelServersCountLine,
  SHOW_SERVERS,
  HIDE_SERVERS,
  readModelServersOpen,
  writeModelServersOpen,
} from "@/lib/modelServers";
import type { Connection, ConnectionTestResult, OAuthStart } from "@/lib/types";

/** A user-added custom endpoint (a routable fleet node) as the card shows it. */
interface EndpointRow {
  id: string;
  label: string;
  /** True for the config-seeded slot (custom_base_url). It renders like any
   *  other endpoint now, but deleting it clears the Settings keys it derives
   *  from rather than removing a stored row. */
  seeded: boolean;
  base_url: string;
  default_model: string;
  api_key_name: string;
  /** v1.424.0 (D8): what the row's MODEL (its default model) can do BY ITSELF
   *  — a live check of it, its server's own statement, or not known (null).
   *  Read from the daemon's per-model answer (`model_capabilities`); an older
   *  daemon's one node-wide flag otherwise. */
  tool_use: boolean | null;
  vision: boolean | null;
  /** Where each answer came from ("checked" / "stated" / "" = not known). */
  caps: CapView;
  /** v1.329.0: the API the endpoint chats in ("openai" when absent). */
  protocol: EndpointProtocol;
}

/** The node fields we read out of GET /fleet's snapshot rows. */
interface EndpointNodeDump {
  id: string;
  label?: string;
  base_url?: string;
  source?: string;
  routable?: boolean;
  default_model?: string;
  api_key_name?: string;
  tool_use?: boolean | null;
  vision?: boolean | null;
  protocol?: string;
}

/** A `GET /fleet` row as the endpoint list reads it (v1.424.0: the per-model
 *  capabilities ride beside the node). */
interface EndpointFleetRow {
  node?: EndpointNodeDump;
  model_capabilities?: Record<string, CapView> | null;
}

/** POST /fleet/nodes/{id}/verify response (tool + vision capability probes). */
interface VerifyResult {
  tool_use: boolean | null;
  vision?: boolean | null;
  /** v1.424.0: the model the check asked. */
  model?: string;
  error?: string;
  /** v1.355.0: the server ANSWERED with an error (it was reached). */
  answered?: boolean;
}
import {
  Badge,
  Card,
  Code,
  OfflineHint,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  WarnNote,
  LoaderInline,
  ConfirmButton,
  type Tone,
} from "@/components/ui";
import { RestHookups } from "@/components/connections/RestHookups";
import { IronProxyCard } from "@/components/connections/IronProxyCard";
import {
  EnvelopeRowControls,
  MeasuredEndpoints,
  type MeasuredEntry,
} from "@/components/connections/EnvelopeCard";
import { CALM_ACTION, ENDPOINT_CHIP, ENDPOINT_CHIP_BUTTON } from "@/components/connections/endpointChip";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { ProviderMark } from "@/components/BrandGlyph";
import { DEMO_REPLIES } from "@/lib/demoWords";
// v1.420.0 (C6.6): a Test's answer in plain words, the probe text folded.
import { testWords, type ConnectionTestWords } from "@/lib/connectionTestWords";
import { DETAILS_WORDS } from "@/lib/failureActions";
// v1.424.0 (D8): one model's own tools / vision, in words.
import { capabilityOf, saveCheckWords, toolsChip, visionChip, type CapView } from "@/lib/modelCapability";
// v1.449.0 (readiness Wave C, items 22 + 24).
import { OAuthAppForm } from "@/components/connections/OAuthAppForm";
import { oauthRedirectAddress } from "@/lib/oauthApp";
import {
  DefaultImpactLine,
  defaultReplacedWords,
  fetchDefaultImpact,
  type DefaultImpact,
} from "@/components/connections/DefaultImpact";

/** v1.420.0 (C6.6): whose app id a sign-in needs — the card's name without
 *  its "(memory)" note ("Dropbox (memory)" → "Dropbox"). */
function appOwner(displayName: string): string {
  return displayName.replace(/\s*\([^)]*\)\s*$/, "") || displayName;
}

/* -------------------------------------------------------------------------- */
/*  Saved-endpoint row lines (v1.330.0, calm wave 12)                          */
/* -------------------------------------------------------------------------- */

/* A saved-endpoint row reads as three lines: the name and address, then the
 * tags (Anthropic, the model, vision, tools, the measured chip), then the
 * actions (Verify tools, Measure, Delete). The tags and the actions are both
 * borderless now, so on one shared line "Verify tools" read like a tag beside
 * the model, and in the narrow card "Measure" landed among the tags while
 * Delete wrapped alone. The measured chip and Measure come from ONE component
 * (EnvelopeRowControls), so the row stays one flex box and CSS `order` puts
 * every action after a full-width break: the visual order is the tags, the
 * break, the actions, then any note. Delete keeps to the right edge. */
const ROW_BREAK = "h-0 basis-full";
const ROW_ACTIONS_BREAK = `order-1 ${ROW_BREAK}`;
const ROW_ACTION = "order-2";
const ROW_NOTE = "order-3";
const ROW_REPORT = "order-4";

/* -------------------------------------------------------------------------- */
/*  Model report card (v1.169.0) — the evidence auto-tier judges on            */
/* -------------------------------------------------------------------------- */

/**
 * One row of GET /routing/quality: the router's OWN judgment of a local
 * (provider, model) — avg completion over evaluated sessions vs the user's
 * quality bar. `avg` is reported even below the evidence gate; `clears` is
 * the server's real gated verdict (same function `_local_oracle` consults).
 */
interface QualityRow {
  provider: string;
  model: string;
  task_class: string | null;
  avg: number | null;
  samples: number;
  bar: number;
  min_samples: number;
  clears: boolean;
}

/** The bar judges LOCAL models only — a report line on a cloud provider would
 *  imply it is being judged too. Mirrors providers/local.is_local_provider. */
function isLocalReportProvider(provider: string): boolean {
  return (
    provider === "ollama" ||
    provider === "custom" ||
    provider === "opencode-cli" ||
    provider.startsWith("fleet-")
  );
}

/**
 * Which providers get ENVELOPE surfaces (v1.201.0) — a narrower set than the
 * quality report. opencode-cli's models are local, but the backend treats
 * every *-cli provider as `trusted` (the CLI owns its own harness), so its
 * GET would answer "fully capable — no measurement needed" right beside a
 * quality line that may say the opposite: a frontier claim on an unmeasured
 * local model is the exact lie the provenance gating exists to prevent.
 * Envelope treatment for opencode-cli is future work — until then it gets NO
 * section, NO chip, NO Measure.
 */
function hasEnvelopeSurface(provider: string): boolean {
  return isLocalReportProvider(provider) && provider !== "opencode-cli";
}

/**
 * avg, displayed so it can never sit on the wrong side of the displayed bar.
 * toFixed(2) rounds 0.7477 to "0.75", which would read "avg 0.75 … below your
 * 0.75 bar" — the verdict is right (the server compares the unrounded value),
 * but the visible evidence would contradict it. Add decimals until the parsed
 * display agrees with `clears`; as a last resort round AWAY from the bar.
 */
function fmtAvg(row: QualityRow): string {
  const avg = row.avg ?? 0;
  for (let dp = 2; dp <= 4; dp++) {
    const s = avg.toFixed(dp);
    if ((Number(s) >= row.bar) === row.clears) return s;
  }
  const scaled = row.clears ? Math.ceil(avg * 100) : Math.floor(avg * 100);
  return (scaled / 100).toFixed(2);
}

/** True when a row carries a real gated verdict (enough evidence to judge). */
function isJudged(row: QualityRow): boolean {
  return row.samples >= row.min_samples && row.avg != null;
}

/** One task class's verdict, for the title tooltip — mirrors qualityLine's
 *  three states so the hover always carries the full per-class picture. */
function classVerdict(r: QualityRow): string {
  if (!isJudged(r)) {
    return `${r.task_class}: not enough evidence (${r.samples} of ${r.min_samples})`;
  }
  return `${r.task_class}: avg ${fmtAvg(r)} (${r.clears ? "clears" : "below the bar"})`;
}

/**
 * The compact report line — honest about which of the three states holds:
 * not enough evidence / below the bar (eligible work routes up) / clears.
 * The verdict word comes from the SERVER's `clears` (the router's own gated
 * check), never re-derived client-side.
 *
 * PER-CLASS HONESTY: the router never judges the aggregate — every live call
 * carries a task class ("chat" or the agent type), so the aggregate verdict is
 * a synthetic judgment no request ever receives. When judged classes DISAGREE
 * with it, a single categorical consequence would be false for some of them
 * (the exact state-collapse v1.165.0 forbids) — render the consequence per
 * class instead, and drop the categorical claim.
 */
function qualityLine(row: QualityRow, classRows: QualityRow[] = []): string {
  if (!isJudged(row)) {
    return `not enough evidence yet (${row.samples} of ${row.min_samples} session${
      row.min_samples === 1 ? "" : "s"
    })`;
  }
  const avg = fmtAvg(row);
  const n = `${row.samples} session${row.samples === 1 ? "" : "s"}`;
  const judged = classRows.filter(isJudged);
  const cleared = judged.filter((r) => r.clears).map((r) => String(r.task_class));
  const failed = judged.filter((r) => !r.clears).map((r) => String(r.task_class));
  const diverges = row.clears ? failed.length > 0 : cleared.length > 0;
  if (diverges) {
    const parts: string[] = [];
    if (cleared.length > 0) {
      parts.push(
        `clears your ${row.bar} bar for ${cleared.join(", ")} work, which can stay local`,
      );
    }
    if (failed.length > 0) {
      parts.push(
        `${cleared.length > 0 ? "below it" : `below your ${row.bar} bar`} for ${failed.join(
          ", ",
        )} work, which routes up`,
      );
    } else {
      // Any class not demonstrably clearing routes up (no evidence => the
      // router does not prefer local) — say so instead of implying the
      // clearing classes speak for everything.
      parts.push("other eligible work routes up");
    }
    return `avg ${avg} over ${n}: ${parts.join("; ")}`;
  }
  return row.clears
    ? `avg ${avg} over ${n}: clears your ${row.bar} bar, so eligible work can stay local`
    : `avg ${avg} over ${n}: below your ${row.bar} bar, so eligible work routes up`;
}

/**
 * The report line(s) for ONE local provider — one line per model the router
 * judges. The line renders from the aggregate row, but its CONSEQUENCE is
 * qualified per task class when the class verdicts diverge (see qualityLine),
 * and the tooltip always carries every class's verdict.
 * Renders nothing for cloud providers or when the report has no rows.
 */
function ModelReportLine({
  rows,
  provider,
  surface,
}: {
  rows: QualityRow[];
  provider: string;
  /** Distinguishes the testid when the same provider's line renders on more
   *  than one surface (its ConnectionCard vs the CLI-tools row) — duplicate
   *  testids on one page would make either instance unaddressable. */
  surface?: string;
}) {
  if (!isLocalReportProvider(provider)) return null;
  const mine = rows.filter(
    (r) => r.provider === provider && r.task_class == null,
  );
  if (mine.length === 0) return null;
  return (
    <div
      className="mt-1 space-y-0.5"
      data-testid={`model-report-${surface ? `${surface}-` : ""}${provider}`}
    >
      {mine.map((r) => {
        const classRows = rows.filter(
          (c) =>
            c.provider === provider &&
            c.model === r.model &&
            c.task_class != null,
        );
        const detail = classRows.map(classVerdict).join("; ");
        return (
          <div key={r.model || "_"}>
            <p
              title={`Auto-tier judges local models on the average completion score of their evaluated sessions. Below the bar (or without enough evidence), eligible work routes to a stronger model. Tune the bar in Settings.${
                detail ? ` Per task class: ${detail}.` : ""
              }`}
              className="flex items-start gap-1 text-[11px] leading-relaxed text-zinc-500"
            >
              <Gauge size={10} className="mt-0.5 shrink-0 text-zinc-600" />
              <span className="min-w-0">
                {mine.length > 1 && r.model ? (
                  <span className="font-mono text-zinc-400">{r.model}: </span>
                ) : null}
                {qualityLine(r, classRows)}
              </span>
            </p>
            {/* Envelope measurements moved OUT of the tiles (v1.204.0, live
                user feedback: they made the cards enormous) — they render in
                the MeasuredEndpoints section below the connect cards. The
                Measure button + provenance chip stay on the endpoint rows. */}
          </div>
        );
      })}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Per-provider presentation (the /connections payload carries no help text)  */
/* -------------------------------------------------------------------------- */

interface ProviderMeta {
  icon: LucideIcon;
  /** Tailwind text color for the icon tile. */
  tint: string;
  /** Where to get an API key (api_key providers). */
  keyUrl?: string;
  keyLabel?: string;
  placeholder?: string;
  /** Where OAuth app credentials come from (oauth providers). */
  docsUrl?: string;
  docsLabel?: string;
}

const META: Record<string, ProviderMeta> = {
  anthropic: {
    icon: Sparkles,
    tint: "text-tone-warn",
    keyUrl: "https://console.anthropic.com/settings/keys",
    keyLabel: "console.anthropic.com",
    placeholder: "sk-ant-…",
  },
  openai: {
    icon: Bot,
    tint: "text-tone-success",
    keyUrl: "https://platform.openai.com/api-keys",
    keyLabel: "platform.openai.com",
    placeholder: "sk-…",
  },
  google: {
    icon: Globe,
    tint: "text-tone-info",
    // v1.355.0 (G46): Gemini takes an API key — the one most users have, from
    // Google AI Studio. The account login (Cloud Console app) stays below it.
    keyUrl: "https://aistudio.google.com/apikey",
    keyLabel: "Google AI Studio",
    // A new AI Studio key starts "AQ." (since 2026-05-28); an older one "AIza".
    placeholder: "AQ.… or AIza…",
    docsUrl: "https://console.cloud.google.com/apis/credentials",
    docsLabel: "Google Cloud Console",
  },
  xai: {
    icon: Zap,
    tint: "text-tone-violet",
    keyUrl: "https://console.x.ai",
    keyLabel: "console.x.ai",
    placeholder: "xai-…",
  },
  openrouter: {
    icon: PlugZap,
    tint: "text-tone-danger",
    keyUrl: "https://openrouter.ai/settings/keys",
    keyLabel: "openrouter.ai",
    placeholder: "sk-or-…",
  },
  custom: {
    icon: Cpu,
    tint: "text-tone-info",
    placeholder: "key (optional for local servers)",
  },
  mock: { icon: MoonStar, tint: "text-tone-warn" },
  quickbooks_online: {
    icon: Globe,
    tint: "text-tone-success",
    docsUrl: "https://developer.intuit.com/app/developer/qbo/docs/develop/authentication-and-authorization/oauth-2.0",
    docsLabel: "Intuit Developer Portal",
  },
  sharefile: {
    icon: Globe,
    tint: "text-tone-info",
    docsUrl: "https://api.sharefile.com/docs/",
    docsLabel: "ShareFile API portal",
  },
  docusign: {
    icon: Globe,
    tint: "text-tone-violet",
    docsUrl: "https://developers.docusign.com/platform/auth/",
    docsLabel: "DocuSign Apps and Keys",
  },
};

function metaFor(provider: string): ProviderMeta {
  return META[provider] ?? { icon: Cpu, tint: "text-zinc-300" };
}

/**
 * v1.316.0 (UX wave 4, oauth-cards-hidden-dev-setup): the daemon now says
 * whether an account login could START (`oauth_client_configured`, a bool —
 * never the id). Additive and local here: an older daemon sends nothing, and
 * then the card keeps today's "Log in with your account".
 */
type ConnRow = Connection & { oauth_client_configured?: boolean };

/**
 * v1.316.0 (UX wave 4, connections-model-path-buried): the cards came in the
 * daemon's alphabetical order — AI models, memory drives and creative media
 * mixed in one grid, so someone who came to "connect a model" read ten equal
 * cards. Grouped now, AI models first. An UNKNOWN provider lands in AI models
 * (most new providers are models), so no card is ever dropped; every card
 * keeps its `conn-card-${provider}` id (deep links and Fleet target it).
 */
type ConnGroupKey = "ai" | "drives" | "creative" | "practice";
const CONN_GROUPS: { key: ConnGroupKey; title: string; hint: string }[] = [
  { key: "ai", title: "AI models", hint: "Where answers come from." },
  {
    key: "drives",
    title: "Cloud drives for memory",
    hint: "Files Jarvis can search and remember.",
  },
  { key: "creative", title: "Creative media", hint: "Images, video and audio." },
  {
    key: "practice",
    title: "Practice & tax apps",
    hint: "Accounting, client files and e-signature accounts. Credentials stay in the vault; live tools are not wired yet.",
  },
];
const GROUP_OF: Record<string, ConnGroupKey> = {
  dropbox: "drives",
  google_drive: "drives",
  onedrive: "drives",
  box: "drives",
  pixio: "creative",
  quickbooks_online: "practice",
  taxdome: "practice",
  karbon: "practice",
  sharefile: "practice",
  docusign: "practice",
};
/** Order inside AI models: the big model makers first, your own endpoint
 *  last. A fixed order (not "connected first"), so a card never jumps away
 *  from under the pointer the moment it connects. */
const AI_ORDER = ["anthropic", "openai", "google", "xai", "openrouter", "custom"];
function groupOf(provider: string): ConnGroupKey {
  return GROUP_OF[provider] ?? "ai";
}
function aiRank(provider: string): number {
  if (provider === "mock") return AI_ORDER.length + 2;
  const i = AI_ORDER.indexOf(provider);
  return i === -1 ? AI_ORDER.length + 1 : i;
}
/** The drives the Directory also connects under the SAME connection id
 *  (its connectors use provider=google_drive / onedrive / dropbox), so the
 *  card can say it is one connection in two places. */
const DIRECTORY_DRIVES = new Set(["dropbox", "google_drive", "onedrive"]);

/** The address a user-registered app must allow as its redirect — the
 *  platform resolver's default (`platform.py`; a
 *  `<provider>_oauth_redirect_uri` secret overrides it). */
function oauthCallback(provider: string): string {
  // v1.449.0: the ONE address (lib/oauthApp, pinned to the daemon's).
  return oauthRedirectAddress(provider);
}

/* -------------------------------------------------------------------------- */
/*  Status pill                                                                */
/* -------------------------------------------------------------------------- */

/** The CLI a keyless provider is served through ("claude-cli"), else null —
 *  read off the daemon's `source` so this page and /health agree (v1.230.0). */
function inheritedVia(conn: Pick<Connection, "source">): string | null {
  const m = /^inherited from (\S+)/.exec(conn.source ?? "");
  return m ? m[1] : null;
}

/** How a CONNECTED card's credential was made (v1.355.0 fix round). The row's
 *  `method` is the spec's primary way — "api_key" for Google since Gemini
 *  takes an AI Studio key — so a user who connected Google through the
 *  account login would read "API key". The daemon's additive `connected_via`
 *  (registry status rows: the stored record's own method) says which; an
 *  older daemon sends none and the card keeps `method`, exactly as before. */
export function authMethodShown(
  conn: Pick<Connection, "method" | "connected"> & { connected_via?: string },
): Connection["method"] {
  const via = conn.connected_via;
  if (conn.connected && (via === "oauth" || via === "api_key")) return via;
  return conn.method;
}

function StatusPill({ conn }: { conn: Connection }) {
  let tone: Tone;
  let label: string;
  // A connection that loaded ZERO tools is not usable, however green it looks
  // (v1.172.0): MCP tools load once at daemon boot, so a server added since
  // startup — or one whose command failed to launch — delivers nothing while
  // the old flat "Connected" badge insisted it was fine. That badge is exactly
  // what hid a dark wiki from a user who then found Jarvis "blind as a bat".
  if (conn.status === "no_tools") {
    tone = "amber";
    label = "0 tools · restart";
  } else if (conn.connected && groupOf(conn.provider) === "practice") {
    tone = "amber";
    label = "Saved · no tools yet";
  } else if (conn.connected) {
    tone = "green";
    // Inherited (v1.230.0, U5): connected THROUGH the logged-in CLI, no key
    // stored here — say so, instead of "Not connected" under an available
    // provider (the audit's live finding).
    // v1.314.0 (UX wave 2): the product the user signed in to ("Claude
    // Code"), never the daemon's CLI id ("claude-cli"), and still told apart
    // from a key stored here ("Connected"). The raw `source` rides the title.
    const via = inheritedVia(conn);
    // v1.354.0 (G47): a keyless model server of the user's own that answers
    // is connected with nothing stored here; the card said "Not connected"
    // while that very endpoint answered every chat.
    label = isOwnEndpoint(conn)
      ? OWN_ENDPOINT_LABEL
      : via
        ? `Connected · via ${providerDisplay(via)}`
        : "Connected";
  } else if (conn.status === "needs_auth") {
    tone = "amber";
    label = "Needs auth";
  } else {
    tone = "slate";
    label = "Not connected";
  }
  // v1.330.0 (calm L2): the calm Badge, no border and no fill; only the dot
  // carries the tone (amber for no_tools even though `connected` stays true).
  // whitespace-nowrap (v1.314.0): the inherited label wrapped to two lines on
  // desktop and three on a phone.
  return (
    <Badge
      variant="calm"
      data-testid="conn-status-pill"
      title={conn.source || undefined}
      value={label}
      tone={tone}
      keepCase
      className="whitespace-nowrap"
    />
  );
}

/* v1.329.0 (calm J3): the ONE quiet chip a saved-endpoint row draws its tags
   with (the Anthropic tag, the model, tools / vision) lives in
   components/connections/endpointChip.ts since K2, so EnvelopeCard's
   measurement chip wears the same shell. Only a small mark inside carries a
   tone token (a check for a verified yes, a dot for a "no" that sends work
   elsewhere).
   v1.330.0 (calm M3): that shell is now the calm Badge's (no hairline), and
   every secondary action on this page (Make default, Test, Verify tools,
   Use an API key instead, Cancel, Rescan) is CALM_ACTION, the same quiet
   ghost as the calm Delete / Disconnect beside it. Each card keeps its one
   clear primary (Connect, Log in, Save endpoint). */

/* -------------------------------------------------------------------------- */
/*  One connection card                                                        */
/* -------------------------------------------------------------------------- */

function ConnectionCard({
  conn,
  onChanged,
  id,
  quality = [],
}: {
  conn: Connection;
  onChanged: () => void;
  /** Anchor id (`conn-card-${provider}`) the header dropdown smooth-scrolls to. */
  id: string;
  /** Model report card rows (v1.169.0) — the custom card shows a line per
   *  local endpoint ("fleet-<id>") and for the legacy "custom" slot. */
  quality?: QualityRow[];
}) {
  const meta = metaFor(conn.provider);
  const Icon = meta.icon;
  const isCustom = conn.provider === "custom";
  const isPractice = groupOf(conn.provider) === "practice";
  // v1.354.0 (G47): connected THROUGH a keyless server that answers. The card
  // keeps its endpoint list and add form then (that IS the connection; there
  // is no key to test or disconnect), only the pill says it works.
  const ownEndpoint = isOwnEndpoint(conn);
  // Deep-link target: /connections?focus=endpoints lands on the custom-endpoint
  // card (where saved endpoints are added, renamed and deleted). One card owns
  // the key — every other provider passes "" so its instance stays inert.
  const endpointsFocusRef = useFocusRef<HTMLDivElement>(isCustom ? "endpoints" : "");

  // The active default provider comes from the shared /health poll. Calling
  // refresh() after switching keeps this card's badge and the topbar model
  // switcher in lock-step.
  const { health, refresh: refreshDaemon } = useDaemon();
  const isDefault = health?.default_provider === conn.provider;

  const [open, setOpen] = useState(false);
  const [key, setKey] = useState("");
  // Custom (OpenAI-compatible) endpoint config — lives in /settings, not the vault.
  const [baseUrl, setBaseUrl] = useState("");
  // The model id. v1.328.0 (B6): its list comes from the server only when
  // the user presses "Fetch available models" (EndpointModelPicker) — the old
  // probe ran on every keystroke of the address AND the key, sending a
  // half-typed key to a half-typed host.
  const [model, setModel] = useState("");
  // v1.329.0 (H3): the API the endpoint chats in. Saved on the node
  // (POST /fleet/nodes `protocol`) and used for every reply, so a model the
  // server listed the Anthropic way also answers the Anthropic way. Set by
  // the user's choice, or by the way "Fetch available models" got an answer.
  const [protocol, setProtocol] = useState<EndpointProtocol>("openai");
  // v1.420.0 (C6.6): did "Fetch available models" tell which way the server
  // answers? The server-type choice shows only when it could NOT (false).
  const [protocolTold, setProtocolTold] = useState<boolean | null>(null);
  // The review: the user opened the server-type choice by hand.
  const [protocolOpen, setProtocolOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [needsSecrets, setNeedsSecrets] = useState(false);
  const [test, setTest] = useState<ConnectionTestResult | null>(null);
  // v1.354.0 (G47): an endpoint was SAVED but its live check could not reach
  // it (a mistyped address, a server that is off). A warning, never green.
  const [saveWarn, setSaveWarn] = useState<string | null>(null);
  // Manual-code OAuth (Anthropic): the provider shows a code to paste back —
  // completion arrives via POST /oauth/{provider}/complete, not a redirect.
  const manualCodeFlow = conn.oauth_manual_code === true;
  const [manualOpen, setManualOpen] = useState(false);
  const [manualCode, setManualCode] = useState("");
  // Redirect-based flows in the DESKTOP app open the provider in the external
  // browser — no window.opener, so no postMessage back. Poll until connected.
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  useEffect(
    () => () => {
      if (pollRef.current) clearInterval(pollRef.current);
    },
    [],
  );

  function startCompletionPoll() {
    if (pollRef.current) clearInterval(pollRef.current);
    const startedAt = Date.now();
    pollRef.current = setInterval(async () => {
      try {
        const d = await get<{ connections: Connection[] }>("/connections");
        const me = d.connections.find((c) => c.provider === conn.provider);
        if (me?.connected) {
          if (pollRef.current) clearInterval(pollRef.current);
          pollRef.current = null;
          setTest({ ok: true, detail: `${conn.display_name} connected via OAuth.` });
          onChanged();
        } else if (Date.now() - startedAt > 120_000) {
          if (pollRef.current) clearInterval(pollRef.current); // give up quietly
          pollRef.current = null;
        }
      } catch {
        /* daemon hiccup — keep polling until the cap */
      }
    }, 2000);
  }

  const isMock = conn.provider === "mock";
  // A provider may offer account-login (OAuth), an API key, or BOTH.
  const canOAuth = (conn.supports_oauth ?? conn.method === "oauth") && !isMock;
  const canKey = (conn.supports_api_key ?? conn.method === "api_key") && !isMock;
  // v1.316.0: the login needs an app the USER registers first, and the daemon
  // says none exists yet. Keyed on canOAuth (never on oauth_help — xAI carries
  // help text but is key-only). Absent field (older daemon) = today's card.
  const needsSetup = canOAuth && (conn as ConnRow).oauth_client_configured === false;
  // v1.355.0 (G46): a card that offers BOTH, whose primary way is the key
  // (the daemon's `method`: Google Gemini since it takes an AI Studio key),
  // shows the key first and the account login after it. Every other card
  // keeps the login first and "Use an API key instead" as the quiet second.
  const keyFirst = canOAuth && canKey && conn.method === "api_key";
  const keySecondary = canOAuth && !keyFirst;

  // SAVED ENDPOINTS (custom card): every routable custom endpoint —
  // user-added routable fleet node — each one its own provider ("fleet-<id>")
  // in every model picker. Loaded for DISPLAY ONLY: the add form always starts
  // EMPTY. (It used to prefill from the saved slot, so "add another endpoint"
  // silently round-tripped and overwrote the first one — the bug this fixes.)
  const [endpoints, setEndpoints] = useState<EndpointRow[]>([]);
  const [epName, setEpName] = useState("");
  const [epBusy, setEpBusy] = useState<string | null>(null);
  const [epError, setEpError] = useState<string | null>(null);
  // Inline rename (v1.102.1). PATCH /fleet/nodes/{id} has always accepted a
  // label — the Fleet page got the control in v1.100.0, but this is the page
  // where endpoints are actually managed, so it was missing where it counts.
  const [renaming, setRenaming] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  // v1.764.0: the server list is FOLDED by default, so this card stands as
  // tall as the cards beside it: one line says how many servers are listed,
  // and Show servers opens the list in place. This browser remembers the
  // choice (localStorage); read after mount so the server render matches.
  const [serversOpen, setServersOpen] = useState(false);
  useEffect(() => {
    const focusEndpoints =
      isCustom && typeof window !== "undefined"
        ? new URLSearchParams(window.location.search).get("focus") === "endpoints"
        : false;
    setServersOpen(focusEndpoints || readModelServersOpen());
    if (!isCustom || typeof window === "undefined") return;
    const onOpen = (e: Event) => {
      if ((e as CustomEvent<SettingsTarget>).detail?.focus === "endpoints") setServersOpen(true);
    };
    const onLoc = () => {
      if (new URLSearchParams(window.location.search).get("focus") === "endpoints") setServersOpen(true);
    };
    window.addEventListener(SETTINGS_OPEN_EVENT, onOpen);
    window.addEventListener(LOCATION_CHANGE_EVENT, onLoc);
    return () => {
      window.removeEventListener(SETTINGS_OPEN_EVENT, onOpen);
      window.removeEventListener(LOCATION_CHANGE_EVENT, onLoc);
    };
  }, [isCustom]);
  function toggleServers() {
    const next = !serversOpen;
    setServersOpen(next);
    writeModelServersOpen(next);
  }

  // v1.449.0 (readiness Wave C, item 24): when THIS card (or one of its
  // saved endpoints) is what answers chats by default, the confirm says so
  // and names the replacement the daemon will choose — read once from the
  // daemon's own rule, before any press. The removal's answer then carries
  // the words of what really happened (`default_replaced`).
  const [impact, setImpact] = useState<DefaultImpact | null>(null);
  const [epImpact, setEpImpact] = useState<{ id: string; impact: DefaultImpact } | null>(null);
  const [afterNote, setAfterNote] = useState<string | null>(null);
  const [epNote, setEpNote] = useState<string | null>(null);
  const defaultProvider = health?.default_provider ?? "";
  useEffect(() => {
    let live = true;
    if (!isDefault || !conn.connected) {
      setImpact(null);
      return;
    }
    void fetchDefaultImpact([conn.provider]).then((r) => {
      if (live) setImpact(r);
    });
    return () => {
      live = false;
    };
  }, [isDefault, conn.connected, conn.provider]);
  const defaultEp = endpoints.find((ep) => defaultProvider === (ep.seeded ? ep.id : `fleet-${ep.id}`)) ?? null;
  const defaultEpId = defaultEp?.id ?? "";
  useEffect(() => {
    let live = true;
    if (!defaultEpId) {
      setEpImpact(null);
      return;
    }
    void fetchDefaultImpact([defaultEpId]).then((r) => {
      if (live) setEpImpact(r ? { id: defaultEpId, impact: r } : null);
    });
    return () => {
      live = false;
    };
  }, [defaultEpId]);

  // v1.355.0 (G72): "LM Studio on this PC" / "llama.cpp" fill the add form
  // (address, server type, and the name when none is typed) and then press
  // the form's own "Fetch available models", so the server's loaded models
  // are listed to pick. Nothing is saved until Save endpoint, as before.
  const keyFormRef = useRef<HTMLFormElement>(null);
  const fetchModelsSoon = useFetchModelsSoon(keyFormRef);
  function pickLocalServer(preset: LocalServerPreset) {
    setBaseUrl(preset.baseUrl);
    setProtocol(preset.protocol);
    setEpName((typed) => (typed.trim() ? typed : preset.name));
    setError(null);
    fetchModelsSoon();
  }

  async function reloadEndpoints() {
    try {
      // /fleet alone (v1.103.1). The seeded slot used to be read separately
      // from /settings to render its own row; it now comes through as a node
      // like any other, so that extra request bought nothing.
      const f = await get<{ nodes?: EndpointFleetRow[] }>("/fleet");
      // v1.424.0 (D8): each row's chips are its DEFAULT MODEL's own answer.
      const capsById = new Map<string, EndpointFleetRow>();
      for (const row of f.nodes ?? []) if (row.node?.id) capsById.set(row.node.id, row);
      setEndpoints(
        (f.nodes ?? [])
          .map((row) => row.node)
          // Include the config-seeded slot (v1.103.1). Filtering to
          // source === "user" pushed it into a bespoke "legacy" row with the
          // name hardcoded to "custom" and no rename — and registry.update()
          // deliberately KEEPS source="config" after promoting a seed, so it
          // would have stayed excluded even once renamed.
          .filter(
            (n): n is EndpointNodeDump =>
              Boolean(n && n.id && (n.source === "user" || n.source === "config") && n.routable),
          )
          .map((n) => {
            const caps = capabilityOf(capsById.get(n.id), n.default_model || "", n);
            return {
              id: n.id,
              seeded: n.source === "config",
              label: n.label || n.id,
              base_url: n.base_url || "",
              default_model: n.default_model || "",
              api_key_name: n.api_key_name || "",
              tool_use: caps.tool_use ?? null,
              vision: caps.vision ?? null,
              caps,
              protocol: (n.protocol === "anthropic" ? "anthropic" : "openai") as EndpointProtocol,
            };
          }),
      );
    } catch {
      /* the list is best-effort — an unreachable daemon just shows nothing */
    }
  }
  useEffect(() => {
    if (isCustom) void reloadEndpoints();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isCustom]);

  /** Re-run the live tool-capability probe for one endpoint row. */
  async function verifyEndpoint(ep: EndpointRow) {
    setEpBusy(ep.id);
    setEpError(null);
    // A fresh check replaces the save's "could not reach" note: its own
    // result (or its own error, just below) is the newer word.
    setSaveWarn(null);
    try {
      const v = await post<VerifyResult>(
        `/fleet/nodes/${encodeURIComponent(ep.id)}/verify`,
        { model: ep.default_model },
      );
      if (v.tool_use === null && v.error) setEpError(`verify: ${v.error}`);
      void reloadEndpoints();
    } catch (err) {
      setEpError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setEpBusy(null);
    }
  }

  /** Delete a user-added endpoint (its provider unregisters live); the vault
   *  key created with it is cleaned up best-effort. */
  async function saveRename(ep: EndpointRow) {
    const label = renameDraft.trim();
    setRenaming(null);
    if (!label || label === ep.label) return; // nothing to do — not an error
    setEpBusy(ep.id);
    setEpError(null);
    try {
      await patch(`/fleet/nodes/${encodeURIComponent(ep.id)}`, { label });
      void reloadEndpoints();
    } catch (err) {
      setEpError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setEpBusy(null);
    }
  }

  async function removeEndpoint(ep: EndpointRow) {
    setEpBusy(ep.id);
    setEpError(null);
    setEpNote(null);
    try {
      const res = await del<unknown>(`/fleet/nodes/${encodeURIComponent(ep.id)}`);
      // v1.449.0 (item 24): the daemon moved the default BEFORE the server
      // went; say where it landed, in its own words.
      const moved = defaultReplacedWords(res);
      if (moved) {
        setEpNote(moved);
        refreshDaemon();
      }
      if (ep.api_key_name) {
        try {
          await del(`/secrets/${encodeURIComponent(ep.api_key_name)}`);
        } catch {
          /* the key may already be gone */
        }
      }
      void reloadEndpoints();
    } catch (err) {
      setEpError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setEpBusy(null);
    }
  }

  /** Clear the settings-seeded slot ("custom" / "ollama"). v1.449.0: through
   *  the same `DELETE /fleet/nodes/{id}` as any endpoint — the daemon clears
   *  the slot's settings keys itself (fleet.registry `_SEED_KEYS`) and, when
   *  the slot held the default model, hands the default on first. A plain
   *  PUT of blank settings did neither. The slot's saved key still goes. */
  async function removeLegacy(ep: EndpointRow) {
    setEpBusy("legacy");
    setEpError(null);
    setEpNote(null);
    try {
      const res = await del<unknown>(`/fleet/nodes/${encodeURIComponent(ep.id)}`);
      const moved = defaultReplacedWords(res);
      if (moved) setEpNote(moved);
      if (ep.id === "custom") {
        // Only the custom slot has a connection record (its saved key); the
        // ollama slot has none, and asking the daemon to disconnect a name
        // it has no record of is an error on every Delete (review).
        try {
          await del(`/connections/${encodeURIComponent(ep.id)}`);
        } catch {
          /* no stored key — fine */
        }
      }
      void reloadEndpoints();
      onChanged();
      refreshDaemon();
    } catch (err) {
      setEpError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setEpBusy(null);
    }
  }

  /* --- API key connect ----------------------------------------------------- */
  async function connectKey(e: React.FormEvent) {
    e.preventDefault();
    // For the custom provider the ENDPOINT is the required bit; the key is
    // optional (local servers like LM Studio / llama.cpp don't need one).
    if (isCustom ? !baseUrl.trim() : !key.trim()) return;
    setBusy(true);
    setError(null);
    setTest(null);
    setSaveWarn(null);
    try {
      if (isCustom) {
        // The address as typed, kept for the save note (the form clears).
        const address = baseUrl.trim();
        // Every save creates a NEW endpoint (its own provider) — nothing is
        // ever overwritten; delete rows in the Saved-endpoints list instead.
        const created = await post<{ node?: { id?: string; label?: string } }>(
          "/fleet/nodes",
          {
            base_url: baseUrl.trim(),
            label: epName.trim(),
            routable: true,
            default_model: model.trim(),
            protocol,
          },
        );
        const nodeId = created.node?.id ?? "";
        if (key.trim() && nodeId) {
          // The optional key: vaulted under a per-endpoint name, then wired to
          // the node so its adapter sends Authorization on every request.
          const secretName = `endpoint_${nodeId}_key`;
          await post("/secrets", {
            name: secretName,
            value: key.trim(),
            kind: "api_key",
            description: `API key for model server ${epName.trim() || baseUrl.trim()}`,
          });
          await patch(`/fleet/nodes/${encodeURIComponent(nodeId)}`, {
            api_key_name: secretName,
          });
          // v1.455.0 (readiness Wave H item 31): this is now the ONE add form
          // (the Model servers page links here), so it carries what that
          // page's form learned in review: the server was added — and its
          // kind detected — BEFORE the key existed, so a keyed gateway read
          // keyless keeps the kind a 401 gives. Detect again now the key is
          // on the server. Best-effort: the server is saved either way.
          await post(`/fleet/nodes/${encodeURIComponent(nodeId)}/detect`, {}).catch(() => {});
        }
        const shown = epName.trim() || created.node?.label || nodeId || "it";
        // AUTO-VERIFY tool support right away (live ping-tool probe) for the
        // MODEL typed: without it that model reads as one that can't call
        // tools. v1.424.0 (D8): that is never "every tool turn goes to
        // another provider" (it was not, since v1.131.0) — picked by name it
        // answers in text only; as the default, it gets the tools written
        // into its instructions.
        let verifyNote = "";
        // v1.354.0 (G47): the check's own error when it could not reach the
        // server. It used to be dropped, so a mistyped address still got a
        // green "Endpoint saved" and nothing said why no reply ever came.
        let unreachable: string | null = null;
        // v1.355.0 integrate: the server answered, with an error.
        let answeredError: string | null = null;
        if (nodeId) {
          try {
            const v = await post<VerifyResult>(
              `/fleet/nodes/${encodeURIComponent(nodeId)}/verify`,
              { model: model.trim() },
            );
            if (v.tool_use === null && v.error) {
              if (v.answered === true) answeredError = v.error;
              else unreachable = v.error;
            } else {
              // v1.424.0 (D8): about the MODEL the check asked, and true to
              // what happens next (lib/modelCapability).
              verifyNote = saveCheckWords(v.tool_use, model.trim() || v.model || "");
            }
          } catch (verr) {
            unreachable = verr instanceof ApiError ? verr.message : String(verr);
          }
        }
        if (answeredError !== null) {
          setSaveWarn(answeredWithErrorNote(address, answeredError));
        } else if (unreachable !== null) {
          setSaveWarn(unreachableNote(address, unreachable));
        } else {
          setTest({
            ok: true,
            detail: `Model server saved. Pick "${shown}" in any model picker.${verifyNote}`,
          });
        }
        setEpName("");
        setBaseUrl("");
        setModel("");
        setProtocol("openai");
        setProtocolOpen(false);
        void reloadEndpoints();
      } else {
        // v1.449.0 (readiness Wave C, item 25): TESTED before it is stored,
        // like the chat's connect door (`?check=1`). A key that fails its
        // check is NOT saved — the box keeps it for a fix, the Test's words
        // say why, and "Nothing was saved" says what did not change. An
        // older daemon ignores `check` and answers without `saved`.
        const answer = await post<KeySaveAnswer>(`/connections/${conn.provider}/key?check=1`, {
          key: key.trim(),
        });
        if (answer?.saved === false) {
          if (answer.test && typeof answer.test.ok === "boolean") setTest(answer.test as ConnectionTestResult);
          setSaveWarn(KEY_NOT_SAVED_NOTE);
          return;
        }
        const result =
          answer?.test && typeof answer.test.ok === "boolean"
            ? (answer.test as ConnectionTestResult)
            : await post<ConnectionTestResult>(`/connections/${conn.provider}/test`);
        setTest(result);
        // The checked route makes nothing the default; while replies are
        // still the demo, a key that passed is chosen for answers with the
        // one explicit press, as the chat door does — the first key used to
        // be promoted on this page, and a user pasting one here expects it.
        if (result?.ok && isDemoDefault(health)) {
          try {
            await post("/onboarding/use-model", { provider: conn.provider });
          } catch {
            /* the key is saved either way; the Connections card offers Make default */
          }
        }
      }
      setKey("");
      setOpen(false);
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  /* --- Test ---------------------------------------------------------------- */
  async function runTest() {
    setBusy(true);
    setError(null);
    try {
      const result = await post<ConnectionTestResult>(`/connections/${conn.provider}/test`);
      setTest(result);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  /* --- Disconnect ---------------------------------------------------------- */
  async function disconnect() {
    setBusy(true);
    setError(null);
    setTest(null);
    setAfterNote(null);
    try {
      const res = await del<unknown>(`/connections/${conn.provider}`);
      // v1.449.0 (item 24): the daemon moved the default BEFORE the account
      // went; say where it landed, in its own words.
      const moved = defaultReplacedWords(res);
      if (moved) {
        setAfterNote(moved);
        refreshDaemon();
      }
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  /* --- Make default -------------------------------------------------------- */
  async function makeDefault() {
    setBusy(true);
    setError(null);
    try {
      await post(`/connections/${conn.provider}/default`);
      onChanged(); // reload the connections list (this card's badge)
      refreshDaemon(); // re-poll /health so the topbar model switcher updates too
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  /* --- OAuth --------------------------------------------------------------- */
  async function connectOAuth() {
    setBusy(true);
    setError(null);
    setNeedsSecrets(false);
    setTest(null);
    try {
      const { authorization_url } = await get<OAuthStart>(`/oauth/${conn.provider}/start`);
      window.open(
        authorization_url,
        "ironjarvis-oauth",
        "width=520,height=640,menubar=no,toolbar=no",
      );
      // Manual-code providers never redirect back — open the paste box now.
      // Redirect flows may complete in an external browser — poll for it.
      if (manualCodeFlow) setManualOpen(true);
      else startCompletionPoll();
    } catch (err) {
      if (err instanceof ApiError && err.status === 400) {
        setNeedsSecrets(true);
      } else {
        setError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      setBusy(false);
    }
  }

  /* --- Manual-code OAuth completion (paste the code the provider showed) --- */
  async function submitManualCode(e: React.FormEvent) {
    e.preventDefault();
    if (!manualCode.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await post(`/oauth/${conn.provider}/complete`, { code: manualCode.trim() });
      setTest({ ok: true, detail: `${conn.display_name} connected via OAuth.` });
      setManualCode("");
      setManualOpen(false);
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  // Listen for the daemon callback's postMessage (OAuth completion).
  useEffect(() => {
    if (!canOAuth) return;
    function onMessage(ev: MessageEvent) {
      const d = ev.data;
      if (!d || d.type !== "ironjarvis-oauth" || d.provider !== conn.provider) return;
      if (d.ok) {
        setTest({ ok: true, detail: `${conn.display_name} connected via OAuth.` });
        onChanged();
      } else {
        setError("OAuth was cancelled or failed. Please try again.");
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [conn.method, conn.provider, conn.display_name, onChanged]);

  // v1.355.0 (G46): the account-login block, lifted into a value so a card
  // whose PRIMARY way is a key (Google Gemini: an AI Studio key) can show it
  // UNDER the key form instead of above it. Every other card renders it
  // exactly where it always was.
  const oauthLogin = canOAuth ? (
    <div className="space-y-2">
      {/* v1.316.0 (UX wave 4): when the login needs an app the user
          registers first, say so BEFORE the press — folded, as steps
          — instead of after a 400. The button below stays clickable
          (never gated behind opening the fold), and the old 400 note
          further down still catches anything this misses. */}
      {needsSetup && (
        <details className="group rounded-xl border border-white/[0.08] bg-white/[0.02] px-3 py-2">
          <summary className="flex cursor-pointer select-none items-center gap-1.5 text-[12px] font-medium text-zinc-300 transition-colors hover:text-zinc-100 [&::-webkit-details-marker]:hidden">
            <ChevronRight
              size={13}
              aria-hidden
              className="shrink-0 transition-transform duration-200 group-open:rotate-90"
            />
            One-time setup (about 5 minutes)
          </summary>
          <ol className="mt-2 list-decimal space-y-1.5 pl-5 text-[11px] leading-relaxed text-zinc-400">
            <li>
              {conn.oauth_help ||
                `${conn.display_name} needs an OAuth app that you register yourself.`}
            </li>
            <li>
              Allow this redirect address:{" "}
              <Code className="break-all">{oauthCallback(conn.provider)}</Code>
            </li>
            <li>
              Paste the app&apos;s ID and secret below and press Save ({appOwner(conn.display_name)} uses
              the ID to know which app is asking you to sign in).
            </li>
            <li>Then press Set up &amp; log in.</li>
          </ol>
          {/* v1.449.0 (readiness Wave C, item 22): the boxes ON the card,
              saved under the names the daemon reads — no hand-typed names. */}
          <div className="mt-2">
            <OAuthAppForm provider={conn.provider} appName={appOwner(conn.display_name)} onSaved={onChanged} />
          </div>
          {meta.docsUrl && (
            <a
              href={meta.docsUrl}
              target="_blank"
              rel="noreferrer"
              className="mt-2 flex items-center gap-1 text-[11px] text-zinc-500 transition-colors hover:text-accent-soft"
            >
              Manage OAuth app in {meta.docsLabel} <ExternalLink size={11} />
            </a>
          )}
        </details>
      )}
      {/* v1.316.0 (accent-overuse-no-primary): outlined, not filled —
          the page's one filled accent is "Add connection". Full width
          for a thumb on a phone, its own width from sm. */}
      <button
        onClick={connectOAuth}
        disabled={busy}
        className={keyFirst ? `${CALM_ACTION} whitespace-nowrap` : "btn-soft w-full py-1.5 text-xs sm:w-auto"}
      >
        {busy ? (
          <LoaderInline label="Starting…" />
        ) : (
          <>
            <ShieldCheck size={14} />{" "}
            {needsSetup ? "Set up & log in" : "Log in with your account"}
          </>
        )}
      </button>
      {manualOpen && (
        <form onSubmit={submitManualCode} className="space-y-2">
          <input
            type="text"
            value={manualCode}
            onChange={(e) => setManualCode(e.target.value)}
            placeholder="Paste the authorization code"
            aria-label="Authorization code"
            autoComplete="off"
            autoFocus
            className="field font-mono text-xs"
          />
          <p className="text-[11px] leading-relaxed text-zinc-500">
            After you approve access, {conn.display_name} shows an authorization
            code. Copy it and paste it here to finish connecting.
          </p>
          <div className="flex items-center gap-2">
            <button
              type="submit"
              disabled={busy || !manualCode.trim()}
              className="btn-accent flex-1 py-1.5 text-xs"
            >
              {busy ? <LoaderInline label="Connecting…" /> : <><Plug size={14} /> Complete sign-in</>}
            </button>
            <button
              type="button"
              onClick={() => {
                setManualOpen(false);
                setManualCode("");
                setError(null);
              }}
              className={CALM_ACTION}
            >
              Cancel
            </button>
          </div>
        </form>
      )}
      {conn.oauth_help && !needsSetup && (
        <p className="text-[11px] leading-relaxed text-zinc-500">{conn.oauth_help}</p>
      )}
      {meta.docsUrl && !needsSetup && (
        <a
          href={meta.docsUrl}
          target="_blank"
          rel="noreferrer"
          className="flex items-center gap-1 text-[11px] text-zinc-500 transition-colors hover:text-accent-soft"
        >
          Manage OAuth app in {meta.docsLabel} <ExternalLink size={11} />
        </a>
      )}
      {needsSecrets && (
        <div className="rounded-xl border border-tone-warn/25 bg-tone-warn/[0.07] px-3 py-2.5 text-[11px] leading-relaxed text-zinc-300">
          No {appOwner(conn.display_name)} app ID yet. {appOwner(conn.display_name)} needs one
          to know which app is asking you to sign in. Paste it below, then connect.
          {/* v1.449.0 (item 22): the boxes, not a trip to Secrets. */}
          <div className="mt-2">
            <OAuthAppForm
              provider={conn.provider}
              appName={appOwner(conn.display_name)}
              testId={`oauth-app-after-${conn.provider}`}
              onSaved={onChanged}
            />
          </div>
        </div>
      )}
    </div>
  ) : null;

  return (
    <div
      ref={endpointsFocusRef}
      id={id}
      className="card-surface flex scroll-mt-24 flex-col gap-4 p-5 transition-all duration-300 hover:-translate-y-0.5 hover:shadow-card-hover"
    >
      {/* Header: icon + name + status. v1.329.0: the row WRAPS. In a narrow
          card (three across beside the Settings sidebar) the nowrap pill used
          to take its whole width and squeeze the name under it, so "Custom
          endpoint" ran beneath "Not connected". Now the name keeps at least
          11rem and the pill drops to its own line when both do not fit. */}
      <div data-testid="conn-card-header" className="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
        <div className="flex min-w-[min(11rem,100%)] flex-1 items-center gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl border border-white/[0.08] bg-white/[0.03]">
            <ProviderMark
              id={conn.provider}
              size={19}
              fallback={<Icon size={19} className={meta.tint} />}
            />
          </span>
          <div className="min-w-0">
            {/* v1.314.0: the scripted model is never named "Mock" to a user
                (lib/onboarding providerDisplay). v1.357.0 (G76): nor in the
                title: the daemon's old name for that row ("Mock (offline)")
                is a retired word, so the demo row carries no title; its
                heading and the line under it already say what it is. */}
            {/* v1.354.0 (G47): the custom slot's card is "Model servers on
                your network" (lib/modelServers); the daemon's name rides the
                title. */}
            <div
              className="text-sm font-semibold text-zinc-100"
              title={!isMock && connectionTitle(conn) !== conn.display_name ? conn.display_name : undefined}
            >
              {isMock ? providerDisplay("mock") : connectionTitle(conn)}
            </div>
            {/* v1.314.0 (UX wave 2): an inherited login has no key, so no
                "API key" method chip; where the login lives is its own line
                (it was squeezed into this row and stacked into a column).
                v1.354.0 (G47 review): nor does a keyless server of the
                user's own: an "API key" chip beside "no key needed" said
                two opposite things on one card. */}
            {inheritedVia(conn) || ownEndpoint ? (
              conn.account ? (
                <div className="text-[11px] text-zinc-600">{conn.account}</div>
              ) : null
            ) : (
              // v1.329.0 (H3): the method chip never breaks inside itself
              // ("API / key" on the Pixio card) and the account wraps under
              // it, word by word, when the card is narrow.
              <div
                data-testid="conn-card-auth"
                className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px] text-zinc-500"
              >
                <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                  {authMethodShown(conn) === "oauth" ? (
                    <>
                      <ShieldCheck size={11} /> Account sign-in
                    </>
                  ) : (
                    <>
                      <KeyRound size={11} /> API key
                    </>
                  )}
                </span>
                {conn.account && (
                  <span className="min-w-0 break-words text-zinc-600">· {conn.account}</span>
                )}
              </div>
            )}
          </div>
        </div>
        <StatusPill conn={conn} />
      </div>
      {/* v1.314.0: its own full-width line, so it never squeezes beside the
          pill. */}
      {inheritedVia(conn) && (
        <p className="-mt-2 text-[11px] leading-snug text-zinc-500">
          Uses your {providerDisplay(inheritedVia(conn))} sign-in. No key is stored here.
        </p>
      )}

      {conn.status === "no_tools" && conn.detail ? (
        <p className="rounded-lg border border-tone-warn/20 bg-tone-warn/[0.06] px-2.5 py-1.5 text-[11px] leading-relaxed text-tone-warn">
          {conn.detail}
        </p>
      ) : null}
      {isPractice ? (
        <p
          data-testid="conn-unwired-note"
          className="rounded-lg border border-tone-warn/20 bg-tone-warn/[0.06] px-2.5 py-1.5 text-[11px] leading-relaxed text-tone-warn"
        >
          Not yet connected to tools. Credentials stay saved in the vault, with no live check or app actions wired yet.
        </p>
      ) : null}

      {/* Body */}
      {isMock ? (
        <p className="text-xs leading-relaxed text-zinc-500">
          The built-in demo model: {DEMO_REPLIES}. Always available for testing. No key
          needed.
        </p>
      ) : (
        <>
      {conn.connected && !ownEndpoint && (
        // v1.354.0 (G47): a card connected through its own keyless server
        // (ownEndpoint) keeps the endpoint list + add form below instead.
        // v1.741.1: the model-server card connected with a saved KEY shows
        // these actions AND, below them, the server list + add form; it used
        // to show the actions alone, so a keyed server hid "Add another".
        // v1.329.0 (H3): the actions row WRAPS inside the card. Three across
        // beside the Settings sidebar, "Make default" + Test + Disconnect did
        // not fit one line, so Disconnect spilled past the card's right edge
        // and "Make default" broke onto two lines. Each label stays whole and
        // the last button drops to its own line instead.
        <div data-testid="conn-card-actions" className="flex min-w-0 flex-wrap items-center gap-2">
          {/* v1.449.0 (item 24): what Disconnect does to the default, said
              before the press, in the daemon's words. */}
          {isDefault && <DefaultImpactLine impact={impact} testId="conn-default-impact" />}
          {afterNote && (
            <p role="status" data-testid="conn-default-moved" className="basis-full text-[11px] text-tone-warn">
              {afterNote}
            </p>
          )}
          {!isPractice &&
            (isDefault ? (
              <span
                title="Jarvis answers with this by default"
                data-testid="conn-default-mark"
                className="inline-flex min-h-7 items-center gap-1.5 whitespace-nowrap px-2.5 py-1 text-xs font-medium text-tone-success"
              >
                <Check size={14} /> Default
              </span>
            ) : (
              <button
                onClick={makeDefault}
                disabled={busy}
                title={`Have Jarvis answer with ${conn.display_name} by default`}
                className={`${CALM_ACTION} whitespace-nowrap`}
              >
                {busy ? <LoaderInline label="Setting…" /> : <><Star size={14} /> Make default</>}
              </button>
            ))}
          <button onClick={runTest} disabled={busy} className={`${CALM_ACTION} whitespace-nowrap`}>
            {busy ? <LoaderInline label="Testing…" /> : <><CheckCircle2 size={14} /> Test</>}
          </button>
          {/* Nothing to disconnect for an inherited login — the key lives in
              the CLI; log out of that CLI to drop it (v1.230.0). */}
          {!inheritedVia(conn) && (
            <ConfirmButton
              variant="calm"
              onConfirm={disconnect}
              label="Disconnect"
              title={`Disconnect ${conn.display_name}`}
              className="whitespace-nowrap"
            />
          )}
        </div>
      )}
      {(!conn.connected || ownEndpoint || isCustom) && (
        <div className="space-y-3">
          {/* Account login (OAuth) — only for user-registered-app providers
              (Google/Gemini, Dropbox, Drive, OneDrive). Anthropic/OpenAI are
              API-key-only; their subscription is inherited from the CLI, so
              canOAuth is false and this button never shows for them. */}
          {canOAuth && !keyFirst && oauthLogin}

          {canOAuth && canKey && !keyFirst && (
            <div className="flex items-center gap-2 text-[10px] uppercase tracking-wider text-zinc-600">
              <span className="h-px flex-1 bg-white/[0.08]" />
              or use an API key
              <span className="h-px flex-1 bg-white/[0.08]" />
            </div>
          )}

          {/* Saved endpoints (custom card): every endpoint added, each its own
              provider — with delete. The add form below always starts empty. */}
          {isCustom && endpoints.length > 0 && (
            <div className="space-y-1.5">
              {/* v1.764.0: the fold line. Folded, this is the card's last
                  line; open, the rows and the add press follow it. */}
              <button
                type="button"
                onClick={toggleServers}
                aria-expanded={serversOpen}
                aria-controls={`model-servers-list-${conn.provider}`}
                data-testid="model-servers-toggle"
                className="flex min-h-7 w-full min-w-0 items-center gap-1.5 rounded-lg px-1 text-left text-[11px] text-zinc-400 transition-colors hover:bg-white/[0.04] hover:text-zinc-200"
              >
                <ChevronRight
                  size={14}
                  aria-hidden
                  className={`shrink-0 transition-transform ${serversOpen ? "rotate-90" : ""}`}
                />
                <span data-testid="model-servers-count" className="font-medium">
                  {modelServersCountLine(endpoints.length)}
                </span>
                <span className="ml-auto shrink-0 text-zinc-500">{serversOpen ? HIDE_SERVERS : SHOW_SERVERS}</span>
              </button>
              {serversOpen && (
              <div id={`model-servers-list-${conn.provider}`} data-testid="model-servers-list" className="space-y-1.5">
              {endpoints.map((ep) => (
                <div
                  key={ep.id}
                  data-testid="endpoint-row"
                  className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2"
                >
                  {renaming === ep.id ? (
                    <input
                      autoFocus
                      value={renameDraft}
                      onChange={(e) => setRenameDraft(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") void saveRename(ep);
                        if (e.key === "Escape") setRenaming(null);
                      }}
                      onBlur={() => void saveRename(ep)}
                      aria-label="Server name"
                      className="w-32 shrink-0 rounded-md border border-accent/40 bg-ink-950 px-1.5 py-0.5 text-[11px] text-zinc-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                    />
                  ) : (
                    <button
                      type="button"
                      onClick={() => {
                        setRenameDraft(ep.label);
                        setRenaming(ep.id);
                      }}
                      title={`${ep.label} (click to rename)`}
                      className="group/rn flex max-w-[9rem] shrink-0 items-center gap-1 truncate rounded px-1 py-0.5 text-[11px] font-medium text-zinc-300 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                    >
                      <span className="truncate">{ep.label}</span>
                      <Pencil
                        size={10}
                        className="shrink-0 text-zinc-600 opacity-0 transition-opacity group-hover/rn:opacity-100 group-focus-visible/rn:opacity-100 [@media(hover:none)]:opacity-100"
                      />
                    </button>
                  )}
                  {/* basis-24 (v1.329.0): in the narrow card the address used
                      to shrink to one letter beside the name; now it wraps
                      to its own line when it cannot have 6rem. */}
                  <span
                    className="min-w-0 flex-1 basis-24 truncate font-mono text-[11px] text-zinc-500"
                    title={ep.base_url}
                  >
                    {ep.base_url}
                  </span>
                  {/* The tags start their own line (see ROW_BREAK). */}
                  <span aria-hidden data-testid="endpoint-row-tags-break" className={ROW_BREAK} />
                  {/* v1.329.0: an endpoint that chats the Anthropic way says
                      so; the OpenAI way is the long-standing default and stays
                      unmarked. */}
                  {ep.protocol === "anthropic" && (
                    <span
                      data-testid="endpoint-row-protocol"
                      className={ENDPOINT_CHIP}
                      title="Replies use the Anthropic Messages API."
                    >
                      Anthropic
                    </span>
                  )}
                  {ep.default_model && (
                    <span data-testid="endpoint-row-model" className={`${ENDPOINT_CHIP} font-mono`}>
                      {ep.default_model}
                    </span>
                  )}
                  {/* Capability chips: what the row's MODEL can do by itself
                      (v1.424.0, D8 — a live check of it, or its server's own
                      statement; the gateway's one flag no longer speaks for
                      every model behind it). Words: lib/modelCapability. */}
                  {ep.vision !== null && (
                    <span
                      data-testid="endpoint-row-vision"
                      className={ENDPOINT_CHIP}
                      title={visionChip(ep.caps, ep.default_model).title}
                    >
                      {ep.vision ? (
                        <>
                          vision <span aria-hidden className="text-tone-success">✓</span>
                        </>
                      ) : (
                        "no vision"
                      )}
                    </span>
                  )}
                  {ep.tool_use === true ? (
                    <span
                      data-testid="endpoint-row-tools"
                      className={ENDPOINT_CHIP}
                      title={toolsChip(ep.caps, ep.default_model).title}
                    >
                      tools <span aria-hidden className="text-tone-success">✓</span>
                    </span>
                  ) : ep.tool_use === false ? (
                    <span
                      data-testid="endpoint-row-tools"
                      className={ENDPOINT_CHIP}
                      title={toolsChip(ep.caps, ep.default_model).title}
                    >
                      <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-tone-warn" />
                      no tools
                    </span>
                  ) : (
                    <button
                      type="button"
                      data-testid="endpoint-row-verify"
                      onClick={() => void verifyEndpoint(ep)}
                      disabled={epBusy === ep.id}
                      className={`${ENDPOINT_CHIP_BUTTON} ${ROW_ACTION}`}
                      title={`${toolsChip(ep.caps, ep.default_model).title} Press to check it.`}
                    >
                      {epBusy === ep.id ? "…" : "Verify tools"}
                    </button>
                  )}
                  {/* Capability envelope (v1.201.0): provenance chip once a
                      profile exists + Measure. Addressing: config-seeded
                      slots use the node id AS the provider — fleet/registry
                      renders BOTH ollama_base_url (id="ollama") and
                      custom_base_url (id="custom") as source="config" nodes,
                      so hardcoding "custom" here would probe the WRONG
                      server for the ollama slot and file the measurement
                      under custom__<model>.json. User nodes are their own
                      "fleet-<id>" provider. */}
                  {ep.default_model && (
                    <EnvelopeRowControls
                      provider={ep.seeded ? ep.id : `fleet-${ep.id}`}
                      model={ep.default_model}
                      actionClassName={ROW_ACTION}
                      noteClassName={ROW_NOTE}
                    />
                  )}
                  {/* The actions start their own line, after every tag. */}
                  <span aria-hidden data-testid="endpoint-row-actions-break" className={ROW_ACTIONS_BREAK} />
                  {/* v1.449.0 (item 24): the default's row says what Delete
                      does to it, before the press. v1.764.0: said ONCE: when
                      the card's own actions row already carries the same
                      sentence (connected with a key, and the default), the
                      row keeps only its "Delete the default?" confirm. */}
                  {epImpact?.id === ep.id && !(conn.connected && !ownEndpoint && isDefault) && (
                    <span className="basis-full">
                      <DefaultImpactLine impact={epImpact.impact} testId={`endpoint-default-impact-${ep.id}`} />
                    </span>
                  )}
                  <ConfirmButton
                    variant="calm"
                    className={`${ROW_ACTION} ml-auto shrink-0`}
                    onConfirm={() => void (ep.seeded ? removeLegacy(ep) : removeEndpoint(ep))}
                    label={epBusy === ep.id ? "…" : "Delete"}
                    confirmLabel={epImpact?.id === ep.id ? "Delete the default?" : "Delete?"}
                    title={`Remove "${ep.label}". It disappears from every model picker and the saved key is cleaned up.`}
                  />
                  {/* The report card for THIS endpoint's provider
                      ("fleet-<id>") — what auto-tier's quality judgment sees
                      (v1.169.0). Full-width so it wraps under the row; the
                      wrapper renders only when a report exists, so an
                      empty div never adds a phantom gap row. */}
                  {quality.some(
                    (r) =>
                      r.provider === `fleet-${ep.id}` && r.task_class == null,
                  ) && (
                    <div className={`w-full basis-full ${ROW_REPORT}`}>
                      <ModelReportLine
                        rows={quality}
                        provider={`fleet-${ep.id}`}
                      />
                    </div>
                  )}
                </div>
              ))}
              {epError && <ErrorNote>{epError}</ErrorNote>}
              {epNote && (
                <p role="status" data-testid="endpoint-default-moved" className="text-[11px] text-tone-warn">
                  {epNote}
                </p>
              )}
              <p className="text-[10px] leading-relaxed text-zinc-600">
                Each model server is listed on its own in every model picker.
              </p>
              </div>
              )}
            </div>
          )}

          {/* API key. v1.764.0: on the model-server card with servers listed,
              the add press and its form sit INSIDE the fold, so the folded
              card ends at its count line. With no server yet it stays out. */}
          {canKey &&
            (!isCustom || endpoints.length === 0 || serversOpen) &&
            (!open ? (
              <button
                onClick={() => setOpen(true)}
                className={keySecondary ? CALM_ACTION : "btn-soft w-full py-1.5 text-xs sm:w-auto"}
              >
                {isCustom ? <Plus size={14} /> : <KeyRound size={14} />}{" "}
                {keySecondary
                  ? "Use an API key instead"
                  : isCustom
                    ? endpoints.length > 0
                      ? "Add another model server"
                      : "Add a model server"
                    : "Connect"}
              </button>
            ) : (
              <form ref={keyFormRef} onSubmit={connectKey} className="space-y-2.5">
                {isCustom && (
                  <>
                    {/* v1.355.0 (G72): one press for the two local servers
                        people run most — fills the fields below and lists
                        the models the server has loaded. */}
                    <LocalServerChips onPick={pickLocalServer} />
                    <label className="block space-y-1">
                      <span className="text-[11px] font-medium text-zinc-400">
                        Name <span className="font-normal text-zinc-600">(how it shows in pickers)</span>
                      </span>
                      <input
                        type="text"
                        value={epName}
                        onChange={(e) => setEpName(e.target.value)}
                        placeholder="e.g. vLLM box / Ollama Cloud"
                        autoComplete="off"
                        className="field text-xs"
                      />
                    </label>
                    <label className="block space-y-1">
                      <span className="text-[11px] font-medium text-zinc-400">
                        Server address
                      </span>
                      <input
                        type="text"
                        value={baseUrl}
                        onChange={(e) => setBaseUrl(e.target.value)}
                        placeholder="http://localhost:1234/v1"
                        autoComplete="off"
                        autoFocus
                        className="field font-mono text-xs"
                      />
                    </label>
                    {/* v1.329.0 (H3): which API the server speaks. Quiet,
                        two options; Fetch below sets it to the way the server
                        answered. v1.420.0 (C6.6): shown ONLY when Fetch could
                        not tell — a person asked "Server type?" before any
                        server was asked could not know the answer. */}
                    {protocolTold === false && (
                      <EndpointProtocolChoice value={protocol} onChange={setProtocol} />
                    )}
                    {/* The review: the choice stays REACHABLE. A server that
                        answers both ways (a LiteLLM proxy lists the OpenAI
                        way and serves /v1/messages too) reads "OpenAI" and
                        the user may want Anthropic: one quiet press opens
                        the choice. And a type picked by hand is SENT even
                        after a new address hides the Fetch result, so it
                        stays on screen while it is not the default. */}
                    {protocolTold !== false &&
                      (protocolOpen || (protocolTold === null && protocol !== "openai")) && (
                        <EndpointProtocolChoice
                          value={protocol}
                          onChange={setProtocol}
                          legend={PROTOCOL_BY_HAND}
                        />
                      )}
                    {protocolTold === true && !protocolOpen && (
                      <button
                        type="button"
                        data-testid="endpoint-protocol-change"
                        onClick={() => setProtocolOpen(true)}
                        className="text-[11px] text-zinc-500 underline-offset-2 hover:text-zinc-300 hover:underline"
                      >
                        Talks to it as {PROTOCOL_LABELS[protocol]}. Change
                      </button>
                    )}
                    {/* v1.328.0 (B6): the Model field + "Fetch available
                        models" — the server lists its own models on request,
                        a searchable list fills the field, typing still works. */}
                    <EndpointModelPicker
                      baseUrl={baseUrl}
                      apiKey={key}
                      value={model}
                      onChange={setModel}
                      protocol={protocol}
                      onProtocol={setProtocol}
                      onTold={setProtocolTold}
                    />
                  </>
                )}
                <input
                  type="password"
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                  placeholder={meta.placeholder ?? "Paste your API key"}
                  aria-label={isCustom ? "API key (optional)" : "API key"}
                  autoComplete="off"
                  autoFocus={!isCustom}
                  className="field font-mono text-xs"
                />
                <p className="text-[11px] leading-relaxed text-zinc-500">
                  {isCustom
                    ? "The key is optional. Local servers usually don't need one. If you set it, it is stored encrypted."
                    : "Paste your API key. It is stored encrypted and never shown again."}
                  {meta.keyUrl && (
                    <>
                      {" "}Get one at{" "}
                      <a
                        href={meta.keyUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-0.5 text-accent-soft hover:text-accent"
                      >
                        {meta.keyLabel} <ExternalLink size={10} />
                      </a>
                      .
                    </>
                  )}
                </p>
                {/* v1.329.0 (H3): wraps like the actions row; "Save endpoint" stays one line. */}
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="submit"
                    disabled={busy || (isCustom ? !baseUrl.trim() : !key.trim())}
                    className="btn-accent flex-1 whitespace-nowrap py-1.5 text-xs"
                  >
                    {busy ? (
                      <LoaderInline label={isCustom ? "Saving…" : "Connecting…"} />
                    ) : (
                      <><Plug size={14} /> {isCustom ? "Save model server" : "Connect"}</>
                    )}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setOpen(false);
                      setKey("");
                      setError(null);
                    }}
                    className={CALM_ACTION}
                  >
                    Cancel
                  </button>
                </div>
              </form>
            ))}

          {/* v1.355.0 (G46): a key-first card offers the account login
              after the key, in the same divider words turned around. */}
          {keyFirst && (
            <div className="flex items-center gap-2 text-[10px] uppercase tracking-wider text-zinc-600">
              <span className="h-px flex-1 bg-white/[0.08]" />
              or log in with your account
              <span className="h-px flex-1 bg-white/[0.08]" />
            </div>
          )}
          {keyFirst && oauthLogin}
        </div>
      )}
        </>
      )}

      {/* Runs on the legacy config slot are recorded under provider "custom"
          — that report card belongs on this card too (v1.169.0). Rendered for
          the card's OWN provider, not just "custom": any LOCAL provider that
          gets a ConnectionCard shows its report where the user configures it
          (the plan's "on each local provider's card"), and the guard inside
          ModelReportLine keeps every cloud card silent. `surface="card"`
          scopes the testid so a provider that also appears on the CLI-tools
          row (ollama) never renders two nodes with one testid. */}
      <ModelReportLine rows={quality} provider={conn.provider} surface="card" />

      {/* v1.316.0 (three-overlapping-catalogs): the Directory connects this
          same drive under the SAME connection id — one connection, two doors.
          One name for that page everywhere: "Directory". */}
      {DIRECTORY_DRIVES.has(conn.provider) && (
        <Link
          href="/marketplace"
          className="inline-flex w-fit items-center gap-1 text-[11px] text-zinc-500 transition-colors hover:text-accent-soft"
          title="The Directory's storage cards connect this same account. Connecting in either place is one connection."
        >
          Same connection in the Directory <ArrowRight size={11} aria-hidden />
        </Link>
      )}

      {/* Test result + errors */}
      {test &&
        (() => {
          // v1.420.0 (C6.6): the Test's plain words (title + fix), the
          // probe's own text folded under Details; an older daemon's raw
          // detail exactly as before.
          const w = testWords(test as ConnectionTestWords);
          const body = (
            <>
              {w.text}
              {w.technical && (
                <details data-testid="conn-test-technical" className="mt-1 text-[11px] opacity-80">
                  <summary className="cursor-pointer">{DETAILS_WORDS}</summary>
                  <p className="mt-1 break-words font-mono">{w.technical}</p>
                </details>
              )}
            </>
          );
          return test.ok ? (
            <SuccessNote>{body}</SuccessNote>
          ) : test.kind === "not_wired" ? (
            <WarnNote>{body}</WarnNote>
          ) : (
            <ErrorNote>{body}</ErrorNote>
          );
        })()}
      {saveWarn && <WarnNote>{saveWarn}</WarnNote>}
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Your plans and your own model servers (detected, never configured)        */
/* -------------------------------------------------------------------------- */

interface CliProviderInfo {
  provider: string;
  name: string;
  description: string;
  hint: string;
  icon: LucideIcon;
  tint: string;
}

/* v1.353.0 (G33): no row tells anyone to open a terminal. Claude Code and
   Codex carry a Sign in press when they are on this PC but signed out
   (lib/cliSignIn — the same press as the chat's connect door) and their
   vendor's page when they are not on this PC; their `hint` is said only
   while neither is known (an older daemon). */
const CLI_PROVIDERS: CliProviderInfo[] = [
  {
    provider: "claude-cli",
    // v1.359.0 (lane 9B): the product's own name, from the one provider
    // table (lib/onboarding), as every other surface says it. The row's id
    // and testids stay.
    name: providerDisplay("claude-cli"),
    description: "Your Claude Max plan",
    hint: "sign in to Claude Code on this PC and it shows up here by itself",
    icon: Sparkles,
    tint: "text-tone-warn",
  },
  {
    provider: "codex-cli",
    name: providerDisplay("codex-cli"),
    description: "Your ChatGPT plan",
    hint: "sign in to Codex on this PC and it shows up here by itself",
    icon: Bot,
    tint: "text-tone-success",
  },
  {
    provider: "grok-cli",
    name: providerDisplay("grok-cli"),
    description: "Your Grok subscription",
    hint: "sign in to Grok on this PC and it shows up here by itself",
    icon: Zap,
    tint: "text-tone-violet",
  },
  {
    provider: "opencode-cli",
    name: providerDisplay("opencode-cli"),
    description: "Your local models only",
    hint: "point an OpenCode provider at a server on your own network",
    icon: Terminal,
    tint: "text-tone-info",
  },
  {
    provider: "ollama",
    name: "Local Ollama",
    description: "Free models running on this machine",
    // v1.353.0 (G34): it never "appeared automatically" — the address had to
    // be saved first. A running Ollama now gets a one-press row (below).
    hint: "not running on this PC",
    icon: Cpu,
    tint: "text-tone-info",
  },
];

/** Where to get Ollama (the connect doors' own link). */
const OLLAMA_DOWNLOAD_URL = "https://ollama.com/download";

const ROW_LINK =
  "font-medium text-accent-soft underline decoration-accent/40 underline-offset-2 transition-colors hover:text-accent";

/** v1.353.0 (G33): what a signed-out Claude Code / Codex row offers — the
 *  ONE sign-in press (lib/cliSignIn): a Build pane opens with the CLI running
 *  on this PC's own login, and the row turns green by itself once the user
 *  finishes there. Never a terminal instruction. Readiness 12A: the press is
 *  the shared components/connections/CliSignInPress (the Rescan note, the
 *  welcome card, the chat's warning and the New task door offer the same). */
function CliSignInAction({ provider }: { provider: string }) {
  const { refresh } = useDaemon();
  return <CliSignInPress provider={provider} onLaunched={() => refresh()} />;
}

/** v1.353.0 (G34): Ollama answers on this PC but its address is not saved,
 *  so nothing can use it yet. One press saves this PC's address — the same
 *  PUT /settings the connect doors' Ollama press makes. It connects; which
 *  model answers stays the user's choice (nothing switches on its own). */
function UseOllamaAction() {
  const { refresh } = useDaemon();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function connect() {
    setBusy(true);
    setError(null);
    try {
      await put("/settings", { values: { ollama_base_url: OLLAMA_LOCAL_URL } });
      refresh(); // the row turns green on this answer, not the next poll
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div data-testid="use-ollama-row" className="mt-1 text-[11px] leading-relaxed text-zinc-500">
      Running on this PC, not connected yet.{" "}
      <button
        type="button"
        onClick={() => void connect()}
        disabled={busy}
        className={`-ml-1 ${CALM_ACTION}`}
      >
        {busy && <Loader2 size={13} className="animate-spin motion-reduce:animate-none" aria-hidden />}
        Use Ollama on this PC
      </button>
      {error && (
        <span role="alert" className="mt-0.5 block text-tone-danger">
          {error}
        </span>
      )}
    </div>
  );
}

function CliProviderRow({
  info,
  available,
  signedOut = false,
  notInstalled = false,
  detected = false,
  addressSaved = false,
  runningNoModel = false,
  report = [],
  envelopeModels = [],
}: {
  info: CliProviderInfo;
  available: boolean;
  /** v1.234.0: installed on this machine but the CLI says it is NOT signed
   *  in — a third state between "ready" and "not detected", because a
   *  logged-out CLI used to read "Detected — ready to use" and refuse the
   *  user's first message. */
  signedOut?: boolean;
  /** v1.353.0 (G33): the daemon says this subscription CLI is not on this PC
   *  (`installed: false`) — the row links the vendor's page. */
  notInstalled?: boolean;
  /** v1.353.0 (G34, Ollama only): running on this PC, address not saved. */
  detected?: boolean;
  /** v1.353.0 integrate (Ollama only): the user saved an address of their
   *  own — while it does not answer, the row says so, not "Get Ollama". */
  addressSaved?: boolean;
  /** v1.455.0 (Ollama only): Ollama answers on this PC (`running`) but has
   *  no model yet (`detected` is false) — the starter download press. */
  runningNoModel?: boolean;
  /** Model report card rows (v1.169.0) — rendered only for LOCAL providers
   *  (ollama, opencode-cli); the cloud CLI rows never get a report line. */
  report?: QualityRow[];
  /** Models on this LOCAL provider that the envelope can measure (v1.201.0):
   *  derived by the page from quality rows + the health default. Cloud CLI
   *  rows always get [] — a trusted provider has nothing to measure. */
  envelopeModels?: string[];
}) {
  const Icon = info.icon;
  const cli = subscriptionCliFor(info.provider);
  const isOllama = info.provider === "ollama";
  // What the line under the description says while this row is not ready:
  // a Sign in press, the vendor's page, the Ollama press, or where to get
  // Ollama. Anything else keeps its one-line hint.
  const action = available ? null : signedOut && cli ? (
    <CliSignInAction provider={info.provider} />
  ) : notInstalled && cli && hasInstallJob(cli.cli) ? (
    // v1.455.0 (readiness Wave H item 28): the first-run door's own press —
    // the vendor's installer in a Build terminal, in view.
    <div data-testid={`cli-get-${info.provider}`}>
      <CliInstallPress
        provider={info.provider}
        cli={cli.cli}
        name={cli.name}
        installUrl={cli.installUrl}
        installUrlLabel={cli.installLabel}
      />
    </div>
  ) : notInstalled && cli ? (
    <div data-testid={`cli-get-${info.provider}`} className="mt-1 text-[11px] leading-relaxed text-zinc-500">
      Not on this PC yet.
      {cli.installUrl && cli.installLabel ? (
        <>
          {" "}
          <a href={cli.installUrl} target="_blank" rel="noreferrer" className={ROW_LINK}>
            {cli.installLabel}
          </a>
        </>
      ) : null}
    </div>
  ) : isOllama && detected ? (
    <UseOllamaAction />
  ) : isOllama && runningNoModel ? (
    // v1.455.0 (Wave H item 28): running but no model — never "Not running".
    <OllamaStarterPress />
  ) : isOllama && addressSaved ? (
    <div data-testid="ollama-not-answering" className="mt-1 text-[11px] leading-relaxed text-zinc-500">
      Not answering at the address you saved. Make sure Ollama is running there, then press
      Look again.
    </div>
  ) : isOllama ? (
    <div data-testid="get-ollama-row" className="mt-1 text-[11px] leading-relaxed text-zinc-500">
      Not running on this PC.{" "}
      <a href={OLLAMA_DOWNLOAD_URL} target="_blank" rel="noreferrer" className={ROW_LINK}>
        Get Ollama
      </a>{" "}
      and download a model; this row then offers it in one press.
    </div>
  ) : null;
  return (
    <div className="flex items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
      <div className="flex min-w-0 items-center gap-3">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-white/[0.08] bg-white/[0.03]">
          <ProviderMark
            id={info.provider}
            size={16}
            fallback={<Icon size={16} className={info.tint} />}
          />
        </span>
        <div className="min-w-0">
          <div className="text-sm font-medium text-zinc-100">{info.name}</div>
          <div className="truncate text-[11px] text-zinc-500">
            {info.description}
            {!available && !action && (
              <span className="text-zinc-600">
                {" "}
                · {info.hint}
              </span>
            )}
          </div>
          {action}
          <ModelReportLine rows={report} provider={info.provider} />
          {envelopeModels.map((m) => (
            <div key={m} className="mt-1 flex flex-wrap items-center gap-1.5">
              <span className="font-mono text-[10px] text-zinc-500">{m}</span>
              <EnvelopeRowControls provider={info.provider} model={m} />
            </div>
          ))}
        </div>
      </div>
      {/* v1.330.0 (calm L2): the calm Badge; the dot carries the tone. */}
      {available ? (
        <Badge variant="calm" value="Detected · ready to use" tone="green" keepCase />
      ) : signedOut ? (
        <Badge
          variant="calm"
          data-testid={`cli-signed-out-${info.provider}`}
          value="Installed · not signed in"
          tone="amber"
          keepCase
        />
      ) : (
        <Badge variant="calm" value="Not detected" tone="slate" keepCase />
      )}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Page                                                                       */
/* -------------------------------------------------------------------------- */

/** One entry of POST /providers/rescan's `detected` list (DetectedModel.as_dict). */
interface RescannedModel {
  provider: string;
  model: string;
  name: string;
  available: boolean;
  source: string;
  base_url: string | null;
  exec_path: string | null;
  context_window: number | null;
  detail: string;
}


/* -------------------------------------------------------------------------- */
/*  Where else things connect                                                  */
/* -------------------------------------------------------------------------- */

/**
 * The rest of the connect surfaces (v1.100.0).
 *
 * This directory used to live on a separate Integrations page. It is NOT
 * redundant with the sidebar: /tools and /channels are Advanced-only, so in
 * Simple mode — the default — these tiles are the ONLY way to reach them. The
 * "AI accounts" tile is gone because you are already on that page.
 *
 * v1.354.0 (G48): the first tile says what it does ("Add a tool"), never the
 * protocol's name; the Tools page it opens still lists them as extensions.
 */
const CONNECT_ELSEWHERE = [
  {
    // v1.354.0 integrate: lands ON the add area (useFocusRef "add"), which
    // sits below the built-in tools and the catalog.
    href: "/tools?focus=add",
    title: "Add a tool",
    desc: "Ready-made extensions that give Jarvis new abilities.",
    icon: <Blocks size={17} />,
  },
  {
    href: "/channels",
    title: "Slack / Telegram / Email",
    desc: "Get updates and reply to Jarvis where you already chat.",
    icon: <MessagesSquare size={17} />,
  },
  {
    href: "/memory?scope=longterm",
    title: "Cloud drives for memory",
    desc: "Box, Drive, Dropbox and more, for long-term memory storage.",
    icon: <Cloud size={17} />,
  },
];

function ConnectElsewhereTile({
  tile,
}: {
  tile: (typeof CONNECT_ELSEWHERE)[number];
}) {
  return (
    <Link
      href={tile.href}
      className="group flex items-start gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3 transition-colors hover:border-accent/25 hover:bg-accent/[0.04]"
    >
      <span className="mt-0.5 shrink-0 text-zinc-500 transition-colors group-hover:text-accent-soft">
        {tile.icon}
      </span>
      <span className="min-w-0">
        <span className="flex items-center gap-1.5 text-[13px] font-medium text-zinc-200">
          {tile.title}
          <ArrowRight
            size={13}
            className="shrink-0 text-zinc-600 transition-all group-hover:translate-x-0.5 group-hover:text-accent-soft"
          />
        </span>
        <span className="mt-0.5 block text-xs leading-relaxed text-zinc-500">
          {tile.desc}
        </span>
      </span>
    </Link>
  );
}

export default function ConnectionsPage() {
  const { data, error, loading, reload } = useApi<{ connections: Connection[] }>("/connections");
  // The model report card (v1.169.0): the router's own quality judgment of
  // each LOCAL model — server truth, fetched once; best-effort (a missing
  // report just renders no lines).
  const { data: qualityData } = useApi<{
    bar: number;
    min_samples: number;
    rows: QualityRow[];
  }>("/routing/quality");
  const qualityRows = qualityData?.rows ?? [];
  // The fleet snapshot, for the MeasuredEndpoints section (v1.204.0): the
  // stored endpoints' (provider, model) pairs — the same measurable list the
  // endpoint rows offer Measure for. Best-effort like everything else here.
  const { data: fleetData } = useApi<{ nodes?: { node?: EndpointNodeDump }[] }>("/fleet");
  const { health, refresh: refreshHealth } = useDaemon();
  const offline = error && error.status === 0;
  const connections = data?.connections ?? [];
  // v1.316.0: the cards in titled groups, AI models first (see CONN_GROUPS).
  const grouped = CONN_GROUPS.map((g) => ({
    ...g,
    items: connections
      .filter((c) => groupOf(c.provider) === g.key)
      .map((c, i) => ({ c, i }))
      .sort((a, b) =>
        g.key === "ai" ? aiRank(a.c.provider) - aiRank(b.c.provider) || a.i - b.i : a.i - b.i,
      )
      .map(({ c }) => c),
  })).filter((g) => g.items.length > 0);
  const connectedCount = connections.filter((c) => c.connected).length;
  // The "+ Add connection" dropdown lists these: everything not yet connected
  // (mock is built-in — nothing to connect). v1.354.0 (G47): the model-server
  // card stays listed while its own server answers, because another server
  // can always be added there.
  const notConnected = connections.filter(
    (c) => (!c.connected || isOwnEndpoint(c)) && c.provider !== "mock",
  );

  // Subscription / local providers are DETECTED by the daemon, not configured
  // here — availability comes from the shared /health poll.
  const daemonProviders = health?.providers ?? [];
  const isDetected = (provider: string) =>
    daemonProviders.some((p) => p.provider === provider && p.available);
  // v1.234.0: installed but the CLI itself says "not signed in" — shown as
  // its own amber state with the remedy, never as "Not detected".
  // v1.316.0 (connections-model-path-buried): what ALREADY works with no key,
  // said first — from the SAME detection the Subscription card below uses, so
  // the two can never disagree. A signed-out CLI is not "ready"; nothing
  // detected = no line at all.
  const readyNow = CLI_PROVIDERS.filter((info) => isDetected(info.provider));
  const isSignedOut = (provider: string) =>
    daemonProviders.some(
      (p) => p.provider === provider && Boolean(p.installed) && p.signed_in === false,
    );
  // v1.353.0 (G33): the daemon KNOWS this subscription CLI is not on this PC
  // (an explicit `installed: false`; an older daemon's row says nothing).
  const isNotInstalled = (provider: string) =>
    daemonProviders.some((p) => p.provider === provider && p.installed === false);
  // v1.353.0 (G34): Ollama answers on this PC but is not connected yet.
  const ollamaDetected = (daemonProviders as HealthRow[]).some(
    (p) => p.provider === "ollama" && !p.available && p.detected === true,
  );
  // v1.353.0 integrate: an Ollama address the user saved that does not
  // answer — the row says so rather than "Get Ollama".
  const ollamaAddressSaved = (daemonProviders as HealthRow[]).some(
    (p) => p.provider === "ollama" && p.address_saved === true,
  );
  // v1.455.0 (Wave H item 28): Ollama answers here but holds no model — the
  // first-run door's "running but has no model yet" reading (/health's
  // `running`, Wave C), so this row never says "Not running".
  const ollamaRunningNoModel = (daemonProviders as HealthRow[]).some(
    (p) => p.provider === "ollama" && !p.available && p.running === true && p.detected !== true,
  );

  // Which models a LOCAL provider's row can Measure (v1.201.0): the models
  // the router has judged (quality rows), plus the health default when this
  // provider IS the default. Cloud providers get [] — trusted by
  // construction, nothing to measure — and so does opencode-cli (see
  // hasEnvelopeSurface).
  const envelopeModelsFor = (provider: string): string[] => {
    if (!hasEnvelopeSurface(provider)) return [];
    const models = qualityRows
      .filter((r) => r.provider === provider && r.task_class == null && r.model)
      .map((r) => r.model);
    if (health?.default_provider === provider && health.default_model) {
      models.push(health.default_model);
    }
    return [...new Set(models)];
  };

  // Every (provider, model) the envelope could have measured — endpoint
  // default models, quality-judged local models, and the health default.
  // MeasuredEndpoints GETs each one and shows ONLY those with a stored
  // profile; when nothing is measured the section is absent entirely.
  const measuredEntries: MeasuredEntry[] = (() => {
    const seen = new Set<string>();
    const out: MeasuredEntry[] = [];
    const add = (provider: string, model: string, label: string) => {
      if (!provider || !model || !hasEnvelopeSurface(provider)) return;
      const k = `${provider}\u0000${model}`;
      if (seen.has(k)) return;
      seen.add(k);
      out.push({ provider, model, label });
    };
    for (const row of fleetData?.nodes ?? []) {
      const n = row.node;
      if (!n?.id || !n.routable || !n.default_model) continue;
      if (n.source !== "user" && n.source !== "config") continue;
      // Config-seeded slots ARE their provider (id "ollama"/"custom");
      // user nodes are their own "fleet-<id>" provider — same addressing
      // as the rows' EnvelopeRowControls (the v1.201 defect pin).
      add(
        n.source === "config" ? n.id : `fleet-${n.id}`,
        n.default_model,
        n.label || n.id,
      );
    }
    for (const r of qualityRows) {
      if (r.task_class == null && r.model) add(r.provider, r.model, r.provider);
    }
    if (health?.default_provider && health.default_model) {
      add(health.default_provider, health.default_model, health.default_provider);
    }
    return out;
  })();

  /* --- Look again for local CLIs and servers (POST /providers/rescan) ---------- */
  // Re-detects locally installed CLI inference providers (Claude/Codex/Grok
  // CLIs) on demand, so a CLI installed mid-session shows up without a
  // daemon restart.
  const [rescanBusy, setRescanBusy] = useState(false);
  // v1.443.0: "Look again" also asks Antigravity again (its own row).
  const [agyLookAgain, setAgyLookAgain] = useState(0);
  // Readiness 12A (G33): `signIn` — subscription CLIs found but not signed
  // in (a Sign in press each); `short` — other rows found but not usable.
  const [rescanNote, setRescanNote] = useState<{
    ok: boolean;
    text: string;
    signIn?: string[];
    short?: string[];
  } | null>(null);

  async function rescanClis() {
    setRescanBusy(true);
    setRescanNote(null);
    setAgyLookAgain((n) => n + 1);
    try {
      const r = await post<{ detected: RescannedModel[] }>("/providers/rescan");
      const detected = r.detected ?? [];
      const label = (id: string) => CLI_PROVIDERS.find((p) => p.provider === id)?.name ?? id;
      const ready = [...new Set(detected.filter((m) => m.available).map((m) => m.provider))];
      const notReady = [
        ...new Set(detected.filter((m) => !m.available).map((m) => m.provider)),
      ].filter((p) => !ready.includes(p));
      const parts: string[] = [];
      if (ready.length) {
        const n = detected.filter((m) => m.available).length;
        parts.push(
          `${ready.map(label).join(", ")} ready to use (${n} model${n === 1 ? "" : "s"})`,
        );
      }
      // Readiness 12A (G33): a subscription CLI that is on this PC but not
      // signed in is NOT part of a green "complete" note, and never a typed
      // terminal recipe: it gets its own line with the one Sign in press
      // (the same press its row below offers). Any other not-usable row
      // keeps its reason, in the same non-green line.
      const signIn = notReady.filter((p) => !!subscriptionCliFor(p));
      const other = notReady.filter((p) => !subscriptionCliFor(p));
      const short: string[] = [];
      for (const p of other) {
        const d = detected.find((m) => m.provider === p && m.detail)?.detail;
        short.push(`${label(p)} found but not usable${d ? ` (${d})` : ""}`);
      }
      setRescanNote({
        ok: true,
        text: parts.length
          ? `Rescan complete: ${parts.join("; ")}.`
          : notReady.length
            ? "Rescan complete."
            : "Rescan complete. Nothing found on this PC yet. Install Claude Code, Codex or the Grok CLI and sign in, and it appears here.",
        signIn,
        short,
      });
      reload(); // connections list
      refreshHealth(); // /health providers → the "Detected" pills below
    } catch (err) {
      setRescanNote({
        ok: false,
        text: err instanceof ApiError ? err.message : String(err),
      });
    } finally {
      setRescanBusy(false);
    }
  }

  /* --- "+ Add connection" dropdown ----------------------------------------- */
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!menuOpen) return;
    function onPointerDown(e: PointerEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setMenuOpen(false);
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  function scrollToCard(provider: string) {
    setMenuOpen(false);
    document
      .getElementById(`conn-card-${provider}`)
      ?.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Connections"
          subtitle="Your accounts: AI models, cloud drives and services. Connect once and everything in Iron Jarvis can use them."
          actions={
            <div className="flex items-center gap-2">
              {data ? (
                <span className="flex items-center gap-2 px-1 py-1.5 text-xs text-zinc-400">
                  <PlugZap size={14} className="text-accent-soft" />
                  {connectedCount} connected
                </span>
              ) : null}
              <div ref={menuRef} className="relative">
                <button
                  type="button"
                  onClick={() => setMenuOpen((v) => !v)}
                  aria-haspopup="menu"
                  aria-expanded={menuOpen}
                  className="btn-accent px-3 py-1.5 text-xs"
                >
                  <Plus size={14} /> Add connection
                </button>
                {menuOpen && (
                  <div
                    role="menu"
                    className="absolute right-0 top-full z-50 mt-2 w-64 rounded-xl border border-white/10 bg-zinc-900/95 p-1.5 shadow-2xl shadow-black/50 backdrop-blur"
                  >
                    {notConnected.length === 0 ? (
                      <div className="px-3 py-2 text-xs text-zinc-400">
                        Everything is connected 🎉
                      </div>
                    ) : (
                      notConnected.map((c) => {
                        const m = metaFor(c.provider);
                        const MenuIcon = m.icon;
                        return (
                          <button
                            key={c.provider}
                            type="button"
                            role="menuitem"
                            onClick={() => scrollToCard(c.provider)}
                            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-xs text-zinc-200 transition-colors hover:bg-white/[0.06]"
                          >
                            <ProviderMark
                              id={c.provider}
                              size={14}
                              fallback={<MenuIcon size={14} className={m.tint} />}
                            />
                            <span className="flex-1 truncate">{connectionTitle(c)}</span>
                          </button>
                        );
                      })
                    )}
                    <div className="my-1.5 h-px bg-white/[0.08]" />
                    <Link
                      href="/memory?scope=longterm"
                      role="menuitem"
                      onClick={() => setMenuOpen(false)}
                      className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
                    >
                      <HardDrive size={14} className="text-tone-info" />
                      <span className="flex-1">Cloud memory drives</span>
                      <ChevronRight size={13} className="text-zinc-600" />
                    </Link>
                    <Link
                      href="/tools?focus=add"
                      role="menuitem"
                      onClick={() => setMenuOpen(false)}
                      className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
                    >
                      <Wrench size={14} className="text-tone-warn" />
                      {/* v1.354.0 (G48): what it does, not the protocol's name. */}
                      <span className="flex-1">Add a tool</span>
                      <ChevronRight size={13} className="text-zinc-600" />
                    </Link>
                  </div>
                )}
              </div>
            </div>
          }
        />
      </Reveal>

      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      {readyNow.length > 0 && (
        <Reveal>
          <div
            data-testid="connections-ready-banner"
            className="flex flex-wrap items-start gap-x-3 gap-y-1.5 rounded-xl border border-tone-success/20 bg-tone-success/[0.05] px-4 py-3 text-[13px] text-zinc-300"
          >
            <CheckCircle2 size={16} className="mt-0.5 shrink-0 text-tone-success" aria-hidden />
            {/* basis-64: on a phone the link wraps below the sentence
                instead of squeezing it into a one-word column. */}
            <span className="min-w-0 flex-1 basis-64">
              <span className="font-medium text-zinc-100">Ready now, no key needed:</span>{" "}
              {readyNow
                .map(
                  (info) =>
                    // providerDisplay knows the common CLIs ("Claude Code");
                    // a row it does not know keeps the row's own name, never
                    // a raw id like "opencode-cli".
                    `${providerDisplay(info.provider) !== info.provider ? providerDisplay(info.provider) : info.name} (${info.description.charAt(0).toLowerCase()}${info.description.slice(1)})`,
                )
                .join(", ")}
              . Choose {readyNow.length === 1 ? "it" : "one"} in any model picker.
            </span>
            <a
              href="#subscription-providers"
              className="ml-7 inline-flex shrink-0 items-center gap-1 text-xs font-medium text-accent-soft hover:text-accent sm:ml-0 sm:mt-0.5"
            >
              See your plans and model servers <ArrowRight size={12} aria-hidden />
            </a>
          </div>
        </Reveal>
      )}

      {loading && !data ? (
        <Reveal>
          <Card>
            <SkeletonRows rows={4} />
          </Card>
        </Reveal>
      ) : (
        grouped.map((group) => (
          <Reveal key={group.key}>
            <section className="space-y-3.5" aria-labelledby={`conn-group-${group.key}`}>
              {/* The Directory's section header (accent bar + uppercase h2). */}
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <span
                  aria-hidden="true"
                  className="h-4 w-1 rounded-full bg-gradient-to-b from-accent to-accent/20 shadow-[0_0_8px_rgb(var(--accent-rgb)/0.4)]"
                />
                <h2
                  id={`conn-group-${group.key}`}
                  className="text-[12px] font-semibold uppercase tracking-[0.14em] text-zinc-300"
                >
                  {group.title}
                </h2>
                <span className="text-[11px] text-zinc-500">{group.hint}</span>
                <span
                  aria-hidden="true"
                  className="h-px min-w-[2rem] flex-1 bg-gradient-to-r from-white/[0.08] to-transparent"
                />
              </div>
              <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                {group.items.map((conn) => (
                  <ConnectionCard
                    key={conn.provider}
                    conn={conn}
                    onChanged={reload}
                    id={`conn-card-${conn.provider}`}
                    quality={qualityRows}
                  />
                ))}
              </div>
            </section>
          </Reveal>
        ))
      )}

      {/* Measured endpoints (v1.204.0): the capability measurements, BELOW
          the connect cards as their own section. Renders nothing at all when
          no endpoint has a stored profile — deliberately not wrapped in
          Reveal so an empty section leaves no husk in the layout. */}
      <MeasuredEndpoints entries={measuredEntries} />

      {/* v1.316.0: the anchor the "Ready now" line links to. The card keeps
          its place (the measured-endpoints order is unchanged). */}
      <Reveal>
        <div id="subscription-providers" className="scroll-mt-24">
        <Card
          title="Your plans and your own model servers"
          icon={<Terminal size={16} className="text-accent-soft" />}
          right={
            <button
              type="button"
              onClick={rescanClis}
              disabled={rescanBusy}
              title="Look again for Claude Code, Codex, Grok and Ollama on this PC, without restarting Iron Jarvis"
              className={CALM_ACTION}
            >
              {rescanBusy ? (
                <LoaderInline label="Looking…" />
              ) : (
                <>
                  <RefreshCw size={13} /> Look again
                </>
              )}
            </button>
          }
        >
          {rescanNote && (
            <div className="mb-3 space-y-2">
              {rescanNote.ok ? (
                <SuccessNote>{rescanNote.text}</SuccessNote>
              ) : (
                <ErrorNote>{rescanNote.text}</ErrorNote>
              )}
              {/* Readiness 12A (G33): what was found but cannot answer yet,
                  in a quiet line of its own — never inside the green note. */}
              {(rescanNote.signIn ?? []).map((p) => (
                <div key={p} data-testid={`rescan-signed-out-${p}`} className="text-xs text-tone-warn">
                  {subscriptionCliFor(p)?.name ?? p} is on this PC but not signed in.{" "}
                  <CliSignInPress
                    provider={p}
                    variant="inline"
                    testIdPrefix="rescan"
                    onLaunched={() => refreshHealth()}
                  />
                </div>
              ))}
              {(rescanNote.short ?? []).length > 0 && (
                <div data-testid="rescan-not-usable" className="text-xs text-tone-warn">
                  {`${(rescanNote.short ?? []).join("; ")}.`}
                </div>
              )}
            </div>
          )}
          <div className="divide-y divide-white/[0.06]">
            {CLI_PROVIDERS.map((info) => (
              <CliProviderRow
                key={info.provider}
                info={info}
                available={isDetected(info.provider)}
                signedOut={isSignedOut(info.provider)}
                notInstalled={isNotInstalled(info.provider)}
                detected={info.provider === "ollama" && ollamaDetected}
                addressSaved={info.provider === "ollama" && ollamaAddressSaved}
                runningNoModel={info.provider === "ollama" && ollamaRunningNoModel}
                report={qualityRows}
                envelopeModels={envelopeModelsFor(info.provider)}
              />
            ))}
            {/* v1.358.0 (lane 8D): LM Studio / llama.cpp running on this PC,
                under Local Ollama and offered the same one press. */}
            <LocalServerRows />
            {/* v1.443.0: Antigravity signs in by itself (its own Google
                sign-in); a Build › Code tool, said so on its row. */}
            <AntigravityRow lookAgain={agyLookAgain} />
          </div>
          <p className="mt-3 text-[11px] leading-relaxed text-zinc-600">
            These use plans you already pay for, so no API keys are needed. Pick them in any model picker.
          </p>
        </Card>
        </div>
      </Reveal>

      {/* Iron-Proxy accounts (v1.301.0): renders nothing on an older daemon,
          so it is not wrapped in Reveal (no empty husk). */}
      <IronProxyCard />

      <Reveal>
        <Card title="Where else things connect" icon={<Compass size={15} />}>
          <div className="grid gap-3 sm:grid-cols-2">
            {CONNECT_ELSEWHERE.map((tile) => (
              <ConnectElsewhereTile key={tile.href} tile={tile} />
            ))}
          </div>
        </Card>
      </Reveal>

      {/* v1.354.0 (G48): REST hookups were connection CHECKS only, so a card
          promising to "connect any service" was a dead end for a new user.
          They sit in a closed fold after every real door (a quiet line, no
          box); anyone who made one still finds it. v1.357.0 (G84): chat can
          call one now (rest_call, named in a message, asked first); the card
          inside says so.
          Offline, RestHookups renders nothing (the page shows the one
          offline hint), so the fold is not drawn either: no line that opens
          onto an empty space. */}
      {!offline && (
        <Reveal>
          <details data-testid="more-ways-to-connect" className="group/more">
            <summary className="flex w-fit cursor-pointer select-none items-center gap-1.5 text-[12px] font-medium text-zinc-400 transition-colors hover:text-zinc-200 [&::-webkit-details-marker]:hidden">
              <ChevronRight
                size={13}
                aria-hidden
                className="shrink-0 transition-transform duration-200 motion-reduce:transition-none group-open/more:rotate-90"
              />
              More ways to connect (advanced)
            </summary>
            <div className="mt-3">
              <RestHookups />
            </div>
          </details>
        </Reveal>
      )}

      {!offline && (
        <Reveal>
          <p className="flex items-center gap-2 text-xs text-zinc-600">
            <KeyRound size={13} />
            Keys and tokens live in the encrypted vault. Manage them anytime in{" "}
            <Link href="/secrets" className="text-accent-soft hover:text-accent">
              Secrets
            </Link>
            .
          </p>
        </Reveal>
      )}
    </PageShell>
  );
}
