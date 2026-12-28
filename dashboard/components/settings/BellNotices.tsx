"use client";

/**
 * 17-a (build-out plan R1.8; "Every new notice: its cap and its off switch":
 * the night review's off switch is a Notifications row). The bell rows a kind
 * of notice can be stopped from, drawn on the Notifications card. It is the
 * Settings page's ONE control for each key below (SettingsHome
 * CONTROLLED_IN_SECTION), so Settings › Connections shows no second
 * "Notifications" heading beside the card; the schema row still serves chat
 * ("stop telling me about the night review"), Settings search and
 * `?focus=<key>`, which open this card. A press saves through THE writer
 * (`PUT /settings/values`), so the change has Undo in the ledger like one
 * made in chat.
 *
 * 17-b (R3.22, D-17.3): a second card, "On your phone", holds the night
 * review's phone message (`night_review_phone`): OFF until the owner turns
 * it on (not set reads off), the count only. The bell switch also stops the
 * line under the next chat reply (the same notice, read in either place).
 * The card names where the message goes ("the service is named", the master
 * plan's notice table): the daemon's own list (`GET /improvements/night/phone`,
 * the list the send itself reads), with any destination limited to chosen
 * alerts said as left out.
 *
 * 36-c (R4.42): a third card, "On this PC", holds Quick Ask's notice
 * (`quick_ask_notice`): a Quick Ask answer that finished while its window was
 * closed always gets a small dot; this switch ADDS a notice and a taskbar
 * flash, once per answer. OFF until the owner turns it on (not set reads off).
 * The desktop app reads it at the answer's end.
 */
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Bell, Monitor, Smartphone } from "lucide-react";
import { get, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { useRecordChanged } from "@/lib/recordChanged";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { Card, ErrorNote } from "@/components/ui";

export interface BellSwitch {
  key: string;
  label: string;
  hint: string;
  /** What a value never set reads as (the setting's own default). */
  defaultOn: boolean;
  /** The card it is drawn on. */
  where: "bell" | "phone" | "pc";
}

/** The schema rows' own words (`settings/schema.py`). */
export const BELL_SWITCHES: readonly BellSwitch[] = [
  {
    key: "night_review_notice",
    label: "Tell me in the bell what the night review found",
    hint:
      "One row in the bell the morning after the night review made suggestions or found a change you " +
      "accepted that may be making things worse, and one line under your next chat reply about its " +
      "suggestions until you read either. Off: they still wait in Improvements, and nothing rings.",
    defaultOn: true,
    where: "bell",
  },
  {
    key: "night_review_phone",
    label: "Send the night review's count to my phone",
    hint:
      "One message the morning after the night review made suggestions or found a change you accepted " +
      "that may be making things worse: how many of each, never what they say or which change. It goes " +
      "to each of your destinations except This PC and any you limited to chosen alerts; the " +
      "Notifications card names them. Off until you turn it on.",
    defaultOn: false,
    where: "phone",
  },
  {
    key: "remote_asks",
    label: "Remote: send asks for my OK to my phone",
    hint:
      "On: when a chat, a coding session or any other work needs your OK, the ask also goes to your " +
      "destinations (Slack, Telegram, email), and you can answer it there. Off: asks wait in Iron " +
      "Jarvis only, and nothing about them is sent. Asks that must be read where they are answered " +
      "(a push, a spend, a page click that pays or sends) never go, on or off. Off until you turn it on. " +
      "The Remote switch beside the model name in a coding session changes the same setting.",
    defaultOn: false,
    where: "phone",
  },
  {
    key: "quick_ask_notice",
    label: "Tell me when a quick answer is ready",
    hint:
      "When a Quick Ask answer finishes while its window is closed, the desktop app shows a notice, " +
      "“Your quick answer is ready”, and flashes the main window's taskbar button while that window is " +
      "open: once for each answer, and the notice holds no words from the chat. Off: only the small dot " +
      "on the tray icon (and on the main window's taskbar button) says so, and the Quick Ask key opens " +
      "the answer. Off until you turn it on.",
    defaultOn: false,
    where: "pc",
  },
];

export const BELL_CARD_TITLE = "In the bell";
/** 17-b: the card of the kinds that may reach the phone. */
export const PHONE_CARD_TITLE = "On your phone";
/** 36-c: the card of what the desktop app shows on this PC itself. */
export const PC_CARD_TITLE = "On this PC";
export const BELL_SAVE_FAILED = "Couldn't change the setting. Try again.";

const WALKAWAY_SWITCH: BellSwitch = {
  key: "walkaway_notices",
  label: "Tell me on my phone when a Swarm or Office file finishes",
  hint:
    "Sends a short summary to your phone destinations when a Swarm run or audited Office file finishes. " +
    "Respects Local only and quiet hours below.",
  defaultOn: true,
  where: "phone",
};

const WALKAWAY_LOCAL_PING_SWITCH: BellSwitch = {
  key: "walkaway_local_ping",
  label: "Send a bare ping when a Local only task finishes",
  hint:
    "When on, finished Local only work sends only a generic ping to your phone destinations " +
    "(no title, file names, or details). Off by default so Local only work sends nothing off this PC.",
  defaultOn: false,
  where: "phone",
};

function saveErrorMessage(err: unknown): string {
  if (
    err &&
    typeof err === "object" &&
    "status" in err &&
    typeof (err as { status?: unknown }).status === "number" &&
    "message" in err &&
    typeof (err as { message?: unknown }).message === "string"
  ) {
    const msg = (err as { message: string }).message.trim();
    if (msg) return msg;
  }
  return BELL_SAVE_FAILED;
}

function readQuietHours(values: Record<string, unknown>): {
  enabled: boolean;
  start: string;
  end: string;
} {
  const comm =
    values.comm && typeof values.comm === "object"
      ? (values.comm as Record<string, unknown>)
      : null;
  const qh =
    comm?.quiet_hours && typeof comm.quiet_hours === "object"
      ? (comm.quiet_hours as Record<string, unknown>)
      : null;
  const enabled =
    typeof values.quiet_hours_enabled === "boolean"
      ? values.quiet_hours_enabled
      : typeof qh?.enabled === "boolean"
        ? qh.enabled
        : false;
  const start =
    typeof values.quiet_hours_start === "string" && values.quiet_hours_start.trim()
      ? values.quiet_hours_start.trim()
      : typeof qh?.start === "string" && qh.start.trim()
        ? qh.start.trim()
        : "22:00";
  const end =
    typeof values.quiet_hours_end === "string" && values.quiet_hours_end.trim()
      ? values.quiet_hours_end.trim()
      : typeof qh?.end === "string" && qh.end.trim()
        ? qh.end.trim()
        : "07:00";
  return { enabled, start, end };
}

/** 17-b: where the night review's phone message goes (the daemon's list). */
export const PHONE_TARGETS_PATH = "/improvements/night/phone";

export interface PhoneDestination {
  name: string;
  /** The destination's service ("slack", "telegram", ...). */
  service: string;
}

export interface PhoneTargets {
  to: PhoneDestination[];
  /** Destinations limited to chosen alerts, which did not choose this one. */
  left_out: PhoneDestination[];
}

const SERVICE_WORDS: Record<string, string> = {
  slack: "Slack",
  telegram: "Telegram",
  discord: "Discord",
  email: "Email",
};

/** `raw` as the daemon's list, or null when it is not that shape. */
export function decodePhoneTargets(raw: unknown): PhoneTargets | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as { to?: unknown; left_out?: unknown };
  const rows = (v: unknown): PhoneDestination[] | null => {
    if (!Array.isArray(v)) return null;
    const out: PhoneDestination[] = [];
    for (const d of v) {
      if (!d || typeof d !== "object") return null;
      const { name, service } = d as { name?: unknown; service?: unknown };
      if (typeof name !== "string" || !name || typeof service !== "string") return null;
      out.push({ name, service });
    }
    return out;
  };
  const to = rows(r.to);
  const leftOut = rows(r.left_out);
  return to && leftOut ? { to, left_out: leftOut } : null;
}

/** "Iron-Jarvis (Slack)": the destination's name and its service. */
export function destinationWords(d: PhoneDestination): string {
  const service = SERVICE_WORDS[d.service] ?? (d.service ? d.service[0].toUpperCase() + d.service.slice(1) : "");
  return service && service.toLowerCase() !== d.name.toLowerCase() ? `${d.name} (${service})` : d.name;
}

/** The line under the phone switch: where it goes, or that nothing can take it. */
export function phoneTargetsLine(t: PhoneTargets): string {
  if (t.to.length === 0) return "No destination to send it to yet. Add one above.";
  return `Goes to: ${t.to.map(destinationWords).join(", ")}.`;
}

/** The destinations limited to chosen alerts, said as left out ("" = none). */
export function phoneLeftOutLine(t: PhoneTargets): string {
  if (t.left_out.length === 0) return "";
  const one = t.left_out.length === 1;
  return `Left out: ${t.left_out.map(destinationWords).join(", ")} (${one ? "it gets" : "they get"} only the alerts you chose).`;
}

/** Is `sw` on, given the saved values (a value never set reads as its default)? */
export function switchOn(sw: BellSwitch, values: Record<string, unknown>): boolean {
  const v = values[sw.key];
  return typeof v === "boolean" ? v : sw.defaultOn;
}

const CARDS: readonly { where: BellSwitch["where"]; title: string; icon: ReactNode; testId: string }[] = [
  { where: "bell", title: BELL_CARD_TITLE, icon: <Bell size={15} />, testId: "bell-notices" },
  { where: "phone", title: PHONE_CARD_TITLE, icon: <Smartphone size={15} />, testId: "phone-notices" },
  { where: "pc", title: PC_CARD_TITLE, icon: <Monitor size={15} />, testId: "pc-notices" },
];

export function BellNotices({ refreshKey }: { refreshKey?: number } = {}) {
  const epoch = useDaemonEpoch();
  // null = not read yet, or unreadable: a switch whose state is unknown is
  // not drawn (it could show the wrong side).
  const [values, setValues] = useState<Record<string, unknown> | null>(null);
  const [loadError, setLoadError] = useState<FailureLike | null>(null);
  // Best-effort live schema labels/hints/defaults; falls back to BELL_SWITCHES.
  const [schemaMeta, setSchemaMeta] = useState<
    Record<string, { label?: string; help?: string; defaultOn?: boolean }>
  >({});
  // 17-b: where the phone message goes; null = not read (no line drawn).
  const [targets, setTargets] = useState<PhoneTargets | null>(null);
  const [busyKeys, setBusyKeys] = useState<Set<string>>(() => new Set());
  const busyKeysRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  // The failed save's line, under the card whose switch it was.
  const [problem, setProblem] = useState<{ where: BellSwitch["where"]; text: string } | null>(null);
  const [qhStart, setQhStart] = useState("22:00");
  const [qhEnd, setQhEnd] = useState("07:00");
  const [qhNote, setQhNote] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    const seq = ++seqRef.current;
    try {
      const r = await get<{ values?: Record<string, unknown> }>("/settings/values");
      if (!mountedRef.current || seq !== seqRef.current) return;
      const vals = r?.values ?? {};
      setLoadError(null);
      setValues(vals);
      const qh = readQuietHours(vals);
      setQhStart(qh.start);
      setQhEnd(qh.end);
    } catch (e) {
      if (!mountedRef.current || seq !== seqRef.current) return;
      if ((e as { status?: unknown } | null)?.status === 404) {
        setLoadError(null);
      } else {
        setLoadError(failureOf(e));
      }
      setValues((cur) => cur);
      return;
    }
    try {
      const s = await get<{
        settings?: { key?: string; label?: string; help?: string; default?: unknown }[];
      }>("/settings/schema");
      if (!mountedRef.current || seq !== seqRef.current) return;
      const meta: Record<string, { label?: string; help?: string; defaultOn?: boolean }> = {};
      for (const row of s?.settings ?? []) {
        if (!row?.key) continue;
        meta[row.key] = {
          label: typeof row.label === "string" && row.label ? row.label : undefined,
          help: typeof row.help === "string" && row.help ? row.help : undefined,
          defaultOn: typeof row.default === "boolean" ? row.default : undefined,
        };
      }
      setSchemaMeta(meta);
    } catch {
      /* fall back silently to exported BELL_SWITCHES */
    }
    try {
      const t = decodePhoneTargets(await get<unknown>(PHONE_TARGETS_PATH));
      if (!mountedRef.current || seq !== seqRef.current) return;
      setTargets(t);
    } catch {
      if (mountedRef.current && seq === seqRef.current) setTargets(null);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, refreshKey, epoch]);

  useRecordChanged("setting", () => {
    void load();
  });

  async function press(sw: BellSwitch, on: boolean) {
    if (busyKeysRef.current.has(sw.key)) return;
    busyKeysRef.current.add(sw.key);
    setBusyKeys(new Set(busyKeysRef.current));
    setProblem(null);
    try {
      await put("/settings/values", { values: { [sw.key]: on } });
      if (!mountedRef.current) return;
      setValues((v) => ({ ...(v ?? {}), [sw.key]: on }));
    } catch (err) {
      if (mountedRef.current) setProblem({ where: sw.where, text: saveErrorMessage(err) });
    } finally {
      busyKeysRef.current.delete(sw.key);
      if (mountedRef.current) setBusyKeys(new Set(busyKeysRef.current));
    }
  }

  async function saveQuietHours(
    nextEnabled: boolean,
    nextStart = qhStart,
    nextEnd = qhEnd,
    source: "toggle" | "hours" = "toggle",
  ) {
    if (busyKeysRef.current.has("quiet_hours")) return;
    busyKeysRef.current.add("quiet_hours");
    setBusyKeys(new Set(busyKeysRef.current));
    setProblem(null);
    setQhNote(null);
    try {
      await put("/settings/values", {
        values: {
          quiet_hours_enabled: nextEnabled,
          quiet_hours_start: nextStart,
          quiet_hours_end: nextEnd,
        },
      });
      if (!mountedRef.current) return;
      setValues((v) => ({
        ...(v ?? {}),
        quiet_hours_enabled: nextEnabled,
        quiet_hours_start: nextStart,
        quiet_hours_end: nextEnd,
      }));
      if (source === "hours") {
        setQhNote(
          nextEnabled
            ? `Quiet hours saved (${nextStart}–${nextEnd}).`
            : `Quiet hours window saved (${nextStart}–${nextEnd}). Turn on Quiet hours to apply it.`,
        );
      } else {
        setQhNote(nextEnabled ? `Quiet hours saved (${nextStart}–${nextEnd}).` : "Quiet hours turned off.");
      }
    } catch (err) {
      if (mountedRef.current) setProblem({ where: "phone", text: saveErrorMessage(err) });
    } finally {
      busyKeysRef.current.delete("quiet_hours");
      if (mountedRef.current) setBusyKeys(new Set(busyKeysRef.current));
    }
  }

  if (values === null) {
    if (!loadError) return null;
    return (
      <Card>
        <LoadFailedLine
          thing="Notification settings"
          error={loadError}
          onRetry={() => void load()}
          testId="bell-notices-load-failed"
        />
      </Card>
    );
  }
  const qh = readQuietHours(values);
  const resolvedWalkaway: BellSwitch = {
    ...WALKAWAY_SWITCH,
    label: schemaMeta[WALKAWAY_SWITCH.key]?.label ?? WALKAWAY_SWITCH.label,
    hint: schemaMeta[WALKAWAY_SWITCH.key]?.help ?? WALKAWAY_SWITCH.hint,
    defaultOn: schemaMeta[WALKAWAY_SWITCH.key]?.defaultOn ?? WALKAWAY_SWITCH.defaultOn,
  };
  const resolvedLocalPing: BellSwitch = {
    ...WALKAWAY_LOCAL_PING_SWITCH,
    label: schemaMeta[WALKAWAY_LOCAL_PING_SWITCH.key]?.label ?? WALKAWAY_LOCAL_PING_SWITCH.label,
    hint: schemaMeta[WALKAWAY_LOCAL_PING_SWITCH.key]?.help ?? WALKAWAY_LOCAL_PING_SWITCH.hint,
    defaultOn: schemaMeta[WALKAWAY_LOCAL_PING_SWITCH.key]?.defaultOn ?? WALKAWAY_LOCAL_PING_SWITCH.defaultOn,
  };
  const walkawayOn = switchOn(resolvedWalkaway, values);
  const walkawayLocalPingOn = switchOn(resolvedLocalPing, values);
  return (
    <>
      {CARDS.map((card) => (
        <Card key={card.where} title={card.title} icon={card.icon}>
          <ul className="space-y-3" data-testid={card.testId}>
            {BELL_SWITCHES.filter((sw) => sw.where === card.where).map((sw) => {
              const live = schemaMeta[sw.key];
              const resolved: BellSwitch = {
                ...sw,
                label: live?.label ?? sw.label,
                hint: live?.help ?? sw.hint,
                defaultOn: live?.defaultOn ?? sw.defaultOn,
              };
              const on = switchOn(resolved, values);
              return (
                <li key={resolved.key} className="flex items-start gap-3">
                  <button
                    type="button"
                    role="switch"
                    aria-checked={on}
                    aria-label={resolved.label}
                    data-testid={`bell-switch-${resolved.key}`}
                    disabled={busyKeys.has(resolved.key)}
                    onClick={() => void press(resolved, !on)}
                    className={`relative mt-0.5 h-[18px] w-8 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
                      on ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
                    }`}
                  >
                    <span
                      className={`absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all ${
                        on ? "left-[0.95rem] bg-accent" : "left-[3px] bg-zinc-400"
                      }`}
                    />
                  </button>
                  <span className="min-w-0">
                    <span className="block text-[13px] text-zinc-200">{resolved.label}</span>
                    <span className="block text-[12px] leading-relaxed text-zinc-500">{resolved.hint}</span>
                    {resolved.key === "night_review_phone" && targets && (
                      <span className="block break-words text-[12px] leading-relaxed text-zinc-400" data-testid="phone-targets">
                        {phoneTargetsLine(targets)}
                        {phoneLeftOutLine(targets) && ` ${phoneLeftOutLine(targets)}`}
                      </span>
                    )}
                  </span>
                </li>
              );
            })}
            {card.where === "phone" && (
              <>
                <li className="flex items-start gap-3">
                  <button
                    type="button"
                    role="switch"
                    aria-checked={walkawayOn}
                    aria-label={resolvedWalkaway.label}
                    data-testid="bell-switch-walkaway_notices"
                    disabled={busyKeys.has(resolvedWalkaway.key)}
                    onClick={() => void press(resolvedWalkaway, !walkawayOn)}
                    className={`relative mt-0.5 h-[18px] w-8 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
                      walkawayOn ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
                    }`}
                  >
                    <span
                      className={`absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all ${
                        walkawayOn ? "left-[0.95rem] bg-accent" : "left-[3px] bg-zinc-400"
                      }`}
                    />
                  </button>
                  <span className="min-w-0">
                    <span className="block text-[13px] text-zinc-200">{resolvedWalkaway.label}</span>
                    <span className="block text-[12px] leading-relaxed text-zinc-500">{resolvedWalkaway.hint}</span>
                  </span>
                </li>
                <li className="flex items-start gap-3">
                  <button
                    type="button"
                    role="switch"
                    aria-checked={walkawayLocalPingOn}
                    aria-label={resolvedLocalPing.label}
                    data-testid="bell-switch-walkaway_local_ping"
                    disabled={busyKeys.has(resolvedLocalPing.key)}
                    onClick={() => void press(resolvedLocalPing, !walkawayLocalPingOn)}
                    className={`relative mt-0.5 h-[18px] w-8 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
                      walkawayLocalPingOn ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
                    }`}
                  >
                    <span
                      className={`absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all ${
                        walkawayLocalPingOn ? "left-[0.95rem] bg-accent" : "left-[3px] bg-zinc-400"
                      }`}
                    />
                  </button>
                  <span className="min-w-0">
                    <span className="block text-[13px] text-zinc-200">{resolvedLocalPing.label}</span>
                    <span className="block text-[12px] leading-relaxed text-zinc-500">{resolvedLocalPing.hint}</span>
                  </span>
                </li>
                <li className="border-t border-white/[0.06] pt-3" data-testid="bell-quiet-hours">
                  <div className="flex items-start gap-3">
                    <button
                      type="button"
                      role="switch"
                      aria-checked={qh.enabled}
                      aria-label="Quiet hours"
                      data-testid="bell-switch-quiet_hours_enabled"
                      disabled={busyKeys.has("quiet_hours")}
                      onClick={() => void saveQuietHours(!qh.enabled, qhStart, qhEnd, "toggle")}
                      className={`relative mt-0.5 h-[18px] w-8 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
                        qh.enabled ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
                      }`}
                    >
                      <span
                        className={`absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all ${
                          qh.enabled ? "left-[0.95rem] bg-accent" : "left-[3px] bg-zinc-400"
                        }`}
                      />
                    </button>
                    <div className="min-w-0 flex-1 space-y-2">
                      <div>
                        <span className="block text-[13px] text-zinc-200">Quiet hours</span>
                        <span className="block text-[12px] leading-relaxed text-zinc-500">
                          Pause walk-away phone summaries during these local hours.
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-2 text-xs text-zinc-300">
                        <label className="inline-flex items-center gap-1.5">
                          <span className="text-zinc-400">From</span>
                          <input
                            type="time"
                            value={qhStart}
                            onChange={(e) => setQhStart(e.target.value)}
                            aria-label="Quiet hours start"
                            data-testid="bell-quiet-hours-start"
                            className="field w-28 py-1 text-xs"
                          />
                        </label>
                        <label className="inline-flex items-center gap-1.5">
                          <span className="text-zinc-400">to</span>
                          <input
                            type="time"
                            value={qhEnd}
                            onChange={(e) => setQhEnd(e.target.value)}
                            aria-label="Quiet hours end"
                            data-testid="bell-quiet-hours-end"
                            className="field w-28 py-1 text-xs"
                          />
                        </label>
                        <button
                          type="button"
                          disabled={busyKeys.has("quiet_hours")}
                          onClick={() => void saveQuietHours(qh.enabled, qhStart, qhEnd, "hours")}
                          data-testid="bell-quiet-hours-save"
                          className="btn-ghost btn-sm"
                        >
                          Save hours
                        </button>
                      </div>
                      {qhNote && (
                        <p role="status" className="text-[11px] text-tone-success">
                          {qhNote}
                        </p>
                      )}
                    </div>
                  </div>
                </li>
              </>
            )}
          </ul>
          {problem?.where === card.where && (
            <div className="mt-3">
              <ErrorNote>{problem.text}</ErrorNote>
            </div>
          )}
        </Card>
      ))}
    </>
  );
}
