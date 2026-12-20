import { Code2, House, Layers, LayoutGrid, Moon, Plug, Store } from "lucide-react";
import { FEATURE_ROWS, type FeatureRow } from "@/lib/featureRows";
import { NAV_ENTRIES, NON_RAIL_ENTRIES, type NavEntry } from "@/lib/nav";
import { CODE_VIEW_HREF } from "@/lib/chatSurface";
import { CODE_BLURB, CODING_VIEW_NAME } from "@/lib/buildWords";
import { PLUGINS_ALIASES, PLUGINS_BLURB, PLUGINS_HREF, PLUGINS_LABEL } from "@/lib/pluginWords";

/**
 * THE SURFACE MANIFEST (calm UI redesign S6, AUDIT §4.2-4.3).
 *
 * Every place in the app, once, with where it lives in the calm shell:
 *
 *   - the SIDEBAR's items (Chat, Build, Everything, Plug-ins since v1.772.0);
 *     "New chat" is an action
 *     and the chat list is not counted. Projects and Settings are icons at
 *     its foot, not rows;
 *   - the EVERYTHING page, which lists every other surface in four columns
 *     (Work, Automations, Knowledge, System) plus the places that become
 *     Settings sections — so any surface is two clicks from home (T2);
 *   - the COMMAND PALETTE, which offers every surface by name and alias.
 *
 * The rows themselves (label, icon, aliases, blurb) still come from the ONE
 * nav catalogue (lib/nav.ts) — this file only says where each one belongs, so
 * a page renamed there is renamed everywhere. A page missing from GROUP_OF
 * fails the T2 test: an unfindable page may as well not ship.
 */

export type SurfaceGroup = "primary" | "work" | "automations" | "knowledge" | "system" | "setup";

export interface Surface extends NavEntry {
  group: SurfaceGroup;
  /** v1.353.0 (G66): a page for people who build on Iron Jarvis rather than
   *  with it. Everything lists these after the everyday entries, under its
   *  column's "More"; the filter, Ctrl K and pins treat them like any other. */
  advanced?: boolean;
}

/** The sidebar's items, in order. v1.406.0 (part 1 + 5, the user's decision
 *  2026-10-29): Chat (with its Chat | Code switch — the coding sessions live
 *  there now), Build (the terminals, and since v1.409.0 its own Code view
 *  for the real Claude Code / Codex), Everything: under the brief's T1 cap
 *  of four. Every automation and admin page (agents, goals, workflows,
 *  schedules, rules, watchers, fleet, the session board, self-development …)
 *  is NOT here: it is on Everything and in Ctrl K (SIDEBAR_EXCLUDED pins the
 *  list).
 *
 *  2026-12-18 (the owner's decision): Projects is NOT a row here. Its way in
 *  from the sidebar is the Projects icon in the dock at the foot
 *  (AppSidebar's SidebarProjects: the newest projects, then "All projects"),
 *  drawn in Chat, Chat › Code and Build alike; a second way in above it was
 *  one more row to read. The page is on Everything (Work) and in Ctrl K, and
 *  can be pinned like any other.
 *
 *  2026-12-19 (the owner: "we should do the exact same with settings so it
 *  no longer appears at the top column on the left and only shows the gear
 *  icon on the bottom next to projects"): Settings is NOT a row here either.
 *  Its way in from the sidebar is the gear beside the Projects icon
 *  (AppSidebar's SidebarSettings: a link, always drawn, in the rail and the
 *  phone drawer). The page is on Everything (Setup) and in Ctrl K, and can be
 *  pinned like any other.
 *
 *  2026-12-19 (plug-in plan P1a; the owner, verbatim: "I'd make the plugins
 *  door part of the left pane at the top below everything with the
 *  appropriate logo next to it. This will allow the user to toggle on or off
 *  plugins they added based on the need and project."): Plug-ins is the
 *  fourth row, directly under Everything, with the plug icon. Four rows is
 *  the brief's T1 cap: never a fifth. */
export const SIDEBAR_HREFS = ["/chat", "/terminals", "/everything", PLUGINS_HREF] as const;

/** v1.406.0 (part 5): the automation and admin rooms that must never be
 *  sidebar items (they stay on Everything and in Ctrl K). */
export const SIDEBAR_EXCLUDED: readonly string[] = [
  "/agents",
  "/autonomy",
  "/workflows",
  "/schedules",
  "/reflex",
  "/sentinels",
  "/webhooks",
  "/fleet",
  "/kanban",
  "/sessions",
  "/activity",
  "/self-dev",
  "/usage",
];

/** Everything's columns, in order. `setup` holds the places that are
 *  Settings sections in the calm shell (Connections, Apps & tools, …). */
export const EVERYTHING_GROUPS: { key: Exclude<SurfaceGroup, "primary">; label: string; hint: string }[] = [
  { key: "work", label: "Work", hint: "Things you make and hand off" },
  { key: "automations", label: "Automations", hint: "Work that runs on its own" },
  { key: "knowledge", label: "Knowledge", hint: "What Jarvis knows and keeps" },
  { key: "system", label: "System", hint: "What ran, what it cost, how it is" },
  { key: "setup", label: "Setup", hint: "Accounts, apps and access" },
];

/** v1.455.0: where each composer feature row sits on Everything. */
const FEATURE_GROUP: Readonly<Record<FeatureRow["id"], SurfaceGroup>> = {
  "night-shift": "automations",
  "try-on": "work",
  "local-only": "setup",
};
const FEATURE_ICON = { "night-shift": Moon, "try-on": Layers, "local-only": House } as const;

/** Where each page lives. Every route the dashboard serves is here. */
const GROUP_OF: Readonly<Record<string, SurfaceGroup>> = {
  "/": "primary",
  "/chat": "primary",
  "/terminals": "primary",
  [CODE_VIEW_HREF]: "primary",
  "/everything": "primary",
  // Plug-in plan P1a: the fourth row (see SIDEBAR_HREFS).
  [PLUGINS_HREF]: "primary",
  // The sidebar's dock icon is its way in (see SIDEBAR_HREFS); listed here so
  // it is on Everything too, where it can be pinned.
  "/projects": "work",
  "/agents": "work",
  "/creative": "work",
  "/templates": "work",
  "/documents": "work",
  "/filesearch": "work",
  "/workflows": "automations",
  "/schedules": "automations",
  "/reflex": "automations",
  "/sentinels": "automations",
  "/autonomy": "automations",
  "/webhooks": "automations",
  "/memory": "knowledge",
  "/skills": "knowledge",
  "/improvements": "knowledge",
  // v1.499.0 (leap 3, Phase 3): the client pages.
  "/clients": "knowledge",
  "/artifacts": "knowledge",
  "/you": "knowledge",
  "/train": "knowledge",
  "/sessions": "system",
  "/kanban": "system",
  "/activity": "system",
  "/usage": "system",
  "/fleet": "system",
  "/self-dev": "system",
  "/updates": "system",
  "/help": "system",
  // The gear at the sidebar's foot is its way in (see SIDEBAR_HREFS); listed
  // here so it is on Everything too, where it can be pinned.
  "/settings": "setup",
  "/connections": "setup",
  "/marketplace": "setup",
  "/secrets": "setup",
  "/channels": "setup",
  "/computeruse": "setup",
  "/tools": "setup",
  // v1.455.0 (readiness Wave G, item 25): the ways of working that live in a
  // composer (lib/featureRows) — each leads to its Handbook section.
  ...Object.fromEntries(
    FEATURE_ROWS.map((f) => [f.href, FEATURE_GROUP[f.id]] as const),
  ),
};

/** Pages that were never on the rail and so are not in lib/nav.ts. */
const EXTRA_ENTRIES: NavEntry[] = [
  {
    href: "/everything",
    label: "Everything",
    icon: LayoutGrid,
    aliases: ["all pages", "all tools", "modules", "directory of pages", "more", "apps", "everything else"],
    blurb: "Every part of Iron Jarvis on one page, grouped, each with one line about what it is for.",
  },
  {
    // Plug-in plan P1a: what the user added from outside, each with the
    // on/off switch its kind already has (lib/pluginWords holds the words).
    href: PLUGINS_HREF,
    label: PLUGINS_LABEL,
    icon: Plug,
    aliases: PLUGINS_ALIASES,
    blurb: PLUGINS_BLURB,
  },
  {
    // v1.406.0 (part 1): the chat page's Code view — the coding sessions,
    // moved out of Build. Not a route of its own (it is `/chat?view=code`),
    // so it is a palette row and never an Everything entry ("primary").
    href: CODE_VIEW_HREF,
    label: CODING_VIEW_NAME,
    icon: Code2,
    aliases: [
      "code",
      "coding",
      "coding session",
      "coding sessions",
      "sessions in a folder",
      "write code",
      "IJ harness",
      "harness",
      "build session",
    ],
    blurb: CODE_BLURB,
  },
  {
    // v1.315.0 left the Directory off the palette; the manifest closes that.
    href: "/marketplace",
    label: "Directory",
    icon: Store,
    aliases: ["marketplace", "connectors", "connect an app", "notion", "github", "app store", "integrations"],
    blurb: "Apps and extensions you can connect — Notion, GitHub, Slack and more.",
  },
  // v1.455.0 (readiness Wave G, item 25): Night shift, Try on several models
  // and Local only — found in Help, on Everything and in Ctrl K.
  ...FEATURE_ROWS.map((f) => ({
    href: f.href,
    label: f.title,
    icon: FEATURE_ICON[f.id],
    aliases: f.aliases,
    blurb: f.desc,
  })),
];

/** v1.353.0 (G66): the developer pages. Everything listed thirty surfaces as
 *  equals, with these beside Documents; a new user could not tell which ones
 *  were for them. They stay one press from Everything (T2: two clicks from
 *  home), under each column's "More". */
export const ADVANCED_HREFS: ReadonlySet<string> = new Set([
  "/self-dev",
  "/webhooks",
  "/fleet",
  "/secrets",
  "/artifacts",
  "/kanban",
]);

export const SURFACES: Surface[] = [...NAV_ENTRIES, ...NON_RAIL_ENTRIES, ...EXTRA_ENTRIES]
  .filter((e, i, all) => all.findIndex((x) => x.href === e.href) === i)
  .filter((e) => GROUP_OF[e.href] !== undefined)
  .map((e) => ({ ...e, group: GROUP_OF[e.href], ...(ADVANCED_HREFS.has(e.href) ? { advanced: true } : {}) }));

/** Hrefs the manifest knows about but has not grouped (the T2 test asserts
 *  this is empty against every catalogue entry). */
export function ungrouped(): string[] {
  return [...NAV_ENTRIES, ...NON_RAIL_ENTRIES, ...EXTRA_ENTRIES]
    .map((e) => e.href)
    .filter((h) => GROUP_OF[h] === undefined);
}

export function surfacesIn(group: SurfaceGroup): Surface[] {
  return SURFACES.filter((s) => s.group === group);
}

export function surfaceFor(href: string): Surface | undefined {
  return SURFACES.find((s) => s.href === href);
}

/** The sidebar's status dot links to /everything#status; a link to the page
 *  you are on changes only the hash, so it also announces the tab. */
export const EVERYTHING_TAB_EVENT = "ij:everything-tab";

// ── Pins (AUDIT Q11) ─────────────────────────────────────────────────────────
// Up to three Everything entries the user pins under the sidebar's items.
// None by default (the item cap is measured on a fresh profile). Kept in
// this browser only: a pin is a per-person convenience, not shared state.

export const PIN_KEY = "ij_sidebar_pins";
export const MAX_PINS = 3;
export const PINS_EVENT = "ij:pins-changed";

export function readPins(): string[] {
  try {
    const raw = JSON.parse(window.localStorage.getItem(PIN_KEY) || "[]");
    if (!Array.isArray(raw)) return [];
    return raw.filter((h): h is string => typeof h === "string" && !!surfaceFor(h)).slice(0, MAX_PINS);
  } catch {
    return [];
  }
}

export function writePins(pins: string[]): void {
  const clean = pins.filter((h, i) => pins.indexOf(h) === i && !!surfaceFor(h)).slice(0, MAX_PINS);
  try {
    window.localStorage.setItem(PIN_KEY, JSON.stringify(clean));
  } catch {
    /* private window: pins last for the page */
  }
  try {
    window.dispatchEvent(new Event(PINS_EVENT));
  } catch {
    /* no window */
  }
}

/** Pin or unpin; refuses a fourth pin (returns false). */
export function togglePin(href: string): boolean {
  const pins = readPins();
  if (pins.includes(href)) {
    writePins(pins.filter((h) => h !== href));
    return true;
  }
  if (pins.length >= MAX_PINS) return false;
  writePins([...pins, href]);
  return true;
}
