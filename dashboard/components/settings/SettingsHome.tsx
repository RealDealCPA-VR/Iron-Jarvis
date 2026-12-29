"use client";

/**
 * SETTINGS, IN SEVEN GROUPS, FROM THE ONE SCHEMA (calm UI redesign S10,
 * AUDIT §4.4, brief non-negotiable 3).
 *
 * Every row is drawn from `GET /settings/schema` — the same declaration the
 * chat's settings tools are generated from — and saved through the same
 * writer (`PUT /settings/values`: validated all-or-nothing, one ledger row,
 * Undo). So a setting is changeable here exactly when it is changeable in
 * chat, and a change made in either place shows in "Changed here or in chat".
 *
 * The groups also hold the pages that were their own routes before (AUDIT
 * Q4/Q8): Connections, the Directory, Notifications, Browser and Secrets under
 * Connections; You and Train under Memory & you; Tools and standing grants
 * under Permissions & ledger; Updates and maintenance under System. Each is the
 * page itself, embedded (its old address redirects here), mounted only when
 * its section is open.
 *
 * A daemon with no schema (older than the dashboard) gets the previous form.
 *
 * v1.352.0 (G27): Permissions & ledger opens with "What Jarvis can reach"
 * (components/settings/AccessSummary.tsx) — read-only, drawn from the SAVED
 * values this page already read plus a few existing reads; its "Manage" /
 * "Review" presses open the group and section where each thing is set.
 */

import dynamic from "next/dynamic";
import Link from "next/link";
import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState, type ComponentType } from "react";
import { ArrowRight, ChevronDown, ChevronLeft, ChevronRight, Palette, RotateCcw, Search } from "lucide-react";
import { get, post, put } from "@/lib/api";
import { useDaemon } from "@/lib/daemon";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { getDeviceId } from "@/lib/device";
import { mergeFresh, useRecordChanged } from "@/lib/recordChanged";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { Card, ErrorNote, LoaderInline, OfflineHint, SuccessNote } from "@/components/ui";
import { EmbeddedPage } from "@/components/EmbeddedPage";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { SettingRow, type SchemaSetting } from "@/components/settings/SettingRow";
import { ModelRoutingCard, MODEL_ROUTING_KEYS } from "@/components/settings/ModelRoutingCard";
import { parseCompaction } from "@/components/settings/StructuredRoutingEditors";
import { SealedRoomLine } from "@/components/settings/SealedRoomLine";
import { VoiceSectionLines } from "@/components/settings/WakeWordLine";
import { TalkKeyLine } from "@/components/settings/TalkKeyLine";
import { settingsRowLabel } from "@/lib/settingsRows";
import { SETTINGS_HASH, SETTINGS_OPEN_EVENT, type SettingsTarget } from "@/lib/settingsOpen";
import { LOCATION_CHANGE_EVENT } from "@/lib/relocated";

const ThemeMaker = dynamic(
  () => import("@/components/ThemeMaker").then((m) => ({ default: m.ThemeMaker })),
  { ssr: false },
);
const LedgerPanel = dynamic(
  () => import("@/components/settings/LedgerPanel").then((m) => ({ default: m.LedgerPanel })),
  { ssr: false },
);
const AccessSummary = dynamic(
  () => import("@/components/settings/AccessSummary").then((m) => ({ default: m.AccessSummary })),
  { ssr: false },
);
const ConnectionsHome = dynamic(
  () => import("@/components/settings/ConnectionsHome").then((m) => ({ default: m.ConnectionsHome })),
  { ssr: false },
);

const page = (load: () => Promise<{ default: ComponentType }>) => dynamic(load, { ssr: false, loading: () => <LoaderInline /> });
const named = <K extends string>(load: () => Promise<Record<K, ComponentType>>, key: K) =>
  dynamic(() => load().then((m) => ({ default: m[key] })), { ssr: false, loading: () => <LoaderInline /> });

interface Group {
  id: string;
  label: string;
  description: string;
}
interface Sub {
  id: string;
  label: string;
  blurb: string;
  Comp: ComponentType;
  /** v1.354.0 (G67): the row's earlier name, still found by Settings search. */
  formerly?: string;
  /** v1.406.0: drawn only when the schema declares this setting (an older
   *  daemon that lacks it has nothing behind the row). */
  requiresKey?: string;
}

/** A row as declared below: a row that holds a relocated page has NO label
 *  of its own — it is named like that page (`settingsRowLabel`). */
type SubDef = Omit<Sub, "label"> & { label?: string };

/** The pages and panels each group holds, beside its settings rows. */
const SUB_DEFS: Record<string, SubDef[]> = {
  models: [
    {
      id: "models-local",
      label: "What your local models can do",
      blurb: "Each local model's measured skills, and which tasks it is trusted with.",
      Comp: named(() => import("@/components/settings/LocalCapabilitiesCard"), "LocalCapabilitiesCard"),
    },
    {
      // v1.394.0 (the long-jobs plan's Phase 5): the user's model team —
      // the agents a coding session or an objective can hand work to, each
      // on its own model; "Make a starter team" lives here.
      id: "models-team",
      label: "Model team",
      blurb: "The agents that take pieces of work, each on its own model, and how much of each plan they have used.",
      Comp: named(() => import("@/components/settings/ModelTeam"), "ModelTeam"),
    },
    {
      // The intelligence plan, 5b: a second model account double-checks
      // finished work (its one control on this page, CONTROLLED_IN_SECTION
      // below): how it stands, and the yes that names the model and account.
      id: "models-double-check",
      label: "Second model double-check",
      blurb: "With more than one model account: one small request per finished task to the model you said yes to.",
      Comp: named(() => import("@/components/chat/DoubleCheck"), "DoubleCheckRow"),
      requiresKey: "double_check",
    },
  ],
  connections: [
    {
      id: "connections-accounts",
      formerly: "Accounts & keys",
      // Wave D item 33: plain words, never the engine room's ("providers",
      // "endpoints", the account manager's program name).
      blurb: "Your model plans and sign-ins, API keys, your own model servers, and several accounts.",
      Comp: page(() => import("@/components/settings/pages/ConnectionsPage")),
    },
    {
      id: "connections-apps",
      formerly: "Apps & tools",
      blurb: "Connect Notion, GitHub, Slack and other apps.",
      Comp: page(() => import("@/components/settings/pages/DirectoryPage")),
    },
    {
      id: "connections-notifications",
      blurb: "Where Iron Jarvis messages you: Telegram, Slack, Discord and email.",
      Comp: page(() => import("@/components/settings/pages/NotificationsPage")),
    },
    {
      id: "connections-browser",
      // v1.353.0 (G71): what exists — no desktop control is offered.
      blurb: "Your browser add-on and the agent browser.",
      Comp: page(() => import("@/components/settings/pages/BrowserPage")),
    },
    {
      // v1.497.0 (vision plan leap 7): pair this computer with another one
      // running Iron Jarvis. It is also the control for `lan_access` (below).
      id: "connections-computers",
      label: "Your other computers",
      blurb: "Pair this computer with another one running Iron Jarvis, so each can hand the other tasks.",
      Comp: named(() => import("@/components/settings/OtherComputers"), "OtherComputers"),
      requiresKey: "lan_access",
    },
    {
      // Next leaps 11-a: a paired phone opens the real app through Tailscale.
      // It is also the control for `phone_access` (below).
      id: "connections-phone",
      label: "Your phone",
      blurb: "Open Iron Jarvis on your phone through Tailscale: add your phone, see when it was used, switch it off.",
      Comp: named(() => import("@/components/settings/YourPhone"), "YourPhone"),
      requiresKey: "phone_access",
    },
    {
      id: "connections-secrets",
      formerly: "Keys & secrets",
      blurb: "The encrypted vault: values are write-only, never shown back.",
      Comp: page(() => import("@/components/settings/pages/SecretsPage")),
    },
  ],
  memory: [
    {
      id: "memory-profile",
      formerly: "Your profile",
      blurb: "Who you are and how you want answers written.",
      Comp: page(() => import("@/components/settings/pages/YouPage")),
    },
    {
      id: "memory-train",
      formerly: "Train on your files",
      blurb: "Your writing, notes, wiki and past conversations, in one place.",
      Comp: page(() => import("@/components/settings/pages/TrainPage")),
    },
    {
      // v1.406.0: which memory base is the main one, and how Jarvis searches
      // and saves to it. Shown only by a daemon whose schema knows the
      // setting (an older one has no /brain to read).
      id: "memory-brain-profile",
      // v1.408.0: renamed from "Brain profile". Settings search still finds it
      // by those words through the schema key (brain_profile, CONTROLLED_IN_SECTION).
      label: "Memory profile",
      blurb: "Your main memory base, and how Jarvis searches it and saves new knowledge to it.",
      Comp: named(() => import("@/components/settings/BrainProfiles"), "BrainProfiles"),
      requiresKey: "brain_profile",
    },
    {
      // Next leaps 16-a: the plain row for search by meaning (its one control
      // on this page, CONTROLLED_IN_SECTION below): how it stands, and the
      // search models found on this PC or your network with what each costs.
      id: "memory-meaning",
      label: "Search by meaning",
      blurb: "Find notes, files and memories by what they are about, with a search model on this PC or your network.",
      Comp: named(() => import("@/components/memory/MeaningSearch"), "MeaningSearchRow"),
      requiresKey: "meaning_search",
    },
  ],
  permissions: [
    {
      id: "permissions-tools",
      formerly: "Tools & permissions",
      blurb: "What each tool may do without asking, extensions and your own tools.",
      Comp: page(() => import("@/components/settings/pages/ToolsPage")),
    },
    {
      id: "permissions-grants",
      label: "Standing grants",
      blurb: "Approvals you gave that stay in place. You can revoke any of them.",
      Comp: named(() => import("@/components/StandingGrants"), "StandingGrants"),
    },
    {
      // Next leaps 35-a: the programs whose windows Jarvis may read (asked
      // once per program), and the list it never touches.
      id: "permissions-programs",
      label: "Programs",
      blurb: "Which programs' windows Jarvis may read, and the ones it never touches.",
      Comp: named(() => import("@/components/settings/DesktopPrograms"), "DesktopPrograms"),
    },
  ],
  system: [
    {
      id: "system-updates",
      blurb: "What version you are on, Stable or Fresh updates, and the restart-to-install switch.",
      Comp: page(() => import("@/components/settings/pages/UpdatesPage")),
    },
    {
      id: "system-maintenance",
      label: "Maintenance",
      blurb: "Back up now, restore, and restart Iron Jarvis.",
      Comp: named(() => import("@/components/settings/MaintenanceCard"), "MaintenanceCard"),
    },
    {
      id: "system-token",
      label: "Access token",
      blurb: "The key a browser outside the app uses to reach Iron Jarvis.",
      Comp: named(() => import("@/components/settings/DaemonTokenCard"), "DaemonTokenCard"),
    },
  ],
};

/** v1.354.0 (G67): every row named. A row whose page had its own address
 *  takes that page's name — the Everything entry, this row and the page's
 *  heading say ONE word (Directory, not "Apps & tools"); the other rows keep
 *  their own words. */
const SUBSECTIONS: Record<string, Sub[]> = Object.fromEntries(
  Object.entries(SUB_DEFS).map(([group, subs]) => [
    group,
    subs.map((sub) => ({ ...sub, label: settingsRowLabel(sub.id, sub.label ?? sub.id) })),
  ]),
);

/** 29-a: a line drawn under a folded section's heading, beside its rows —
 *  the sealed room's state sits in the existing Night shift section (the
 *  master plan's calm note). Drawn only while that fold is open. */
export const SECTION_LINES: Record<string, ComponentType> = {
  "Night shift": SealedRoomLine,
  // Next leaps 37-a: the natural voice's download, sample and Remove sit in
  // the existing Voice section, beside its two rows. 37-c: then what "Hey
  // Jarvis" really does (listening and its processor share, or paused, why).
  Voice: VoiceSectionLines,
  // Next leaps 37-b: the talk key as the desktop app really holds it (on,
  // taken by another program, off), beside its row in Desktop app.
  "Desktop app": TalkKeyLine,
};

/** The Appearance group's own Theme card (not a folded section). */
const APPEARANCE_SECTION = "appearance";

/** 43-c (second review): a section a link opens is looked for every
 *  SCROLL_RETRY_MS, at most SCROLL_TRIES times (5 s), and brought into view
 *  once it is there. */
export const SCROLL_RETRY_MS = 50;
export const SCROLL_TRIES = 100;

/** v1.405.0 review: settings whose ONE control on this page lives in one of
 *  its sections (the schema row still serves chat and the config tools). A
 *  second, plain control beside it would disagree with it until a reload. A
 *  search for its words, or `?focus=<key>`, opens that section instead. */
export const CONTROLLED_IN_SECTION: Record<string, string> = {
  update_channel: "system-updates",
  brain_profile: "memory-brain-profile",
  // v1.433.0 (D1): the Appearance card's theme switcher IS this row (it
  // saves it, lib/deviceSettings) — a plain field beside it disagreed with it.
  "device.theme": APPEARANCE_SECTION,
  // v1.442.0 (Wave 7 group C): "Your own theme colours" is the theme
  // maker's picks; the maker on the Appearance card is its control (picking
  // or editing the chat theme there saves the row, lib/deviceSettings).
  "device.theme_colors": APPEARANCE_SECTION,
  // Wave C (item 29): settings that had TWO controls on this page — a plain
  // row here and the better control in a section — and the two disagreed
  // until a reload. The section's control is the one: the Your browser card
  // (its access level, with the add-on's state beside it) and the Maintenance
  // card's backup copy folder (with the copy's own status line; its media
  // switch rides the same card). NOT the two endpoint addresses
  // (custom_base_url, ollama_base_url): the Connections page's endpoint rows
  // can Test, fetch models, take a key and REMOVE a seeded slot, and the
  // Ollama press writes one fixed local address, but nothing there lets the
  // user TYPE an address — the fleet registry keeps a seeded slot's address
  // config-driven (v1.365.3) — so the plain row is their only editor and
  // stays (the Wave C review found the first cut had hidden it).
  browser_access: "connections-browser",
  // v1.454.0: the browsing preferences' card sits on the same section.
  browsing_preferences: "connections-browser",
  // Next leaps 07-a: the Jarvis browser card's own choice is this row.
  jarvis_browser_access: "connections-browser",
  backup_mirror_dir: "system-maintenance",
  backup_mirror_media: "system-maintenance",
  // Wave D item 32: the Several accounts card on Connections has a Group
  // picker per account (components/connections/IronProxyCard); the raw JSON
  // of account ids beside it was a second control nobody could read.
  account_groups: "connections-accounts",
  // v1.497.0: "Let other computers on my network reach this Iron Jarvis" is
  // turned on and off by the Your other computers card, which restarts Iron
  // Jarvis to apply it (a plain switch here would save it and apply nothing).
  lan_access: "connections-computers",
  // Next leaps 11-a: "Let a paired phone reach this PC" is the Your phone
  // card's own switch (the door opens and closes at once, beside its phones).
  phone_access: "connections-phone",
  // 17-a: the night review's bell switch is a Notifications row, drawn on the
  // Notifications card (settings/BellNotices), never as a second
  // "Notifications" heading beside that card.
  night_review_notice: "connections-notifications",
  // 17-b: and its phone message, on the same card's "On your phone".
  night_review_phone: "connections-notifications",
  // Remote: asks for your OK to your phone, on the same card (the composer's
  // Remote chip changes the same setting).
  remote_asks: "connections-notifications",
  // 36-c: Quick Ask's notice and taskbar flash, on the card's "On this PC".
  quick_ask_notice: "connections-notifications",
  // v1.807.0: walk-away phone summaries + quiet hours, drawn on BellNotices.
  walkaway_notices: "connections-notifications",
  walkaway_local_ping: "connections-notifications",
  quiet_hours_enabled: "connections-notifications",
  quiet_hours_start: "connections-notifications",
  quiet_hours_end: "connections-notifications",
  // Next leaps 16-a: search by meaning's value is a search model, chosen
  // with its measured cost on its own section (never a text box).
  meaning_search: "memory-meaning",
  // 5b: the second model's double-check holds a model and an account, said
  // and chosen on its own section (never a text box).
  double_check: "models-double-check",
  // Phase 4A: deduplicate settings whose dedicated rich control lives in an
  // embedded section on this page (Profile -> YouPage, Iron-Proxy ->
  // ConnectionsPage, Agent browser -> BrowserPage, MCP auto-approve -> ToolsPage).
  "profile.about": "memory-profile",
  "profile.tone": "memory-profile",
  "profile.writing_style": "memory-profile",
  "profile.formatting": "memory-profile",
  "profile.formatting_rules": "memory-profile",
  "profile.language": "memory-profile",
  "profile.enforce_language": "memory-profile",
  "profile.reading_level": "memory-profile",
  "profile.response_length": "memory-profile",
  "profile.accessibility": "memory-profile",
  "profile.enabled": "memory-profile",
  "profile.voice_card": "memory-profile",
  "profile.voice_source": "memory-profile",
  "profile.office_style": "memory-profile",
  iron_proxy_enabled: "connections-accounts",
  mcp_auto_approve: "permissions-tools",
  agent_browser_enabled: "connections-browser",
};

/**
 * Wave D item 32 (ease review 15, lanes I12/J5): a row the schema marks
 * `advanced`, or one edited as a JSON box, is FOLDED under a closed "More
 * options (N)" at the end of its group. Search and a direct link
 * (`?focus=<key>`, `#settings-<key>`, lib/settingsOpen) still reach it: the
 * link opens the fold, a search shows the row flat.
 */
export function foldedRow(def: Pick<SchemaSetting, "advanced" | "type">): boolean {
  return !!def.advanced || def.type === "dict";
}

/** The words on the fold: how many rows it hides, and (review) how many of
 *  them hold a value other than a fresh install's or an unsaved edit — a
 *  closed fold must never hide that an expert setting was changed. */
export function moreOptionsLabel(count: number, changed = 0): string {
  return changed > 0 ? `More options (${count}, ${changed} changed)` : `More options (${count})`;
}

/** A stable reading of a value for comparison with the schema's default:
 *  object keys sorted, and "", null and undefined all read as "not set". */
function stableValue(v: unknown): string {
  if (v === undefined || v === null || v === "") return "null";
  const norm = (x: unknown): unknown => {
    if (Array.isArray(x)) return x.map(norm);
    if (x && typeof x === "object") {
      return Object.fromEntries(Object.keys(x as Record<string, unknown>).sort().map((k) => [k, norm((x as Record<string, unknown>)[k])]));
    }
    return x;
  };
  return JSON.stringify(norm(v));
}

/** Review: a folded row whose SAVED value is not the default the schema
 *  states (`default` absent = not known: never reported). */
export function changedFromDefault(def: Pick<SchemaSetting, "default">, saved: unknown): boolean {
  if (!def || !("default" in def)) return false;
  return stableValue(saved) !== stableValue(def.default);
}

function readSection(): { section: string; focus: string } {
  try {
    const p = new URLSearchParams(window.location.search);
    let section = p.get("section") || "";
    if (!section && window.location.hash === "#appearance") section = "appearance";
    // v1.455.0 (Wave H item 35): `/connections?tab=<tab>` (the landing's
    // address, lib/connectionsHome) opens the Connections GROUP — the
    // landing at its top — never the accounts section the alias names.
    if (section.startsWith("connections") && /^(discover|connected|import)$/.test(p.get("tab") || "")) {
      section = "connections";
    }
    let focus = p.get("focus") || "";
    // Wave D item 32: `#settings-<key>` names a row too (lib/settingsOpen
    // reads the same form).
    if (!focus && window.location.hash.startsWith(SETTINGS_HASH)) {
      try {
        focus = decodeURIComponent(window.location.hash.slice(SETTINGS_HASH.length));
      } catch {
        focus = window.location.hash.slice(SETTINGS_HASH.length);
      }
    }
    return { section, focus };
  } catch {
    return { section: "", focus: "" };
  }
}

function matches(def: SchemaSetting, q: string): boolean {
  const hay = [def.key, def.label, def.help ?? "", ...(def.aliases ?? [])].join(" ").toLowerCase();
  return q
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((w) => hay.includes(w));
}

const normalizeForCompare = (key: string, v: unknown): unknown => {
  if (key === "context_compaction") {
    return parseCompaction(v);
  }
  return v;
};

const same = (a: unknown, b: unknown, key = "") =>
  stableValue(normalizeForCompare(key, a)) === stableValue(normalizeForCompare(key, b));

export function SettingsHome() {
  const { online, checking, health, refresh } = useDaemon();
  const epoch = useDaemonEpoch();
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [defs, setDefs] = useState<SchemaSetting[]>([]);
  const [loadError, setLoadError] = useState("");
  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const refreshSeqRef = useRef(0);
  const savingRef = useRef(false);
  const undoBusyRef = useRef(false);
  const groupsRef = useRef<Group[] | null>(null);
  groupsRef.current = groups;
  const loadErrorRef = useRef("");
  loadErrorRef.current = loadError;
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadSeqRef.current += 1;
      refreshSeqRef.current += 1;
      savingRef.current = false;
      undoBusyRef.current = false;
    };
  }, []);
  const [original, setOriginal] = useState<Record<string, unknown>>({});
  const [form, setForm] = useState<Record<string, unknown>>({});
  // Next leaps 38-a: a setting changed from Chat beside (or any chat) shows
  // at once; a value the user is still editing here is left as they left it.
  const formRef = useRef(form);
  formRef.current = form;
  const originalRef = useRef(original);
  originalRef.current = original;
  const refreshValues = useCallback(async () => {
    const seq = ++refreshSeqRef.current;
    try {
      const v = await get<{ values?: Record<string, unknown> }>(
        `/settings/values?device_id=${encodeURIComponent(deviceId.current || getDeviceId())}`,
      );
      if (!mountedRef.current || seq !== refreshSeqRef.current) return;
      const fresh = v.values ?? {};
      setForm(mergeFresh(formRef.current, originalRef.current, fresh));
      setOriginal(fresh);
    } catch {
      /* keep current form on transient read error */
    }
    if (mountedRef.current && seq === refreshSeqRef.current) {
      setLedgerKey((k) => k + 1);
    }
  }, []);

  useRecordChanged("setting", () => {
    void refreshValues();
  });
  const [active, setActive] = useState("models");
  const [openSub, setOpenSub] = useState<string>("");
  const [focusKey, setFocusKey] = useState("");
  // v1.445.0: bumped on every request to focus a setting, so asking for the
  // SAME setting twice (Ctrl K twice) still brings it back into view.
  const [focusN, setFocusN] = useState(0);
  const [query, setQuery] = useState("");
  const deferredQuery = useDeferredValue(query);
  const [saving, setSaving] = useState(false);
  const [undoing, setUndoing] = useState(false);
  const [saved, setSaved] = useState<{ action_id: string; count: number } | null>(null);
  const [error, setError] = useState("");
  const [ledgerKey, setLedgerKey] = useState(0);
  // AUDIT §8 (390 px): on a phone the groups are a drill-down list — the list
  // first, a group's page after a press, "All settings" back.
  const [phoneList, setPhoneList] = useState(true);
  // Wave D item 32: which groups have their "More options" fold open. Closed
  // by default; a direct link to a folded row opens its group's fold.
  const [moreOpen, setMoreOpen] = useState<Record<string, boolean>>({});
  const deviceId = useRef("");
  // A section brought into view a moment after it opens. The waiting scroll
  // is dropped when the page goes away: run after that, it reached a page
  // with no document (the Linux release's dashboard gate, v1.546.0).
  const scrolls = useRef(new Set<number>());
  // 43-c (second review): a section shows only once the settings are read
  // (and its page loads lazily), so a link from another page ("Pair it")
  // found nothing to scroll to 50 ms in. It is looked for again every
  // SCROLL_RETRY_MS until it is there, at most SCROLL_TRIES times.
  const scrollSoon = useCallback((id: string) => {
    let tries = 0;
    const look = () => {
      const t = window.setTimeout(() => {
        scrolls.current.delete(t);
        const el = document.getElementById(id);
        if (el) el.scrollIntoView?.({ block: "start" });
        else if (++tries < SCROLL_TRIES) look();
      }, SCROLL_RETRY_MS);
      scrolls.current.add(t);
    };
    look();
  }, []);
  useEffect(() => {
    const waiting = scrolls.current;
    return () => {
      waiting.forEach((t) => window.clearTimeout(t));
      waiting.clear();
    };
  }, []);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    deviceId.current = getDeviceId();
    setLoadError("");
    try {
      const [schema, values] = await Promise.all([
        get<{ groups?: Group[]; settings?: SchemaSetting[] }>("/settings/schema"),
        get<{ values?: Record<string, unknown> }>(
          `/settings/values?device_id=${encodeURIComponent(deviceId.current)}`,
        ),
      ]);
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      refreshSeqRef.current += 1;
      const list = (schema.settings ?? []).filter((d) => !d.pattern);
      setGroups(schema.groups ?? []);
      setDefs(list);
      setOriginal(values.values ?? {});
      setForm(values.values ?? {});
    } catch (e) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setLoadError((e as { message?: string })?.message || "Couldn't read the settings.");
    }
  }, []);

  // C7-D1: auto-recover when the daemon comes back or the bearer token changes
  // if Settings failed to load (or never loaded its groups).
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (groupsRef.current === null || loadErrorRef.current) {
      void load();
    }
  }, [epoch, load]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      if (groupsRef.current === null || loadErrorRef.current) {
        void load();
      }
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, [load]);

  useEffect(() => {
    void load();
    const { section, focus } = readSection();
    if (focus) setFocusKey(focus);
    if (focus || section) setPhoneList(false);
    if (section) {
      const group = section.split("-")[0];
      setActive(group);
      if (section.includes("-")) {
        setOpenSub(section);
        // 43-c (second review): opened from another page's link, the
        // section is brought into view too (it used to open out of sight).
        // Skip when an inner ?focus=<key> (e.g. focus=endpoints) is targeting
        // a specific card inside the section so scrollSoon doesn't race it.
        if (!focus) scrollSoon(section);
      }
    }
  }, [load, scrollSoon]);

  // v1.445.0: a LATER address change while Settings is open (Ctrl K, a link
  // from one section to another, Back/Forward) opens its section too. The
  // address used to be read only on mount, so those presses did nothing.
  useEffect(() => {
    let last = `${window.location.search}${window.location.hash}`;
    const open = (t: SettingsTarget | null) => {
      if (!t) return;
      if (t.focus) {
        // Review: a search left in the box would hide the row the link names.
        setQuery("");
        setFocusKey(t.focus);
        setFocusN((n) => n + 1);
      }
      setPhoneList(false);
      if (t.section) {
        setQuery("");
        setActive(t.section.split("-")[0]);
        if (t.section.includes("-")) {
          setOpenSub(t.section);
          if (!t.focus) scrollSoon(t.section);
        }
      }
    };
    const fromAddress = () => {
      const now = `${window.location.search}${window.location.hash}`;
      if (now === last) return;
      last = now;
      if (!window.location.pathname.startsWith("/settings")) return;
      const { section, focus } = readSection();
      open(section || focus ? { section, focus } : null);
    };
    const fromEvent = (e: Event) => open((e as CustomEvent<SettingsTarget>).detail ?? null);
    window.addEventListener(SETTINGS_OPEN_EVENT, fromEvent);
    window.addEventListener("popstate", fromAddress);
    const nav = (window as unknown as { navigation?: EventTarget }).navigation;
    nav?.addEventListener?.("currententrychange", fromAddress);
    return () => {
      window.removeEventListener(SETTINGS_OPEN_EVENT, fromEvent);
      window.removeEventListener("popstate", fromAddress);
      nav?.removeEventListener?.("currententrychange", fromAddress);
    };
  }, [scrollSoon]);

  // ?focus=<key>: open that setting's group and bring the row into view.
  useEffect(() => {
    if (!focusKey || defs.length === 0) return;
    const def = defs.find((d) => d.key === focusKey);
    if (!def) return;
    const sub = CONTROLLED_IN_SECTION[def.key];
    if (sub) {
      goTo(def.group, sub);
      return;
    }
    setActive(def.group);
    // Wave D item 32: a folded row's link opens its group's fold first.
    if (foldedRow(def)) setMoreOpen((m) => (m[def.group] ? m : { ...m, [def.group]: true }));
    const t = window.setTimeout(() => {
      document.getElementById(`setting-${def.key}`)?.scrollIntoView?.({ block: "center" });
    }, 50);
    return () => window.clearTimeout(t);
  }, [focusKey, focusN, defs]);

  // Only schema-managed settings rendered by this form (excluding keys whose
  // own control lives inside an auto-saving embedded section) count toward the
  // Save bar.
  const rowDefs = useMemo(
    () => defs.filter((d) => !(d.key in CONTROLLED_IN_SECTION)),
    [defs],
  );
  const managedKeys = useMemo(() => new Set(rowDefs.map((d) => d.key)), [rowDefs]);
  const changedKeys = useMemo(
    () => Object.keys(form).filter((k) => managedKeys.has(k) && !same(form[k], original[k], k)),
    [form, original, managedKeys],
  );
  const providerOptions = useMemo(() => {
    const rows = (health?.providers ?? []) as { provider?: string; available?: boolean }[];
    return ["auto", ...rows.filter((r) => r.available && r.provider).map((r) => String(r.provider)), "mock"];
  }, [health]);

  const syncHash = useCallback((hash: string) => {
    try {
      if (typeof window === "undefined" || !window.location.pathname.startsWith("/settings")) return;
      const next = hash ? `/settings#${encodeURIComponent(hash)}` : "/settings";
      if (`${window.location.pathname}${window.location.search}${window.location.hash}` !== next) {
        window.history.replaceState(window.history.state, "", next);
        window.dispatchEvent(new Event(LOCATION_CHANGE_EVENT));
      }
    } catch {
      /* no history (tests) */
    }
  }, []);

  // Open a group (and one of its sections) from inside the page — the
  // access summary's "Manage apps" / "Review" presses.
  const goTo = useCallback(
    (groupId: string, sub?: string) => {
      setQuery("");
      setActive(groupId);
      setPhoneList(false);
      syncHash(sub || groupId);
      if (!sub) return;
      setOpenSub(sub);
      scrollSoon(sub);
    },
    [scrollSoon, syncHash],
  );

  async function save() {
    if (savingRef.current || saving || changedKeys.length === 0) return;
    savingRef.current = true;
    refreshSeqRef.current += 1;
    setSaving(true);
    setError("");
    setSaved(null);
    const values = Object.fromEntries(changedKeys.map((k) => [k, form[k]]));
    const changeCount = changedKeys.length;
    try {
      const res = await put<{ updated?: string[]; action_id?: string }>("/settings/values", {
        values,
        device_id: deviceId.current,
      });
      refreshSeqRef.current += 1;
      if (!mountedRef.current) return;
      setOriginal((o) => ({ ...o, ...values }));
      setSaved({ action_id: res.action_id ?? "", count: (res.updated ?? []).length || changeCount });
      setLedgerKey((k) => k + 1);
      refresh();
    } catch (e) {
      if (mountedRef.current) setError((e as { message?: string })?.message || "Couldn't save.");
    } finally {
      savingRef.current = false;
      if (mountedRef.current) setSaving(false);
    }
  }

  async function undoSave() {
    const actionId = saved?.action_id;
    if (!actionId || undoBusyRef.current) return;
    undoBusyRef.current = true;
    refreshSeqRef.current += 1;
    setUndoing(true);
    setError("");
    try {
      await post(`/undo/${encodeURIComponent(actionId)}`, {});
      if (!mountedRef.current) return;
      setSaved(null);
      setLedgerKey((k) => k + 1);
      await load();
      if (!mountedRef.current) return;
      refresh();
    } catch (e) {
      if (mountedRef.current) setError((e as { message?: string })?.message || "Couldn't undo.");
    } finally {
      undoBusyRef.current = false;
      if (mountedRef.current) setUndoing(false);
    }
  }

  function selectGroup(groupId: string) {
    setActive(groupId);
    setQuery("");
    setPhoneList(false);
    syncHash(groupId);
  }

  function toggleSub(subId: string) {
    const next = openSub === subId ? "" : subId;
    setOpenSub(next);
    syncHash(next || active);
  }

  const q = deferredQuery.trim();
  // Wave D item 32: a group shows its everyday rows; the advanced and JSON
  // rows wait under "More options (N)". A search shows every match flat.
  const groupRows = rowDefs.filter((d) => d.group === active);
  const shown = q ? rowDefs.filter((d) => matches(d, q)) : groupRows.filter((d) => !foldedRow(d));
  const folded = q ? [] : groupRows.filter(foldedRow);
  const foldOpen = !!moreOpen[active];
  const foldedSections = Array.from(new Set(folded.map((d) => d.section)));
  // Review: what the closed fold holds that is not a fresh install's value,
  // or an edit not saved yet — said on the fold, so it is never out of sight.
  const foldChanged = folded.filter((d) => changedFromDefault(d, original[d.key]) || !same(form[d.key], original[d.key], d.key));
  const foldUnsaved = folded.filter((d) => !same(form[d.key], original[d.key], d.key));
  const viaControlled = q
    ? defs.filter((d) => d.key in CONTROLLED_IN_SECTION && matches(d, q)).map((d) => CONTROLLED_IN_SECTION[d.key])
    : [];
  // v1.433.0: a search that finds the theme row shows the Theme card itself.
  const themeCard = q ? viaControlled.includes(APPEARANCE_SECTION) : active === APPEARANCE_SECTION;
  const declared = (s: Sub) => !s.requiresKey || defs.some((d) => d.key === s.requiresKey);
  const subsShown = (
    q
      ? Object.values(SUBSECTIONS)
          .flat()
          .filter(
            (s) =>
              viaControlled.includes(s.id) ||
              [s.label, s.blurb, s.formerly ?? ""].join(" ").toLowerCase().includes(q.toLowerCase()),
          )
      : SUBSECTIONS[active] ?? []
  ).filter(declared);
  const sections = Array.from(new Set(shown.map((d) => (q ? groups?.find((g) => g.id === d.group)?.label ?? d.group : d.section))));
  const group = groups?.find((g) => g.id === active);

  // One row, wherever it is drawn (a group's list or its fold).
  const row = (d: SchemaSetting) => (
    <SettingRow
      key={d.key}
      def={d}
      value={form[d.key]}
      changed={!same(form[d.key], original[d.key], d.key)}
      highlight={d.key === focusKey}
      providerOptions={d.key === "default_provider" ? providerOptions : undefined}
      // v1.353.0 (G57): the default-model list follows the
      // provider chosen in THIS form, saved or not — never the
      // old provider's models paired with the new provider.
      modelProvider={d.key === "default_model" ? String(form.default_provider ?? "") || undefined : undefined}
      // v1.356.0 (G77): "after a restart" is a press that opens
      // Settings › System › Maintenance in place (never a
      // /settings?section= link — the v1.353.0 rule).
      onOpenMaintenance={() => goTo("system", "system-maintenance")}
      onChange={(v) => setForm((f) => ({ ...f, [d.key]: v }))}
    />
  );

  return (
    <PageShell>
      <Reveal>
        <PageHeader title="Settings" subtitle="Everything you can set, in seven groups. Each can also be changed by asking in chat." />
      </Reveal>
      {!checking && !online && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}
      {loadError && (
        <Reveal>
          <ErrorNote>
            <span className="flex flex-wrap items-center justify-between gap-2">
              <span>{loadError}</span>
              <button
                type="button"
                onClick={() => void load()}
                className="rounded-md border border-current/25 px-2.5 py-0.5 text-[12px] font-medium hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
              >
                Try again
              </button>
            </span>
          </ErrorNote>
        </Reveal>
      )}
      <Reveal>
        <div className="relative isolate max-w-md">
          <Search size={14} className="pointer-events-none absolute left-3 top-1/2 z-[1] -translate-y-1/2 text-zinc-500" aria-hidden />
          <label htmlFor="settings-search" className="sr-only">
            Search settings
          </label>
          <input
            id="settings-search"
            data-testid="settings-search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search settings…"
            className="field w-full pl-8"
          />
        </div>
      </Reveal>
      <div className="grid grid-cols-[minmax(0,1fr)] gap-6 md:grid-cols-[13rem_minmax(0,1fr)]">
        {/* The seven groups. A phone gets a select (no sideways scroll). */}
        <nav aria-label="Settings groups" className="md:sticky md:top-2 md:self-start">
          {phoneList && !q && (
            <ul className="divide-y divide-white/[0.05] rounded-2xl border border-white/[0.06] md:hidden" data-testid="settings-groups-phone">
              {(groups ?? []).map((g) => (
                <li key={g.id}>
                  <button
                    type="button"
                    onClick={() => selectGroup(g.id)}
                    className="flex w-full items-center gap-3 px-4 py-3 text-left"
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block text-body-lg text-zinc-100">{g.label}</span>
                      <span className="block text-meta text-zinc-500">{g.description}</span>
                    </span>
                    <ChevronRight size={15} className="shrink-0 text-zinc-500" aria-hidden />
                  </button>
                </li>
              ))}
            </ul>
          )}
          <ul className="hidden space-y-0.5 md:block" data-testid="settings-groups">
            {(groups ?? []).map((g) => (
              <li key={g.id}>
                <button
                  type="button"
                  aria-current={!q && g.id === active ? "page" : undefined}
                  onClick={() => selectGroup(g.id)}
                  className={`w-full rounded-lg px-3 py-2 text-left text-[13px] ${
                    !q && g.id === active ? "bg-accent/[0.08] text-accent-soft" : "text-zinc-300 hover:bg-white/[0.04]"
                  }`}
                >
                  {g.label}
                </button>
              </li>
            ))}
          </ul>
        </nav>

        <div
          className={`min-w-0 max-w-[936px] space-y-6 ${phoneList && !q ? "hidden md:block" : ""}`}
          data-testid="settings-group"
          data-group={q ? "search" : active}
        >
          {!q && (
            <button
              type="button"
              onClick={() => setPhoneList(true)}
              className="inline-flex items-center gap-1 text-meta text-zinc-400 hover:text-zinc-200 md:hidden"
            >
              <ChevronLeft size={13} aria-hidden /> All settings
            </button>
          )}
          {!q && group && (
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <div>
                <h2 className="text-lg font-semibold text-zinc-50">{group.label}</h2>
                <p className="text-[13px] text-zinc-400">{group.description}</p>
              </div>
              {(active === "models" || active === "connections") && (
                <div className="flex flex-wrap items-center gap-3">
                  {active === "connections" && (
                    <Link
                      href="/plugins"
                      data-testid="settings-plugins-link"
                      className="inline-flex items-center gap-1 rounded-sm text-[12px] text-accent-soft hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                    >
                      Manage extensions <ArrowRight size={12} aria-hidden />
                    </Link>
                  )}
                  <Link
                    href="/fleet"
                    data-testid="settings-model-servers-link"
                    className="inline-flex items-center gap-1 rounded-sm text-[12px] text-accent-soft hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                  >
                    Model servers <ArrowRight size={12} aria-hidden />
                  </Link>
                </div>
              )}
            </div>
          )}
          {!q && active === "permissions" && groups !== null && (
            <AccessSummary
              values={original}
              defs={defs}
              onGo={goTo}
              onRefresh={refreshValues}
              refreshKey={ledgerKey}
            />
          )}
          {/* v1.455.0 (readiness Wave H, the owner's decision on item 35): the
              ONE front door for connections — Discover / Connected / Import —
              above the group's own sections, which it opens in place. */}
          {!q && active === "connections" && <ConnectionsHome onGo={goTo} />}
          {q && shown.length === 0 && subsShown.length === 0 && !themeCard && (
            <p className="text-[13px] text-zinc-400">Nothing matches “{q}”. Ctrl K also searches pages and chats.</p>
          )}
          {(groups === null && !loadError) || sections.length > 0 || folded.length > 0 || changedKeys.length > 0 || saved || error ? (
            <div className="space-y-6" data-testid="settings-schema-group">
              {groups === null && !loadError ? (
                <LoaderInline label="Loading settings…" />
              ) : (
                sections.map((sec) => {
                  const rows = shown.filter((d) => (q ? (groups?.find((g) => g.id === d.group)?.label ?? d.group) : d.section) === sec);
                  // 37-a: a section's line is drawn where its everyday rows are
                  // (the folded copy below is then left out, so never twice).
                  const Line = !q && sec ? SECTION_LINES[sec] : undefined;
                  return (
                    <section key={sec || "_"} className="rounded-2xl border border-white/[0.06] bg-white/[0.015]">
                      {sec && <h3 className="px-3 pt-3 text-[13px] font-medium text-zinc-400">{sec}</h3>}
                      {Line ? <Line /> : null}
                      <div className="divide-y divide-white/[0.04]">{rows.map(row)}</div>
                    </section>
                  );
                })
              )}

              {!q && active === "models" && MODEL_ROUTING_KEYS.some((k) => managedKeys.has(k)) && (
                <ModelRoutingCard
                  form={form}
                  availableKeys={managedKeys}
                  onChange={(k, v) => setForm((f) => ({ ...f, [k]: v }))}
                />
              )}

              {/* Wave D item 32: the group's advanced and JSON rows, folded. The
                  rows exist only while the fold is open (a direct link opens it);
                  the button says how many wait inside. */}
              {folded.length > 0 && (
                <section
                  data-testid="settings-more-options"
                  data-open={foldOpen ? "true" : "false"}
                  className="rounded-2xl border border-white/[0.06] bg-white/[0.015]"
                >
                  <button
                    type="button"
                    aria-expanded={foldOpen}
                    aria-controls={`settings-more-${active}`}
                    onClick={() => setMoreOpen((m) => ({ ...m, [active]: !foldOpen }))}
                    className="flex w-full items-center gap-3 px-3 py-3 text-left"
                  >
                    {foldOpen ? <ChevronDown size={15} className="text-zinc-400" aria-hidden /> : <ChevronRight size={15} className="text-zinc-400" aria-hidden />}
                    <span className="min-w-0 flex-1">
                      <span className="block text-[13px] font-medium text-zinc-300">{moreOptionsLabel(folded.length, foldChanged.length)}</span>
                      <span className="block text-[12px] text-zinc-500">Expert settings and raw values. Most people never need these.</span>
                      {foldChanged.length > 0 && (
                        <span data-testid="settings-more-changed" className="block text-[12px] text-tone-warn">
                          Changed: {foldChanged.map((d) => d.label).join(", ")}
                          {foldUnsaved.length > 0 ? ` (${foldUnsaved.length} not saved yet)` : ""}.
                        </span>
                      )}
                    </span>
                  </button>
                  {foldOpen && (
                    <div id={`settings-more-${active}`} className="border-t border-white/[0.06]">
                      {foldedSections.map((sec) => {
                        const Line = sec && !sections.includes(sec) ? SECTION_LINES[sec] : undefined;
                        return (
                        <div key={sec || "_"}>
                          {sec && <h3 className="px-3 pt-3 text-[13px] font-medium text-zinc-400">{sec}</h3>}
                          {Line ? <Line /> : null}
                          <div className="divide-y divide-white/[0.04]">{folded.filter((d) => d.section === sec).map(row)}</div>
                        </div>
                        );
                      })}
                    </div>
                  )}
                </section>
              )}

              {(changedKeys.length > 0 || saved || error) && (
                <div
                  data-testid="settings-save-bar"
                  className="sticky bottom-3 z-30 flex flex-wrap items-center gap-3 rounded-2xl border border-white/10 bg-ink-900/95 px-4 py-3 shadow-xl backdrop-blur"
                >
                  {changedKeys.length > 0 && (
                    <>
                      <span className="text-[13px] text-zinc-300">
                        {changedKeys.length} unsaved change{changedKeys.length === 1 ? "" : "s"}
                      </span>
                      <button type="button" onClick={() => void save()} disabled={saving} className="btn-accent btn-sm">
                        {saving ? <LoaderInline label="Saving…" /> : "Save changes"}
                      </button>
                      <button type="button" onClick={() => setForm(original)} className="btn-ghost btn-sm">
                        Reset
                      </button>
                    </>
                  )}
                  {saved && changedKeys.length === 0 && (
                    <span className="flex items-center gap-3">
                      <SuccessNote>
                        Saved {saved.count} setting{saved.count === 1 ? "" : "s"}.
                      </SuccessNote>
                      {saved.action_id && (
                        <button
                          type="button"
                          onClick={() => void undoSave()}
                          disabled={undoing}
                          className="btn-ghost btn-sm inline-flex items-center gap-1"
                        >
                          <RotateCcw size={12} aria-hidden /> Undo
                        </button>
                      )}
                    </span>
                  )}
                  {error && <ErrorNote>{error}</ErrorNote>}
                </div>
              )}
            </div>
          ) : null}

          {themeCard && (
            <div id="appearance" data-testid="settings-appearance" className="scroll-mt-20">
              <Card title="Theme" icon={<Palette size={15} />}>
                <p className="mb-3 text-[12px] leading-relaxed text-zinc-500">
                  Pick a theme, or make your own. It changes right away and is remembered on this device.
                </p>
                <ThemeSwitcher variant="drawer" />
                <ThemeMaker />
              </Card>
            </div>
          )}

          {subsShown.map((s) => {
            const open = openSub === s.id;
            const Comp = s.Comp;
            return (
              <section key={s.id} id={s.id} data-testid={`settings-sub-${s.id}`} className="scroll-mt-20 rounded-2xl border border-white/[0.06]">
                <button
                  type="button"
                  aria-expanded={open}
                  onClick={() => toggleSub(s.id)}
                  className="flex w-full items-center gap-3 px-4 py-3 text-left"
                >
                  {open ? <ChevronDown size={15} className="text-zinc-400" /> : <ChevronRight size={15} className="text-zinc-400" />}
                  <span className="min-w-0 flex-1">
                    <span className="block text-[14px] font-medium text-zinc-100">{s.label}</span>
                    <span className="block text-[12px] text-zinc-500">{s.blurb}</span>
                  </span>
                </button>
                {open && (
                  <div className="border-t border-white/[0.06] p-3">
                    <EmbeddedPage>
                      <Comp />
                    </EmbeddedPage>
                  </div>
                )}
              </section>
            );
          })}

          {!q && active === "permissions" && (
            <LedgerPanel refreshKey={ledgerKey} onUndone={() => void refreshValues()} />
          )}
        </div>
      </div>
    </PageShell>
  );
}
