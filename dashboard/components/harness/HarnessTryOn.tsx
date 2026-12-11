"use client";

/**
 * v1.397.0: the box's "Try on…" control (lib/buildAttempts, the daemon's
 * harness/attempts.py) — the second way to ask for attempts besides the words
 * "try this with A, B and C". Opt-in, per message: the picks ride the NEXT
 * message only (`try_on`), and the chip says so ("Try on 2 models") until it
 * is sent or cleared. At most three; under Local only the list offers only
 * models that stay on this network (the daemon refuses any other anyway).
 *
 * v1.400.7 (the user, with a screenshot of one long flat list of every model
 * of every provider): the list is GROUPED BY PROVIDER, the composer's model
 * menu's shape (components/chat/ModelMenu) — one row per provider, local
 * first, each marked where it runs, each opening a pop-out of its models with
 * a checkbox and "local" / "cloud" on every one; no model listed twice; the
 * user's own model server named once (lib/tryOnMenu). A typed word finds a
 * model across every provider; the picks are listed at the top, so a tick
 * inside a closed pop-out is still in sight.
 *
 * v1.400.8: the list itself (picks, find box, provider rows, models) is
 * TryOnModels, shared with the Tonight form; this file is the menu around it.
 *
 * v1.437.0 (the new-session box, HarnessStartComposer): `unavailable` says why
 * Try on cannot be used there yet (no folder, a folder outside a git
 * repository, a session that starts by planning). The chip stays in the row,
 * focusable, named by its words, its tooltip saying why; a press opens the
 * same box with that reason in place of the list — never a chip that silently
 * does nothing.
 *
 * Next leaps 23-a (THE COUNCIL, D-23.1): the chip reads "Council…" and lists
 * the user's coding tools that are installed and signed in (Claude Code,
 * Codex, …) ABOVE the models (`tools`, read when the list first opens:
 * `onOpen`). A pick of a tool makes the next message start from the
 * council's start card (lib/council); under Local only no tool is offered
 * (each works in the cloud, or cannot be told to stay local).
 *
 * The list is PORTALED to the page and fixed above the chip, always inside
 * the window (`tryOnMenuPosition`): the session's columns clip what overflows
 * them, and on a phone the chip sits mid-row. A provider's pop-out floats
 * beside its row on the right (the chip sits at the box's left edge, so the
 * left has no room — components/chat/FitPanel `toward`); below 640 px it opens
 * under its row, inside the list. A disclosure (not a form): every button is
 * `type="button"`; Escape closes an open pop-out (the focus back on its
 * provider), then the list (the focus back on the chip); a press outside
 * closes it. The menu has no backdrop blur: a backdrop filter makes a box the
 * containing block of the FIXED pop-outs inside it, and would clip them.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { Layers, X } from "lucide-react";
import { TryOnModels, isPhone } from "@/components/harness/TryOnModels";
import { composerChipClass, fitIconChip, fitShows, fitWords, iconOnlyTitle } from "@/lib/composerChips";
import {
  MAX_ATTEMPTS,
  tryOnChipWords,
  tryOnMenuPosition,
  type TryOnPick,
  type TryOnRow,
} from "@/lib/buildAttempts";
import { tryOnGroups } from "@/lib/tryOnMenu";
import { toolPick, type CouncilTool } from "@/lib/council";
import { TRY_ON_ALONE } from "@/lib/sessionTeam";
import type { CatalogRow } from "@/lib/answeredModel";

type Place = ReturnType<typeof tryOnMenuPosition>;

/** The council chip's tooltip (next leaps 23-a: tools and models). */
const TRY_ON_TITLE =
  "The council: your coding tools and models each do this message in their own copy of the folder — then keep the one you want";

/** v1.403.0: the tooltip while the session has a TEAM — "Try on" is not the
 *  team: each model does the whole task alone. */
export function tryOnTitle(teamSet: boolean): string {
  return teamSet ? `${TRY_ON_TITLE}. ${TRY_ON_ALONE}.` : TRY_ON_TITLE;
}

export function TryOnControl({
  models,
  localOnly,
  picks,
  onChange,
  disabled,
  iconOnly = false,
  teamSet = false,
  unavailable = "",
  fix,
  fixNote = null,
  note = "",
  tools = [],
  onOpen,
}: {
  models: readonly (TryOnRow & CatalogRow)[];
  localOnly: boolean;
  picks: readonly TryOnPick[];
  onChange: (next: TryOnPick[]) => void;
  disabled?: boolean;
  /** v1.400.0: the composer's toolbar (lib/toolbarFit) has taken its
   *  `tryon` step; the chip's tooltip then leads with its words. Its shape
   *  follows the toolbar's `data-fit-tryon` (CSS). */
  iconOnly?: boolean;
  /** v1.403.0: the session has a team (the tooltip says Try on is not it). */
  teamSet?: boolean;
  /** v1.437.0: why Try on cannot be used here, in words ("" = it can). */
  unavailable?: string;
  /** v1.455.0 (0j.4 item 33): a press that removes the reason (the folder
   *  is not set up for copies yet: set it up), drawn under it. */
  fix?: { label: string; busy?: boolean; onPress: () => void };
  /** What that press said (done, or why not). */
  fixNote?: string | null;
  /** Next leaps 23-d: a line above the list when the council CAN be used but
   *  works differently here (a folder that is not a repository: plain
   *  copies), with `fix` drawn under it as an offer. */
  note?: string;
  /** Next leaps 23-a: the coding tools listed above the models. */
  tools?: readonly CouncilTool[];
  /** Next leaps 23-a: the list opened (the host reads the tools then). */
  onOpen?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [place, setPlace] = useState<Place | null>(null);
  /** The provider whose pop-out is open (kept here: the menu's own buttons'
   *  Escape closes it first). */
  const [sub, setSub] = useState<string | null>(null);
  const chipRef = useRef<HTMLButtonElement | null>(null);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const doneRef = useRef<HTMLButtonElement | null>(null);
  const groups = useMemo(() => tryOnGroups(models, localOnly), [models, localOnly]);

  // Each opening starts with every pop-out closed (and, TryOnModels mounting
  // afresh, an empty find box).
  const [openedFor, setOpenedFor] = useState(false);
  if (open !== openedFor) {
    setOpenedFor(open);
    if (open) setSub(null);
  }
  const onOpenRef = useRef(onOpen);
  onOpenRef.current = onOpen;
  useEffect(() => {
    if (open) onOpenRef.current?.();
  }, [open]);
  // Next leaps 23-a: the coding tools, above the models (never under Local only).
  const shownTools = localOnly ? [] : tools;
  const toolPicked = (id: string) => picks.some((p) => p.tool === id);
  const toggleTool = (t: CouncilTool) => {
    if (toolPicked(t.id)) onChange(picks.filter((p) => p.tool !== t.id));
    else if (picks.length < MAX_ATTEMPTS) onChange([...picks, toolPick(t)]);
  };

  const measure = useCallback(() => {
    const chip = chipRef.current;
    if (!chip) return;
    const r = chip.getBoundingClientRect();
    const de = document.documentElement;
    const next = tryOnMenuPosition(
      { left: r.left, top: r.top },
      { width: de.clientWidth || window.innerWidth, height: de.clientHeight || window.innerHeight },
    );
    setPlace((prev) =>
      prev &&
      prev.left === next.left &&
      prev.bottom === next.bottom &&
      prev.width === next.width &&
      prev.maxHeight === next.maxHeight
        ? prev
        : next,
    );
  }, []);

  useLayoutEffect(() => {
    if (open) measure();
  }, [open, measure]);

  // v1.437.0: with nothing to pick (`unavailable`), the focus goes into the
  // box once per opening, on its only button.
  useEffect(() => {
    if (open && unavailable) doneRef.current?.focus({ preventScroll: true });
  }, [open, unavailable]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node | null;
      if (t && (boxRef.current?.contains(t) || chipRef.current?.contains(t))) return;
      setOpen(false);
    };
    // A scroll inside the list moves the rows, not the chip: the list stays.
    const onScroll = (e: Event) => {
      if (e.target instanceof Node && boxRef.current?.contains(e.target)) return;
      measure();
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [open, measure]);

  const close = () => {
    setOpen(false);
    chipRef.current?.focus();
  };
  const onMenuKey = (e: KeyboardEvent<HTMLDivElement>) => {
    // An IME composing a word owns its keys (its Escape drops the word).
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      if (sub) {
        const id = sub;
        setSub(null);
        Array.from(boxRef.current?.querySelectorAll<HTMLElement>('[data-testid="harness-try-on-group"]') ?? [])
          .find((el) => el.dataset.group === id)
          ?.focus();
        return;
      }
      close();
      return;
    }
    if (e.key !== "Tab") return;
    // The list is on the page's top layer — the end of the page in tab order:
    // Shift+Tab from its first control goes back to the chip, Tab from its
    // last moves on from the chip (the model menu's rule).
    const items = Array.from(
      e.currentTarget.querySelectorAll<HTMLElement>("input:not([disabled]), button:not([disabled])"),
    );
    if (!items.length) return;
    const at = document.activeElement;
    if (e.shiftKey && at === items[0]) {
      e.preventDefault();
      chipRef.current?.focus();
    } else if (!e.shiftKey && at === items[items.length - 1]) {
      chipRef.current?.focus();
    }
  };

  const menu = open ? (
    <div
      ref={boxRef}
      data-testid="harness-try-on-menu"
      role="group"
      aria-label="Who does this in the council"
      onKeyDown={onMenuKey}
      style={{
        position: "fixed",
        left: place?.left ?? 16,
        bottom: place?.bottom ?? 96,
        width: place?.width ?? 320,
        maxHeight: place?.maxHeight,
      }}
      className="z-[60] flex flex-col rounded-xl border border-white/10 bg-zinc-900 p-2 shadow-xl shadow-black/40"
    >
      {unavailable ? (
        // v1.437.0: why it cannot be used here, in the list's place.
        <div className="shrink-0">
          <p data-testid="harness-try-on-unavailable" className="px-1 pb-1 text-[12px] leading-5 text-zinc-400">
            {unavailable}
          </p>
          {fix ? (
            <button
              type="button"
              data-testid="harness-try-on-fix"
              onClick={fix.onPress}
              disabled={fix.busy}
              className="mx-1 mb-1 inline-flex h-7 items-center rounded-lg border border-white/10 px-2 text-[12px] text-zinc-200 transition-colors hover:bg-white/[0.06] disabled:opacity-50"
            >
              {fix.busy ? "Setting it up…" : fix.label}
            </button>
          ) : null}
          {fixNote ? (
            <p data-testid="harness-try-on-fix-note" role="status" className="px-1 pb-1 text-[12px] leading-5 text-zinc-400">
              {fixNote}
            </p>
          ) : null}
        </div>
      ) : (
        <>
          {note ? (
            <p data-testid="harness-try-on-note" className="shrink-0 px-1 pb-1 text-[12px] leading-5 text-zinc-400">
              {note}
            </p>
          ) : null}
          {note && fix ? (
            <button
              type="button"
              data-testid="harness-try-on-fix"
              onClick={fix.onPress}
              disabled={fix.busy}
              className="mx-1 mb-1 inline-flex h-7 shrink-0 items-center self-start rounded-lg border border-white/10 px-2 text-[12px] text-zinc-200 transition-colors hover:bg-white/[0.06] disabled:opacity-50"
            >
              {fix.busy ? "Making it a repository…" : fix.label}
            </button>
          ) : null}
          {fixNote ? (
            <p data-testid="harness-try-on-fix-note" role="status" className="shrink-0 px-1 pb-1 text-[12px] leading-5 text-zinc-400">
              {fixNote}
            </p>
          ) : null}
          <p className="shrink-0 px-1 pb-1 text-[12px] leading-5 text-zinc-400">
            {/* v1.455.0 (0j.4 item 33): the user's words, never "branch". */}
            Pick up to {MAX_ATTEMPTS}. Each does your next message in its own copy of the folder; you keep one.
            {localOnly ? " Local only: models on this PC or your network." : ""}
            {teamSet ? " Each one works alone, without the team." : ""}
          </p>
          {shownTools.length ? (
            <div data-testid="council-tools" role="group" aria-label="Coding tools" className="mb-1 shrink-0 px-1">
              <p className="pb-0.5 text-[11px] uppercase tracking-wide text-zinc-500">Coding tools</p>
              <ul className="grid gap-0.5">
                {shownTools.map((t) => {
                  const picked = toolPicked(t.id);
                  const full = !picked && picks.length >= MAX_ATTEMPTS;
                  return (
                    <li key={t.id}>
                      <label
                        data-testid="council-tool"
                        data-tool={t.id}
                        title={full ? `At most ${MAX_ATTEMPTS} attempts` : undefined}
                        className={`flex min-w-0 cursor-pointer items-center gap-2 rounded-lg px-1.5 py-1 text-[12px] text-zinc-200 hover:bg-white/[0.05] ${full ? "opacity-50" : ""}`}
                      >
                        <input
                          type="checkbox"
                          checked={picked}
                          disabled={full}
                          onChange={() => toggleTool(t)}
                          className="h-3.5 w-3.5 shrink-0 accent-[var(--accent)]"
                        />
                        <span className="min-w-0 truncate">{t.label}</span>
                        <span className="ml-auto shrink-0 text-[11px] text-zinc-500">its own session</span>
                      </label>
                    </li>
                  );
                })}
              </ul>
              <p className="pt-1 text-[11px] uppercase tracking-wide text-zinc-500">Models</p>
            </div>
          ) : null}
          <TryOnModels
            groups={groups}
            picks={picks}
            onChange={onChange}
            localOnly={localOnly}
            layout="pop-out"
            openGroup={sub}
            onOpenGroup={setSub}
            refitKey={place}
            // The focus goes into the list once per opening (it is at the page's
            // end): the find box on a wide window, the first provider on a phone
            // (a focused box there pops the keyboard over the list).
            autoFocus={isPhone() ? "group" : "filter"}
            className="flex min-h-0 flex-col"
          />
        </>
      )}
      <div className="flex shrink-0 justify-end gap-1 pt-1">
        {picks.length && !unavailable ? (
          <button
            type="button"
            onClick={() => onChange([])}
            className="rounded-full px-2.5 py-1 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
          >
            Clear
          </button>
        ) : null}
        <button
          type="button"
          ref={doneRef}
          data-testid="harness-try-on-done"
          onClick={close}
          className="rounded-full bg-white/[0.08] px-3 py-1 text-[12px] text-zinc-200 hover:bg-white/[0.14]"
        >
          Done
        </button>
      </div>
    </div>
  ) : null;

  return (
    <div className="flex items-center">
      <button
        ref={chipRef}
        type="button"
        data-testid="harness-try-on"
        aria-expanded={open}
        aria-haspopup="true"
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
        // v1.400.0: its words were its name; in a toolbar out of room they go.
        aria-label={tryOnChipWords(picks)}
        // v1.437.0: not usable here — still focusable, and it says why.
        aria-disabled={unavailable ? true : undefined}
        data-unavailable={unavailable ? "true" : undefined}
        title={
          unavailable
            ? iconOnly
              ? iconOnlyTitle(tryOnChipWords(picks), unavailable)
              : unavailable
            : iconOnly
              ? iconOnlyTitle(tryOnChipWords(picks), tryOnTitle(teamSet))
              : tryOnTitle(teamSet)
        }
        className={`${composerChipClass(picks.length > 0)}${picks.length > 0 ? "" : ` ${fitIconChip("tryon")}`}${unavailable ? " opacity-60" : ""}`}
      >
        <Layers size={14} aria-hidden className="shrink-0" />
        <span className={fitWords("tryon")}>{tryOnChipWords(picks)}</span>
        {/* Review: with models picked, a layers icon alone would tell it by
            hue; the chip keeps the count, as the chat's tools chip does. */}
        {picks.length > 0 ? <span className={`hidden ${fitShows("tryon")}`}>{picks.length}</span> : null}
      </button>
      {picks.length > 0 && !open && !unavailable ? (
        <button
          type="button"
          data-testid="harness-try-on-clear"
          aria-label="Do not ask the council"
          title="Do not ask the council"
          onClick={() => onChange([])}
          className="ml-0.5 inline-grid h-5 w-5 place-items-center rounded-full text-zinc-500 hover:bg-white/[0.08] hover:text-zinc-200"
        >
          <X size={11} aria-hidden />
        </button>
      ) : null}
      {menu && typeof document !== "undefined" ? createPortal(menu, document.body) : null}
    </div>
  );
}
