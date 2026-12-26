import {
  LayoutDashboard,
  MessageSquare,
  Boxes,
  History,
  Images,
  Sparkles,
  BrainCircuit,
  Code2,
  Workflow,
  Bot,
  Wrench,
  CalendarClock,
  FileSearch,
  FileText,
  KeyRound,
  PlugZap,
  Megaphone,
  Webhook,
  Zap,
  MonitorCog,
  Radar,
  SquareTerminal,
  GitBranch,
  Gauge,
  Server,
  DownloadCloud,
  Settings,
  LifeBuoy,
  BarChart3,
  LayoutTemplate,
  UserRound,
  GraduationCap,
  FolderKanban,
  SquareKanban,
  Lightbulb,
  Users,
  type LucideIcon,
} from "lucide-react";
import { BUILD_BLURB, CHAT_BLURB } from "@/lib/buildWords";
import { PLUGINS_HREF, PLUGINS_LABEL } from "@/lib/pluginWords";

/**
 * The navigation catalogue — the SINGLE source of truth for "what pages exist".
 *
 * This used to be a private `const NAV` inside Sidebar.tsx, which meant the only
 * way to reach a page was to already know its name and find it in the rail. The
 * global search ("one front door") needs the same data, so it lives here and the
 * rail consumes it.
 */
export interface NavEntry {
  href: string;
  label: string;
  icon: LucideIcon;
  /** Plain-English terms a user might type to reach this page. */
  aliases: string[];
  /** One short line: what lives on this page (shown in search results). */
  blurb: string;
}

export interface NavSectionDef {
  label: string;
  items: NavEntry[];
}

// ALIASES ARE NOT DECORATION. This month's user reports were all the same
// shape: someone knew what they wanted to DO ("rename endpoint", "redact") and
// could not guess which page name held it. Every entry therefore carries the
// words a NON-TECHNICAL person types, not the words we chose for the rail.
// When you add a page, add its aliases in the same change — the nav test fails
// otherwise, on purpose: an unfindable page may as well not ship.

// THREE HERO SURFACES lead the nav: Chat (talk — with the project panel),
// Build (terminals — make things), Projects (the context spine hub). Every
// other page is support cast, grouped behind them and mostly Advanced-only;
// Sessions/Activity are review surfaces shown only in Advanced mode.
export const NAV: NavSectionDef[] = [
  {
    label: "Work",
    items: [
      {
        href: "/",
        // Calm UI redesign S8: the home IS a new chat; what was the Overview
        // is Everything › Status (its own palette row).
        label: "Home",
        icon: LayoutDashboard,
        aliases: ["home", "start", "main page", "new chat", "ask"],
        blurb: "A new chat — ask anything. Recent chats and projects are in the sidebar.",
      },
      // Projects has its own entry (below, since v1.151.1) AND lives inside
      // Chat (composer toggle + right-rail workspace). In the sidebar it is
      // the Projects icon at the foot, not a row (lib/surfaces SIDEBAR_HREFS).
      {
        href: "/chat",
        label: "Chat",
        icon: MessageSquare,
        // "projects" points here on purpose: the Projects module now lives
        // inside chat, so someone hunting for their project lands right.
        // v1.406.0 (part 1): the coding sessions live behind this page's
        // Chat | Code switch now, so their words find it (Ctrl K also has a
        // row for the Code view itself, lib/surfaces). "IJ harness" and
        // "harness" were their old words and stay searchable forever
        // (VOCABULARY.md's rename rule).
        aliases: [
          "talk",
          "ask",
          "message",
          "projects",
          "assistant",
          "conversation",
          "code",
          "coding session",
          "coding sessions",
          "IJ harness",
          "harness",
          // Next leaps 23-a (D-23.1): the council lives in Chat › Code's box;
          // "try on" (its old name) and "race" still find it.
          "council",
          "try on",
          "race",
        ],
        blurb: CHAT_BLURB,
      },
      {
        href: "/terminals",
        label: "Build",
        icon: SquareTerminal,
        // Nobody types "Build" when they want a shell — they type "terminal".
        // v1.357.0 (G76): "pane" is retired from the screen (VOCABULARY.md),
        // so it stays here: a word the app taught keeps finding the page.
        // v1.406.0 (part 1): Build is the terminals only — the coding
        // sessions moved to Chat's Code view (their aliases moved with them).
        // v1.420.0 (C5.1): Build's own Code view (v1.409.0) drives the real
        // Claude Code / Codex, so "code" finds Build too (and Chat), and the
        // tools' own names find the page that runs them.
        aliases: [
          "terminal",
          "terminals",
          "shell",
          "command line",
          "console",
          "cli",
          "pane",
          "code",
          "claude code",
          "codex",
        ],
        blurb: BUILD_BLURB,
      },
      {
        // v1.151.1: Projects was MISSING from this catalogue entirely — no rail
        // row, no search entry, no tile — while the comment above this array
        // calls it one of the three hero surfaces and CLAUDE.md calls it the
        // product's context spine. Its only route in was a shortcut card on the
        // Overview, so removing that card (redundant with the new tile grid)
        // made a real page unreachable and surfaced the older gap.
        href: "/projects",
        label: "Projects",
        icon: FolderKanban,
        // People ask for the THING they are working on, not for "projects".
        // v1.499.0: "client" moved to the Clients page (owner decision 12);
        // "matter", "case" and "workspace" stay here.
        aliases: [
          "project",
          "context",
          "workspace",
          "matter",
          "case",
          "folder",
          "board",
          "kanban",
        ],
        blurb:
          "Keep each piece of work together — a brief, its folder and files — so every chat and task about it knows the background.",
      },
      {
        href: "/sessions",
        // v1.455.0 (owner decision 34): "Sessions" meant three things (an
        // agent run, a coding session, a terminal); this page is the agent
        // runs. The old word stays searchable (VOCABULARY.md rename rule).
        label: "Agent runs",
        icon: Boxes,
        aliases: ["sessions", "runs", "past work", "history", "transcript", "what the agent did"],
        // v1.353.0 (G66): Sessions and Agents read as the same thing; this
        // one is the record of what ran, Agents is where a job is given.
        blurb: "Every task an agent ran, step by step.",
      },
      {
        href: "/activity",
        label: "Activity",
        icon: History,
        // "history" answers here AND at /sessions on purpose: both are honest
        // answers to "show me what already happened".
        // Next leaps 40-a: its Your day tab answers to the day's words as
        // its own row in Ctrl K ("deep:your-day", /activity?view=day).
        aliases: ["log", "what happened", "audit", "timeline", "undo", "recent", "history"],
        blurb: "Every action, tool, and decision — replayable, newest first.",
      },
      {
        href: "/creative",
        label: "Creative",
        icon: Images,
        aliases: ["images", "pictures", "video", "music", "art", "generate media"],
        blurb: "Generate and browse images, video, and audio.",
      },
    ],
  },
  {
    label: "Automate",
    items: [
      {
        href: "/workflows",
        label: "Workflows",
        icon: Workflow,
        aliases: ["automation", "pipeline", "steps", "flow chart", "multi-step"],
        blurb: "Wire agents into a visual, multi-step workflow, then run it.",
      },
      {
        href: "/schedules",
        label: "Schedules",
        icon: CalendarClock,
        // "cron" earns a slot even though the page deliberately hides it.
        aliases: [
          "recurring",
          "every day",
          "cron",
          "timer",
          "reminder",
          "remind me",
          "later",
          "morning briefing",
          "daily digest",
          "automate",
        ],
        blurb: "Hand work to an agent on a schedule — it runs and reports to your destinations.",
      },
      // Kanban lives INSIDE a project now (Projects → open a project → Board).
      {
        href: "/templates",
        label: "Templates",
        icon: LayoutTemplate,
        aliases: ["saved prompts", "presets", "reuse", "prompt library", "starters"],
        blurb: "Saved prompts you reuse, with the task and agent prefilled.",
      },
      {
        href: "/agents",
        label: "Agents",
        icon: Bot,
        // v1.309.0: the page is ONE objective worked by the team (v1.308.0) —
        // the old blurb still promised the round table, so search described a
        // screen that no longer exists and "objective" (the word the screen
        // uses) found nothing. "mission" stays as an alias: it is the URL's
        // word. "panel" went: the @-mention panel lives in chat now.
        aliases: [
          "objective",
          "mission",
          "personas",
          "roles",
          "team",
          "your team",
          "subagents",
          "assistants",
        ],
        blurb:
          "For tasks bigger than one chat: give Jarvis one objective, your team of agents works it, and the result comes back here.",
      },
      {
        href: "/tools",
        label: "Tools",
        icon: Wrench,
        // "auto-approve" is the #1 reported miss: people look for the approval
        // switch under Settings, but per-tool permission lives here.
        aliases: [
          "auto-approve",
          "permissions",
          "approve tools",
          "mcp",
          "mcp servers",
          "packs",
          "plugins",
          "plug-ins",
          "extensions",
          "capabilities",
        ],
        // v1.353.0 (G66): what it is for, in words — "extensions (MCP)" named
        // the protocol. "mcp" stays an alias above for people who know it.
        blurb: "Add abilities like GitHub, a database or your own scripts, and choose which ones ask first.",
      },
      {
        href: "/autonomy",
        label: "Autonomy",
        icon: Gauge,
        aliases: ["trust", "on its own", "suggestions", "proposals", "emergency stop", "kill switch", "stop everything"],
        blurb: "What Iron Jarvis wants to do on its own — and the switch that stops it.",
      },
      {
        href: "/sentinels",
        label: "Watchers",
        icon: Radar,
        aliases: ["sentinels", "watch a folder", "monitor", "alerts", "triggers"],
        blurb: "Watch a folder and get a suggestion when files change.",
      },
      {
        href: "/computeruse",
        label: "Browser",
        icon: MonitorCog,
        // v1.235.0: the label became Browser (D03/D04 — "Your browser" is the
        // canonical name). The route stays /computeruse so links, docs and the
        // frozen RAIL pin keep resolving. "browser" is NOT an alias any more:
        // nav.test.ts refuses an alias that merely restates the label.
        aliases: [
          "chrome",
          "my browser",
          "tabs",
          "computer control",
          "click for me",
          "screen control",
          "web automation",
          "rpa",
        ],
        blurb: "Read and drive your own browser, plus agent control of a separate one.",
      },
      {
        href: "/webhooks",
        label: "Webhooks",
        icon: Webhook,
        aliases: ["callbacks", "incoming url", "http hooks", "integrations", "post to a url"],
        // v1.353.0 (G66): what a webhook is FOR, not what it is called.
        blurb: "Let another app start work here, or get told when work finishes.",
      },
      {
        href: "/reflex",
        label: "Rules",
        icon: Zap,
        // Leap 05-a (D-05.1): the one place for "when this happens, do that";
        // "automation" finds it.
        // Leap 05-b: every way work starts by itself is listed here, your
        // schedules too, and "when another task fails" is one of them.
        aliases: [
          "reflexes", "when this then that", "auto react", "if this", "triggers", "automation", "automations",
          "when a task fails", "what runs on its own",
        ],
        // One line, at most 120 characters (nav.test.ts): a result row is one
        // line tall. "file lands in a folder" is pinned by
        // leap-05a-rule-card.test.tsx; "another task fails" by
        // leap-05b-starts-on-rules.test.tsx.
        blurb: "When a file lands in a folder, a download finishes, a message arrives or another task fails, start work. Schedules too.",
      },
      {
        href: "/self-dev",
        // v1.313.0: one name everywhere — the page title, Settings' toggle and
        // Help all say "Self-development"; the old word stays findable.
        label: "Self-development",
        icon: GitBranch,
        aliases: [
          "self-improvement",
          "improve itself",
          "edit its own code",
          "fix itself",
          "source",
          "repo",
        ],
        blurb: "Let Iron Jarvis improve its own source — every change review-gated.",
      },
    ],
  },
  {
    label: "Knowledge",
    items: [
      // "You" sits at the head of Knowledge because everything under it is what
      // Iron Jarvis knows, and this is the part that is about the PERSON. It is
      // an ESSENTIAL href (Sidebar.tsx): a page that decides how every answer
      // is written must not be Advanced-only — that mistake is on record from
      // v1.101.0, where "it's in the sidebar" turned out to mean "in the
      // sidebar for me, not for the user".
      {
        href: "/you",
        label: "You",
        icon: UserRound,
        // People do not search for "profile" — they describe the symptom
        // ("too wordy") or the need ("answer in english", "dyslexia").
        aliases: [
          "profile",
          "my profile",
          "about me",
          "tone",
          "writing style",
          "office style",
          "spreadsheet formatting",
          "deliverable",
          "excel",
          "powerpoint",
          "answer in english",
          "language",
          "response length",
          "too wordy",
          "shorter answers",
          "dyslexia",
          "accessibility",
          "reading level",
          "personality",
          "how it talks to me",
        ],
        blurb:
          "Who you are, how you want answers written, and which language — applied to every model.",
      },
      {
        href: "/train",
        // v1.313.0: the page's own title, so the crumb and the row agree.
        label: "Train Jarvis on me",
        icon: GraduationCap,
        // Nobody types "onboarding". They type what they want to hand over.
        aliases: [
          "train on me",
          "learn my style",
          "writing samples",
          "my voice",
          "import my notes",
          "teach it about me",
          "onboarding",
          "wiki",
          "knowledge base setup",
        ],
        blurb:
          "One on-ramp for your writing, notes, wiki, and past conversations — every doorway in one place.",
      },
      // ONE memory surface (working / lessons / long-term live inside as scopes).
      {
        href: "/memory",
        label: "Memory",
        icon: BrainCircuit,
        // People never call it "Memory" first: they say "where are my notes"
        // or "what does it remember about me".
        aliases: [
          "memory base",
          "notes",
          "brain",
          "remember",
          "what it knows",
          "lessons",
          "long-term",
          "knowledge base",
        ],
        blurb: "One memory surface: working notes, lessons learned, and long-term facts.",
      },
      {
        href: "/documents",
        label: "Documents",
        icon: FileText,
        // "redact"/"pii" are here because scrubbing a client file is a document
        // operation, but people hunt for it under Settings or Secrets.
        aliases: [
          "redact",
          "pii",
          "pdf",
          "word",
          "excel",
          "read a file",
          "write a document",
          "extract text",
        ],
        blurb: "Read text out of any PDF/Word/Excel file, or have a real document written.",
      },
      {
        href: "/filesearch",
        label: "File Search",
        icon: FileSearch,
        aliases: ["find a file", "search my drive", "where is", "grep", "search file contents"],
        blurb: "Search any local drive by file name, contents, or meaning.",
      },
      {
        href: "/skills",
        label: "Skills",
        icon: Sparkles,
        aliases: ["slash commands", "how-tos", "playbooks", "claude skills", "recipes"],
        blurb: "Reusable skills your agents call on, including your Claude Code ones.",
      },
      {
        href: "/artifacts",
        label: "What agents made",
        icon: Code2,
        aliases: ["artifacts", "scripts", "generated code", "outputs", "saved code", "run again"],
        blurb: "The code agents wrote to get things done — kept, readable, runnable.",
      },
    ],
  },
  {
    label: "Connections",
    items: [
      // Marketplace left the nav: it's reached from the chat "+" menu's
      // Connectors flyout (the route stays alive).
      {
        href: "/connections",
        label: "Connections",
        icon: PlugZap,
        // Every one of these came off a real report. "rename endpoint" in
        // particular sent people to Settings for a week before it landed here.
        aliases: [
          "rename endpoint",
          "endpoints",
          "ollama",
          "vllm",
          "api keys",
          "api key",
          "add a model",
          "openai",
          "anthropic",
          "sign in",
          "accounts",
          "providers",
        ],
        blurb: "Your accounts and model servers. Connect once and everything can use them.",
      },
      // Advanced-only by construction: NOT in Sidebar's ESSENTIAL_HREFS.
      {
        href: "/fleet",
        label: "Model servers",
        icon: Server,
        // "ollama"/"vllm" answer HERE as well as at /connections — deliberately.
        // A dead ollama endpoint was the exact thing a user searched for this
        // month, and both pages are a legitimate answer: /connections to edit
        // it, /fleet to see whether it is actually serving anything.
        aliases: [
          "local fleet",
          "fleet",
          "local models",
          "my own models",
          "offline models",
          "ollama",
          "vllm",
          "gpu",
          "loaded models",
          "what is running",
          // Next leaps 43-a: the Models tab (the model library).
          "model library",
          "download a model",
          "models that fit",
          "which models fit my pc",
          "hugging face",
        ],
        blurb: "Every model server you can reach, and what each one has loaded and is serving.",
      },
      {
        href: "/secrets",
        label: "Secrets",
        icon: KeyRound,
        aliases: ["passwords", "credentials", "tokens", "vault", "env vars", "save a password"],
        blurb: "Encrypted credential store — values are write-only, never shown back.",
      },
      {
        href: "/channels",
        label: "Notifications",
        icon: Megaphone,
        // "channels" stays an alias: the page carried that name until v1.113.0
        // and search must keep answering the old vocabulary forever.
        // v1.353.0 (G56): this is also where two-way chat lives — "phone"
        // used to find a row that only said "alerts", so nobody learned they
        // could talk to Jarvis from their phone. The blurb is Help's sentence.
        aliases: [
          "notify me",
          "email",
          "slack",
          "telegram",
          "discord",
          "text me",
          "alerts to phone",
          "channels",
          "add a destination",
          "phone",
          "chat from my phone",
          "two-way",
          "message jarvis from my phone",
        ],
        blurb: "Where alerts go, and how you chat with Iron Jarvis from your phone.",
      },
    ],
  },
  {
    label: "System",
    items: [
      {
        href: "/usage",
        label: "Usage",
        icon: BarChart3,
        // Billing anxiety is the trigger: "how much am I spending" comes long
        // before anyone thinks of the word "usage".
        aliases: [
          "tokens", "cost", "spend", "how much", "billing", "credits", "quota",
          // Next leaps 46-a: the By switch (folder, client, automation, agent).
          "cost by folder", "cost by client", "what a rule cost", "what an agent cost",
        ],
        blurb: "What each AI model used and cost, and how much work ran.",
      },
      {
        href: "/updates",
        label: "Updates",
        icon: DownloadCloud,
        aliases: ["version", "update", "upgrade", "new version", "changelog", "release"],
        blurb: "What version you're on, what's new, and the restart-to-install switch.",
      },
      {
        href: "/settings",
        label: "Settings",
        icon: Settings,
        aliases: ["preferences", "options", "config", "setup", "change theme"],
        blurb: "Tune how Iron Jarvis behaves — your preferences, saved across restarts.",
      },
      {
        href: "/help",
        label: "Help",
        icon: LifeBuoy,
        aliases: [
          "how does this work",
          "support",
          "docs",
          "guide",
          "getting started",
          // v1.223.0: the built-in Iron Jarvis Guide lives on this page.
          "ask the guide",
          "ask about iron jarvis",
          "how do i",
          "what does",
          "expert",
        ],
        blurb:
          "What Iron Jarvis is, how to get your first result out of it, and the Guide — ask it anything about this app.",
      },
    ],
  },
];

/** Flattened, in nav order. */
export const NAV_ENTRIES: NavEntry[] = NAV.flatMap((s) => s.items);

/**
 * v1.315.0 (UX wave 3, "kanban-orphan-route") — pages the search box and the
 * title-bar crumb must FIND that are deliberately NOT sidebar rows. NAV_ENTRIES
 * is the rail (nav.test pins it, and the Sidebar renders every row of it), so
 * a page reached from the bell or a deep link lives here instead: the palette
 * offers it (components/CommandPalette PAGE_ITEMS) and `labelForPath` names
 * it — never a new rail row. The Session board was reachable only from the
 * bell, its crumb said the developer word "Kanban", and typing "kanban" sent
 * people to Projects alone (that Projects alias stays — nav.test pins it).
 */
export const NON_RAIL_ENTRIES: NavEntry[] = [
  // 24-a (R3.6, D-24.2): "Board", since it holds coding work too (its
  // Coding view, beside Agent runs); the old name still finds it.
  {
    href: "/kanban",
    label: "Board",
    icon: SquareKanban,
    aliases: [
      "session board",
      "kanban",
      "board of runs",
      "session lanes",
      "approve sessions",
      "review board",
      "drag to approve",
      "coding board",
      "coding lanes",
      "ready to review",
      "merged branches",
    ],
    blurb: "Coding work and agent runs as cards in lanes: queued, working, needs you, ready to review, merged.",
  },
  // v1.495.0 (vision plan leap 5, Phase 1): one page for every suggestion
  // that waits for an answer. Not a rail row: Everything and Ctrl K reach it.
  {
    href: "/improvements",
    label: "Improvements",
    icon: Lightbulb,
    aliases: [
      "suggestions",
      "inbox",
      "improvements inbox",
      "accept or decline",
      "waiting suggestions",
      "skill drafts",
      "what jarvis suggests",
    ],
    blurb:
      "Every suggestion Iron Jarvis is waiting on you to accept or decline, in one place.",
  },
  // v1.499.0 (vision plan leap 3, Phase 3): the people and businesses the
  // owner works for. Not a rail row this release (owner decision 12):
  // Everything, Ctrl K, Memory and the chat's doors reach it. "client" and
  // "customer" find it instead of Projects.
  {
    href: "/clients",
    label: "Clients",
    icon: Users,
    aliases: [
      "client",
      "customer",
      "customers",
      "my clients",
      "client list",
      "who are my clients",
      "client folders",
      "client preferences",
    ],
    blurb: "The people and businesses you do work for: each one's folders, work and preferences together.",
  },
];

/**
 * The nav label for a pathname — longest-prefix match so nested routes
 * (`/sessions/abc123`) resolve to their parent entry; "/" and unknown paths
 * answer null rather than a guess. The title bar's "where am I" and a pop-out
 * window's title share this one rule (v1.283.0).
 */
export function labelForPath(pathname: string | null | undefined): string | null {
  if (!pathname || pathname === "/") return null;
  const covers = (href: string) => pathname === href || pathname.startsWith(`${href}/`);
  let best: { href: string; label: string } | null = null;
  for (const entry of NAV_ENTRIES) {
    if (entry.href === "/") continue; // matches everything; never a useful label
    if (!covers(entry.href)) continue;
    if (!best || entry.href.length > best.href.length) best = entry;
  }
  // v1.313.0: a crumb override wins over a nav row of the SAME or a shorter
  // href, so a page whose sidebar word differed from its title was named by
  // its title, and the deep-link routes get a crumb at all.
  // v1.315.0: a NON_RAIL_ENTRIES page is named by its own label (one place —
  // the palette shows the same words), ahead of the crumb overrides.
  const crumbs: [string, string][] = [
    ...NON_RAIL_ENTRIES.map((e): [string, string] => [e.href, e.label]),
    ...Object.entries(CRUMB_LABELS),
  ];
  for (const [href, label] of crumbs) {
    if (!covers(href)) continue;
    if (!best || href.length >= best.href.length) best = { href, label };
  }
  return best?.label ?? null;
}

/**
 * v1.313.0 — crumb names that are NOT sidebar rows. The title bar's "/ Page"
 * crumb must name a page the way the page names itself (its PageHeader
 * title), and every route that renders a page must have one. Two kinds live
 * here, deliberately OUTSIDE `NAV` (nav.test pins the sidebar's structure,
 * and these are never rail rows; since the calm UI redesign S6 the
 * Directory and Everything ARE palette entries, through lib/surfaces.ts):
 *  - deep-link routes with no rail row of their own: /marketplace
 *    (its page is titled "Directory"), and /ltm + /lessons, which render the
 *    Memory surface and so ARE the Memory page;
 *  - (v1.452.0: /fleet left this list — its sidebar word and its title
 *    are both "Model servers" now.)
 * /integrations is a server redirect to /connections and needs no entry.
 */
const CRUMB_LABELS: Readonly<Record<string, string>> = {
  // v1.315.0: /kanban moved to NON_RAIL_ENTRIES ("Board" since 24-a) — it is
  // findable in search now, so it carries a label, aliases and a blurb.
  "/marketplace": "Directory",
  "/ltm": "Memory",
  "/lessons": "Memory",
  // Calm UI redesign S6: the directory of every surface (lib/surfaces.ts).
  "/everything": "Everything",
  // Plug-in plan P1a: the fourth row of the left pane (lib/surfaces.ts).
  [PLUGINS_HREF]: PLUGINS_LABEL,
};
