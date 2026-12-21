"use client";

import type { ReactNode } from "react";

// Real brand marks, bundled at build time from Simple Icons (import-only — no
// logos are hand-drawn here) so nothing phones a logo CDN and the marks work
// fully offline, in keeping with the local-first ethos. Imported per-icon so
// only the marks we use ship in the bundle. Any id without a brand mark falls
// back to its emoji (Marketplace) or a provided lucide icon (Connections).
import {
  // Marketplace connectors
  siGithub,
  siPostgresql,
  siSentry,
  siPuppeteer,
  siGmail,
  siNotion,
  siGooglemaps,
  siGoogledrive,
  siGooglecalendar,
  siGooglesheets,
  siGoogledocs,
  siDropbox,
  siBox,
  siBrave,
  siStripe,
  siLinear,
  siQuickbooks,
  siXero,
  siAtlassian,
  siFigma,
  // Connections / model providers
  siAnthropic,
  siClaude,
  siGooglegemini,
  siOllama,
  siOpenrouter,
} from "simple-icons";

interface BrandIcon {
  title: string;
  hex: string; // brand color, no leading "#"
  path: string; // single 24x24 SVG path
}

/**
 * Id → Simple Icons brand mark. Ids are globally unique in the app's vocabulary
 * (Marketplace connector ids + model-provider ids don't collide). Brands not in
 * the set fall back:
 *   - OpenAI: removed from Simple Icons at OpenAI's request → lucide Bot.
 *   - xAI / Grok: no dedicated mark (the only "X" is Twitter's — misleading) →
 *     lucide Zap.
 */
const BRAND: Record<string, BrandIcon> = {
  // --- Marketplace connectors ---
  github: siGithub,
  postgres: siPostgresql,
  sentry: siSentry,
  puppeteer: siPuppeteer,
  gmail: siGmail,
  notion: siNotion,
  google_maps: siGooglemaps,
  google_drive: siGoogledrive,
  google_calendar: siGooglecalendar,
  google_sheets: siGooglesheets,
  google_docs: siGoogledocs,
  dropbox: siDropbox,
  box: siBox,
  brave_search: siBrave,
  stripe: siStripe,
  linear: siLinear,
  quickbooks_online: siQuickbooks,
  xero: siXero,
  atlassian: siAtlassian,
  figma: siFigma,
  // --- Model providers (Connections) ---
  anthropic: siAnthropic,
  "claude-cli": siClaude,
  google: siGooglegemini, // the Google provider is Gemini
  openrouter: siOpenrouter,
  ollama: siOllama,
};

/** The brand mark for an id, or undefined when there is none. */
export function brandIcon(id: string): BrandIcon | undefined {
  return BRAND[id];
}

/** Whether an id has a real brand mark (vs. a fallback). */
export function hasBrandMark(id: string): boolean {
  return id in BRAND;
}

/** Sentinel for a brand colour too dark to draw as-is. */
const THEME_INK = "currentColor";

/**
 * A brand color too dark to read on the dark UI (GitHub #181717, Notion #000000,
 * Anthropic #191919, Ollama #000000, …) draws in the THEME's strongest text ink
 * instead; brighter brand colors render as-is.
 *
 * v1.313.0: that ink used to be a literal near-white (#e8e8ea), which was
 * invisible on Daylight and Liquid Glass's white tiles. It is now
 * `currentColor` under `text-zinc-100` set ON THE SVG ITSELF (so an accent
 * button around it cannot recolour the mark), and the zinc scale inverts per
 * Mark: near-white on the dark themes, near-black on the light ones.
 */
function displayFill(hex: string): string {
  const h = hex.replace("#", "");
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return Number.isNaN(lum) || lum < 0.4 ? THEME_INK : `#${h}`;
}

/** The raw brand SVG in its (legibility-adjusted) color. */
function BrandSvg({ brand, size }: { brand: BrandIcon; size: number }) {
  const fill = displayFill(brand.hex);
  return (
    <svg
      role="img"
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill={fill}
      className={fill === THEME_INK ? "text-zinc-100" : undefined}
      aria-label={`${brand.title} logo`}
    >
      <path d={brand.path} />
    </svg>
  );
}

/**
 * The connector's real brand mark on a softly glowing tile, in its brand color
 * (Marketplace). Falls back to the emoji `glyph` for connectors with no brand
 * mark (the emoji tile keeps the prior look, incl. the emerald tint when
 * connected). Purely presentational.
 */
export function BrandGlyph({
  id,
  glyph,
  connected = false,
}: {
  id: string;
  glyph: string;
  connected?: boolean;
}) {
  const brand = brandIcon(id);

  if (!brand) {
    return (
      <span
        aria-hidden="true"
        className="relative grid h-12 w-12 shrink-0 place-items-center"
      >
        <span
          className={`absolute inset-0 rounded-2xl blur-[10px] transition-colors ${
            connected ? "bg-emerald-400/20" : "bg-accent/15"
          }`}
        />
        <span
          className={`relative grid h-12 w-12 place-items-center rounded-2xl border text-2xl leading-none ${
            connected
              ? "border-emerald-400/30 bg-emerald-400/[0.06]"
              : "border-white/[0.1] bg-white/[0.03]"
          }`}
        >
          {glyph}
        </span>
      </span>
    );
  }

  const fill = displayFill(brand.hex);
  return (
    <span
      aria-hidden="true"
      className="relative grid h-12 w-12 shrink-0 place-items-center"
    >
      <span
        className="absolute inset-0 rounded-2xl blur-[10px]"
        style={{
          backgroundColor: fill === THEME_INK ? "rgb(var(--zinc-100))" : fill,
          opacity: 0.16,
        }}
      />
      <span className="relative grid h-12 w-12 place-items-center rounded-2xl border border-white/[0.1] bg-white/[0.04]">
        <BrandSvg brand={brand} size={24} />
      </span>
    </span>
  );
}

/**
 * Just the brand MARK for an id (no tile), in its brand color — for surfaces
 * that own their own tile (Connections cards, the Add-connection menu, the CLI
 * provider rows). Renders `fallback` (a lucide icon) when there is no brand
 * mark, so brand-less providers (OpenAI, xAI, custom, mock) keep their current
 * look.
 */
export function ProviderMark({
  id,
  size = 18,
  fallback,
}: {
  id: string;
  size?: number;
  fallback: ReactNode;
}) {
  const brand = brandIcon(id);
  if (!brand) return <>{fallback}</>;
  return <BrandSvg brand={brand} size={size} />;
}

/** Accent tints for apps without a Simple Icons entry (trademark-removed or
 *  specialized practice tools), so every Popular plug-ins row has a crisp,
 *  consistent geometric badge instead of a raw emoji. */
const MONOGRAM_TONE: Readonly<Record<string, { label: string; bg: string; fg: string }>> = {
  slack: { label: "SL", bg: "bg-fuchsia-500/15 border-fuchsia-400/25", fg: "text-fuchsia-300" },
  microsoft_365: { label: "M3", bg: "bg-sky-500/15 border-sky-400/25", fg: "text-sky-300" },
  onedrive: { label: "OD", bg: "bg-blue-500/15 border-blue-400/25", fg: "text-blue-300" },
  taxdome: { label: "TD", bg: "bg-indigo-500/15 border-indigo-400/25", fg: "text-indigo-300" },
  karbon: { label: "KB", bg: "bg-violet-500/15 border-violet-400/25", fg: "text-violet-300" },
  sharefile: { label: "SF", bg: "bg-teal-500/15 border-teal-400/25", fg: "text-teal-300" },
  docusign: { label: "DS", bg: "bg-amber-500/15 border-amber-400/25", fg: "text-amber-300" },
  pixio: { label: "PX", bg: "bg-rose-500/15 border-rose-400/25", fg: "text-rose-300" },
};

/**
 * Compact 36x36 brand tile for dense lists (Popular plug-ins grid on /plugins).
 * Uses bundled Simple Icons SVGs where available, otherwise a clean two-letter
 * monogram badge tinted to the app — fully offline and light/dark theme safe.
 */
export function BrandBadge({ id, name }: { id: string; name: string }) {
  const brand = brandIcon(id);
  if (brand) {
    return (
      <span
        aria-hidden="true"
        className="grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-white/[0.1] bg-white/[0.04]"
      >
        <BrandSvg brand={brand} size={20} />
      </span>
    );
  }
  const tone = MONOGRAM_TONE[id] ?? {
    label: (name.replace(/[^A-Za-z0-9]/g, "").slice(0, 2) || "PL").toUpperCase(),
    bg: "bg-white/[0.06] border-white/[0.12]",
    fg: "text-zinc-200",
  };
  return (
    <span
      aria-hidden="true"
      className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl border text-xs font-semibold tracking-tight ${tone.bg} ${tone.fg}`}
    >
      {tone.label}
    </span>
  );
}
