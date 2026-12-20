/**
 * The places the Help page leads with (v1.450.0, readiness item 41).
 *
 * The Help page described a menu that no longer exists (Simple mode's seven
 * places, the Overview's tiles). Today the sidebar has four places
 * (`lib/surfaces.SIDEBAR_HREFS`), and this list is the Help page's words for
 * them, in the sidebar's order. `__tests__/help-today-v1450.test.tsx` holds
 * the two equal, so one more sidebar place (or one taken away) turns the test
 * red until Help says so too.
 *
 * Projects is not one of them (2026-12-18): its way in is the Projects
 * icon at the foot of the sidebar, and `HELP_PROJECTS` is Help's sentence
 * for that, drawn under the places. Settings is not one either (2026-12-19):
 * it is the gear beside that icon, and `HELP_SETTINGS` is its sentence.
 *
 * Plug-ins is the fourth (plug-in plan P1a, 2026-12-19): its words come from
 * `lib/pluginWords`, the one place outside its page that says "plug-in".
 *
 * Imports only that words module (the test reads it without the page).
 */

import { PLUGINS_HELP_DESC, PLUGINS_HREF, PLUGINS_LABEL } from "@/lib/pluginWords";

export interface HelpPlace {
  href: string;
  title: string;
  desc: string;
}

export const HELP_PLACES: readonly HelpPlace[] = [
  {
    href: "/chat",
    title: "Chat",
    desc: "Ask anything, attach files, and let it work. The Chat | Code switch at the top opens coding sessions that write, run and check code in a folder you pick.",
  },
  {
    href: "/terminals",
    title: "Build",
    desc: "Your terminals, and the Code view that drives your own Claude Code, Codex, Pi, OpenCode, Grok or Antigravity.",
  },
  {
    href: "/everything",
    title: "Everything",
    desc: "Every other page, with one line each, and Status: what is running and how the app is doing.",
  },
  {
    href: PLUGINS_HREF,
    title: PLUGINS_LABEL,
    desc: PLUGINS_HELP_DESC,
  },
];

/** Where Projects is: said in words, with a link, under the places. */
export const HELP_PROJECTS = {
  href: "/projects",
  title: "Projects",
  desc: "is the folder icon at the foot of the sidebar: your newest projects, then All projects. One place per piece of work: its brief, its folder and the knowledge every chat inside it starts from.",
} as const;

/** Where Settings is: said in words, with a link, under Projects' line. */
export const HELP_SETTINGS = {
  href: "/settings",
  title: "Settings",
  desc: "is the gear icon at the foot of the sidebar, beside Projects: models, connections, automation, memory, permissions, appearance and system. Search finds any setting by what you would call it.",
} as const;
