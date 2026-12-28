"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import dynamic from "next/dynamic";
// v1.250.0 (S-08): `m` + the layout's LazyMotion. Import-and-tag switch only —
// the markup below is untouched.
import { AnimatePresence, m } from "framer-motion";
import {
  Megaphone,
  Search,
  PlugZap,
  Cpu,
  Plus,
  CornerDownLeft,
  MessageSquare,
  Sparkles,
  Database,
  GraduationCap,
  Eraser,
  Package,
  LayoutTemplate,
  BarChart3,
  Bot,
  FolderKanban,
  CalendarClock,
  Phone,
  Users,
  Boxes,
  FileText,
  Brain,
  StickyNote,
  Palette,
  SlidersHorizontal,
  Gauge,
  ScanText,
  PanelRight,
  Keyboard,
  CalendarDays,
  Wand2,
  type LucideIcon,
} from "lucide-react";
import { EVERYTHING_TAB_EVENT, SURFACES } from "@/lib/surfaces";
import { hasOpenModal } from "@/components/Modal";
import { announceChatViewLink } from "@/lib/chatSurface";
import { announceHelpLink } from "@/lib/helpLinks";
import { announceSettingsLink } from "@/lib/settingsOpen";
import { announceChatThreadLink, chatThreadHref } from "@/lib/chatThreadLink";
import { landAt } from "@/lib/olderMessages";
import { scorePalette, type PaletteItem } from "@/lib/palette";
import { get } from "@/lib/api";
import { normalizeIso } from "@/lib/format";
import { recordOpen } from "@/lib/appTiles";
import { useDaemon } from "@/lib/daemon";
const DocPreview = dynamic(
  () => import("@/components/chat/DocPreview").then((m) => ({ default: m.DocPreview })),
  { ssr: false },
);
import { allThemes, isLightTheme } from "@/lib/theme";
// v1.433.0: a "Theme:" command is a screen pick, so it saves this device's row.
import { chooseTheme } from "@/lib/deviceSettings";
import {
  ABOUT_PAGE_HREF,
  capturePageContext,
  isChatSurface,
  stashPageContext,
} from "@/lib/pageContext";
import { CHAT_BESIDE_WORDS, besideAutoTools, setChatBesideOpen } from "@/lib/chatBeside";
import { DO_IT_HERE_BLURB, DO_IT_HERE_WORDS, DO_MAX_CHARS, DO_MIN_CHARS } from "@/lib/paletteDo";
import { isPopoutWindow } from "@/lib/desktopShell";

/** Next leaps 38-b: the press's code (the chat stream, its cards) loads only
 *  when "Do it here" is pressed, never on the server (38-a's rule for the
 *  layout: the chat modules' `useId`s disagreed with the server's). */
const PaletteDoIt = dynamic(() => import("@/components/PaletteDoIt"), { ssr: false });

/**
 * THE FRONT DOOR (v1.111.0).
 *
 * This used to be a private list of routes copy-pasted out of the sidebar: it
 * went stale the moment a page was renamed, and it could only ever answer
 * "which PAGE is that" — never "which skill", "which chat", "which project",
 * and never "the thing I want is a control halfway down a page". Now it is the
 * single results surface: pages come from the one nav catalogue (lib/nav.ts),
 * deep links reach mid-page capabilities, and the live daemon supplies skills,
 * threads and projects. Ranking lives in lib/palette.ts so it can be unit
 * tested instead of eyeballed.
 *
 * v1.142.0 adds the one thing a client-side matcher can never do: search what
 * was SAID. "In your conversations" is a live lane over the daemon's full-text
 * index — it ranks itself, it merges below the name matches, and on a daemon
 * that has no such index it simply isn't there.
 */

/** A palette item plus the two things the pure scorer has no business knowing:
 *  what it looks like, and what pressing Enter does when it isn't a link. */
interface PaletteRow extends PaletteItem {
  icon: LucideIcon;
  /** When set, run this instead of navigating to href (e.g. open the switcher). */
  run?: () => void;
  /** History lane only: the matching line, already split into plain and
   *  highlighted runs. Rendered as TEXT NODES — see splitSnippet. */
  parts?: SnippetPart[];
  /** History lane only: when the conversation happened ("3d ago" / "Mar 12"). */
  when?: string;
  /** History lane only: a truer badge than the generic kind ("Phone", "Session"). */
  badge?: string;
  /** Files lane only (C-08): open this file's preview instead of navigating. */
  previewPath?: string;
}

/** Row badge text — small, so a result never leaves you guessing what it IS. */
const KIND_LABEL: Record<PaletteItem["kind"], string> = {
  setting: "Setting",
  page: "Page",
  action: "Action",
  skill: "Skill",
  project: "Project",
  thread: "Thread",
  // History rows carry their own, more specific badge (see HISTORY_KINDS); this
  // is only the fallback that keeps the map total.
  history: "Conversation",
};

// ── Pages ────────────────────────────────────────────────────────────────────
// Straight off NAV_ENTRIES. Aliases and blurbs come along untouched: they were
// written for exactly this box (see the essay at the top of lib/nav.ts), and a
// second hand-maintained copy here is what rotted last time.
// v1.315.0: plus NON_RAIL_ENTRIES — pages that are found, never railed (the
// Session board; reached from the bell and, now, from here).
// Calm UI redesign S6: off the SURFACE MANIFEST (lib/surfaces.ts), which is
// the nav catalogue plus the pages it never railed (Everything, the
// Directory) — so every surface the app has is one search away (T2).
const PAGE_ITEMS: PaletteRow[] = SURFACES.map((e) => ({
  id: `page:${e.href}`,
  kind: "page" as const,
  label: e.label,
  blurb: e.blurb,
  aliases: e.aliases,
  href: e.href,
  icon: e.icon,
}));

// ── Deep links ───────────────────────────────────────────────────────────────
// WHY a curated list and not just pages: this month's top complaint was not
// "I can't find the page", it was "I found the page and still can't find the
// thing" — the capability lives in a tab, a panel, or a button halfway down.
// Each row below is a capability someone actually hunted for, addressed by the
// query string the page already understands. Keep it SHORT and evidence-driven;
// this is not a second nav.
const DEEP_LINK_ITEMS: PaletteRow[] = [
  {
    // Redesign S8: the old Overview's operational content.
    id: "deep:status",
    kind: "page",
    label: "Everything → Status",
    blurb: "What is running, health, failing background work and recent events.",
    aliases: ["overview", "dashboard", "status", "health", "what is running", "diagnostics", "system health"],
    href: "/everything#status",
    icon: Gauge,
  },
  {
    id: "deep:redact",
    kind: "page",
    label: "Documents → Hide personal details (redact)",
    blurb: "Scrub names, SSNs and account numbers out of a file before sharing it.",
    aliases: ["redact", "redact pii", "pii", "black out", "remove personal data"],
    href: "/documents?focus=redact",
    icon: Eraser,
  },
  {
    id: "deep:endpoints",
    kind: "page",
    label: "Connections → Your model servers",
    blurb: "Rename, re-point or remove a model server you added.",
    aliases: ["your endpoints", "endpoints", "rename endpoint", "remove endpoint", "custom endpoint"],
    href: "/connections?focus=endpoints",
    icon: PlugZap,
  },
  {
    id: "deep:packs",
    kind: "page",
    label: "Tools → Extensions",
    blurb: "Connect an extension and set what it may run without asking.",
    aliases: ["auto-approve", "mcp", "connect a pack", "connect a plug-in", "plug-ins", "extensions"],
    href: "/tools?focus=packs",
    icon: Package,
  },
  {
    // 36-a (R2.2): Quick Ask is the desktop app's box, not a page, so the row
    // opens its Handbook section in Help. The tray's old word ("quick task")
    // and the code's ("spotlight") stay search words (VOCABULARY.md).
    id: "deep:quick-ask",
    kind: "page",
    label: "Quick Ask, from any app",
    blurb: "Press the Quick Ask key in any program, ask, and the answer appears in a small window right there.",
    // 36-b: the box's three presses find it too.
    aliases: [
      "quick ask", "quick task", "spotlight", "hotkey", "ask from anywhere", "global shortcut",
      "what i copied", "my screen", "screen picture", "add a file to quick ask",
    ],
    href: "/help?guide=handbook&section=quick-ask-the-answer-appears-right-there",
    icon: Keyboard,
  },
  {
    id: "deep:schedule-task",
    kind: "page",
    label: "Schedules → Schedule a task",
    blurb: "An agent runs it on repeat and sends the result to your destinations.",
    aliases: ["schedule a task", "remind me", "every morning", "daily digest", "recurring task"],
    href: "/schedules?focus=add",
    icon: CalendarClock,
  },
  {
    // Next leaps 40-a review: Activity's Your day tab, by its address. On
    // the Activity entry these words opened the Timeline tab.
    id: "deep:your-day",
    kind: "page",
    label: "Activity → Your day",
    blurb: "Everything Iron Jarvis changed on one day, how it was before, and Undo for one or many.",
    aliases: ["your day", "undo these", "rewind the day", "what changed today", "before and after"],
    href: "/activity?view=day",
    icon: CalendarDays,
  },
  {
    id: "deep:add-destination",
    kind: "page",
    label: "Notifications → Add a destination",
    blurb: "Send alerts to your phone, Slack, Discord, or email — Telegram takes ~2 minutes.",
    aliases: ["telegram", "slack", "discord", "notify my phone", "add destination"],
    href: "/channels?focus=add",
    icon: Megaphone,
  },
  {
    id: "deep:import-ai-memories",
    kind: "page",
    label: "Memory → Import from another AI",
    blurb: "Bring what ChatGPT, Claude or Gemini remembers about you into Iron Jarvis.",
    aliases: ["import chatgpt memories", "chatgpt memory", "import memories", "bring memories", "gemini saved info"],
    // scope picks the tab, focus picks the card, and view=list overrides a
    // persisted graph view (the card only exists in list view).
    href: "/memory?scope=longterm&view=list&focus=import-ai",
    icon: Database,
  },
  {
    id: "deep:new-chat",
    kind: "action",
    label: "New chat",
    blurb: "Start a fresh conversation with Iron Jarvis.",
    aliases: ["new chat", "start chat", "fresh chat", "new conversation", "chat"],
    href: "/chat?new=1",
    icon: MessageSquare,
  },
  {
    id: "deep:add-base",
    kind: "page",
    label: "Memory → Add a memory base",
    blurb: "Point long-term memory at an Obsidian vault, a folder, or Notion.",
    aliases: ["add a memory base", "new memory base", "obsidian", "vault", "notion"],
    // BOTH params, deliberately: /memory?focus=add-base alone opens the page on
    // its DEFAULT (working) scope, where there is no such control — the user
    // lands on the wrong tab and concludes the search lied. `scope` picks the
    // tab, `focus` picks the control inside it; neither implies the other.
    href: "/memory?scope=longterm&focus=add-base",
    icon: Database,
  },
  {
    id: "deep:lessons",
    kind: "page",
    label: "Memory → What I've learned",
    blurb: "Lessons distilled out of past runs, newest first.",
    aliases: ["lessons", "learned", "insights", "distill"],
    href: "/memory?scope=lessons",
    icon: GraduationCap,
  },
  {
    id: "deep:ltm",
    kind: "page",
    label: "Memory → Long-term",
    blurb: "The durable facts and notes Iron Jarvis recalls across sessions.",
    aliases: ["long-term", "obsidian", "notion", "vault", "brain", "store"],
    href: "/memory?scope=longterm",
    icon: Database,
  },
];

// ── Actions ──────────────────────────────────────────────────────────────────
// Things that DO something rather than go somewhere. They also double as the
// empty-query teaching surface below, which is why the list stays at five: an
// opening screen that lists twenty options teaches nothing.
const ACTION_ITEMS: PaletteRow[] = [
  {
    id: "action:new-session",
    kind: "action",
    label: "New agent run",
    blurb: "Hand Iron Jarvis a task and let an agent run it.",
    aliases: ["new session", "session", "run", "task", "agent", "start", "launch", "create"],
    href: "/sessions?new=1",
    icon: Plus,
  },
  {
    id: "action:connect-a-model",
    kind: "action",
    label: "Connect a model",
    blurb: "Add an account, an API key or your own model server.",
    aliases: [
      "llm",
      "api key",
      "oauth",
      "anthropic",
      "openai",
      "google",
      "grok",
      "xai",
      "provider",
      "account",
      "login",
    ],
    href: "/connections",
    icon: PlugZap,
  },
  {
    id: "action:switch-model",
    kind: "action",
    label: "Switch model",
    blurb: "Change which model answers, without leaving this page.",
    aliases: [
      "provider",
      "model",
      "default",
      "active",
      "grok",
      "claude",
      "gpt",
      "gemini",
      "change",
      "router",
    ],
    icon: Cpu,
    // The switcher is mounted elsewhere and owns its own open state; we only
    // knock on its door (same contract the TitleBar uses for us).
    run: () => window.dispatchEvent(new Event("ij:open-switcher")),
  },
  {
    id: "action:view-usage",
    kind: "action",
    label: "View usage & cost",
    blurb: "What each AI model used and cost, and how much work ran.",
    aliases: ["tokens", "cost", "spend", "report", "analytics", "billing"],
    href: "/usage",
    icon: BarChart3,
  },
  {
    id: "action:open-templates",
    kind: "action",
    label: "Open task templates",
    blurb: "Saved prompts with the task and agent prefilled.",
    aliases: ["preset", "saved", "reusable", "task", "template"],
    href: "/templates",
    icon: LayoutTemplate,
  },
];

// ── Themes ───────────────────────────────────────────────────────────────────
// v1.314.0 (UX wave 2): one "Theme: <name>" command per theme, built from the
// SAME list the title bar's dots render (lib/theme.ts) — never a copy here.
// A `run` row, not a link: it applies in place through the one setter, so the
// bar's dots, the drawer and Settings → Appearance all follow, and the user
// stays on the page they were on.
/** One "Theme: <name>" row per theme — the Marks and, since v1.317.0, the
 *  user's own palettes (read when the palette opens, so a palette saved a
 *  moment ago is offered) — plus the door to the theme maker. */
function themeItems(): PaletteRow[] {
  const rows: PaletteRow[] = allThemes().map((t) => ({
    id: `theme:${t.id}`,
    kind: "action" as const,
    label: `Theme: ${t.name}`,
    blurb: t.flavor,
    aliases: [
      "theme",
      "appearance",
      "colors",
      "colours",
      "look",
      isLightTheme(t.id) ? "light mode" : "dark mode",
      t.mark,
    ],
    icon: Palette,
    run: () => {
      chooseTheme(t.id);
    },
  }));
  rows.push({
    id: "theme:make-your-own",
    kind: "page" as const,
    label: "Make your own theme",
    blurb: "Pick your colours — you get a dark and a light version.",
    aliases: ["custom theme", "palette", "colours", "colors", "theme maker", "dark mode", "light mode"],
    icon: Palette,
    href: "/settings#appearance",
  });
  return rows;
}

// ── "Ask Jarvis about this page" (v1.325.0) ──────────────────────────────────
// The user is looking at something and wants to ask about IT. The row reads
// the page's text at the press (lib/pageContext — never what is typed in a
// box, never the palette or another dialog), leaves it in sessionStorage for
// the chat page, and opens `/chat?about=page`, which takes it for the next
// turn. Not offered ON the chat surface: chat is not a page you ask about.
//
// SEARCHABLE, NOT ON THE EMPTY SCREEN. The empty-query list is the five verbs
// (see ACTION_ITEMS) and its size is the point; a context row there would be a
// sixth verb that means nothing on half the pages. It answers to what people
// say out loud: "explain this page", "what is this", "summarize this page".
const ABOUT_PAGE_ID = "action:ask-about-page";

function aboutPageItem(go: (href: string) => void): PaletteRow {
  return {
    id: ABOUT_PAGE_ID,
    kind: "action",
    label: "Ask Jarvis about this page",
    blurb: "Opens chat with what is on this page, ready for your question.",
    aliases: [
      "explain this page",
      "summarize this page",
      "summarise this page",
      "what is this",
      "what am i looking at",
      "help with this page",
      "ask about this page",
    ],
    icon: ScanText,
    run: () => {
      // Read the page NOW, while it is still the page on screen. A refused
      // storage still opens chat — takePageContext() there then answers null.
      stashPageContext(capturePageContext());
      go(ABOUT_PAGE_HREF);
    },
  };
}

// ── Chat beside (next leaps 38-a) ─────────────────────────────────────────────
// The side chat on any page, opened from here (or the title bar's icon). Like
// "about this page": searchable, not on the empty screen, never on the chat
// itself or in a pop-out window. Opening it changes nothing else; the panel
// remembers it is open on this device.
const CHAT_BESIDE_ID = "action:chat-beside";

function chatBesideItem(): PaletteRow {
  return {
    id: CHAT_BESIDE_ID,
    kind: "action",
    label: CHAT_BESIDE_WORDS,
    blurb: "A small chat on the right of this page, that knows the page.",
    aliases: [
      "side chat",
      "chat on the side",
      "chat next to this page",
      "side panel",
      "assistant",
      "ride along",
      "ask beside",
    ],
    icon: PanelRight,
    run: () => setChatBesideOpen(true),
  };
}

/** GET /settings/schema → `{settings: [...]}` (the one settings schema). */
interface SchemaSettingRow {
  key: string;
  label: string;
  help?: string;
  aliases?: string[];
  pattern?: boolean;
}

/** One row per setting (opens Settings at that row) and one "in chat" row
 *  that puts the request in the composer — typed, never sent. Pattern keys
 *  (per-tool permissions) are a family, not one row. */
export function settingRows(settings: SchemaSettingRow[]): PaletteRow[] {
  const out: PaletteRow[] = [];
  for (const s of settings) {
    if (!s || typeof s.key !== "string" || !s.key || s.pattern) continue;
    const label = s.label || s.key;
    const aliases = [...(Array.isArray(s.aliases) ? s.aliases : []), s.key.replace(/[._]/g, " ")];
    out.push({
      id: `setting:${s.key}`,
      kind: "setting",
      label,
      blurb: clip(s.help),
      aliases,
      href: `/settings?focus=${encodeURIComponent(s.key)}`,
      icon: SlidersHorizontal,
    });
    out.push({
      id: `setting-chat:${s.key}`,
      kind: "action",
      label: `${label} — do it in chat`,
      blurb: "Opens chat with the request typed; nothing changes until you send it.",
      aliases,
      href: `/chat?ask=${encodeURIComponent(`Change my ${label.toLowerCase()} setting to `)}`,
      icon: MessageSquare,
    });
  }
  return out;
}

/** GET /skills → `{skills: [...]}`. */
interface SkillRow {
  name: string;
  description?: string;
  source?: string;
}
/** GET /chat/threads → `{threads: [...]}`, newest first, capped at 100 server-side. */
interface ThreadRow {
  id: string;
  title: string;
  persona?: string;
  messages?: number | unknown[];
  updated_at?: string;
}
/** GET /projects → `{projects: [...]}` (the daemon sends far more per row). */
interface ProjectRow {
  id: string;
  name: string;
  brief?: string;
}

/** Blurbs are a one-line hint, not a paragraph — clip before they wrap. */
function clip(text: string | undefined, max = 80): string | undefined {
  const t = (text || "").replace(/\s+/g, " ").trim();
  if (!t) return undefined;
  return t.length > max ? `${t.slice(0, max - 1)}…` : t;
}

/** Newest ~20 threads is the honest ceiling: past that it is archaeology, and
 *  every extra row is one more thing the ranker has to out-score. */
const THREAD_LIMIT = 20;
/** Rows shown for a query. Nine leaves the ask row visible without scrolling. */
const RESULT_LIMIT = 9;
/** Recent chats on the empty screen — a taste, not the whole history. */
const EMPTY_THREADS = 5;

// ── "In your conversations" (v1.142.0) ───────────────────────────────────────
// THE NEED: "that chat from March about the S-corp election". Everything above
// this line matches TITLES — the twenty newest threads, by name. What the user
// actually remembers is something SAID inside a conversation, which no title
// search can reach and which no amount of ranking on the client can invent.
// GET /search/history is the daemon's full-text index over every past chat,
// message thread, round-table and session; this lane is its only UI.
//
// It is deliberately NOT part of scorePalette's input. That matcher ANDs
// substrings over labels, aliases and blurbs — feeding it rows the index
// already ranked by relevance would re-rank them by a rule that cannot see the
// message text, and would drop most of them outright.

/** Section label above the lane. */
const HISTORY_HEADER = "In your conversations";
/** Rows RENDERED: enough to recognise the conversation you meant, few enough
 *  that the ask row and the title matches above stay on screen. */
const HISTORY_LIMIT = 5;
/** Rows ASKED FOR — deliberately wider than the five that are shown.
 *
 * The index answers per MESSAGE, not per conversation (search/index.py's MATCH
 * has no GROUP BY), so one chatty thread can legitimately own every row of a
 * five-row answer. Collapsed to one row per conversation below, that is a lane
 * showing ONE result for a query with dozens of matching conversations — the
 * exact failure this feature exists to fix. Asking for a wider window costs a
 * local SQLite index nothing (its own ceiling is 200) and is the only way five
 * DISTINCT conversations can survive the collapse. */
const HISTORY_FETCH = 20;
/** Below three characters the index returns noise, and every keystroke would
 *  cost a round trip for it. */
const HISTORY_MIN_CHARS = 3;
/** v1.446.0: the chat-title lane asks from 2 characters, 8 at most. */
const TITLE_MIN_CHARS = 2;
const TITLE_FETCH = 8;
/** Long enough that a typed word costs one request, not six; short enough that
 *  the lane lands while you are still reading the rows above it. */
const HISTORY_DEBOUNCE_MS = 180;
/** A snippet is one line of a result row, not a paragraph. */
const SNIPPET_MAX = 150;

/** GET /search/history?q&limit → `{hits, mode, count}`. Every field is optional
 *  here on purpose: this is untrusted-shaped data from an endpoint that may be
 *  older, newer, or absent, and a missing field must cost one row, not the box. */
interface HistoryHit {
  kind?: string;
  ref?: string;
  thread_id?: string;
  title?: string;
  /** FTS5 snippet(): the matching text with `[…]` markers around the terms. */
  snippet?: string;
  role?: string;
  at?: string | null;
  project_id?: string;
  score?: number;
  seq?: number;
  /** 48-c: where the message sits in its chat (0 = the first message). */
  position?: number;
}
interface HistoryResponse {
  hits?: HistoryHit[];
  mode?: string;
  count?: number;
  /** H-21: the search model did not answer, so the conversations were found
   *  by words only: the daemon's sentence, naming it. */
  meaning_down?: string;
}

/** One run of snippet text: `hit` marks the part the index matched. */
interface SnippetPart {
  text: string;
  hit: boolean;
}

/** What each indexed kind IS, in the user's words. "Round-table" and "Session"
 *  are the app's own nouns; a kind we don't know about is dropped rather than
 *  rendered as a mystery row. */
const HISTORY_KINDS: Record<string, { badge: string; icon: LucideIcon }> = {
  chat: { badge: "Chat", icon: MessageSquare },
  comm: { badge: "Phone", icon: Phone },
  round: { badge: "Round-table", icon: Users },
  session: { badge: "Session", icon: Boxes },
};

/** Where Enter goes. Chat AND messaging threads both open through the chat
 *  page's `?thread=` param (GET /chat/threads/{id} serves both — a messaging
 *  thread simply comes back owned by the daemon), which is the exact shape the
 *  live thread rows above already use. Sessions are a real route. The
 *  round-table had no per-thread URL, so `/agents?thread=` was a link that
 *  landed on the page and then auto-selected the NEWEST thread — a result that
 *  opens a different conversation than the one you clicked, and says nothing
 *  about it. app/agents/page.tsx now honours the param, so every kind here
 *  opens the conversation the row is actually about. */
/** 48-c: a conversation's link without the message it opens at. */
function withoutAt(href: string | undefined): string {
  return (href || "").replace(/&at=\d+$/, "");
}

function historyHref(kind: string, ref: string, position?: number | null): string {
  const id = encodeURIComponent(ref);
  if (kind === "session") return `/sessions/${id}`;
  // 48-c: a conversation opens AT the message the search found (`at`, its
  // place in the conversation), however far back it sits.
  const at = landAt(position);
  if (kind === "round") return `/agents?thread=${id}${at === null ? "" : `&at=${at}`}`;
  return chatThreadHref(ref, at);
}

/**
 * Split an FTS5 snippet into plain and matched runs.
 *
 * The snippet is USER AND MODEL TEXT — whatever was typed into a chat months
 * ago — so it is rendered as React text nodes and never as HTML. This function
 * exists precisely so that no dangerouslySetInnerHTML is needed to show which
 * words matched: the `[markers]` become structure here, at parse time.
 *
 * Every hostile shape degrades to plain text instead of throwing: an unclosed
 * `[`, a stray `]`, `[]`, nesting, and a snippet that is nothing but brackets.
 * A user who genuinely typed square brackets gets them highlighted — a cosmetic
 * false positive, and the only alternative would be trusting a marker scheme
 * the text itself can forge.
 */
function splitSnippet(raw: string | undefined): SnippetPart[] {
  const text = (raw || "").replace(/\s+/g, " ").trim();
  if (!text) return [];
  const parts: SnippetPart[] = [];
  let i = 0;
  while (i < text.length) {
    const open = text.indexOf("[", i);
    if (open < 0) break;
    const close = text.indexOf("]", open + 1);
    if (close < 0) break; // unclosed marker: the remainder is plain text
    const inner = text.slice(open + 1, close);
    if (!inner) {
      // "[]" marks nothing. Keep it literal so the two characters don't vanish.
      parts.push({ text: text.slice(i, close + 1), hit: false });
      i = close + 1;
      continue;
    }
    if (open > i) parts.push({ text: text.slice(i, open), hit: false });
    parts.push({ text: inner, hit: true });
    i = close + 1;
  }
  if (i < text.length) parts.push({ text: text.slice(i), hit: false });
  return clampParts(parts);
}

/**
 * Trim the PARSED runs to SNIPPET_MAX visible characters.
 *
 * Clipping the raw string first (the obvious order) was wrong twice over: the
 * `[]` markers spent the character budget the reader never sees, and a cut that
 * landed mid-marker left a bare `[` in the visible text and silently dropped
 * the highlight it opened — "…before the [el…" instead of "…before the el…".
 * Both were reproducible on ordinary snippets, because FTS5 puts a marker pair
 * around every matched term and there are usually several.
 */
function clampParts(parts: SnippetPart[]): SnippetPart[] {
  let total = 0;
  for (const part of parts) total += part.text.length;
  if (total <= SNIPPET_MAX) return parts;
  const out: SnippetPart[] = [];
  let used = 0;
  for (const part of parts) {
    const room = SNIPPET_MAX - 1 - used; // -1 leaves space for the ellipsis
    if (room <= 0) break;
    if (part.text.length <= room) {
      out.push(part);
      used += part.text.length;
      continue;
    }
    // The cut falls inside this run. Keep what fits — a truncated highlight is
    // still a highlight — and never split a surrogate pair, which would render
    // the last emoji as a replacement glyph.
    const cut = part.text.slice(0, room);
    const safe = /[\uD800-\uDBFF]$/.test(cut) ? cut.slice(0, -1) : cut;
    if (safe) out.push({ text: safe, hit: part.hit });
    break;
  }
  // The ellipsis is narration, not content: always its own plain run so it can
  // never end up inside a <mark>.
  out.push({ text: "…", hit: false });
  return out;
}

/** "3d ago" while it is still recent, "Mar 12" once it isn't — because past a
 *  week nobody thinks "142 days ago", they think "that one from March", which
 *  is the whole reason this lane exists. normalizeIso first: the daemon writes
 *  naive UTC, which a browser would otherwise read as local time (and a future
 *  timestamp would print as a negative age). */
function historyWhen(iso: string | null | undefined): string | undefined {
  if (!iso) return undefined;
  const d = new Date(normalizeIso(iso));
  if (Number.isNaN(d.getTime())) return undefined;
  const mins = Math.floor((Date.now() - d.getTime()) / 60000);
  if (mins < 1) return "just now"; // covers clock skew (a negative age) too
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 7) return `${days}d ago`;
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    ...(sameYear ? {} : { year: "numeric" }),
  });
}

/** Hits → rows, dropping anything unrenderable and collapsing repeats.
 *  ONE ROW PER CONVERSATION: the index can legitimately return three messages
 *  from the same thread, and three rows with the same title stacked on top of
 *  each other read as a bug. The first is kept — it is the best-scoring one. */
function historyRows(hits: HistoryHit[] | undefined): PaletteRow[] {
  const rows: PaletteRow[] = [];
  const seen = new Set<string>();
  // Not `hits ?? []`: a body that answers with something other than a list
  // (an older shape, a proxy's error page) must be no lane, not a throw.
  if (!Array.isArray(hits)) return rows;
  for (const hit of hits) {
    const kind = String(hit?.kind || "");
    const meta = HISTORY_KINDS[kind];
    const ref = String(hit?.ref || hit?.thread_id || "").trim();
    if (!meta || !ref) continue;
    // One row per conversation: its best hit, which names the message.
    const where = historyHref(kind, ref);
    if (seen.has(where)) continue;
    seen.add(where);
    const href = historyHref(kind, ref, hit?.position);
    rows.push({
      id: `history:${where}`,
      kind: "history",
      label: String(hit?.title || "").trim() || "(untitled)",
      href,
      icon: meta.icon,
      badge: meta.badge,
      parts: splitSnippet(hit?.snippet),
      when: historyWhen(hit?.at),
    });
    if (rows.length >= HISTORY_LIMIT) break;
  }
  return rows;
}

// -- "In your files & memory" (C-08) -----------------------------------------
// The lane above finds what was SAID. This one finds what the app MADE and what
// it REMEMBERS: files in your chat folder and project folders, long-term notes,
// remembered facts, project knowledge and lessons. Before this, "where's the
// Smith 2024 summary sheet?" meant looking in three places, and files were not
// searchable at all. GET /search/all runs those stores side by side, each on
// its own deadline, and says which lane it had to cut short.
//
// Same shape as the conversation lane on purpose: debounce, abort, generation
// guard, and latch OFF on 404/405 so an older daemon costs one request, not one
// per keystroke. Rows carry the `history` kind (they are not fed to
// scorePalette either) with their OWN badge -- "File", "Note", "Memory",
// "Project", "Lesson" -- so lib/palette.ts's shared kind union is untouched.

const FOUND_HEADER = "In your files & memory";
const FOUND_LIMIT = 6;
const FOUND_MIN_CHARS = 3;
const FOUND_DEBOUNCE_MS = 220;

interface FoundFile {
  title?: string;
  path?: string;
  folder?: string;
  at?: string | null;
  project_id?: string | null;
}
interface FoundMemory {
  kind?: string;
  title?: string;
  snippet?: string;
  href?: string;
  source?: string;
}
interface FoundResponse {
  files?: FoundFile[];
  memory?: FoundMemory[];
  partial?: string[];
}

/** What each memory store IS, in the user's words. */
const FOUND_KINDS: Record<string, { badge: string; icon: LucideIcon }> = {
  note: { badge: "Note", icon: StickyNote },
  memory: { badge: "Memory", icon: Brain },
  project: { badge: "Project", icon: FolderKanban },
  lesson: { badge: "Lesson", icon: GraduationCap },
};

/** Files first (you asked for a thing you can open), then memory. */
function foundRows(data: FoundResponse | undefined): PaletteRow[] {
  const rows: PaletteRow[] = [];
  const seen = new Set<string>();
  for (const f of Array.isArray(data?.files) ? data!.files! : []) {
    const path = String(f?.path || "").trim();
    if (!path || seen.has(path)) continue;
    seen.add(path);
    rows.push({
      id: `found:file:${path}`,
      kind: "history",
      label: String(f?.title || "").trim() || path,
      icon: FileText,
      badge: "File",
      blurb: String(f?.folder || ""),
      when: historyWhen(f?.at),
      previewPath: path,
    });
    if (rows.length >= FOUND_LIMIT) return rows;
  }
  for (const m of Array.isArray(data?.memory) ? data!.memory! : []) {
    const href = String(m?.href || "").trim();
    const meta = FOUND_KINDS[String(m?.kind || "")];
    if (!href || !meta) continue;
    const id = `found:${m?.kind}:${String(m?.title || "")}:${href}`;
    if (seen.has(id)) continue;
    seen.add(id);
    rows.push({
      id,
      kind: "history",
      label: String(m?.title || "").trim() || meta.badge,
      href,
      icon: meta.icon,
      badge: meta.badge,
      blurb: String(m?.snippet || ""),
    });
    if (rows.length >= FOUND_LIMIT) break;
  }
  return rows;
}

/** lib/api's `get` forwards any extra init fields straight into fetch (see
 *  `api`'s `...rest`), so an AbortSignal rides along fine — its published opts
 *  type just doesn't advertise the field. Narrowed here rather than widened in
 *  lib/api.ts, which this lane does not own. */
type AbortableGet = <T>(path: string, opts: { signal: AbortSignal }) => Promise<T>;
const getAbortable = get as unknown as AbortableGet;

export function CommandPalette() {
  const router = useRouter();
  const [open, setOpenState] = useState(false);
  // 38-b review 1: while a question card waits in the box (a press of Do it
  // here asked for your OK), NO door closes the box: Esc that reaches the
  // window (before the card arms its keys), a click outside, Ctrl K. Every
  // close goes through this one setter, so a new door cannot skip it. The
  // card's own No (or Esc once it has focus) answers it; then the box closes
  // as before. Chat beside's rule (ChatBesidePanel: Esc only with no card).
  const askingRef = useRef(false);
  const setOpen = useCallback((next: boolean | ((o: boolean) => boolean)) => {
    setOpenState((o) => {
      const v = typeof next === "function" ? next(o) : next;
      return !v && askingRef.current ? o : v;
    });
  }, []);
  /** A question card arrived (or was answered). One that arrives while the
   *  box is closed (closed while the press worked) opens it again: a turn
   *  waiting on the user is never left where nobody sees it. */
  const onDoAsking = useCallback((a: boolean) => {
    askingRef.current = a;
    if (a) setOpenState(true);
  }, []);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const prevFocusRef = useRef<HTMLElement | null>(null);

  // Live item sources, fetched once (see ensureLive).
  const [skillItems, setSkillItems] = useState<PaletteRow[]>([]);
  // Calm UI redesign S6 (AUDIT §4.3 / R5): every setting in the one schema,
  // plus a "do it in chat" row that only types the request.
  const [settingItems, setSettingItems] = useState<PaletteRow[]>([]);
  const [threadItems, setThreadItems] = useState<PaletteRow[]>([]);
  const [projectItems, setProjectItems] = useState<PaletteRow[]>([]);

  // The "In your conversations" lane. Unlike the three catalogues above, this
  // one is fetched PER QUERY (see the effect below), never once.
  const [historyItems, setHistoryItems] = useState<PaletteRow[]>([]);
  // H-21: the conversation lane's search model did not answer: one quiet
  // line says the lane matched words only, naming it ("" otherwise).
  const [historyDown, setHistoryDown] = useState("");
  // v1.446.0: chats found BY TITLE across every chat (GET /chat/threads/search),
  // not only the newest 100 the "threads" lane reads.
  const [titleItems, setTitleItems] = useState<PaletteRow[]>([]);
  const titleGenRef = useRef(0);
  const titleOffRef = useRef(false);
  /** Bumped by every query change. A response whose generation is stale is
   *  DROPPED, not merged: two requests in flight can settle out of order, and
   *  the older one landing last would paint the previous query's results under
   *  the current query's rows. */
  const historyGenRef = useRef(0);
  // The files & memory lane (C-08) -- its own state, generation and latch.
  const [foundItems, setFoundItems] = useState<PaletteRow[]>([]);
  const foundGenRef = useRef(0);
  const foundOffRef = useRef(false);
  /** The file a row asked to preview, or null. Survives the palette closing. */
  const [previewPath, setPreviewPath] = useState<string | null>(null);
  const openRef = useRef(open);
  openRef.current = open;
  const previewPathRef = useRef(previewPath);
  previewPathRef.current = previewPath;
  // Next leaps 38-b: "Do it here". `doFor` is the query the daemon said reads
  // as a change (the row shows only while the box holds exactly those
  // words: an answer about older words never shows). `doing` is the press
  // working or shown in the box; it outlives a close while it works.
  const [doFor, setDoFor] = useState<string | null>(null);
  const doGenRef = useRef(0);
  const doOffRef = useRef(false);
  const [doing, setDoing] = useState<{ id: number; text: string } | null>(null);
  const [doSlot, setDoSlot] = useState<HTMLElement | null>(null);
  const doBusyRef = useRef(false);
  const [doBusy, setDoBusy] = useState(false);
  const onDoBusy = useCallback((b: boolean) => {
    doBusyRef.current = b;
    setDoBusy(b);
  }, []);
  /** Results favour the project you are working in (never filter to it). */
  const activeProject = useDaemon().health?.active_project?.id ?? "";
  /** A 404 means an older daemon with no index at all. Asking again on every
   *  keystroke for the rest of the session would be pure noise, so the lane
   *  switches itself off — silently, which is the entire degrade story. */
  const historyOffRef = useRef(false);

  /**
   * ONE GATE PER SOURCE, not one shared flag.
   *
   * A single `fetchedRef` was wrong twice over, and both bugs only showed up
   * with a flaky daemon:
   *  1. ANY one failure reopened the gate for ALL THREE, so the next open
   *     re-requested two catalogues that had already succeeded.
   *  2. It reopened that gate while the other two were still IN FLIGHT — so a
   *     close/reopen inside that window fired a second copy of requests that
   *     had never settled.
   * Keyed refs fix both: a source is asked at most once while it is in flight
   * or after it has succeeded, and the source that failed is the only one
   * retried. A source that succeeds with an EMPTY list is a success, not a
   * miss — it stays gated instead of being re-asked on every single open.
   */
  const loadedRef = useRef<Record<string, boolean>>({});
  const loadedAtRef = useRef<Record<string, number>>({});
  // FE-P1-7: revalidate live threads/projects on Ctrl+K re-open once stale so
  // chats/projects created since first open appear without redundant bursts.
  const PALETTE_REVALIDATE_MS = 15_000;

  function once(key: string, load: () => Promise<unknown>, revalidateMs = 0) {
    if (loadedRef.current[key]) {
      const at = loadedAtRef.current[key] ?? 0;
      if (!(revalidateMs > 0 && at > 0 && Date.now() - at >= revalidateMs)) return;
    }
    loadedRef.current[key] = true;
    loadedAtRef.current[key] = 0; // mark in-flight
    // Every failure degrades to silence, on purpose: a stopped daemon must not
    // take navigation down with it. The static pages/actions/deep links are
    // pure client data and keep working, which is exactly when you most need to
    // reach Connections or Updates.
    load()
      .then(() => {
        loadedAtRef.current[key] = Date.now();
      })
      .catch(() => {
        loadedRef.current[key] = false;
        loadedAtRef.current[key] = 0;
      });
  }

  /**
   * Fetch the live catalogue on FIRST open — never at mount. This component is
   * mounted on every page from layout.tsx; fetching eagerly would put three
   * requests on every cold load for a UI most loads never open.
   */
  function ensureLive() {
    once("skills", () =>
      get<{ skills: SkillRow[] }>("/skills").then((d) =>
        setSkillItems(
          (d.skills ?? []).map((s) => ({
            id: `skill:${s.name}`,
            kind: "skill" as const,
            // Shown the way it is INVOKED. Someone who has typed "/redact" in
            // chat is looking for that string, not for "Redact (skill)".
            label: `/${s.name}`,
            blurb: clip(s.description),
            href: `/chat?skill=${encodeURIComponent(s.name)}`,
            icon: Sparkles,
          })),
        ),
      ),
    );

    once("settings", () =>
      get<{ settings?: SchemaSettingRow[] }>("/settings/schema").then((d) =>
        setSettingItems(settingRows(d.settings ?? [])),
      ),
    );

    once(
      "threads",
      () =>
        get<{ threads: ThreadRow[] }>("/chat/threads").then((d) =>
          setThreadItems(
            (d.threads ?? []).slice(0, THREAD_LIMIT).map((t) => ({
              id: `thread:${t.id}`,
              kind: "thread" as const,
              label: t.title || "(untitled)",
              // Date only. Deliberately NO generic aliases ("chat", "thread") on
              // live rows: twenty items answering to one common word would push
              // the page you actually wanted off a nine-row list.
              blurb: clip(threadWhen(t.updated_at)),
              href: `/chat?thread=${encodeURIComponent(t.id)}`,
              icon: MessageSquare,
            })),
          ),
        ),
      PALETTE_REVALIDATE_MS,
    );

    once(
      "projects",
      () =>
        get<{ projects: ProjectRow[] }>("/projects").then((d) =>
          setProjectItems(
            (d.projects ?? []).map((p) => ({
              id: `project:${p.id}`,
              kind: "project" as const,
              label: p.name,
              blurb: clip(p.brief),
              href: `/projects/${p.id}`,
              icon: FolderKanban,
            })),
          ),
        ),
      PALETTE_REVALIDATE_MS,
    );
  }

  // Ctrl/⌘K toggles; Esc closes. Unchanged — the shortcut is muscle memory.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // `e.key` is optional on synthetic/IME events; a throw here would take
      // the whole listener (and therefore Esc) down with it.
      if ((e.metaKey || e.ctrlKey) && e.key?.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((o) => (o ? false : hasOpenModal() ? false : true));
      } else if (e.key === "Escape") {
        if (hasOpenModal()) return;
        if (openRef.current) {
          setOpen(false);
        } else if (previewPathRef.current) {
          e.preventDefault();
          setPreviewPath(null);
        }
      }
    };
    // The visible search button in the TitleBar dispatches this. An event (not
    // a prop or a store) keeps the palette the sole owner of its open state, so
    // any surface can offer a way in without any of them holding a duplicate.
    // OPEN, never toggle: clicking a button labelled "Search" must never be the
    // thing that closes the search.
    const onOpen = () => setOpen(true);
    window.addEventListener("keydown", onKey);
    window.addEventListener("ij:open-palette", onOpen);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("ij:open-palette", onOpen);
    };
  }, []);

  useEffect(() => {
    if (open) {
      // Remember what had focus so we can restore it on close (don't dump focus to
      // <body> — a keyboard/screen-reader user would lose their place).
      prevFocusRef.current = document.activeElement as HTMLElement | null;
      setQuery("");
      setActive(0);
      ensureLive();
      requestAnimationFrame(() => {
        // 38-b: a question card shown again in the box keeps the focus it
        // took; anything else, the box's own field.
        const ae = document.activeElement;
        if (!(ae && ae.closest?.('[role="dialog"][aria-label="Search Iron Jarvis"]'))) inputRef.current?.focus();
      });
    } else {
      // 38-b: a press that finished is put away with the box; one still
      // working stays (the turn goes on) and the next Ctrl K shows it.
      if (!doBusyRef.current) setDoing(null);
      prevFocusRef.current?.focus?.();
    }
    // ensureLive is stable enough for this effect's purpose (it self-gates on a
    // ref), and listing it would only churn the dependency array.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  /**
   * The one asynchronous lane: full-text search over past conversations.
   *
   * Three guards, each for a failure this pattern has in it:
   *  - DEBOUNCE. The daemon is asked once the typing pauses, not six times
   *    across "s-corp".
   *  - ABORT. The moment the query changes, the outstanding request is torn
   *    down instead of being left to finish work nobody will read.
   *  - GENERATION. Abort is best-effort (a response already in the pipe still
   *    resolves), so the answer is checked against the query counter before it
   *    is allowed anywhere near the visible rows. Belt AND braces, because
   *    "late response overwrites the newer one" is invisible in testing and
   *    infuriating in use.
   *
   * Results are held while the NEXT query is in flight rather than being
   * cleared per keystroke: blanking the lane on every character makes rows
   * appear and disappear under the arrow keys, and a hit list that lags one
   * word behind for 180ms is strictly calmer than one that strobes. They are
   * cleared outright the moment the query is too short to search — including
   * when it is emptied, and when the palette closes.
   */
  useEffect(() => {
    // Every run orphans whatever the previous one might still be waiting on.
    const gen = ++historyGenRef.current;
    const needle = open ? query.trim() : "";
    if (!needle || needle.length < HISTORY_MIN_CHARS || historyOffRef.current) {
      // Identity-stable when it is already empty: no lane, no re-render, no
      // chance of nudging the highlight for a list that did not change.
      setHistoryItems((prev) => (prev.length ? [] : prev));
      setHistoryDown("");
      return;
    }
    let ctrl: AbortController | null = null;
    const timer = setTimeout(() => {
      ctrl = new AbortController();
      getAbortable<HistoryResponse>(
        `/search/history?q=${encodeURIComponent(needle)}&limit=${HISTORY_FETCH}`,
        { signal: ctrl.signal },
      )
        .then((d) => {
          if (gen !== historyGenRef.current) return; // a newer query won
          setHistoryItems(historyRows(d?.hits));
          setHistoryDown(typeof d?.meaning_down === "string" ? d.meaning_down : "");
        })
        .catch((err: unknown) => {
          // Duck-typed rather than instanceof ApiError so this stays honest
          // under any api client that reports a status.
          //
          // WHICH FAILURES TURN THE LANE OFF, and why only these two: 404 is a
          // daemon with no such route (verified — nothing registers a /search
          // prefix before v1.142 and there is no catch-all to dress the miss up
          // as something else, so FastAPI answers a plain 404). 405 is the path
          // existing for some other method: a different daemon, same verdict.
          // Neither can start working later in this page's life, so asking
          // again on every keystroke for the rest of the session is pure noise.
          // This is the pair app/agents/page.tsx already reads as "this daemon
          // doesn't have that feature".
          //
          // Everything else stays retryable ON PURPOSE. status 0 is offline or
          // an abort (lib/api reports both that way); 500 is a daemon that fell
          // over or is still booting; 401/403 is a token the user is about to
          // fix. Latching on any of those would cost the user the lane for the
          // rest of the session over something that resolves itself in seconds.
          const status = (err as { status?: number } | null)?.status;
          if (status === 404 || status === 405) {
            historyOffRef.current = true;
          }
          // Best effort, always: an offline daemon, a 500, a syntax the index
          // hated, an abort — every one of them is an empty lane and no error
          // UI. Navigation must never be worse for having offered search.
          if (gen !== historyGenRef.current) return;
          setHistoryItems((prev) => (prev.length ? [] : prev));
          setHistoryDown("");
        });
    }, HISTORY_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      ctrl?.abort();
    };
  }, [open, query]);

  /** v1.446.0: the chat-title lane. Same three guards as the lane above
   *  (debounce, abort, generation); a daemon without /chat/threads/search
   *  (404/405) turns it off for the session. Only TITLE matches are taken:
   *  words said inside a chat are the conversation lane's job above. */
  useEffect(() => {
    const gen = ++titleGenRef.current;
    const needle = open ? query.trim() : "";
    if (!needle || needle.length < TITLE_MIN_CHARS || titleOffRef.current) {
      setTitleItems((prev) => (prev.length ? [] : prev));
      return;
    }
    let ctrl: AbortController | null = null;
    const timer = setTimeout(() => {
      ctrl = new AbortController();
      getAbortable<{ threads?: (ThreadRow & { match?: string })[] }>(
        `/chat/threads/search?q=${encodeURIComponent(needle)}&limit=${TITLE_FETCH}`,
        { signal: ctrl.signal },
      )
        .then((d) => {
          if (gen !== titleGenRef.current) return;
          setTitleItems(
            (d?.threads ?? [])
              .filter((t) => t && t.id && t.match !== "text")
              .map((t) => ({
                id: `thread:${t.id}`,
                kind: "thread" as const,
                label: t.title || "(untitled)",
                blurb: clip(threadWhen(t.updated_at)),
                href: `/chat?thread=${encodeURIComponent(t.id)}`,
                icon: MessageSquare,
              })),
          );
        })
        .catch((err: unknown) => {
          const status = (err as { status?: number } | null)?.status;
          if (status === 404 || status === 405) titleOffRef.current = true;
          if (gen !== titleGenRef.current) return;
          setTitleItems((prev) => (prev.length ? [] : prev));
        });
    }, HISTORY_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      ctrl?.abort();
    };
  }, [open, query]);

  /** The files & memory lane. Same three guards as the lane above; a daemon
   *  without /search/all (404/405) turns it off for the session. */
  useEffect(() => {
    const gen = ++foundGenRef.current;
    const needle = open ? query.trim() : "";
    if (!needle || needle.length < FOUND_MIN_CHARS || foundOffRef.current) {
      setFoundItems((prev) => (prev.length ? [] : prev));
      return;
    }
    let ctrl: AbortController | null = null;
    const timer = setTimeout(() => {
      ctrl = new AbortController();
      const scope = activeProject
        ? `&project_id=${encodeURIComponent(activeProject)}`
        : "";
      getAbortable<FoundResponse>(
        `/search/all?q=${encodeURIComponent(needle)}${scope}`,
        { signal: ctrl.signal },
      )
        .then((d) => {
          if (gen !== foundGenRef.current) return;
          setFoundItems(foundRows(d));
        })
        .catch((err: unknown) => {
          const status = (err as { status?: number } | null)?.status;
          if (status === 404 || status === 405) foundOffRef.current = true;
          if (gen !== foundGenRef.current) return;
          setFoundItems((prev) => (prev.length ? [] : prev));
        });
    }, FOUND_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      ctrl?.abort();
    };
  }, [open, query, activeProject]);

  /** Next leaps 38-b: do these words read as a change (GET
   *  /chat/reads-as-change)? The lanes' three guards (debounce, abort,
   *  generation; a 404/405 turns it off for the session). Never asked with
   *  the device's Auto tools off (the turn could not make the change), while
   *  a press is in the box, or for words too short or too long to be a
   *  simple request. */
  useEffect(() => {
    const gen = ++doGenRef.current;
    const needle = open && !doing ? query.trim() : "";
    if (
      !needle ||
      needle.length < DO_MIN_CHARS ||
      needle.length > DO_MAX_CHARS ||
      doOffRef.current ||
      !besideAutoTools()
    ) {
      setDoFor(null);
      return;
    }
    let ctrl: AbortController | null = null;
    const timer = setTimeout(() => {
      ctrl = new AbortController();
      getAbortable<{ change?: unknown }>(`/chat/reads-as-change?q=${encodeURIComponent(needle)}`, {
        signal: ctrl.signal,
      })
        .then((d) => {
          if (gen !== doGenRef.current) return;
          setDoFor(d?.change === true ? needle : null);
        })
        .catch((err: unknown) => {
          const status = (err as { status?: number } | null)?.status;
          if (status === 404 || status === 405) doOffRef.current = true;
          if (gen !== doGenRef.current) return;
          setDoFor(null);
        });
    }, HISTORY_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      ctrl?.abort();
    };
  }, [open, query, doing]);

  const allItems = useMemo(
    () => [
      ...PAGE_ITEMS,
      ...DEEP_LINK_ITEMS,
      ...ACTION_ITEMS,
      // v1.325.0: read where we are when the palette OPENS (window.location,
      // not usePathname — the palette tests mock next/navigation with
      // useRouter alone, as HubTabs found in v1.318.0).
      ...(open && typeof window !== "undefined" && !isChatSurface(window.location.pathname)
        ? [aboutPageItem((href) => router.push(href))]
        : []),
      ...(open && typeof window !== "undefined" && !isChatSurface(window.location.pathname) && !isPopoutWindow()
        ? [chatBesideItem()]
        : []),
      ...themeItems(),
      ...settingItems,
      ...skillItems,
      ...threadItems,
      ...projectItems,
    ],
    // `open`: theme rows are re-read each time the palette opens (v1.317.0),
    // and so is "about this page" (the page may have changed since).
    [settingItems, skillItems, threadItems, projectItems, open, router],
  );

  /** id → row, so the pure scorer can hand back plain items and we can still
   *  recover the icon and the click handler. */
  const byId = useMemo(() => {
    const m = new Map<string, PaletteRow>();
    for (const item of allItems) m.set(item.id, item);
    return m;
  }, [allItems]);

  const q = query.trim();

  /** The flat, selectable list plus the headers that label its segments.
   *  Computed TOGETHER because a header is addressed by row index: worked out
   *  in a second memo, the index would be a copy of this one's arithmetic, and
   *  the day the lane order changes only one of the two would follow.
   *  Headers are decoration; the keyboard model never has to know about them. */
  const { rows, headers } = useMemo<{
    rows: PaletteRow[];
    headers: Record<number, string>;
  }>(() => {
    if (!q) {
      // EMPTY QUERY = the "what can I even do here" screen. The five actions
      // teach the verbs; the recent chats are the single most likely thing a
      // returning user came back for. No conversation lane here: there is no
      // query to search for, and a lane that appears with nothing in it is a
      // worse answer than no lane.
      const h: Record<number, string> = { 0: "Do something" };
      if (threadItems.length) h[ACTION_ITEMS.length] = "Recent chats";
      return { rows: [...ACTION_ITEMS, ...threadItems.slice(0, EMPTY_THREADS)], headers: h };
    }
    const scored = scorePalette(q, allItems, RESULT_LIMIT);
    const matched = scored
      .map((s) => byId.get(s.id))
      .filter((r): r is PaletteRow => Boolean(r));
    // The conversation lane sits BELOW everything the client could match by
    // name and ABOVE the ask row. Below, because a page or a thread TITLE the
    // user named outright is a more certain answer than a phrase buried in a
    // months-old message. Above, because the ask row is the end of the road.
    // A conversation already offered above by title is not offered twice.
    // v1.446.0: chats matched by title anywhere (past the newest 100) join the
    // name matches, each offered once.
    const seen = new Set(matched.map((r) => r.href).filter(Boolean));
    for (const r of titleItems) {
      if (r.href && !seen.has(r.href)) {
        matched.push(r);
        seen.add(r.href);
      }
    }
    const above = seen;
    // 48-c: a conversation row names its message (`&at=`); it is the same
    // conversation as a title match all the same.
    const lane = historyItems.filter((r) => !above.has(r.href) && !above.has(withoutAt(r.href)));
    // Files & memory sit below the conversations: a thing you can open beats a
    // phrase in a months-old message only when you named it outright, which the
    // title matches above already cover.
    const found = foundItems.filter((r) => !r.href || !above.has(r.href));
    const h: Record<number, string> = {};
    if (lane.length) h[matched.length] = HISTORY_HEADER;
    if (found.length) h[matched.length + lane.length] = FOUND_HEADER;
    // THE ROW THAT MAKES SEARCH NEVER A DEAD END. Appended for every non-empty
    // query, matches or not: "no results" is where a search tells you to go
    // away, and the one thing this app can always do with a sentence is answer
    // it. Always last so it never steals the top slot from a real destination.
    // 38-b: "Do it here" under the ask row, only while the daemon's yes is
    // about exactly these words.
    const tail = doFor !== null && doFor === q ? [askRow(q), doRow()] : [askRow(q)];
    return { rows: [...matched, ...lane, ...found, ...tail], headers: h };
  }, [q, allItems, byId, threadItems, historyItems, foundItems, titleItems, doFor]);

  // Clamp rather than trust: live results can arrive after the user has already
  // arrowed down, and an out-of-range index would silently Enter into nothing.
  // Belt to the braces of resetting `active` alongside every setQuery — this is
  // the guard for a shrink that no keystroke caused.
  const activeIdx = rows.length ? Math.min(active, rows.length - 1) : 0;

  function run(row: PaletteRow | undefined) {
    // rows is never empty by construction (see the `rows` memo), but Enter is
    // wired straight to an index — so the one thing that must never happen is
    // an exception out of a keystroke.
    if (!row) return;
    if (row.id === DO_ID) {
      // 38-b: the request is carried out IN the box: it stays open.
      setDoing({ id: Date.now(), text: q });
      setDoFor(null);
      return;
    }
    setOpen(false);
    // Clear HERE, not only on the next open. The open effect also resets, but
    // it runs a commit later: for one frame the reopened palette would render
    // last time's query, last time's result list, and the old highlight before
    // snapping to empty. Resetting at the moment we act means the palette is
    // already clean while it is invisible.
    setQuery("");
    setActive(0);
    if (row.run) {
      row.run();
      return;
    }
    // A file has no page to go to: it opens in the same preview the chat's
    // Files rail uses (C-08).
    if (row.previewPath) {
      setPreviewPath(row.previewPath);
      return;
    }
    // Search is how a lot of navigation actually happens here, so it counts
    // toward "most used" too — counting only the rail would rank the grid by
    // half the story (v1.151.0).
    if (row.href) {
      // 48-c: counted per conversation, not per message a search landed on.
      recordOpen(withoutAt(row.href));
      router.push(row.href);
      // Redesign S8: a hash-only move on /everything changes no route, so
      // the page is told which tab to show too.
      if (row.href === "/everything#status") {
        window.dispatchEvent(new CustomEvent(EVERYTHING_TAB_EVENT, { detail: "status" }));
      }
      // v1.406.0 (part 1): the same trap for the chat page's Code view
      // (`/chat?view=code` changes only the query when Chat is open).
      announceChatViewLink(row.href);
      // v1.445.0: the same trap for Settings: a "Default model" press while
      // Settings is open changed only the query, and nothing moved.
      announceSettingsLink(row.href);
      // v1.455.0: and for a Help guide link while Help is open (lib/helpLinks).
      announceHelpLink(row.href);
      // v1.477.1: and for a saved chat while Chat is open (lib/chatThreadLink).
      announceChatThreadLink(row.href);
    }
  }

  /** 38-b: "Continue in Chat" from a press: the day's chat on the chat page
   *  (the same doors a chat row uses while Chat is open). */
  function openChatFromDo(href: string) {
    setOpen(false);
    setDoing(null);
    router.push(href);
    announceChatThreadLink(href);
  }

  return (
    <>
      {doing && (
        // Mounted while a press is in the box, open or closed: closing the box
        // only takes its slot away, the turn goes on.
        <PaletteDoIt
          key={doing.id}
          text={doing.text}
          slot={open ? doSlot : null}
          onBusy={onDoBusy}
          onAsking={onDoAsking}
          onOpenChat={openChatFromDo}
        />
      )}
      {previewPath && (
        <div
          data-testid="palette-preview"
          className="fixed inset-y-0 right-0 z-50 flex w-[min(560px,100%)] flex-col border-l border-white/10 bg-ink-950/95 shadow-card-hover backdrop-blur-xl"
        >
          <DocPreview path={previewPath} onClose={() => setPreviewPath(null)} />
        </div>
      )}
      <AnimatePresence>
        {open && (
        <m.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.15 }}
          className="fixed inset-0 z-50 flex items-start justify-center bg-black/60 px-4 pt-[14vh] backdrop-blur-sm"
          onClick={() => setOpen(false)}
        >
          <m.div
            role="dialog"
            aria-modal="true"
            aria-label="Search Iron Jarvis"
            // Never part of the page a turn reads (lib/pageContext skips it).
            data-no-page-context=""
            initial={{ opacity: 0, y: -10, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -10, scale: 0.98 }}
            transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
            className="w-full max-w-xl overflow-hidden rounded-2xl border border-white/10 bg-ink-850/95 shadow-card-hover backdrop-blur-xl"
            onClick={(e) => e.stopPropagation()}
            onKeyDown={(e) => {
              // Trap Tab within the dialog (the input is the only tab-stop; results
              // are arrow-key navigated) so focus can't slip behind the overlay.
              if (e.key === "Tab") {
                if (doing) {
                  // 38-b: a card in the box has buttons: Tab goes round the
                  // box's own controls, never behind the overlay.
                  const all = Array.from(
                    e.currentTarget.querySelectorAll<HTMLElement>(
                      'button:not([disabled]), a[href], input, textarea, [tabindex]:not([tabindex="-1"])',
                    ),
                  );
                  if (all.length) {
                    const at = all.indexOf(document.activeElement as HTMLElement);
                    const next = e.shiftKey ? (at <= 0 ? all.length - 1 : at - 1) : at === all.length - 1 ? 0 : at + 1;
                    e.preventDefault();
                    all[next]?.focus();
                    return;
                  }
                }
                e.preventDefault();
                inputRef.current?.focus();
              }
            }}
          >
            <div className="flex items-center gap-3 border-b hairline px-4 py-3">
              <Search size={16} aria-hidden="true" className="text-accent-soft/80" />
              <input
                ref={inputRef}
                value={doing ? doing.text : query}
                readOnly={!!doing && doBusy}
                onChange={(e) => {
                  // 38-b: typing again after a press goes back to searching
                  // (never while it works: the field is read-only then).
                  if (doing) {
                    if (doBusy) return;
                    setDoing(null);
                  }
                  // Reset the highlight IN THE SAME EVENT as the query, not in
                  // an effect keyed on it. A `useEffect(() => setActive(0),
                  // [query])` lands one commit LATE, so every keystroke that
                  // shortened the list first painted a frame whose
                  // aria-activedescendant named a row from the OLD list — a
                  // screen reader can be told about a row that is already gone.
                  // Batched together, no such frame exists.
                  setQuery(e.target.value);
                  setActive(0);
                }}
                role="combobox"
                aria-expanded
                aria-controls="ij-palette-list"
                aria-autocomplete="list"
                aria-label="Search pages, skills, chats and projects"
                aria-activedescendant={!doing && rows.length ? `ij-palette-row-${activeIdx}` : undefined}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                  if (doing) {
                    // The press is in the box: no row to move to or run.
                    if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter") e.preventDefault();
                    return;
                  }
                  // FLAT keyboard model: one index across every kind of row,
                  // including the ask row. Section headers are skipped by
                  // construction (they aren't rows), so Down never lands on a
                  // thing that can't be chosen.
                  if (e.key === "ArrowDown") {
                    e.preventDefault();
                    setActive(Math.min(activeIdx + 1, rows.length - 1));
                  } else if (e.key === "ArrowUp") {
                    e.preventDefault();
                    setActive(Math.max(activeIdx - 1, 0));
                  } else if (e.key === "Enter") {
                    e.preventDefault();
                    run(rows[activeIdx]);
                  }
                }}
                placeholder="Search anything — pages, skills, chats, or just ask…"
                className="flex-1 rounded-md bg-transparent text-sm text-zinc-100 placeholder:text-zinc-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
              />
              <kbd className="rounded border border-white/10 bg-white/[0.04] px-1.5 py-0.5 text-[10px] font-medium text-zinc-500">
                esc
              </kbd>
            </div>
            {doing ? (
              // 38-b: where the press draws itself (components/PaletteDoIt).
              <div ref={setDoSlot} id="ij-palette-do" data-testid="palette-do-slot" />
            ) : (
            <div
              id="ij-palette-list"
              role="listbox"
              aria-label="Results"
              className="max-h-[min(32rem,60vh)] overflow-y-auto p-2"
            >
              {rows.map((row, i) => {
                const Icon = row.icon;
                const on = i === activeIdx;
                const isAsk = row.id === ASK_ID;
                const isDo = row.id === DO_ID;
                return (
                  // role="presentation" keeps the wrapper out of the a11y tree
                  // so the listbox still sees options as its direct children.
                  <div key={row.id} role="presentation">
                    {headers[i] && (
                      <div className="px-3 pb-1 pt-2 text-[10px] font-semibold uppercase tracking-wider text-zinc-600">
                        {headers[i]}
                      </div>
                    )}
                    <button
                      id={`ij-palette-row-${i}`}
                      role="option"
                      aria-selected={on}
                      data-href={row.href}
                      type="button"
                      onMouseEnter={() => setActive(i)}
                      onClick={() => run(row)}
                      className={`flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm transition-colors ${
                        // The ask row is visually a footer, not a result: a
                        // hairline above it says "past here, we stop matching
                        // and start answering".
                        isAsk ? "mt-1 border-t border-white/10 pt-3" : ""
                      } ${
                        on ? "bg-accent/[0.1] text-accent-soft" : "text-zinc-300 hover:bg-white/[0.04]"
                      }`}
                    >
                      <Icon size={16} aria-hidden="true" className={on ? "text-accent" : "text-zinc-500"} />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-2">
                          <span className="truncate font-medium">{row.label}</span>
                          {row.id.startsWith("setting-chat:") && (
                            <span className="shrink-0 rounded-full border border-white/10 bg-white/[0.04] px-1.5 py-px text-[10px] font-normal text-zinc-400">
                              In chat
                            </span>
                          )}
                        </span>
                        {row.parts?.length ? (
                          // The matching line, as TEXT NODES. The markers the
                          // index puts around matched terms became structure at
                          // parse time (splitSnippet) precisely so that months-old
                          // user and model text is never handed to an HTML sink.
                          <span className="block truncate text-[11px] text-zinc-500">
                            {row.parts.map((part, p) =>
                              part.hit ? (
                                <mark
                                  key={p}
                                  className="rounded bg-accent/20 px-0.5 text-accent-soft"
                                >
                                  {part.text}
                                </mark>
                              ) : (
                                <span key={p}>{part.text}</span>
                              ),
                            )}
                          </span>
                        ) : row.blurb ? (
                          <span className="block truncate text-[11px] text-zinc-500">{row.blurb}</span>
                        ) : null}
                      </span>
                      {row.when && (
                        <span className="shrink-0 text-[10px] text-zinc-600">{row.when}</span>
                      )}
                      {!isAsk && !isDo && (
                        <span className="shrink-0 text-[10px] uppercase tracking-wide text-zinc-600">
                          {row.badge ?? KIND_LABEL[row.kind]}
                        </span>
                      )}
                      {on && <CornerDownLeft size={13} aria-hidden="true" className="text-accent-soft/70" />}
                    </button>
                  </div>
                );
              })}
            </div>
            )}
            {!doing && historyDown ? (
              <p
                data-testid="palette-meaning-down"
                className="border-t border-white/[0.06] px-4 py-2 text-[11px] text-zinc-500"
              >
                {historyDown}
              </p>
            ) : null}
          </m.div>
        </m.div>
        )}
      </AnimatePresence>
    </>
  );
}

/** Stable id for the ask row so the renderer can spot it without string-matching
 *  the user's own query back out of the label. */
const ASK_ID = "ask:iron-jarvis";

/** The always-last fallback row. Kind "action" because that is what it is —
 *  pressing Enter starts a conversation, it doesn't navigate to a listing. */
function askRow(query: string): PaletteRow {
  return {
    id: ASK_ID,
    kind: "action",
    label: `Ask Iron Jarvis: “${query}”`,
    blurb: "Open a chat with this as your first message.",
    href: `/chat?ask=${encodeURIComponent(query)}`,
    icon: Bot,
  };
}

/** Next leaps 38-b: the "Do it here" row's stable id. */
const DO_ID = "do:iron-jarvis";

/** "Do it here", right under the ask row, only when the daemon said the
 *  words read as a change. Pressing it keeps the box open and carries the
 *  request out there (components/PaletteDoIt). */
function doRow(): PaletteRow {
  return {
    id: DO_ID,
    kind: "action",
    label: DO_IT_HERE_WORDS,
    blurb: DO_IT_HERE_BLURB,
    icon: Wand2,
  };
}

/** "Jul 27" / "Jul 27, 2025" — enough to recognise a conversation, short enough
 *  to sit on one line. An unparseable date degrades to nothing rather than to
 *  the string "Invalid Date".
 *
 *  normalizeIso for the same reason historyWhen needs it: SQLite hands the
 *  daemon back NAIVE datetimes, so `updated_at` arrives without a zone and a
 *  browser reads it as local time — hours out, and near midnight a whole day
 *  out. That was already wrong on its own; with the conversation lane below
 *  dating the same thread correctly, one box would print two different days
 *  for one conversation. */
function threadWhen(iso: string | undefined): string | undefined {
  if (!iso) return undefined;
  const d = new Date(normalizeIso(iso));
  if (Number.isNaN(d.getTime())) return undefined;
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    ...(sameYear ? {} : { year: "numeric" }),
  });
}
