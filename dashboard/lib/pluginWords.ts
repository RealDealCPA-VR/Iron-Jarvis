/**
 * The Plug-ins row and page's words (plug-in plan P1a,
 * docs/PACKS-PLAN-2026-12-19.md) — with app/plugins/ and components/plugins/,
 * the only dashboard files that may say "plug-in" (dashboard/__tests__/helpers/
 * retiredWords.ts isPluginSurface).
 *
 * VOCABULARY.md: a plug-in is anything the user added from OUTSIDE Iron
 * Jarvis (an extension, a web service, a memory base, a program on this PC);
 * an extension may be one PART of a plug-in, and an extension's own pages
 * never call it a plug-in. "Pack" is never shown.
 *
 * The owner's decision (2026-12-19), verbatim: "I'd make the plugins door
 * part of the left pane at the top below everything with the appropriate
 * logo next to it. This will allow the user to toggle on or off plugins they
 * added based on the need and project."
 */

/** The page, and its read (`GET /plugins`, daemon/routes/plugins.py). */
export const PLUGINS_HREF = "/plugins";
export const PLUGINS_PATH = "/plugins";

/** The row's and the page's name. */
export const PLUGINS_LABEL = "Plug-ins";
/** Ctrl K and Everything's one line (at most 120 characters). */
export const PLUGINS_BLURB = "Everything you added from outside, each with its on/off switch where it has one.";
/** What people type for it (Ctrl K). */
export const PLUGINS_ALIASES: string[] = [
  "plugins",
  "plug ins",
  "add-ons",
  "what I added",
  "things I connected",
  "turn a plugin on or off",
];
/** Under the page's title. */
export const PLUGINS_SUBTITLE =
  "Everything you added to Iron Jarvis from outside, in one list. Switch one off when you don't need it.";
/** Help's line for the row. */
export const PLUGINS_HELP_DESC =
  "Everything you added from outside — extensions, web services, memory bases, programs — with their switches.";

/** The kinds the page lists, in its order (the read's own order). */
export type PluginKind = "extension" | "web_service" | "memory_base" | "program";
export const PLUGIN_KINDS: readonly PluginKind[] = ["extension", "web_service", "memory_base", "program"];

/** What each kind is, in plain words. */
export const KIND_WORDS: Readonly<Record<PluginKind, string>> = {
  extension: "Extension",
  web_service: "Web service",
  memory_base: "Memory base",
  program: "Program on this PC",
};

/** Each kind's plural, in a sentence ("Your extensions couldn't be read"). */
export const KIND_PLURAL: Readonly<Record<string, string>> = {
  extension: "Your extensions",
  web_service: "Your web services",
  memory_base: "Your memory bases",
  program: "Your programs on this PC",
  skill: "Your skills",
};

/** Where a thing came from (the record's own `origin`). */
export function originWords(origin: string): string {
  switch (origin) {
    case "yours":
      return "You added it";
    case "came_with_app":
      return "Comes with Iron Jarvis";
    case "elsewhere":
      return "From outside Iron Jarvis";
    case "jarvis":
      return "Made by Jarvis";
    default:
      return "Where it came from isn't recorded";
  }
}

/** The page where each kind is managed, by its own name. */
export const PLACE_WORDS: Readonly<Record<PluginKind, string>> = {
  extension: "Open Tools",
  web_service: "Open Connections",
  memory_base: "Open Memory",
  program: "Open Programs",
};
/** The same link's name for a screen reader: which row it belongs to (the
 *  visible words stay PLACE_WORDS). */
export function placeLinkName(kind: PluginKind, name: string): string {
  return `${PLACE_WORDS[kind]} for ${name}`;
}
/** The page an extension's own presses are on (its row's Open Tools link):
 *  a switch note that needs one ends there (lib/extensionWords switchedNote). */
export const EXTENSION_PAGE = "Tools";

/** A memory base's row: how it is, in Memory's words (it has no on/off).
 *  A program's row says its answer in the Programs page's own words
 *  (components/settings/DesktopPrograms accessWords). */
export const MEMORY_BASE_STATE = "Always searched";

/** A web service's switch, on hover (an extension's switch keeps its own
 *  page's words: lib/extensionWords). */
export function webServiceSwitchTitle(on: boolean): string {
  return on
    ? "On: chats and agents can use it. Switch off to pause it without losing its settings."
    : "Off: it is paused. Switch on to use it again; nothing needs typing again.";
}
/** What a web service's switch did, in words. */
export function webServiceSwitchedWords(name: string, on: boolean): string {
  return on ? `"${name}" is on.` : `"${name}" is off. Its settings are kept.`;
}

/** The one quiet line for the skills from outside Iron Jarvis (another
 *  tool's folder, GitHub, or a folder the user named: never one source). */
export function skillsLine(n: number): string {
  return n === 1 ? "1 skill came from outside Iron Jarvis." : `${n} skills came from outside Iron Jarvis.`;
}
export const SKILLS_LINK = "See them on Skills";

/** Nothing added yet. */
export const EMPTY_TITLE = "Nothing plugged in yet";
export const EMPTY_BODY =
  "When you add an extension, a web service, a memory base or a program on this PC, it shows here, with its switch where it has one.";

/** A store that could not be read: never shown as empty. */
export function unreadableWords(kind: string): string {
  return `${KIND_PLURAL[kind] ?? "Some of what you added"} couldn't be read just now, so they aren't listed. That doesn't mean there are none.`;
}
/** A kind whose read was cut. */
export const MORE_WORDS = "Only the first part is listed here; the rest are on their own page.";

/** The whole read failed. */
export const LOAD_THING = "What you plugged in";
/** A press went through but the list after it could not be read: the
 *  switches may be out of date (LoadFailedLine adds "Try again"). */
export const REFRESH_THING = "The updated list";

// --- P1a.5: Popular plug-ins discovery grid below the installed list ---
export const POPULAR_HEADING = "Popular plug-ins";
export const POPULAR_SHOW_ALL = "Show all";
export const POPULAR_TAB_POPULAR = "Popular";
export const POPULAR_TAB_PRACTICE = "Practice & Accounting";
export const POPULAR_ADDED_BADGE = "Added";
export const POPULAR_ADD_LABEL = (name: string) => `Add ${name}`;
export const POPULAR_CONNECT_BTN = "Connect";
export const POPULAR_SIGNIN_BTN = "Add & sign in";
export const POPULAR_OPEN_DIRECTORY = "Set up in Directory";

// --- P1b: Per-project scoping ---
export const SCOPE_ALL_PROJECTS = "Everywhere";
export const SCOPE_PROJECT_LABEL = "Scope";
export const SCOPE_MEMORY_GLOBAL = "Always searched (all projects)";
export const SCOPE_PROGRAM_GLOBAL = "Applies on this PC";

// --- P1c–P1d: Inspect & add box, Remove & Undo ---
export const ADD_BOX_PLACEHOLDER = "Paste a GitHub repo, folder path, file, or app name…";
export const ADD_BOX_BUTTON = "Inspect";
export const ADD_CONFIRM_BUTTON = "Add plug-in";
export const REMOVE_BUTTON = "Remove";
export const UNDO_REMOVE_BUTTON = "Undo";

// --- P5–P10: Screens, Reach, Versions, Export, Housekeeping ---
export const REACH_LABELS: Readonly<Record<string, string>> = {
  sealed: "Sealed",
  this_pc: "This PC (not shut in)",
  may_reach: "May reach",
};
export const OPEN_SCREEN_BUTTON = "Open screen";
export const EXPORT_BUNDLE_BUTTON = "Export bundle";
export const CHECK_UPDATES_BUTTON = "Check updates";
export const ROLLBACK_BUTTON = "Put back previous version";
