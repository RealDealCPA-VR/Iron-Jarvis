"use client";

import { useEffect, useId, useRef, useState } from "react";
import {
  Search,
  Megaphone,
  Send,
  Radio,
  Plus,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  FileCode2,
  Info,
  Pencil,
  Lightbulb,
  Trash2,
} from "lucide-react";
import { IconButton } from "@/components/IconButton";
import { get, post, del, ApiError } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import {
  Card,
  Badge,
  Dot,
  OfflineHint,
  Empty,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  LoaderInline,
  ConfirmButton,
} from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { PageHeader } from "@/components/PageHeader";
import { AllConnectionsLink } from "@/components/connections/AllConnectionsLink";
import { timeAgo } from "@/lib/format";
import { PageShell, Reveal } from "@/components/motion";
import { ChooserTiles } from "@/components/ChooserTiles";
import { PageGrid } from "@/components/PageGrid";
import { useFocusRef } from "@/lib/useFocusRef";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { withPhoneChat } from "@/lib/phoneChat";
import { BellNotices } from "@/components/settings/BellNotices";

/** A configured outbound channel. Shape changed from string[] → object list. */
interface ChannelInfo {
  name: string;
  type: string;
  /** No config row — mock/console/this-pc; ready by definition. */
  builtin?: boolean;
  /** The LAST REAL test result, persisted: green provably means "delivered". */
  last_test_ok?: boolean | null;
  last_test_at?: string | null;
  events?: string[];
  /** Two-way (v1.136.0): the destination also LISTENS for messages. */
  inbound_enabled?: boolean;
  /** Full chat from this destination — replies mirror to the desktop Chat page. */
  chat_enabled?: boolean;
  /** How many sender ids the fail-closed allowlist holds (0 = nobody). */
  allowed_senders_count?: number;
  /** v1.231.0 (audit AE8): the LAST failed inbound poll — a revoked bot
   *  token, a refused IMAP login — cleared by the next poll that comes back.
   *  While set, the destination is NOT listening, whatever the last test said. */
  last_poll_error?: string | null;
  last_poll_error_at?: string | null;
  /** v1.427.6: field keys that hold something (names only — never a secret),
   *  so Edit can keep them when their box is left blank. */
  saved_fields?: string[];
  /** v1.427.6: the stored plain values Edit may show (no webhook, no ids). */
  values?: Record<string, string>;
  /** v1.427.6: why two-way cannot hear the user yet; empty/absent = it can. */
  two_way_note?: string | null;
  /** v1.444.0: what a two-way Slack destination has heard since it connected
   *  (null for every other destination, or with two-way off). */
  listening?: {
    connected_at?: string | null;
    last_event_at?: string | null;
    last_message_at?: string | null;
    channel_found?: boolean | null;
    words?: string;
    tone?: "warn" | "quiet";
  } | null;
}

/** v1.427.6: a saved field the form is never handed back (the daemon's
 *  ``HIDDEN_VALUES``): its box stays blank and says it is saved. */
const HIDDEN_VALUE_KEYS = new Set(["webhook_url", "allowed_senders"]);

/** A field the add-form must collect for a given channel type. */
interface ChannelField {
  key: string;
  label: string;
  secret: boolean;
  help?: string;
  /** Optional server hint; "bool" renders as a real toggle (v1.136.0). */
  type?: string;
}

interface ChannelType {
  type: string;
  fields: ChannelField[];
  /** One-paste app manifest (JSON) for types that support it (slack); null otherwise. */
  manifest?: string | null;
  /** Human instructions for where to paste the manifest. */
  manifest_help?: string | null;
}

interface ChannelResult {
  ok?: boolean;
  detail?: string;
  [k: string]: unknown;
}

/** POST /comm/channels/{name}/test — sends a REAL message through the channel. */
interface ChannelTestResult {
  name: string;
  ok: boolean;
  detail?: string;
  [k: string]: unknown;
}

/** Built-in channels have no config; deleting them is a server-side no-op. */
const BUILTIN = new Set(["mock", "console"]);

/** v1.314.0: the demo destination named "mock" only RECORDS a message inside
 *  the app; it delivers nothing. Its name is a machine word, so a person reads
 *  "Test log (in-app only)" (with a "Test only" badge, listed after the real
 *  destinations) while the value sent stays "mock" and the raw name stays in a
 *  title. Keyed on the NAME, never on `builtin` (This PC is built in too). */
const TEST_LOG = "mock";
const TEST_LOG_LABEL = "Test log (in-app only)";

/** What a person reads for a destination name. */
function destLabel(name: string): string {
  if (name === TEST_LOG) return TEST_LOG_LABEL;
  if (name === "this-pc") return "This PC";
  return name;
}

/** Real destinations first, the test log last (a stable sort keeps the rest). */
function testLogLast<T extends { name: string }>(rows: T[]): T[] {
  return [...rows].sort((a, b) => Number(a.name === TEST_LOG) - Number(b.name === TEST_LOG));
}

/** Normalize the loose /comm/notify response into per-channel rows. */
function normalize(res: unknown): { name: string; ok: boolean | null; detail: string }[] {
  if (!res || typeof res !== "object") return [];
  return Object.entries(res as Record<string, unknown>).map(([name, v]) => {
    if (v && typeof v === "object") {
      const r = v as ChannelResult;
      return {
        name,
        ok: typeof r.ok === "boolean" ? r.ok : null,
        detail: typeof r.detail === "string" ? r.detail : JSON.stringify(v),
      };
    }
    return { name, ok: null, detail: String(v) };
  });
}

/** A short, actionable fix for a failed channel test, from the daemon's detail. */
function tipFor(detail?: string): string {
  const d = (detail || "").toLowerCase();
  if (d.includes("delivery method") || d.includes("webhook_url") || d.includes("token_secret"))
    return "add an Incoming Webhook URL, or a bot token + a channel, then re-test.";
  if (d.includes("did not resolve") || d.includes("token secret"))
    return "the saved token is missing — re-enter it via Edit.";
  if (d.includes("chat_id")) return "add your Chat ID via Edit.";
  if (d.includes("host") || d.includes("from_addr") || d.includes("to_addr"))
    return "fill in the email sending details (the mail server and both addresses) via Edit.";
  return "open Edit and re-check the destination's details.";
}

/** Tile metadata per addable type (v1.118.0): what you have, what it asks
 * for, honest effort — easiest first. The built-in "This PC" is not here
 * because it needs nothing; the list card shows it pre-connected instead. */
const DEST_META: Record<
  string,
  { label: string; blurb: string; needs: string; effort: "quickest" | "easy" | "needs a token" | "technical"; order: number }
> = {
  telegram: {
    label: "Telegram",
    blurb: "Alerts on your phone, via a bot you own.",
    needs: "a bot token from @BotFather — your chat is detected automatically",
    effort: "quickest",
    order: 1,
  },
  slack: {
    label: "Slack",
    blurb: "Messages into a channel your team watches.",
    needs: "one Incoming Webhook URL (two-way setup is optional, under Advanced)",
    effort: "easy",
    order: 2,
  },
  discord: {
    label: "Discord",
    blurb: "Messages into a server channel.",
    needs: "one webhook URL (channel settings → Integrations → Webhooks)",
    effort: "easy",
    order: 3,
  },
  email: {
    label: "Email (sending)",
    blurb: "Plain email to any address you choose.",
    needs: "your email's sending details (the mail server, and who it comes from and goes to)",
    effort: "technical",
    order: 4,
  },
};

/** Which fields form the EASY path per type; everything else is Advanced.
 * null = no split (email is all-primary — it is honest about being technical).
 * v1.353.0 (G56): Telegram's chat switch and its allowed senders are on the
 * easy path — chatting from your phone is the reason most people add a bot,
 * and it used to need the Advanced fold and a typed user id (lib/phoneChat
 * fills the id from the detected chat). Listening stays under Advanced: chat
 * turns it on by itself. */
const PRIMARY_KEYS: Record<string, string[] | null> = {
  slack: ["webhook_url"],
  discord: ["webhook_url"],
  telegram: ["token", "chat_id", "chat_enabled", "allowed_senders"],
  // v1.446.0: the sending details are the easy path; listening for mail (the
  // reading server, its port, the switch, the allowed senders) is Advanced.
  email: ["host", "port", "username", "password", "from_addr", "to_addr"],
};

/** v1.446.0 (ease-of-use review item 13): what Add tells the daemon so a
 * name already in use is refused instead of replacing that destination
 * (routes/comm.py ``NEW_FLAG``). Edit never sends it. */
const NEW_FLAG = "new_destination";

/** The daemon's name rule (routes/comm.py), said beside the name box. */
const NAME_RX = /^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/;
const NAME_RULE = "Use letters, numbers, - and _, starting with a letter.";

/** The alert choice a destination already holds, as the boxes to tick:
 * a saved list keeps only the alerts this page offers; none saved = all. */
function savedAlertChoice(events?: string[]): string[] {
  const all = DESTINATION_EVENT_OPTIONS.map((e) => e.key);
  if (!events || events.length === 0) return all;
  return all.filter((k) => events.includes(k));
}

/** Friendly names for the per-destination event routing checkboxes (N5). */
const EVENT_LABELS: Array<{ key: string; label: string }> = [
  { key: "review.requested", label: "A review needs you" },
  { key: "approval.requested", label: "An agent asks permission to use a tool" },
  { key: "session.completed", label: "A task finished" },
  { key: "workflow.completed", label: "A workflow finished" },
  { key: "provider.failed", label: "A model failed" },
  { key: "provider.failover", label: "A model failed over" },
  { key: "autonomy.executed", label: "Autonomy acted on its own" },
  { key: "skill.proposal_created", label: "Skill suggestions" },
  // Goal news (v1.209.0) — the three DECISIONS a standing goal can announce.
  // Routine iteration heartbeats are deliberately not offered: they are not in
  // DEFAULT_ALERT_EVENTS either (comm/notifier.py), so a checkbox for them
  // would promise a message the server never sends.
  { key: "goal.satisfied", label: "A goal was achieved" },
  { key: "goal.tripped", label: "A goal hit its safety breaker" },
  { key: "goal.iteration_refused", label: "A goal run was held back (budget or state)" },
  // v1.400.3: the night shift's ONE message a night (DEFAULT_ALERT_EVENTS has
  // had it since v1.399.0). Without a box here, ticking any smaller set saved
  // a list without it and the summary silently stopped. This list must match
  // DEFAULT_ALERT_EVENTS exactly (tests/test_notification_events_v14003.py).
  { key: "build.night_summary", label: "The night shift's summary (one message a night)" },
  // v1.406.0 part 3: a coding session's pull request — Iron Jarvis stopped
  // fixing its failing checks, or they pass after the reviewed fix it pushed.
  { key: "build.ci_done", label: "Your pull request's checks: fixed, or Iron Jarvis gave up" },
  // v1.446.0 (ease-of-use review item 20): a rule that could not start its
  // action (comm/notifier.DEFAULT_ALERT_EVENTS gained it in the same release).
  { key: "reflex.failed", label: "A rule couldn't start" },
];

/** Per-destination walk-away filter option (kept outside EVENT_LABELS so the
 *  DEFAULT_ALERT_EVENTS parity test stays exact). */
const WALKAWAY_EVENT = {
  key: "walkaway",
  label: "A Swarm or Office file finished (walk-away)",
};
const DESTINATION_EVENT_OPTIONS: ReadonlyArray<{ key: string; label: string }> = [
  ...EVENT_LABELS,
  WALKAWAY_EVENT,
];

/** v1.420.0 (C6.6): what the user READS on the email fields. The server's
 * own labels say "SMTP host" / "SMTP port" (wire-honest); the screen says
 * what the box is for. The address examples stay (they are what to type). */
const EMAIL_FIELD_COPY: Record<string, { label?: string; help?: string }> = {
  host: { label: "Mail server for sending", help: "e.g. smtp.gmail.com" },
  port: { label: "Sending port", help: "usually 587" },
  // v1.446.0: two-way email, worded like Telegram's. The keys are the ones
  // EmailChannel.poll reads (comm/channels.py) and chat's channel_connect
  // and channel_toggle write.
  imap_host: {
    label: "Reading mail server",
    help: "e.g. imap.gmail.com. Iron Jarvis reads your inbox from here. Needed only to listen for incoming mail.",
  },
  imap_port: { label: "Reading port", help: "usually 993" },
  inbound_enabled: {
    label: "Listen for incoming mail",
    help:
      "Let Iron Jarvis read new mail in this inbox and act on mail from the allowed senders below. Needs the reading mail server and the password above.",
  },
  allowed_senders: {
    label: "Allowed senders",
    help:
      "Email addresses allowed to message Iron Jarvis, separated by commas. The list fails closed: empty allows nobody.",
  },
};

/** What the user READS on the telegram two-way fields (v1.136.0). Since Wave C
 * (item 29) the server's own labels are plain words too (the wire's switch
 * words are gone from the catalog); these keep the fuller Telegram help. The
 * chat toggle's exact wording is the vocabulary decision from the messaging
 * plan: two-way is a per-destination upgrade, not a new noun. */
const TELEGRAM_FIELD_COPY: Record<string, { label?: string; help?: string }> = {
  chat_enabled: {
    label: "Chat with Iron Jarvis from this destination",
    help:
      "Message your bot and talk to the full Iron Jarvis. Replies land on your phone AND in a shared conversation on the desktop Chat page. Ticking this also turns on listening and puts your detected chat ID in the allowed senders below.",
  },
  inbound_enabled: {
    label: "Listen for incoming messages",
    help:
      "Let Iron Jarvis read messages sent to this bot (required for commands and for chat).",
  },
  allowed_senders: {
    label: "Allowed senders",
    help:
      "Telegram user ids allowed to talk to Iron Jarvis, separated by commas. In a private chat with your bot the chat ID above is your user id, so ticking chat fills it in. The list fails closed: empty allows nobody.",
  },
};

export default function ChannelsPage() {
  // v1.316.0 (form-labels-not-associated): ties each label to its field;
  // a label that names a GROUP (the type tiles) or a read-only value (the
  // editing Type badge) is a plain heading, not a <label>.
  const fid = useId();
  const { data, error, loading, reload } = useApi<{ channels: ChannelInfo[] }>("/comm/channels");
  const { data: typesData } = useApi<{ types: ChannelType[] }>("/comm/channel-types");
  const offline = error && error.status === 0;
  const channels = testLogLast(Array.isArray(data?.channels) ? data.channels : []);
  const channelTypes = Array.isArray(typesData?.types) ? typesData.types : [];

  /* --- Send test message --------------------------------------------------- */
  const [message, setMessage] = useState("");
  const [channel, setChannel] = useState("");
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [results, setResults] = useState<ReturnType<typeof normalize> | null>(null);
  const [bellRefreshKey, setBellRefreshKey] = useState(0);

  /* --- Add channel --------------------------------------------------------- */
  const [showAdd, setShowAdd] = useState(false);
  const [addType, setAddType] = useState("");
  const [addName, setAddName] = useState("");
  const [addValues, setAddValues] = useState<Record<string, string>>({});
  const [addBusy, setAddBusy] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);
  const [addSuccess, setAddSuccess] = useState<string | null>(null);
  // Non-null when the add form is reconfiguring an EXISTING channel (Edit). The
  // add endpoint replaces on the same name, so Edit = re-submit through it.
  const [editing, setEditing] = useState<string | null>(null);
  // v1.427.6: what the destination being edited already holds. A blank box
  // KEEPS its saved value (the daemon's rule); "Remove" puts a key in
  // `clearKeys`; a shown value the user erased is removed too.
  const [editSaved, setEditSaved] = useState<string[]>([]);
  const [editShown, setEditShown] = useState<Record<string, string>>({});
  const [editSendersCount, setEditSendersCount] = useState(0);
  const [clearKeys, setClearKeys] = useState<string[]>([]);
  // Advanced fields collapsed by default (v1.118.0): Slack used to present
  // NINE fields as equals; the easy path is one webhook URL.
  const [advOpen, setAdvOpen] = useState(false);
  // Per-destination event routing (N5). Full set = "everything" = omitted on
  // the wire, which is the pre-v1.118 behaviour for every existing channel.
  const [addEvents, setAddEvents] = useState<string[]>(DESTINATION_EVENT_OPTIONS.map((e) => e.key));
  // Telegram chat-id auto-detect (N3): poll getUpdates while the user goes and
  // messages their bot — the classic "what is my chat id" wall, removed.
  const visible = useDocumentVisible();
  const [detecting, setDetecting] = useState(false);
  const [detectErr, setDetectErr] = useState<string | null>(null);
  const [detectNote, setDetectNote] = useState<string | null>(null);
  const [detectChats, setDetectChats] = useState<Array<{ id: number; label: string }>>([]);
  const detectTimerRef = useRef<number | null>(null);
  const detectTimeoutRef = useRef<number | null>(null);
  const detectGenRef = useRef(0);
  const detectInFlightRef = useRef(false);
  const detectingRef = useRef(false);
  const detectPollRef = useRef<(() => Promise<void>) | null>(null);
  const detectWasHiddenRef = useRef(false);
  const detectMountedRef = useRef(true);
  const deletingIdsRef = useRef<Set<string>>(new Set());
  const manifestCopyTimerRef = useRef<number | null>(null);

  function stopDetect() {
    detectGenRef.current += 1;
    detectInFlightRef.current = false;
    detectingRef.current = false;
    detectPollRef.current = null;
    detectWasHiddenRef.current = false;
    if (detectTimerRef.current !== null) {
      window.clearInterval(detectTimerRef.current);
      detectTimerRef.current = null;
    }
    if (detectTimeoutRef.current !== null) {
      window.clearTimeout(detectTimeoutRef.current);
      detectTimeoutRef.current = null;
    }
    if (detectMountedRef.current) setDetecting(false);
  }
  useEffect(() => {
    detectMountedRef.current = true;
    return () => {
      detectMountedRef.current = false;
      deletingIdsRef.current.clear();
      testBusyRef.current.clear();
      sendBusyRef.current = false;
      addBusyRef.current = false;
      stopDetect();
      if (manifestCopyTimerRef.current !== null) {
        window.clearTimeout(manifestCopyTimerRef.current);
        manifestCopyTimerRef.current = null;
      }
    };
  }, []); // never leak the poller or timeout

  useEffect(() => {
    if (!detecting) {
      detectWasHiddenRef.current = false;
      return;
    }
    if (!visible) {
      detectWasHiddenRef.current = true;
      if (detectTimerRef.current !== null) {
        window.clearInterval(detectTimerRef.current);
        detectTimerRef.current = null;
      }
      return;
    }
    if (detectWasHiddenRef.current) {
      detectWasHiddenRef.current = false;
      void detectPollRef.current?.();
    }
    const id = window.setInterval(() => void detectPollRef.current?.(), 2500);
    detectTimerRef.current = id;
    return () => {
      window.clearInterval(id);
      if (detectTimerRef.current === id) detectTimerRef.current = null;
    };
  }, [detecting, visible]);

  function startDetect() {
    const token = (addValues["token"] ?? "").trim();
    if (!token || detectingRef.current) return;
    stopDetect();
    detectingRef.current = true;
    const gen = ++detectGenRef.current;
    setDetectErr(null);
    setDetectNote(null);
    setDetectChats([]);
    setDetecting(true);
    const poll = async () => {
      if (!detectMountedRef.current || gen !== detectGenRef.current || detectInFlightRef.current) return;
      detectInFlightRef.current = true;
      try {
        const r = await post<{ chats: Array<{ id: number; label: string }> }>(
          "/comm/telegram/detect-chat",
          { token },
        );
        if (!detectMountedRef.current || gen !== detectGenRef.current) return;
        const chats = Array.isArray(r?.chats) ? r.chats : [];
        if (chats.length === 1) {
          // One chat answered — that's you. Fill and stop. With chat already
          // ticked, the id also becomes the allowed sender (lib/phoneChat).
          setAddValues((v) => withPhoneChat({ ...v, chat_id: String(chats[0].id) }));
          stopDetect();
        } else if (chats.length > 1) {
          setDetectChats(chats); // several chats — let the user pick
          stopDetect();
        }
      } catch (err) {
        if (!detectMountedRef.current || gen !== detectGenRef.current) return;
        // A bad token is an answer, not a retry loop.
        setDetectErr(err instanceof ApiError ? err.message : String(err));
        stopDetect();
      } finally {
        if (gen === detectGenRef.current) detectInFlightRef.current = false;
      }
    };
    detectPollRef.current = poll;
    void poll();
    // Watching an unmessaged bot forever helps nobody — give up after 90s.
    detectTimeoutRef.current = window.setTimeout(() => {
      if (!detectMountedRef.current || gen !== detectGenRef.current) return;
      stopDetect();
      setDetectNote("No message received after 90 seconds. Message your bot and try again.");
    }, 90_000);
  }

  // ?focus=add (the global search's deep link) opens the form directly.
  const addFocusRef = useFocusRef<HTMLDivElement>("add");
  useEffect(() => {
    try {
      if (new URLSearchParams(window.location.search).get("focus") === "add")
        setShowAdd(true);
    } catch {
      /* malformed URL — ignore */
    }
  }, []);

  /* --- One-paste app manifest (slack) --------------------------------------- */
  // Open by default — the one-paste manifest is the EASIEST setup path and was
  // getting missed when tucked behind a collapsed toggle.
  const [manifestOpen, setManifestOpen] = useState(true);
  const [manifestCopied, setManifestCopied] = useState(false);

  /* --- Delete channel ------------------------------------------------------ */
  const [listError, setListError] = useState<string | null>(null);

  /* --- Per-channel test (real delivery) ------------------------------------ */
  const testBusyRef = useRef(new Set<string>());
  const [testBusyIds, setTestBusyIds] = useState<Set<string>>(() => new Set());
  const sendBusyRef = useRef(false);
  const addBusyRef = useRef(false);
  const [testResult, setTestResult] = useState<{
    name: string;
    ok: boolean;
    detail?: string;
  } | null>(null);

  async function testChannel(name: string) {
    if (testBusyRef.current.has(name)) return;
    testBusyRef.current.add(name);
    setTestBusyIds(new Set(testBusyRef.current));
    setTestResult(null);
    setListError(null);
    try {
      const res = await post<ChannelTestResult>(
        `/comm/channels/${encodeURIComponent(name)}/test`,
      );
      if (!detectMountedRef.current) return;
      setTestResult({ name, ok: res.ok, detail: res.detail });
    } catch (err) {
      if (!detectMountedRef.current) return;
      // Honest failure: surface the daemon's detail instead of pretending.
      setTestResult({
        name,
        ok: false,
        detail: err instanceof ApiError ? err.message : String(err),
      });
    } finally {
      testBusyRef.current.delete(name);
      if (detectMountedRef.current) setTestBusyIds(new Set(testBusyRef.current));
    }
  }

  const selectedType = channelTypes.find((t) => t.type === addType);

  async function copyManifest() {
    const manifest = selectedType?.manifest;
    if (!manifest) return;
    try {
      await navigator.clipboard.writeText(manifest);
      if (!detectMountedRef.current) return;
      setManifestCopied(true);
      if (manifestCopyTimerRef.current !== null) window.clearTimeout(manifestCopyTimerRef.current);
      manifestCopyTimerRef.current = window.setTimeout(() => {
        manifestCopyTimerRef.current = null;
        if (detectMountedRef.current) setManifestCopied(false);
      }, 2000);
    } catch {
      /* clipboard blocked — the YAML is still selectable in the <pre> */
    }
  }

  async function send(e: React.FormEvent) {
    e.preventDefault();
    if (sendBusyRef.current || !message.trim()) return;
    sendBusyRef.current = true;
    setBusy(true);
    setFormError(null);
    setResults(null);
    try {
      const body: { message: string; channels?: string[] } = { message: message.trim() };
      if (channel) body.channels = [channel];
      const res = await post<unknown>("/comm/notify", body);
      if (!detectMountedRef.current) return;
      setResults(normalize(res));
    } catch (err) {
      if (!detectMountedRef.current) return;
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      sendBusyRef.current = false;
      if (detectMountedRef.current) setBusy(false);
    }
  }

  async function addChannel(e: React.FormEvent) {
    e.preventDefault();
    const name = addName.trim();
    if (addBusyRef.current || !name || !addType) return;
    addBusyRef.current = true;
    setAddBusy(true);
    setAddError(null);
    setAddSuccess(null);
    try {
      // All field values (secret + plain) go into `config` keyed by field.key;
      // the server routes secret fields to the encrypted vault.
      const config: Record<string, string | string[]> = {};
      selectedType?.fields.forEach((f) => {
        config[f.key] = addValues[f.key] ?? "";
      });
      if (editing) {
        // A value the form showed and the user erased means "remove it" —
        // a blank box otherwise keeps what is saved (the daemon's rule).
        const erased = Object.keys(editShown).filter(
          (k) => !(addValues[k] ?? "").trim(),
        );
        const clear = Array.from(new Set([...clearKeys, ...erased]));
        if (clear.length) config["clear"] = clear;
      }
      if (editing) {
        // v1.446.0: an edit always says its alert choice — every box ticked
        // is an empty list (= everything). Omitting it keeps what is saved
        // (the daemon's rule), which is what an edit with no box ticked does.
        if (addEvents.length >= DESTINATION_EVENT_OPTIONS.length) config["events"] = [];
        else if (addEvents.length) config["events"] = addEvents;
      } else {
        // Full set = everything = omit (the server treats absent as all).
        if (addEvents.length && addEvents.length < DESTINATION_EVENT_OPTIONS.length)
          config["events"] = addEvents;
        // A name already in use is refused, never quietly replaced.
        config[NEW_FLAG] = "true";
      }
      const saved = await post<{ two_way_note?: string }>("/comm/channels", {
        name,
        type: addType,
        config,
      });
      if (!detectMountedRef.current) return;
      const twoWayNote = (saved && typeof saved === "object" && saved.two_way_note) || "";
      // ADDING IS TESTING (v1.118.0): a destination that only fails later, the
      // night it mattered, is the exact trap this flow exists to remove. Send
      // the real test now; green means delivered, red keeps the form open with
      // the actionable fix.
      let tested: { ok: boolean; detail?: string };
      try {
        tested = await post<ChannelTestResult>(
          `/comm/channels/${encodeURIComponent(name)}/test`,
        );
      } catch (err) {
        tested = {
          ok: false,
          detail: err instanceof ApiError ? err.message : String(err),
        };
      }
      if (!detectMountedRef.current) return;
      reload();
      setBellRefreshKey((k) => k + 1);
      if (!tested.ok) {
        setAddError(
          `Saved, but the test message did not deliver — ${tested.detail ?? "no detail"}. ` +
            `Fix: ${tipFor(tested.detail)}`,
        );
        return; // form stays open; the row already shows its red state
      }
      setAddSuccess(
        `“${name}” ${editing ? "updated" : "added"} — test message delivered ✓` +
          (twoWayNote ? ` ${twoWayNote}` : ""),
      );
      setAddName("");
      setAddType("");
      setAddValues({});
      setAddEvents(DESTINATION_EVENT_OPTIONS.map((e) => e.key));
      setAdvOpen(false);
      stopDetect();
      setDetectErr(null);
      setDetectNote(null);
      setDetectChats([]);
      setShowAdd(false);
      setEditing(null);
    } catch (err) {
      if (!detectMountedRef.current) return;
      // Keep the form open so the user can fix a bad name/type/config — the
      // daemon's detail carries the actionable tip (e.g. Slack needs a webhook).
      setAddError(err instanceof ApiError ? err.message : String(err));
    } finally {
      addBusyRef.current = false;
      if (detectMountedRef.current) setAddBusy(false);
    }
  }

  /** Open the form to RECONFIGURE an existing channel (name + type locked). */
  function openEdit(c: ChannelInfo) {
    stopDetect();
    setDetectErr(null);
    setDetectNote(null);
    setDetectChats([]);
    setEditing(c.name);
    setAddType(c.type);
    setAddName(c.name);
    // Seed the two-way TOGGLES from the row's live state (v1.136.0): the add
    // endpoint replaces config wholesale and drops blank fields, so an edit
    // that opened with the toggles blank would silently switch two-way OFF —
    // and a toggle that reads as the setting must BE the setting (v1.127.0).
    // Older daemons omit these GET fields; then this seeds nothing (status quo).
    // v1.427.6: the stored plain values (a channel, a chat ID, a mail host)
    // fill their boxes; secrets, the webhook and the allowlist stay blank and
    // say they are saved — a blank box keeps them.
    const shown: Record<string, string> = { ...(c.values ?? {}) };
    const seed: Record<string, string> = { ...shown };
    if (typeof c.inbound_enabled === "boolean")
      seed.inbound_enabled = String(c.inbound_enabled);
    if (typeof c.chat_enabled === "boolean")
      seed.chat_enabled = String(c.chat_enabled);
    setAddValues(seed);
    setEditShown(shown);
    setEditSaved(c.saved_fields ?? []);
    setEditSendersCount(c.allowed_senders_count ?? 0);
    setClearKeys([]);
    // v1.446.0: the saved alert choice, so an edit no longer resets it to
    // everything (approval asks the user had turned off included).
    const alerts = savedAlertChoice(c.events);
    setAddEvents(alerts);
    // What is saved under Advanced (Slack's bot and app tokens, email's
    // reading server) is shown, so the user sees it is kept instead of
    // hunting for it — and so is a narrowed alert choice.
    const primary = PRIMARY_KEYS[c.type];
    setAdvOpen(
      (!!primary && (c.saved_fields ?? []).some((k) => !primary.includes(k))) ||
        alerts.length < DESTINATION_EVENT_OPTIONS.length,
    );
    setShowAdd(true);
    setAddError(null);
    setAddSuccess(null);
    setManifestOpen(c.type === "slack");
    setManifestCopied(false);
  }
  function openEditByName(name: string) {
    const c = channels.find((x) => x.name === name);
    if (c) openEdit(c);
  }

  async function deleteChannel(name: string) {
    if (deletingIdsRef.current.has(name)) return;
    deletingIdsRef.current.add(name);
    setListError(null);
    try {
      await del(`/comm/channels/${encodeURIComponent(name)}`);
      if (!detectMountedRef.current) return;
      reload();
      setBellRefreshKey((k) => k + 1);
    } catch (err) {
      if (!detectMountedRef.current) return;
      setListError(err instanceof ApiError ? err.message : String(err));
    } finally {
      deletingIdsRef.current.delete(name);
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Notifications"
          subtitle="Where Iron Jarvis sends alerts. Add a destination, then send a test message to one or all of them."
          actions={
            <button
              type="button"
              onClick={() => {
                // Always open a FRESH add (never inherit an in-progress edit).
                stopDetect();
                setDetectErr(null);
                setDetectNote(null);
                setDetectChats([]);
                if (editing) {
                  setEditing(null);
                  setAddType("");
                  setAddName("");
                  setAddValues({});
                  setAddEvents(DESTINATION_EVENT_OPTIONS.map((e) => e.key));
                  setAdvOpen(false);
                  setShowAdd(true);
                } else {
                  setShowAdd((v) => !v);
                }
                setAddError(null);
                setAddSuccess(null);
              }}
              className={showAdd && !editing ? "btn-ghost" : "btn-accent"}
            >
              <Plus size={14} /> Add destination
            </button>
          }
        />
        {/* v1.455.0 (Wave H item 35): the one connections front door. */}
        <AllConnectionsLink testId="notifications-all-connections" />
      </Reveal>
      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      {addSuccess && !showAdd && (
        <Reveal>
          <SuccessNote>{addSuccess}</SuccessNote>
        </Reveal>
      )}

      {showAdd && (
        <Reveal>
          <div ref={addFocusRef}>
          <Card
            title={editing ? `Edit “${editing}”` : "Add a destination"}
            icon={editing ? <Pencil size={15} /> : <Plus size={15} />}
          >
            <form onSubmit={addChannel} className="space-y-3.5">
              {editing && (
                <div className="rounded-xl border border-accent/20 bg-accent/[0.05] px-3.5 py-2.5 text-[12px] leading-relaxed text-zinc-300">
                  Change what you need in{" "}
                  <span className="font-mono text-accent-soft">{editing}</span> and
                  leave the rest: a blank box keeps what&apos;s saved. Saved tokens
                  and secrets aren&apos;t shown, for your security; type a new one
                  only to replace it.
                </div>
              )}
              {editing ? (
                <div>
                  <p className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Type
                  </p>
                  <Badge value={DEST_META[addType]?.label ?? addType} tone="cyan" />
                </div>
              ) : (
                <div>
                  <p className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Where should alerts go?
                  </p>
                  <ChooserTiles
                    ariaLabel="Destination type"
                    value={addType}
                    onChange={(key: string) => {
                      setAddType(key);
                      setAddValues({});
                      setAdvOpen(false);
                      stopDetect();
                      setDetectErr(null);
                      setDetectNote(null);
                      setDetectChats([]);
                      setManifestOpen(false);
                      setManifestCopied(false);
                    }}
                    options={channelTypes
                      .filter((t) => DEST_META[t.type])
                      .sort((a, b) => DEST_META[a.type].order - DEST_META[b.type].order)
                      .map((t) => ({
                        key: t.type,
                        ...DEST_META[t.type],
                        icon: <Megaphone size={15} />,
                      }))}
                  />
                  <p
                    data-testid="notifications-whatsapp-sms-hint"
                    className="mt-2 text-[11px] leading-relaxed text-zinc-500"
                  >
                    Looking for WhatsApp or SMS? Use Telegram (quickest phone setup) or Email above. Direct WhatsApp and SMS destinations aren&apos;t built in yet.
                  </p>
                </div>
              )}

              <div>
                <label htmlFor={`${fid}-name`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                  Name
                </label>
                <input
                  id={`${fid}-name`}
                  type="text"
                  value={addName}
                  onChange={(e) => setAddName(e.target.value)}
                  placeholder="team-alerts"
                  aria-label="Destination name"
                  autoComplete="off"
                  disabled={!!editing}
                  className="field font-mono text-sm disabled:opacity-60"
                />
                <p className="mt-1 text-[11px] leading-relaxed text-zinc-500">
                  A short name you&apos;ll use to send to it, e.g. team-alerts.{" "}
                  {NAME_RULE}
                </p>
                {!editing && addName.trim() !== "" && !NAME_RX.test(addName.trim()) && (
                  <p
                    data-testid="channel-name-rule"
                    className="mt-1 text-[12px] leading-relaxed text-tone-warn"
                  >
                    That name won&apos;t work. {NAME_RULE}
                  </p>
                )}
              </div>

              {(() => {
                if (!selectedType) return null;
                const primaryKeys = PRIMARY_KEYS[addType] ?? null;
                const primary = primaryKeys
                  ? selectedType.fields.filter((f) => primaryKeys.includes(f.key))
                  : selectedType.fields;
                const advanced = primaryKeys
                  ? selectedType.fields.filter((f) => !primaryKeys.includes(f.key))
                  : [];
                const renderField = (f: ChannelField) => {
                  const copy =
                    addType === "telegram"
                      ? TELEGRAM_FIELD_COPY[f.key]
                      : addType === "email"
                        ? EMAIL_FIELD_COPY[f.key]
                        : undefined;
                  const label = copy?.label ?? f.label;
                  const help = copy?.help ?? f.help;
                  // Boolean settings render as REAL toggles (v1.136.0) — a
                  // control that reads as a setting must BE the setting
                  // (v1.127.0 lesson). The form state still stores the wire's
                  // "true"/"false" strings, so POST semantics are unchanged.
                  const isBool =
                    f.type === "bool" ||
                    f.key === "inbound_enabled" ||
                    f.key === "chat_enabled";
                  if (isBool) {
                    const on =
                      (addValues[f.key] ?? "").trim().toLowerCase() === "true";
                    return (
                      <label
                        key={f.key}
                        className={`flex cursor-pointer items-start gap-2.5 rounded-xl border p-2.5 transition-colors ${
                          on
                            ? "border-accent/25 bg-accent/[0.05]"
                            : "border-white/[0.06] hover:bg-white/[0.03]"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={on}
                          onChange={() =>
                            setAddValues((v) => {
                              const next = { ...v, [f.key]: on ? "false" : "true" };
                              // v1.353.0 (G56): ticking chat turns listening on
                              // and lets the detected chat ID in (lib/phoneChat).
                              return f.key === "chat_enabled" ? withPhoneChat(next) : next;
                            })
                          }
                          aria-label={label}
                          className="mt-0.5 accent-accent"
                        />
                        <span className="min-w-0">
                          <span className="block text-[12.5px] text-zinc-200">
                            {label}
                          </span>
                          {help && (
                            <span className="block text-[11px] leading-snug text-zinc-500">
                              {help}
                            </span>
                          )}
                        </span>
                      </label>
                    );
                  }
                  return (
                  <div key={f.key}>
                    <label htmlFor={`${fid}-f-${f.key}`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      {label}
                    </label>
                    <input
                      id={`${fid}-f-${f.key}`}
                      type={f.secret ? "password" : "text"}
                      placeholder={
                        editing &&
                        editSaved.includes(f.key) &&
                        !clearKeys.includes(f.key) &&
                        (f.secret || HIDDEN_VALUE_KEYS.has(f.key))
                          ? f.key === "allowed_senders"
                            ? `${editSendersCount} saved — leave blank to keep`
                            : "Saved — leave blank to keep it"
                          : undefined
                      }
                      value={addValues[f.key] ?? ""}
                      onChange={(e) => {
                        const next = e.target.value;
                        setAddValues((v) => ({ ...v, [f.key]: next }));
                        if (next) setClearKeys((k) => k.filter((x) => x !== f.key));
                      }}
                      // A chat ID typed by hand counts once the box is left
                      // (never per keystroke: "1", "12"… are not senders).
                      onBlur={
                        addType === "telegram" && f.key === "chat_id"
                          ? () => setAddValues((v) => withPhoneChat(v))
                          : undefined
                      }
                      aria-label={label}
                      autoComplete="off"
                      className={`field text-sm ${f.secret ? "font-mono" : ""}`}
                    />
                    {editing &&
                      editSaved.includes(f.key) &&
                      (f.secret || HIDDEN_VALUE_KEYS.has(f.key)) && (
                        <p className="mt-1 text-[11px] leading-relaxed text-zinc-500">
                          {clearKeys.includes(f.key) ? (
                            <>
                              <span data-testid={`channel-clear-note-${f.key}`}>
                                The saved one will be removed when you save.
                              </span>{" "}
                              <button
                                type="button"
                                onClick={() =>
                                  setClearKeys((k) => k.filter((x) => x !== f.key))
                                }
                                className="text-accent-soft hover:underline"
                              >
                                Keep it
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              data-testid={`channel-clear-${f.key}`}
                              onClick={() => {
                                setClearKeys((k) => (k.includes(f.key) ? k : [...k, f.key]));
                                setAddValues((v) => ({ ...v, [f.key]: "" }));
                              }}
                              className="text-zinc-400 hover:text-zinc-200 hover:underline"
                            >
                              Remove the saved one
                            </button>
                          )}
                        </p>
                      )}
                    {help && (
                      <p className="mt-1 text-[11px] leading-relaxed text-zinc-500">{help}</p>
                    )}
                    {addType === "telegram" && f.key === "chat_id" && (
                      <div className="mt-2 space-y-2">
                        {detecting ? (
                          <p className="flex items-center gap-2 text-[12px] text-accent-soft">
                            <Radio size={13} className="animate-pulse" />
                            Now send your bot any message — watching…
                            <button
                              type="button"
                              onClick={stopDetect}
                              className="text-zinc-500 transition-colors hover:text-zinc-300"
                            >
                              stop
                            </button>
                          </p>
                        ) : (
                          <button
                            type="button"
                            onClick={startDetect}
                            disabled={!(addValues["token"] ?? "").trim()}
                            className="btn-ghost px-2.5 py-1.5 text-[12px] disabled:opacity-40"
                            title="Reads your bot's recent messages once to find your chat"
                          >
                            <Search size={13} /> Detect my chat ID
                          </button>
                        )}
                        {detectChats.length > 1 && (
                          <div className="flex flex-wrap gap-1.5">
                            {detectChats.map((c) => (
                              <button
                                key={c.id}
                                type="button"
                                onClick={() => {
                                  setAddValues((v) => withPhoneChat({ ...v, chat_id: String(c.id) }));
                                  setDetectChats([]);
                                }}
                                className="rounded-full border border-accent/30 bg-accent/[0.08] px-2.5 py-1 text-[11.5px] text-accent-soft transition-colors hover:bg-accent/[0.14]"
                              >
                                {c.label}
                              </button>
                            ))}
                          </div>
                        )}
                        {detectErr && (
                          <p role="alert" className="text-[11.5px] text-rose-300">{detectErr}</p>
                        )}
                        {detectNote && (
                          <p role="status" className="text-[11.5px] text-zinc-400">{detectNote}</p>
                        )}
                      </div>
                    )}
                  </div>
                  );
                };
                return (
                  <>
                    {primary.map(renderField)}
                    <div className="rounded-xl border border-white/[0.05] bg-white/[0.02]">
                      <button
                        type="button"
                        onClick={() => setAdvOpen((v) => !v)}
                        aria-expanded={advOpen}
                        className="flex w-full items-center gap-1.5 px-3 py-2 text-left text-[11px] uppercase tracking-[0.1em] text-zinc-400 transition-colors hover:text-accent-soft"
                      >
                        {advOpen ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                        Advanced
                        {advanced.length > 0 ? ` · two-way & extras (${advanced.length})` : ""}
                        {" · which alerts"}
                      </button>
                      {advOpen && (
                        <div className="space-y-3.5 border-t hairline px-3 py-3">
                          {advanced.map(renderField)}
                          <div>
                            <p className="mb-1.5 text-[12px] font-medium text-zinc-400">
                              Send this destination
                            </p>
                            <div className="grid gap-1.5 sm:grid-cols-2">
                              {DESTINATION_EVENT_OPTIONS.map((ev) => {
                                const on = addEvents.includes(ev.key);
                                return (
                                  <label
                                    key={ev.key}
                                    className={`flex cursor-pointer items-center gap-2 rounded-lg border p-2 text-[12px] transition-colors ${
                                      on
                                        ? "border-accent/25 bg-accent/[0.05] text-zinc-200"
                                        : "border-white/[0.06] text-zinc-500 hover:bg-white/[0.03]"
                                    }`}
                                  >
                                    <input
                                      type="checkbox"
                                      data-testid={`channel-event-${ev.key}`}
                                      checked={on}
                                      onChange={() =>
                                        setAddEvents((prev) =>
                                          prev.includes(ev.key)
                                            ? prev.filter((k) => k !== ev.key)
                                            : [...prev, ev.key],
                                        )
                                      }
                                      className="accent-accent"
                                    />
                                    {ev.label}
                                  </label>
                                );
                              })}
                            </div>
                            <p className="mt-1 text-[11px] text-zinc-600">
                              Everything ticked = all alerts (the default).
                            </p>
                          </div>
                        </div>
                      )}
                    </div>
                  </>
                );
              })()}

              {/* One-paste app setup: only for types that ship a manifest (slack). */}
              {selectedType?.manifest && (
                <div className="rounded-xl border border-white/[0.06] bg-white/[0.02]">
                  <button
                    type="button"
                    onClick={() => setManifestOpen((v) => !v)}
                    aria-expanded={manifestOpen}
                    className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left text-xs font-medium text-zinc-300 transition-colors hover:text-accent-soft"
                  >
                    <span className="inline-flex items-center gap-2">
                      <FileCode2 size={13} className="text-accent-soft/80" />
                      One-paste Slack app setup
                    </span>
                    {manifestOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                  </button>
                  {manifestOpen && (
                    <div className="space-y-2 border-t hairline px-3.5 pb-3.5 pt-2.5">
                      {selectedType.manifest_help && (
                        <p className="text-[11px] leading-relaxed text-zinc-500">
                          {selectedType.manifest_help}
                        </p>
                      )}
                      <div className="relative">
                        <pre className="max-h-72 overflow-auto rounded-xl border border-white/[0.06] bg-ink-900/80 px-3.5 py-3 font-mono text-[11px] leading-relaxed text-zinc-300">
                          {selectedType.manifest}
                        </pre>
                        <button
                          type="button"
                          onClick={copyManifest}
                          title="Copy the manifest YAML to your clipboard"
                          className="absolute right-2 top-2 inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-ink-950/90 px-2 py-1 text-[11px] font-medium text-zinc-400 transition-colors hover:border-accent/40 hover:text-accent-soft"
                        >
                          {manifestCopied ? (
                            <>
                              <Check size={12} className="text-emerald-300" /> Copied
                            </>
                          ) : (
                            <>
                              <Copy size={12} /> Copy
                            </>
                          )}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}

              <div className="flex items-center gap-2">
                <button
                  type="submit"
                  disabled={addBusy || !addName.trim() || !addType}
                  className="btn-accent"
                >
                  {addBusy ? (
                    <LoaderInline label={editing ? "Saving…" : "Adding…"} />
                  ) : editing ? (
                    <>
                      <Pencil size={14} /> Save changes
                    </>
                  ) : (
                    <>
                      <Plus size={14} /> Add destination
                    </>
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    stopDetect();
                    setDetectErr(null);
                    setDetectNote(null);
                    setDetectChats([]);
                    setShowAdd(false);
                    setEditing(null);
                    setAddError(null);
                    // An edit's alert choice must not ride into the next Add.
                    setAddEvents(DESTINATION_EVENT_OPTIONS.map((e) => e.key));
                  }}
                  className="btn-ghost"
                >
                  Cancel
                </button>
              </div>
              {addError && <ErrorNote>{addError}</ErrorNote>}
            </form>
          </Card>
          </div>
        </Reveal>
      )}

      {/* First-run walkthrough (v1.136.0, the LongTerm idiom): shown until one
          chat-enabled destination exists, then it gets out of the way for good
          — an onboarding panel that never leaves becomes furniture. Gated on a
          loaded list so it never flashes over an offline or still-loading page. */}
      {data && !channels.some((c) => c.chat_enabled) && (
        <Reveal>
          <div className="rounded-2xl border border-accent/15 bg-accent/[0.04] p-4">
            <div className="flex items-start gap-2.5">
              <Info size={15} className="mt-0.5 shrink-0 text-accent-soft" />
              <div className="min-w-0 space-y-3">
                <div>
                  <h3 className="text-[13px] font-semibold text-zinc-100">
                    Chat with Iron Jarvis from your phone
                  </h3>
                  <p className="mt-1 text-[12px] leading-relaxed text-zinc-400">
                    A destination doesn&apos;t have to be one-way. Turn on chat
                    and your Telegram bot becomes a real conversation with Iron
                    Jarvis — the same one you see on the desktop Chat page.
                  </p>
                </div>
                <ol className="space-y-2">
                  {[
                    {
                      t: "Add a Telegram destination",
                      d: "Create a bot with @BotFather, paste its token here, and use Detect my chat ID.",
                    },
                    {
                      // v1.353.0 (G56): no Advanced fold and no typed id —
                      // the switch sits under the chat ID and fills the list.
                      t: "Turn on “Chat with Iron Jarvis from this destination”",
                      d: "Tick it right under the chat ID. Your detected chat ID goes into the allowed senders for you; that list fails closed, so only the ids on it can talk to Iron Jarvis.",
                    },
                    {
                      t: "Message your bot",
                      d: "Replies come back on your phone, and the conversation appears in Chat on this desktop too.",
                    },
                  ].map((step, i) => (
                    <li key={step.t} className="flex gap-2.5">
                      <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full border border-accent/30 bg-accent/[0.08] text-[11px] font-semibold text-accent-soft">
                        {i + 1}
                      </span>
                      <span className="min-w-0">
                        <span className="block text-[12.5px] text-zinc-200">
                          {step.t}
                        </span>
                        <span className="block text-[11.5px] leading-snug text-zinc-500">
                          {step.d}
                        </span>
                      </span>
                    </li>
                  ))}
                </ol>
              </div>
            </div>
          </div>
        </Reveal>
      )}

      <Reveal>
        {/* v1.314.0: PageGrid (wave-1 carry-over) — 2 columns at lg as before. */}
        <PageGrid cols={2}>
          <Card title={`Destinations${channels.length ? ` · ${channels.length}` : ""}`} icon={<Radio size={15} />}>
            {loading && !data ? (
              <SkeletonRows rows={3} />
            ) : error && !data ? (
              <LoadFailedLine thing="Destinations" error={error} onRetry={reload} />
            ) : channels.length === 0 ? (
              <Empty icon={<Megaphone size={22} />}>
                No destinations configured yet. Click{" "}
                <span className="font-medium text-accent-soft">Add destination</span> to connect
                Slack, Discord, Telegram, or email.
              </Empty>
            ) : (
              <ul className="space-y-2">
                {channels.map((c) => (
                  <li
                    key={c.name}
                    className="flex items-center justify-between gap-2.5 rounded-xl border border-white/[0.05] bg-white/[0.02] px-3 py-2.5"
                  >
                    <div className="flex min-w-0 items-center gap-2.5">
                      {/* v1.118.0: the dot is a TEST RESULT, not decoration —
                          green = last real send delivered; rose = it failed;
                          zinc = never tested. Built-ins are ready by nature. */}
                      <span
                        className={`h-2 w-2 shrink-0 rounded-full ${
                          c.last_poll_error
                            ? "bg-rose-400"
                            : c.builtin || c.last_test_ok
                              ? "bg-emerald-400"
                              : c.last_test_ok === false
                                ? "bg-rose-400"
                                : "bg-zinc-600"
                        }`}
                      />
                      <div className="min-w-0">
                        <span className="flex items-center gap-2">
                          <span
                            className="truncate text-sm font-medium text-zinc-200"
                            title={c.name === TEST_LOG || c.name === "this-pc" ? `Name: ${c.name}` : undefined}
                          >
                            {destLabel(c.name)}
                          </span>
                          {c.name === TEST_LOG ? (
                            <Badge value="Test only" tone="amber" keepCase />
                          ) : (
                            c.type && <Badge value={c.type} tone="cyan" />
                          )}
                          {/* Two-way (v1.136.0): this destination also
                              LISTENS — with chat on, it's a full conversation
                              mirrored to the desktop Chat page. */}
                          {(c.chat_enabled || c.inbound_enabled) && (
                            <Badge value="two-way" tone="violet" />
                          )}
                        </span>
                        <span className="block text-[11px] text-zinc-500">
                          {c.name === "this-pc"
                            ? "Pops a notification on this device — no setup (desktop app)"
                            : c.name === TEST_LOG
                              ? "Keeps a copy inside the app for testing — nothing is sent anywhere"
                              : c.builtin
                              ? "Built-in — always available"
                              : c.last_test_ok
                                ? `Working — tested ${c.last_test_at ? timeAgo(c.last_test_at) : "earlier"}`
                                : c.last_test_ok === false
                                  ? "Failing: open Test for the fix"
                                  : "Untested: hit Test once"}
                          {(c.events?.length ?? 0) > 0 &&
                            ` · ${c.events!.length} alert kind${c.events!.length === 1 ? "" : "s"}`}
                          {c.chat_enabled && " · chat on"}
                        </span>
                        {/* v1.231.0 (AE8): a dead token used to read "Working —
                            tested 3 days ago" forever; the daemon's last failed
                            poll now lands on the row, with the fix in its words. */}
                        {/* v1.427.6: two-way is on but cannot hear the user
                            (an empty allowlist, no app token…), said where the
                            user looks — not only in the logs. */}
                        {c.two_way_note && (
                          <span
                            data-testid={`channel-two-way-note-${c.name}`}
                            className="block text-[11px] text-tone-warn"
                          >
                            {c.two_way_note}
                          </span>
                        )}
                        {/* v1.444.0: what Slack has sent since the socket
                            connected, and where Jarvis answers. A connected
                            socket that has heard nothing used to look exactly
                            like one that works. */}
                        {!c.two_way_note && c.listening?.words && (
                          <span
                            data-testid={`channel-listening-${c.name}`}
                            className={`block text-[11px] ${
                              c.listening.tone === "warn" ? "text-tone-warn" : "text-zinc-400"
                            }`}
                          >
                            {c.listening.words}
                            {c.listening.last_message_at
                              ? ` Last message from you: ${timeAgo(c.listening.last_message_at)}.`
                              : ""}
                          </span>
                        )}
                        {c.last_poll_error && (
                          <span
                            data-testid={`channel-poll-error-${c.name}`}
                            className="block text-[11px] text-tone-danger"
                          >
                            Not listening — {c.last_poll_error}
                            {c.last_poll_error_at ? ` (${timeAgo(c.last_poll_error_at)})` : ""}
                          </span>
                        )}
                      </div>
                    </div>
                    {!(c.builtin ?? BUILTIN.has(c.name)) && (
                      <div className="flex shrink-0 items-center gap-1.5">
                        {/* v1.447.0 (calm sweep): Edit and Delete are the row's
                            pencil and trash (named in words, a tip on hover or
                            focus; Delete still two presses). Test stays words. */}
                        <IconButton
                          label="Edit"
                          tip={`Edit ${c.name}`}
                          testId={`channel-edit-${c.name}`}
                          icon={<Pencil size={14} aria-hidden />}
                          onClick={() => openEdit(c)}
                        />
                        <button
                          type="button"
                          onClick={() => void testChannel(c.name)}
                          disabled={testBusyIds.has(c.name)}
                          title={`Send a real test message through ${c.name}`}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.08] px-2.5 py-1 text-xs font-medium text-accent-soft transition-colors hover:bg-accent/[0.14] disabled:opacity-50"
                        >
                          {testBusyIds.has(c.name) ? (
                            <LoaderInline label="Testing…" />
                          ) : (
                            <>
                              <Send size={13} /> Test
                            </>
                          )}
                        </button>
                        <ConfirmButton
                          onConfirm={() => deleteChannel(c.name)}
                          confirmLabel="Delete?"
                          icon={<Trash2 size={14} aria-hidden />}
                          testId={`channel-delete-${c.name}`}
                          title={`Delete destination ${c.name}`}
                        />
                      </div>
                    )}
                    {(c.builtin ?? BUILTIN.has(c.name)) && c.name === "this-pc" && (
                      <button
                        type="button"
                        onClick={() => void testChannel(c.name)}
                        disabled={testBusyIds.has(c.name)}
                        title="Pop a test notification on this device right now"
                        className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.08] px-2.5 py-1 text-xs font-medium text-accent-soft transition-colors hover:bg-accent/[0.14] disabled:opacity-50"
                      >
                        {testBusyIds.has(c.name) ? (
                          <LoaderInline label="Testing…" />
                        ) : (
                          <>
                            <Send size={13} /> Test
                          </>
                        )}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {testResult && (
              <div className="mt-3 space-y-2">
                {testResult.ok ? (
                  <SuccessNote>
                    Test message delivered — check {destLabel(testResult.name)}.
                  </SuccessNote>
                ) : (
                  <>
                    <ErrorNote>
                      Test to {destLabel(testResult.name)} failed
                      {testResult.detail ? ` — ${testResult.detail}` : "."}
                    </ErrorNote>
                    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-accent/15 bg-accent/[0.04] px-3 py-2 text-[12px] text-zinc-300">
                      <Lightbulb size={13} className="shrink-0 text-accent-soft" />
                      <span className="min-w-0 flex-1">
                        Fix it fast: {tipFor(testResult.detail)}
                      </span>
                      <button
                        type="button"
                        onClick={() => openEditByName(testResult.name)}
                        className="inline-flex items-center gap-1 rounded-lg border border-accent/30 bg-accent/[0.08] px-2 py-1 text-[11px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.14]"
                      >
                        <Pencil size={12} /> Edit {testResult.name}
                      </button>
                    </div>
                  </>
                )}
              </div>
            )}
            {listError && (
              <div className="mt-3">
                <ErrorNote>{listError}</ErrorNote>
              </div>
            )}
          </Card>

          <Card title="Send test message" icon={<Send size={15} />}>
            <form onSubmit={send} className="space-y-3.5">
              <div>
                <label htmlFor={`${fid}-message`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                  Message
                </label>
                <textarea
                  id={`${fid}-message`}
                  value={message}
                  onChange={(e) => setMessage(e.target.value)}
                  rows={3}
                  placeholder="Hello from Iron Jarvis…"
                  className="field resize-y"
                />
              </div>
              <div>
                <label htmlFor={`${fid}-dest`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                  Destination
                </label>
                {/* v1.314.0: our concept is a destination (VOCABULARY.md);
                    option VALUES stay the destination names the API takes. */}
                <select id={`${fid}-dest`} aria-label="Destination" value={channel} onChange={(e) => setChannel(e.target.value)} className="field">
                  <option value="">All destinations</option>
                  {channels.map((c) => (
                    <option key={c.name} value={c.name}>
                      {destLabel(c.name)}
                    </option>
                  ))}
                </select>
              </div>
              <button type="submit" disabled={busy || !message.trim()} className="btn-accent">
                {busy ? <LoaderInline label="Sending…" /> : <><Send size={14} /> Send</>}
              </button>
              {formError && <ErrorNote>{formError}</ErrorNote>}
            </form>

            {results && (
              <div className="mt-4 space-y-2">
                <div className="text-[12px] font-medium text-zinc-400">Result</div>
                {results.length === 0 ? (
                  <Empty>No destination answered.</Empty>
                ) : (
                  results.map((r) => (
                    <div
                      key={r.name}
                      className="flex items-start justify-between gap-3 rounded-xl border border-white/[0.05] bg-white/[0.02] px-3 py-2.5"
                    >
                      <div className="min-w-0">
                        <span
                          className="text-sm font-medium text-zinc-200"
                          title={r.name === TEST_LOG ? `Name: ${r.name}` : undefined}
                        >
                          {destLabel(r.name)}
                        </span>
                        <div className="truncate text-xs text-zinc-500">{r.detail}</div>
                      </div>
                      {r.ok === null ? (
                        <Badge value="sent" tone="slate" />
                      ) : (
                        <Badge value={r.ok ? "ok" : "failed"} tone={r.ok ? "green" : "red"} />
                      )}
                    </div>
                  ))
                )}
              </div>
            )}
          </Card>
        </PageGrid>
      </Reveal>
      {/* 17-a: the bell rows a kind of notice can be stopped from. */}
      <Reveal>
        <BellNotices refreshKey={bellRefreshKey} />
      </Reveal>
    </PageShell>
  );
}
