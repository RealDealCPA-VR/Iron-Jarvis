"use client";

/**
 * The pane rail — Build's spine (v1.218.0).
 *
 * v1.217.0 taught the app what each pane's agent is DOING and then put the
 * answer on the panes themselves: a chip in each header and a strip above the
 * canvas. The user's verdict on opening it was exact — "it looks the exact
 * same, no tabs to see different terminals with a status pane on the left" —
 * and they were right. The states were real; the SHAPE was not. herdr's whole
 * feel comes from the list: every agent in one column with its state, one pane
 * in focus, and nothing to hunt for. A free-form canvas of overlapping windows
 * is the thing that framing exists to replace.
 *
 * So this is the list, and Build now opens on it.
 *
 * WHY EVERY PANE STILL RENDERS. Only one pane is VISIBLE here, but none is
 * unmounted and none is `display:none` — the page stacks them all in the same
 * box and toggles `visibility`. That constraint is older than this component
 * (v1.190.0): a terminal in a zero-sized holder wraps its replay into a
 * default-sized buffer that no later fit can undo, so a hidden pane must keep
 * a real box. The rail selects; it never tears down.
 *
 * WHAT IT REFUSES TO DO. It does not reorder itself by state. Sorting the
 * blocked pane to the top is the obvious move and it is wrong: the list is
 * something you click, and a list that rearranges under the cursor while an
 * agent's state flickers costs more than the scan it saves. Blocked rows are
 * found by the amber pulse instead, and the header carries a jump for the case
 * where the list is long enough to scroll.
 *
 * WHAT IT ALSO OWNS (v1.238.0). Per-pane CAPABILITIES, for the same reason
 * renaming moved here in v1.219.0: this is the only surface that lists every
 * pane, so it is the only one where you can set five of them without visiting
 * five panes. Browser is enforced (v1.238.0); Memory is enforced from v1.290.0
 * but ONLY for what a program launched in the pane (Claude Code, Codex…) can
 * read through Jarvis's MCP link — memory_search, memory_read and ltm_search,
 * read-only — and the pane's own chat is not gated by it. Files, Shell and
 * Extensions are recorded, not enforced. The popover says each of those in its
 * own copy rather than shipping checkboxes that look live and gate nothing —
 * which is the v1.218.0 lesson written as a rule.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Check, Pencil, Plus, SlidersHorizontal, X } from "lucide-react";

import { get, patch } from "@/lib/api";
import { hasOpenModal } from "@/components/Modal";
import { formatAge } from "@/lib/threadStatus";
import {
  PaneDot,
  stateWord,
  type PaneDisplay,
} from "@/components/terminal/PaneState";
import type { BrowserStatus } from "@/lib/types";
import type { PaneAccountBadge } from "@/lib/paneAccounts";

/**
 * A pane's Capabilities (v1.238.0, D20). Deliberately declared HERE rather than
 * imported: the popover is the only consumer, and every field is optional, so a
 * `PaneCapabilities` from `lib/types` assigns to it without this file having to
 * be edited in lock-step with that one.
 */
export interface RailPaneCapabilities {
  files?: boolean;
  shell?: boolean;
  browser?: boolean;
  extensions?: boolean;
  memory?: boolean;
}

export type RailCapabilityKey = keyof RailPaneCapabilities;

/** The five boxes, in D20's order. */
export const PANE_CAPABILITIES: {
  key: RailCapabilityKey;
  label: string;
  hint: string;
}[] = [
  { key: "files", label: "Files", hint: "read and write in this terminal's folder" },
  { key: "shell", label: "Shell", hint: "run commands in this terminal" },
  { key: "browser", label: "Browser", hint: "drive your browser through Jarvis" },
  { key: "extensions", label: "Extensions", hint: "use this install's extensions" },
  {
    key: "memory",
    label: "Memory",
    hint: "search and read this install's memory and the earlier work in this folder (read-only)",
  },
];

/** The capability whose box also waits on an INSTALL setting (browser_access). */
export const ENFORCED_CAPABILITY: RailCapabilityKey = "browser";

/**
 * v1.290.0: Memory is enforced, but narrowly — the daemon's MCP server admits
 * EXACTLY memory_search, memory_read and ltm_search (read-only) to a program
 * launched in a pane whose Memory box is ticked. The pane's own chat is not
 * gated by it. The word says both halves so the box never claims more.
 */
export const MEMORY_CAPABILITY: RailCapabilityKey = "memory";

/** The two `browser_access` words under which a pane's Browser box can be live. */
const BROWSER_ACCESS_LIVE = ["read_only", "interactive"];

/** Every key present and boolean, so a PATCH body is never half a map. */
export function fullCapabilities(
  ...layers: (RailPaneCapabilities | null | undefined)[]
): Required<RailPaneCapabilities> {
  const out: Required<RailPaneCapabilities> = {
    files: false,
    shell: false,
    browser: false,
    extensions: false,
    memory: false,
  };
  for (const layer of layers) {
    if (!layer) continue;
    for (const cap of PANE_CAPABILITIES) {
      const v = layer[cap.key];
      if (typeof v === "boolean") out[cap.key] = v;
    }
  }
  return out;
}

/**
 * What a capability box says about itself — the WORD, never colour alone.
 *
 * `access` is the live `config.browser_access`; `""` means the install setting
 * has not answered yet, and `failed` means asking for it did not work. Both are
 * unavailable, because a Browser box that renders live on an unknown setting is
 * the v1.218.0 lie in miniature.
 *
 * `on` is THIS PANE'S recorded value, and it is a parameter because from
 * v1.238.0 an unticked Browser box is not decoration — the daemon's chat gate
 * and its outward MCP grant both refuse a pane that has not been ticked. A
 * single word "enforced" printed under both a ticked and an unticked box
 * described the SETTING and left the user to guess what it did to the pane in
 * front of them, which is the same distance between copy and code the v1.218.0
 * lesson is about. So the word names the effect on this pane, in the direction
 * the box is currently pointing.
 */
export function capabilityStatus(
  key: RailCapabilityKey,
  access: string,
  failed: boolean,
  on = false,
): { word: string; available: boolean; offForInstall: boolean } {
  if (key === MEMORY_CAPABILITY) {
    return {
      word: on
        ? "enforced — a launched agent may search and read memory through Jarvis (read-only); this terminal's chat is not affected"
        : "enforced — a launched agent gets no memory tools through Jarvis; this terminal's chat is not affected",
      available: true,
      offForInstall: false,
    };
  }
  if (key !== ENFORCED_CAPABILITY) {
    return {
      word: "recorded, not enforced yet — nothing gates on it",
      available: true,
      offForInstall: false,
    };
  }
  if (failed) {
    return { word: "install setting unreadable", available: false, offForInstall: false };
  }
  if (!access) {
    return { word: "checking this install", available: false, offForInstall: false };
  }
  if (!BROWSER_ACCESS_LIVE.includes(access)) {
    return { word: "off for this install", available: false, offForInstall: true };
  }
  return {
    word: on
      ? "enforced — this terminal may use your browser"
      : "enforced — this terminal gets no browser tools",
    available: true,
    offForInstall: false,
  };
}

export interface RailPane {
  id: string;
  /** The pane's human handle, else its shell's name. */
  label: string;
  state: PaneDisplay;
  /** The CLI's own name — "Claude Code", "Grok CLI", "Pi" — not its id.
   *  Empty when the pane is a plain shell. */
  cli?: string | null;
  /** The pane's folder — the second line, and often the real identifier. */
  cwd?: string | null;
  /** Terminal output arrived that this browser has not shown. */
  unseen?: boolean;
  /** The pane's hidden chat layer is holding an approval. */
  chatApproval?: boolean;
  /** Server-side per-pane Capabilities (D20). Absent = the daemon has not been
   *  asked yet, which renders as five unticked boxes — the safe default and
   *  exactly how an old `terminals.json` snapshot restores. */
  capabilities?: RailPaneCapabilities | null;
  /** v1.302.0: the account the pane started on — the header chip's short
   *  label ("Claude · Work Max"). Absent for a pane without accounts. */
  account?: PaneAccountBadge | null;
  /** v1.329.0: when the terminal was opened (the daemon's `created_at`), drawn
   *  as a quiet age on the row ("now", "12m", "3h"), like the chat list. */
  since?: string | null;
}

/** The colour of a row's state word: tone tokens only, so Daylight inks it. */
function stateTone(state: PaneDisplay): string {
  if (state === "blocked") return "text-tone-warn";
  if (state === "working") return "text-accent-soft";
  // v1.353.0 (G52): "stopped — take a look" is not a success — the same
  // quiet zinc as PaneState's done look (no green anywhere for it).
  if (state === "done") return "text-zinc-300";
  return "";
}

/** The row's ghost actions (v1.329.0): hidden on a mouse screen until the row
 *  is hovered or holds focus, always shown on a touch screen, and real buttons
 *  in the tab order either way, so the keyboard reaches them too. */
const RAIL_ACTION =
  "grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-[opacity,color,background-color] focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";
/** The rail's footer presses ("New terminal", and the page's "Canvas"): quiet
 *  ghost rows that fill on hover, the same shape as a terminal row. */
export const RAIL_FOOTER_BUTTON =
  "flex h-8 w-full items-center gap-2 rounded-[10px] px-2.5 text-left text-[13px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const RAIL_ACTIONS_HIDDEN =
  "[@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/row:opacity-100 [@media(hover:hover)]:group-focus-within/row:opacity-100";

export function PaneRail({
  panes,
  focusedId,
  onFocus,
  onClose,
  onRename,
  onNew,
  busy = false,
  footer,
  now,
  reopening = 0,
  restoreFailed,
  notReopened,
}: {
  panes: RailPane[];
  focusedId: string | null;
  onFocus: (id: string) => void;
  onClose: (id: string) => void;
  /** Commit a new name for a pane. "" clears it back to the shell's name. */
  onRename: (id: string, name: string) => void;
  onNew: () => void;
  busy?: boolean;
  /** The layout switch, supplied by the page so the rail owns no modes. */
  footer?: React.ReactNode;
  /** "Now" for the ages (tests pass a fixed clock). */
  now?: number;
  /** v1.406.0 (part 6 follow-up): panes the daemon is still reopening after
   *  a restart. With no pane yet, the empty line says so instead. */
  reopening?: number;
  /** v1.418.1: the sentence for panes the daemon GAVE UP reopening after a
   *  restart (lib/restoreFailed), shown as one quiet line; absent = none. */
  restoreFailed?: string;
  /** Third plan TM3 + TM19: those terminals one row each, with Try again and
   *  Close (components/terminal/NotReopenedList). Shown in place of the
   *  one-line sentence when the daemon names them. */
  notReopened?: React.ReactNode;
}) {
  const clock = now ?? Date.now();
  const blocked = panes.filter((p) => p.state === "blocked");

  // RENAMING FROM THE RAIL (v1.219.0). The name was editable in the pane
  // header, which is the one place you are already looking at that pane — so
  // naming the OTHER four meant visiting each one. The rail is where you see
  // them all, so it is where naming them belongs.
  //
  // A single click must keep selecting the pane: that is what the rail is for,
  // and the click-to-edit the header uses would fight it. So renaming has its
  // own two doors — the pencil that appears on hover, and a double-click on the
  // name for anyone who expects that — and neither steals the plain click.
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (editing) inputRef.current?.select();
  }, [editing]);

  const begin = useCallback((p: RailPane) => {
    setDraft(p.label);
    setEditing(p.id);
  }, []);
  const commit = useCallback(
    (id: string, previous: string) => {
      setEditing(null);
      const next = draft.trim();
      if (next !== previous) onRename(id, next);
    },
    [draft, onRename],
  );

  // CAPABILITIES, PER PANE (v1.238.0, D20). The rail is the only surface that
  // lists every pane, and per-pane configuration already lives here since
  // renaming moved in v1.219.0 — so this is where the five boxes belong.
  //
  // The plain click still SELECTS: the popover has its own affordance, exactly
  // as rename does, and neither steals the row.
  //
  // The install-wide `browser_access` is read WHEN A POPOVER OPENS rather than
  // polled. Build already runs several pollers and this answer is only ever
  // looked at while the panel is on screen; asking once, at the moment the user
  // is standing there, is both live and free the rest of the time.
  const [capsOpen, setCapsOpen] = useState<string | null>(null);
  const [access, setAccess] = useState("");
  const [accessFailed, setAccessFailed] = useState(false);
  const [capsError, setCapsError] = useState<string | null>(null);
  // Optimistic, per pane, so a box responds to the click; the daemon is the
  // truth and the next list refresh replaces it. A refused PATCH puts it back.
  const [overlay, setOverlay] = useState<Record<string, RailPaneCapabilities>>({});
  const overlayRef = useRef<Record<string, RailPaneCapabilities>>(overlay);
  overlayRef.current = overlay;
  const mountedRef = useRef(true);
  const capsOpenRef = useRef<string | null>(capsOpen);
  capsOpenRef.current = capsOpen;
  const capsSeqRef = useRef(0);
  const capsTriggerRefs = useRef<Map<string, HTMLButtonElement | null>>(new Map());
  const capBusyRef = useRef<Set<string>>(new Set());
  const [capBusy, setCapBusy] = useState<Set<string>>(() => new Set());
  const termsSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const openCaps = useCallback((id: string) => {
    const seq = ++capsSeqRef.current;
    const termsSeq = ++termsSeqRef.current;
    capsOpenRef.current = id;
    setCapsOpen(id);
    setCapsError(null);
    setAccessFailed(false);
    setAccess("");
    get<BrowserStatus>("/browser/status")
      .then((s) => {
        if (!mountedRef.current || capsSeqRef.current !== seq || capsOpenRef.current !== id) return;
        setAccess(String(s?.access || "off"));
      })
      .catch(() => {
        if (!mountedRef.current || capsSeqRef.current !== seq || capsOpenRef.current !== id) return;
        setAccessFailed(true);
      });
    // RE-READ THE PANE, every open. `panes` comes from the Build page, which
    // fetches /terminals once on mount and never polls — so after a tick, a
    // close and a reopen, `p.capabilities` is the value from page load and the
    // popover would render a box the daemon has already changed. Showing a
    // stale grant is the worst half of this surface's job done wrong: the user
    // reads "no Browser" off a pane whose running harness is holding a token
    // that resolves to browser:true. There is no GET /terminals/{id}, so the
    // list route answers and the one row is lifted into the overlay.
    get<{ terminals?: { id?: string; capabilities?: RailPaneCapabilities | null }[] }>(
      "/terminals",
    )
      .then((r) => {
        if (!mountedRef.current || termsSeqRef.current !== termsSeq || capsOpenRef.current !== id) return;
        const row = (r?.terminals || []).find((t) => t?.id === id);
        if (!row) return;
        const merged = fullCapabilities(row.capabilities);
        setOverlay((o) => {
          const existing = o[id];
          const nextMap = { ...merged };
          if (existing) {
            for (const cap of PANE_CAPABILITIES) {
              const held = existing[cap.key];
              if (capBusyRef.current.has(`${id}:${cap.key}`) && typeof held === "boolean") {
                nextMap[cap.key] = held;
              }
            }
          }
          const next = { ...o, [id]: nextMap };
          overlayRef.current = next;
          return next;
        });
      })
      .catch(() => {
        // The props are still the best answer available, and the boxes render
        // from them. Nothing is invented and nothing is claimed.
      });
  }, []);

  const closeCaps = useCallback(() => {
    capsSeqRef.current += 1;
    termsSeqRef.current += 1;
    capsOpenRef.current = null;
    setCapsOpen(null);
    setCapsError(null);
    // The overlay is DROPPED on close and re-seeded from the daemon on the next
    // open (see `openCaps`), so it can never become a long-lived second copy of
    // the truth that quietly diverges from the pane.
    overlayRef.current = {};
    setOverlay({});
  }, []);

  useEffect(() => {
    if (!capsOpen) return;
    const openId = capsOpen;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
      if (hasOpenModal()) return;
      e.preventDefault();
      e.stopPropagation();
      closeCaps();
      capsTriggerRefs.current.get(openId)?.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [capsOpen, closeCaps]);

  const toggleCap = useCallback(async (p: RailPane, key: RailCapabilityKey) => {
    const busyKey = `${p.id}:${key}`;
    if (capBusyRef.current.has(busyKey)) return;
    const capsSeq = capsSeqRef.current;
    termsSeqRef.current += 1;
    const before = fullCapabilities(p.capabilities, overlayRef.current[p.id]);
    const prevVal = before[key];
    const nextVal = !prevVal;
    capBusyRef.current.add(busyKey);
    setCapBusy(new Set(capBusyRef.current));
    setOverlay((o) => {
      const base = fullCapabilities(p.capabilities, o[p.id]);
      const next = { ...o, [p.id]: { ...base, [key]: nextVal } };
      overlayRef.current = next;
      return next;
    });
    setCapsError(null);
    try {
      // ONLY THE KEY THAT CHANGED. `TerminalSession.update_capabilities` is a
      // real partial merge, and sending the whole five-key map made this
      // client's cached idea of the other four AUTHORITATIVE: with a stale
      // `before` — which is what a reopened popover had — ticking Shell
      // shipped `browser: false` alongside it and revoked, silently, a
      // capability the user had granted and the daemon had stored. One key is
      // the only body that can say what the click meant.
      const body = await patch<{ capabilities?: RailPaneCapabilities | null }>(
        `/terminals/${encodeURIComponent(p.id)}`,
        { capabilities: { [key]: nextVal } },
      );
      if (!mountedRef.current || capsSeqRef.current !== capsSeq || capsOpenRef.current !== p.id) return;
      // The daemon answers with the pane's whole merged map. Adopt it: it is
      // the truth, and it is how a value changed by another surface between
      // the read and the write stops being wrong on screen.
      if (body && body.capabilities) {
        const merged = fullCapabilities(body.capabilities);
        setOverlay((o) => {
          const existing = o[p.id];
          const nextMap = { ...merged };
          if (existing) {
            for (const cap of PANE_CAPABILITIES) {
              const held = existing[cap.key];
              if (cap.key !== key && capBusyRef.current.has(`${p.id}:${cap.key}`) && typeof held === "boolean") {
                nextMap[cap.key] = held;
              }
            }
          }
          const next = { ...o, [p.id]: nextMap };
          overlayRef.current = next;
          return next;
        });
      }
    } catch {
      if (!mountedRef.current || capsSeqRef.current !== capsSeq || capsOpenRef.current !== p.id) return;
      setOverlay((o) => {
        const base = fullCapabilities(p.capabilities, o[p.id]);
        const next = { ...o, [p.id]: { ...base, [key]: prevVal } };
        overlayRef.current = next;
        return next;
      });
      setCapsError("Could not save that. The terminal still has the capabilities it had.");
    } finally {
      capBusyRef.current.delete(busyKey);
      if (mountedRef.current) setCapBusy(new Set(capBusyRef.current));
    }
  }, []);

  return (
    <div
      data-testid="pane-rail"
      className="flex h-full flex-col gap-2 overflow-hidden"
    >
      <div className="flex shrink-0 items-center justify-between px-2.5">
        {/* v1.314.0 (UX wave 2): ONE name for one thing. The header says
            "New terminal", so the rail says Terminals / New terminal too —
            "pane" stays an internal word (testids, code), never a label.
            v1.329.0: the quiet heading the chat list uses. */}
        <span className="text-[11px] font-medium uppercase tracking-[0.06em] text-zinc-500">
          Terminals
        </span>
        {blocked.length > 0 ? (
          // The count is a BUTTON, not a label: with the list unsorted, this is
          // how "never hunt for the stuck one" stays true once the rail is long
          // enough to scroll.
          <button
            type="button"
            data-testid="rail-jump-blocked"
            onClick={() => onFocus(blocked[0].id)}
            title="Go to the terminal waiting on you"
            className="rounded-md px-1.5 py-0.5 text-[12px] font-medium text-tone-warn transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
          >
            {blocked.length} needs you
          </button>
        ) : (
          // zinc-500, not zinc-700 (v1.313.0): the count is information, and
          // zinc-700 measured ~1.6:1 on the rail in every theme.
          <span className="text-[12px] tabular-nums text-zinc-500">{panes.length}</span>
        )}
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-px overflow-y-auto">
        {panes.length === 0 && reopening > 0 ? (
          <p data-testid="rail-reopening" className="px-2.5 py-3 text-meta text-zinc-500">
            Reopening {reopening} {reopening === 1 ? "terminal" : "terminals"}…
          </p>
        ) : panes.length === 0 ? (
          // A helper paragraph, so the 12px `meta` step in zinc-500 (v1.313.0;
          // it was 11.5px zinc-600, under AA). Dense rail rows keep their size.
          <p className="px-2.5 py-3 text-meta text-zinc-500">
            No terminals open yet. Open one and it appears here with whatever
            is running inside it.
          </p>
        ) : (
          panes.map((p) => {
            const active = p.id === focusedId;
            const word = stateWord(p.state);
            const age = formatAge(p.since, clock);
            const actionsShown = capsOpen === p.id;
            // v1.329.0 (calm chat): a LIST ROW, not a card. No border, no
            // accent box: the open terminal has a subtle fill, the rest are
            // ghosts that fill on hover, like the chat list. A blocked row is
            // found by its pulsing dot and its "needs you" word, never a tint.
            return (
              <div
                key={p.id}
                data-testid={`rail-row-${p.id}`}
                data-active={active ? "true" : undefined}
                className={`group/row relative flex min-w-0 items-center rounded-[10px] transition-colors ${
                  active ? "bg-white/[0.07]" : "hover:bg-white/[0.05]"
                }`}
              >
                {editing === p.id ? (
                  <div className="flex min-w-0 flex-1 items-center gap-2 px-2.5 py-1.5">
                    <PaneDot state={p.state} />
                    <input
                      ref={inputRef}
                      autoFocus
                      data-testid="rail-rename-input"
                      aria-label={`Rename terminal ${p.label}`}
                      value={draft}
                      onChange={(e) => setDraft(e.target.value)}
                      onBlur={() => commit(p.id, p.label)}
                      onKeyDown={(e) => {
                        if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                        if (e.key === "Enter") commit(p.id, p.label);
                        // Escape ABANDONS. A rename you cannot back out of is
                        // one people stop starting.
                        if (e.key === "Escape") setEditing(null);
                      }}
                      className="field min-w-0 flex-1 py-0.5 text-[13px]"
                    />
                  </div>
                ) : (
                <button
                  type="button"
                  onClick={() => onFocus(p.id)}
                  onDoubleClick={() => begin(p)}
                  aria-current={active ? "true" : undefined}
                  title={p.cwd || undefined}
                  // Room on the right for the ghost actions: always on touch;
                  // on a mouse only while they show (they take the age's place).
                  className={`flex min-w-0 flex-1 items-start gap-2 rounded-[10px] py-1.5 pl-2.5 text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                    actionsShown
                      ? "pr-[84px]"
                      : "pr-[84px] [@media(hover:hover)]:pr-2.5 [@media(hover:hover)]:group-hover/row:pr-[84px] [@media(hover:hover)]:group-focus-within/row:pr-[84px]"
                  }`}
                >
                  <span className="mt-[7px] flex shrink-0">
                    <PaneDot state={p.state} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex min-w-0 items-center gap-1.5">
                      <span
                        className={`min-w-0 flex-1 truncate text-[13px] ${
                          active ? "text-zinc-100" : "text-zinc-300"
                        }`}
                      >
                        {p.label}
                      </span>
                      {/* Two things the pane's own header cannot tell you from
                          here: an approval waiting in the pane's HIDDEN chat
                          layer, and output you have not seen. Both are about a
                          pane you are not looking at, which is the only kind
                          this list is for. */}
                      {p.chatApproval ? (
                        <span
                          data-testid={`rail-chat-approval-${p.id}`}
                          title="An approval is waiting in this terminal's chat"
                          className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-tone-warn"
                        />
                      ) : null}
                      {p.unseen && !active ? (
                        <span
                          data-testid={`rail-unseen-${p.id}`}
                          title="New output you have not seen"
                          className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent"
                        />
                      ) : null}
                      {age ? (
                        <time
                          dateTime={p.since || undefined}
                          data-testid={`rail-age-${p.id}`}
                          title="Opened this long ago"
                          className={`shrink-0 text-[12px] tabular-nums text-zinc-500 transition-opacity ${
                            actionsShown
                              ? ""
                              : "[@media(hover:hover)]:group-hover/row:opacity-0 [@media(hover:hover)]:group-focus-within/row:opacity-0"
                          }`}
                        >
                          {age}
                        </time>
                      ) : null}
                    </span>
                    {/* The quiet second line: the state WORD (always — never
                        colour alone), then the CLI by the name the Launch menu
                        used, then the account. */}
                    <span className="block min-w-0 truncate text-[12px] text-zinc-500">
                      {word ? <span className={stateTone(p.state)}>{word}</span> : null}
                      {p.cli ? (
                        <>
                          {word ? <span aria-hidden="true"> · </span> : null}
                          <span data-testid={`rail-cli-${p.id}`}>{p.cli}</span>
                        </>
                      ) : null}
                      {p.account ? (
                        <>
                          {word || p.cli ? <span aria-hidden="true"> · </span> : null}
                          <span
                            data-testid={`rail-account-${p.id}`}
                            data-tone={p.account.tone}
                            title={p.account.tooltip}
                            className={
                              p.account.tone === "amber"
                                ? "text-tone-warn"
                                : p.account.tone === "red"
                                  ? "text-tone-danger"
                                  : ""
                            }
                          >
                            {p.account.label}
                          </span>
                        </>
                      ) : null}
                    </span>
                  </span>
                </button>
                )}

                {/* The ghost actions, over the row's right edge where the age
                    sits. Hidden on a mouse screen until the row is hovered or
                    focused; always there on touch; always in the tab order. */}
                {editing === p.id ? null : (
                  <span className="absolute right-1 top-1 flex items-center gap-0.5">
                    <button
                      ref={(el) => {
                        if (el) capsTriggerRefs.current.set(p.id, el);
                        else capsTriggerRefs.current.delete(p.id);
                      }}
                      type="button"
                      onClick={() => (capsOpen === p.id ? closeCaps() : openCaps(p.id))}
                      title="Capabilities for this terminal"
                      aria-label={`Capabilities for ${p.label}`}
                      aria-expanded={capsOpen === p.id}
                      data-testid={`rail-caps-${p.id}`}
                      className={`${RAIL_ACTION} hover:bg-white/[0.08] hover:text-zinc-200 ${
                        capsOpen === p.id ? "text-accent-soft" : RAIL_ACTIONS_HIDDEN
                      }`}
                    >
                      <SlidersHorizontal size={13} />
                    </button>
                    <button
                      type="button"
                      onClick={() => begin(p)}
                      title="Rename this terminal"
                      aria-label={`Rename ${p.label}`}
                      data-testid={`rail-rename-${p.id}`}
                      className={`${RAIL_ACTION} hover:bg-white/[0.08] hover:text-zinc-200 ${
                        actionsShown ? "" : RAIL_ACTIONS_HIDDEN
                      }`}
                    >
                      <Pencil size={13} />
                    </button>
                    <button
                      type="button"
                      onClick={() => onClose(p.id)}
                      title="Close this terminal"
                      aria-label={`Close ${p.label}`}
                      data-testid={`rail-close-${p.id}`}
                      className={`${RAIL_ACTION} hover:bg-tone-danger/15 hover:text-tone-danger ${
                        actionsShown ? "" : RAIL_ACTIONS_HIDDEN
                      }`}
                    >
                      <X size={14} />
                    </button>
                  </span>
                )}

                {capsOpen === p.id ? (
                  <>
                    <button
                      aria-hidden
                      tabIndex={-1}
                      onClick={closeCaps}
                      className="fixed inset-0 z-30 cursor-default"
                    />
                    <div
                      role="dialog"
                      aria-label={`Capabilities for ${p.label}`}
                      data-testid={`rail-caps-panel-${p.id}`}
                      // v1.500.0 (one sidebar): the rail sits in the app
                      // sidebar now, a scroll box 16rem wide; a fixed w-72
                      // panel ran off its left edge. It spans the row.
                      className="absolute inset-x-0 top-full z-40 mt-1 rounded-xl border border-white/10 bg-ink-900/95 p-2 shadow-card backdrop-blur"
                    >
                      <p className="px-1 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-zinc-500">
                        Capabilities
                      </p>
                      <div className="space-y-1">
                        {PANE_CAPABILITIES.map((cap) => {
                          const on = fullCapabilities(p.capabilities, overlay[p.id])[cap.key];
                          const status = capabilityStatus(cap.key, access, accessFailed, on);
                          // WITHDRAWING A GRANT IS ALWAYS ALLOWED. Only the
                          // off->on direction waits on the install setting; a
                          // box that is ON but unavailable was still the user's
                          // recorded choice, and locking it left them having to
                          // re-enable Browser install-wide in order to take it
                          // away from one pane.
                          const clickable = status.available || on;
                          return (
                            <button
                              key={cap.key}
                              type="button"
                              role="checkbox"
                              aria-checked={on}
                              disabled={!clickable || capBusy.has(`${p.id}:${cap.key}`)}
                              data-testid={`rail-cap-${p.id}-${cap.key}`}
                              onClick={() => toggleCap(p, cap.key)}
                              className={`flex w-full items-start gap-2 rounded-lg border px-2 py-1.5 text-left transition-colors ${
                                !status.available && !on
                                  ? "cursor-not-allowed border-white/[0.06] bg-white/[0.02] opacity-70"
                                  : on
                                    ? "border-accent/30 bg-accent/[0.06]"
                                    : "border-white/[0.06] bg-white/[0.02] hover:border-white/15"
                              }`}
                            >
                              <span
                                className={`mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded border ${
                                  on
                                    ? "border-accent/50 bg-accent text-ink-950"
                                    : "border-white/15 bg-transparent text-transparent"
                                }`}
                              >
                                <Check size={11} strokeWidth={3} />
                              </span>
                              <span className="min-w-0 flex-1">
                                <span className="block text-[12px] font-medium text-zinc-200">
                                  {cap.label}
                                </span>
                                <span className="block text-[10px] leading-relaxed text-zinc-500">
                                  {cap.hint}
                                </span>
                                {/* THE WORD, always. Never colour alone, and
                                    never merely unticked: an unavailable box has
                                    to SAY what makes it unavailable. */}
                                <span
                                  data-testid={`rail-cap-word-${p.id}-${cap.key}`}
                                  className={`block text-[10px] ${
                                    status.available ? "text-zinc-500" : "text-tone-warn"
                                  }`}
                                >
                                  {status.word}
                                </span>
                                {/* D20 example, said out loud: global off plus
                                    pane checked equals unavailable. */}
                                {on && !status.available ? (
                                  <span
                                    data-testid={`rail-cap-conflict-${p.id}-${cap.key}`}
                                    className="block text-[10px] leading-relaxed text-tone-warn"
                                  >
                                    Ticked for this terminal, but unavailable — the install setting wins. Untick it here if you want the grant gone.
                                  </span>
                                ) : null}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                      {capabilityStatus(ENFORCED_CAPABILITY, access, accessFailed).offForInstall ? (
                        <p className="mt-1.5 px-1 text-[10px] leading-relaxed text-tone-warn">
                          Browser is off for this whole install.{" "}
                          <Link
                            href="/computeruse"
                            className="text-accent-soft underline-offset-2 hover:underline"
                          >
                            Open the Browser page
                          </Link>{" "}
                          to turn it on.
                        </p>
                      ) : null}
                      <p
                        data-testid={`rail-caps-footnote-${p.id}`}
                        className="mt-1.5 border-t border-white/[0.06] px-1 pt-1.5 text-[10px] leading-relaxed text-zinc-500"
                      >
                        <span className="text-zinc-300">Browser</span> is enforced. A terminal
                        starts unticked, and an unticked Browser box means this terminal&rsquo;s chat and
                        anything it launches get no browser tools.{" "}
                        <span className="text-zinc-300">Memory</span> is enforced only for a program
                        launched here (Claude Code, Codex&hellip;): ticked, it may search and read
                        memory through Jarvis, read-only; this terminal&rsquo;s own chat is not affected.
                        Files, Shell and Extensions are recorded here and shown to you; nothing gates
                        on them yet.
                      </p>
                      {capsError ? (
                        <p
                          role="alert"
                          className="mt-1.5 px-1 text-[10px] leading-relaxed text-tone-warn"
                        >
                          {capsError}
                        </p>
                      ) : null}
                    </div>
                  </>
                ) : null}
              </div>
            );
          })
        )}
        {notReopened ? (
          notReopened
        ) : restoreFailed ? (
          <p data-testid="rail-restore-failed" className="px-2.5 py-3 text-meta text-zinc-500">
            {restoreFailed}
          </p>
        ) : null}
      </div>

      <div className="flex shrink-0 flex-col gap-px border-t border-white/[0.06] pt-2">
        {/* v1.329.0: a quiet ghost row, not an accent box. */}
        <button
          type="button"
          onClick={onNew}
          disabled={busy}
          data-testid="rail-new-pane"
          className={RAIL_FOOTER_BUTTON}
        >
          <Plus size={14} className="shrink-0" />
          New terminal
        </button>
        {footer}
      </div>
    </div>
  );
}
