"use client";

/**
 * BROWSE PALETTES: the shelf of ready-made starting points inside the theme
 * maker (Settings → Appearance → Your themes).
 *
 * Search by name, narrow by colour family, pick a card. Picking only FILLS the
 * maker's form (name, main colour, second colour, background feel): the maker
 * still shows both versions, checks readability and saves, exactly as it does
 * for colours typed by hand. Data and matching live in lib/paletteLibrary.ts.
 */

import { useMemo, useState } from "react";
import { Search, X } from "lucide-react";
import {
  FAMILIES,
  PALETTE_LIBRARY,
  familyCounts,
  familyLabel,
  familyOf,
  searchLibrary,
  surfaceLabel,
  swatchesOf,
  type Family,
  type LibraryPalette,
} from "@/lib/paletteLibrary";

function Chip({
  on,
  onClick,
  dot,
  children,
}: {
  on: boolean;
  onClick: () => void;
  dot?: string;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[12px] transition-colors ${
        on
          ? "border-accent/50 bg-accent/[0.12] text-accent-soft"
          : "border-white/10 text-zinc-400 hover:border-white/20 hover:text-zinc-200"
      }`}
    >
      {dot && <span className="h-2.5 w-2.5 rounded-full" style={{ background: dot }} aria-hidden />}
      {children}
    </button>
  );
}

function PaletteCard({ palette, onPick }: { palette: LibraryPalette; onPick: (p: LibraryPalette) => void }) {
  const swatches = swatchesOf(palette);
  const family = familyLabel(familyOf(palette));
  // The tile is the theme's own dark page with its two colours over it.
  const [page, , main, glow] = swatches.map((s) => s.colour);
  return (
    <button
      type="button"
      data-testid={`palette-card-${palette.id}`}
      aria-label={`Start from ${palette.name}`}
      onClick={() => onPick(palette)}
      className="flex items-stretch gap-2.5 rounded-xl border border-white/[0.07] bg-white/[0.02] p-2 text-left transition-colors hover:border-accent/40 hover:bg-accent/[0.05]"
    >
      <span
        aria-hidden
        className="w-10 shrink-0 rounded-lg border border-white/10"
        style={{ background: `linear-gradient(160deg, ${main} 0%, ${glow} 62%, ${page} 100%)` }}
      />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[13px] font-medium text-zinc-200">{palette.name}</span>
        <span className="block truncate text-[11px] text-zinc-500">
          {family} · {surfaceLabel(palette.surface)} background
        </span>
        <span className="mt-1.5 flex overflow-hidden rounded-md border border-white/10" aria-hidden>
          {swatches.map((s) => (
            <span key={s.what} title={s.what} className="h-4 flex-1" style={{ background: s.colour }} />
          ))}
        </span>
        <span className="mt-1 block truncate font-mono text-[10px] text-zinc-500">
          {palette.accent}
          {palette.second ? ` ${palette.second}` : ""}
        </span>
      </span>
    </button>
  );
}

export function PaletteLibrary({
  onPick,
  onClose,
}: {
  onPick: (p: LibraryPalette) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [family, setFamily] = useState<Family | "">("");
  const counts = useMemo(() => familyCounts(), []);
  const hits = useMemo(() => searchLibrary(query, family), [query, family]);

  return (
    <div
      data-testid="palette-library"
      role="group"
      aria-label="Palettes"
      className="space-y-2 rounded-xl border border-white/10 bg-ink-900/60 p-2.5"
    >
      <div className="flex items-center gap-2">
        <label className="relative min-w-0 flex-1">
          <Search
            size={13}
            aria-hidden
            className="pointer-events-none absolute left-2.5 top-1/2 z-10 -translate-y-1/2 text-zinc-500"
          />
          <input
            type="search"
            aria-label="Search palettes"
            placeholder="Search palettes"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="field w-full pl-8 text-[13px]"
          />
        </label>
        <button
          type="button"
          aria-label="Close palettes"
          title="Close"
          onClick={onClose}
          className="rounded-md p-1.5 text-zinc-400 hover:text-zinc-100"
        >
          <X size={14} aria-hidden />
        </button>
      </div>

      <div className="flex flex-wrap gap-1" role="group" aria-label="Show palettes by colour">
        <Chip on={family === ""} onClick={() => setFamily("")}>
          All {PALETTE_LIBRARY.length}
        </Chip>
        {FAMILIES.map((f) => (
          <Chip key={f.id} on={family === f.id} onClick={() => setFamily(f.id)} dot={f.dot}>
            {f.label} {counts[f.id]}
          </Chip>
        ))}
      </div>

      {hits.length === 0 ? (
        <p data-testid="palette-library-empty" className="px-1 py-3 text-[12px] text-zinc-500">
          No palettes match.{" "}
          <button
            type="button"
            className="text-accent-soft underline"
            onClick={() => {
              setQuery("");
              setFamily("");
            }}
          >
            Show all palettes
          </button>
        </p>
      ) : (
        <div
          data-testid="palette-library-grid"
          className="grid max-h-[340px] grid-cols-1 gap-1.5 overflow-y-auto pr-0.5 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2"
        >
          {hits.map((p) => (
            <PaletteCard key={p.id} palette={p} onPick={onPick} />
          ))}
        </div>
      )}

      <p className="px-1 text-[11px] text-zinc-500">
        Pick one to start from. You can change any colour before you save.
      </p>
    </div>
  );
}
