/**
 * Settings cards in chat (calm UI redesign S3/S4) — the wire shape and its
 * WHITELIST decoder. Kept outside lib/api.ts (which ~70 test files mock
 * wholesale) and outside useChatStream so both chat lanes decode identically.
 *
 * The daemon sends `config_cards` on every turn (possibly empty):
 *   { kind: "change", key, label, old, new, restart, change_id }
 *   { kind: "secret", name, label, help, why, request_id }
 *   { kind: "rehearsal", rehearsal_id, subject_kind, name } (leap 06-a)
 *   { kind: "stack", plan_id, documents, … }  (v1.564.0: lib/stackPlan)
 *   { kind: "folder_sort", plan_id, rows, … }  (idea 31-b: lib/folderSort)
 *   { kind: "recording", recording_id, status, … }  (idea 33-a: lib/recording)
 *   { kind: "sign_in", name, company, address }  (next leaps 45-c)
 * A secret card never carries a value — the model never had one.
 */

import { decodeRecordingCard, type RecordingCard } from "./recording";
import { decodeFolderSortCard, type FolderSortCard } from "./folderSort";
import { decodeStackCard, type StackCard } from "./stackPlan";

export interface ConfigChangeCard {
  kind: "change";
  /** Redesign S5: a RECORD's change names itself ("Schedule changed",
   *  "Workflow removed"); absent on a setting's card ("Setting changed"). */
  title?: string;
  key: string;
  label: string;
  old: unknown;
  new: unknown;
  /** v1.448.0 (Wave A, A3): the option's DISPLAY NAME for `old` / `new`
   *  when the setting's row has one ("Ask before commands", "Daylight",
   *  "Claude Code"); absent for free text, a number, a switch. The card
   *  shows the name, never the wire value. */
  old_label?: string;
  new_label?: string;
  restart?: boolean;
  change_id: string;
  /** Set on the message once the user pressed Undo. */
  undone?: boolean;
  /** Wave 3 group G review: what the Undo REALLY did when that was not
   *  "put it back as it was" (a made project ARCHIVED because work was filed
   *  in it, a change that was already undone) — the daemon's own words, so
   *  the card never claims more than the Undo did. */
  undone_note?: string;
  /** Leap 05-a: a rule's card says When, Do, Where it works and Limits —
   *  the daemon's words (composed by code, triggers/starts.describe). */
  rule?: RuleCardLines;
  /** Leap 06-c: a rule, schedule or goal Jarvis just made that waits to be
   *  kept: the card's "Ready to rehearse" section (Rehearse is its main
   *  button; Keep it without rehearsing and Undo are text buttons). */
  rehearse?: ReadyToRehearse;
  /** Set on the message once Keep it without rehearsing was pressed. */
  kept_live?: boolean;
}

/** Leap 06-c: what a record that waits to be kept shows on its card. */
export interface ReadyToRehearse {
  kind: "rule" | "schedule" | "goal";
  id: string;
  name: string;
  /** "rehearse_next" | "rehearse_first". */
  mode: string;
  /** "Ready to rehearse". */
  title: string;
  /** What it waits for, in the daemon's words. */
  words: string;
}

/** Whitelisted and cut; null for anything that is not one. */
export function decodeReadyToRehearse(raw: unknown): ReadyToRehearse | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const kind = r.kind === "rule" || r.kind === "schedule" || r.kind === "goal" ? r.kind : null;
  const id = typeof r.id === "string" ? r.id.trim().slice(0, 80) : "";
  if (!kind || !id) return null;
  const cut = (v: unknown, n: number) => (typeof v === "string" ? v.trim().slice(0, n) : "");
  return {
    kind,
    id,
    name: cut(r.name, 120),
    mode: cut(r.mode, 40),
    title: cut(r.title, 60) || "Ready to rehearse",
    words: cut(r.words, 400),
  };
}

/** Leap 05-a: the four lines of a rule's card (and of its row on Rules). */
export interface RuleCardLines {
  when: string;
  does: string;
  where: string;
  limits: string;
}

/** The four lines, whitelisted and cut; null unless at least one is there. */
export function decodeRuleLines(raw: unknown): RuleCardLines | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const cut = (v: unknown) => (typeof v === "string" ? v.trim().slice(0, 400) : "");
  const out = { when: cut(r.when), does: cut(r.does), where: cut(r.where), limits: cut(r.limits) };
  return out.when || out.does || out.where || out.limits ? out : null;
}

export interface SecretRequestCard {
  kind: "secret";
  name: string;
  label: string;
  help?: string;
  why?: string;
  request_id: string;
  /** Set on the message once saved: "stored" | "replaced" (never a value). */
  saved?: "stored" | "replaced";
  /** The ledger action of the save, for its Undo. */
  action_id?: string;
  undone?: boolean;
}

/** Next leaps 43-a: a model download chat started (`model_download`). The
 *  card reads the download's progress live (events) and has Cancel; what it
 *  carries is only what the approval card already showed. */
export interface ModelDownloadCard {
  kind: "download";
  id: string;
  node_id: string;
  model: string;
  name: string;
  server: string;
  source: string;
  size_words: string;
  free_after_words: string;
  bytes_total: number | null;
  /** 43-c (fourth review): the pairing a download on another computer runs
   *  through (absent for this computer's own), so the card can say what
   *  this computer knows of that computer whatever happened since. */
  pairing?: string;
}

/** Next leaps 43-d: a model try chat started (`model_try`). The card reads
 *  the questions and both answers from `GET /chat/try-model/{id}` itself
 *  (components/fleet/ModelTryCard); it carries only which try it is. */
export interface ModelTryConfigCard {
  kind: "try";
  id: string;
  thread_id: string;
  model: string;
  name: string;
  server: string;
  /** The model menu's choice ("provider::model") for "Use this model". */
  choice: string;
  total: number;
}

/** Leap 06-a: "rehearse it" — the rehearsal's report card. The card reads
 *  `GET /rehearsals/{id}` itself (components/RehearsalReport). */
export interface RehearsalCard {
  kind: "rehearsal";
  rehearsal_id: string;
  /** "rule" | "schedule" | "workflow" | "goal". */
  subject_kind: string;
  name: string;
}

/** Next leaps 45-c: an extension added from chat that signs in on its
 *  company's own page. `address` is that page, started by the chat's tool
 *  after its card ("" when it could not start: the press asks again); the
 *  card opens it once by itself (`opened` is set then, so a reload never
 *  opens it again) and says which tools are ready once signed in. Never a
 *  token: the daemon keeps it in its vault. */
export interface SignInConfigCard {
  kind: "sign_in";
  name: string;
  company: string;
  address: string;
  /** Set on the message once its page was opened. */
  opened?: boolean;
}

/** The company's page, kept only when it is an https address (or this PC's
 *  own loopback) with no name or password in it; "" otherwise. */
export function signInPage(raw: unknown): string {
  const text = typeof raw === "string" ? raw.trim() : "";
  if (!text || text.length > 4096 || /\s/.test(text)) return "";
  try {
    const u = new URL(text);
    if (u.username || u.password) return "";
    if (u.protocol === "https:") return text;
    if (u.protocol === "http:" && ["127.0.0.1", "[::1]", "localhost"].includes(u.hostname)) return text;
  } catch {
    return "";
  }
  return "";
}

export type ConfigCard =
  | ConfigChangeCard
  | SignInConfigCard
  | SecretRequestCard
  | ModelDownloadCard
  | ModelTryConfigCard
  | RehearsalCard
  | StackCard
  | FolderSortCard
  | RecordingCard;

const str = (v: unknown): string => (typeof v === "string" ? v : "");

/** Keep only well-formed cards; junk and unknown kinds die here. */
export function decodeConfigCards(raw: unknown): ConfigCard[] {
  if (!Array.isArray(raw)) return [];
  const out: ConfigCard[] = [];
  for (const c of raw.slice(0, 12)) {
    if (!c || typeof c !== "object") continue;
    const r = c as Record<string, unknown>;
    if (r.kind === "change" && str(r.key) && str(r.change_id)) {
      const rule = decodeRuleLines(r.rule);
      const rehearse = decodeReadyToRehearse(r.rehearse);
      out.push({
        kind: "change",
        ...(str(r.title) ? { title: str(r.title).slice(0, 60) } : {}),
        key: str(r.key),
        label: str(r.label) || str(r.key),
        old: r.old,
        new: r.new,
        ...(str(r.old_label) ? { old_label: str(r.old_label).slice(0, 120) } : {}),
        ...(str(r.new_label) ? { new_label: str(r.new_label).slice(0, 120) } : {}),
        restart: r.restart === true,
        change_id: str(r.change_id),
        ...(r.undone === true ? { undone: true } : {}),
        ...(r.undone === true && str(r.undone_note) ? { undone_note: str(r.undone_note).slice(0, 300) } : {}),
        ...(rule ? { rule } : {}),
        ...(rehearse ? { rehearse } : {}),
        ...(rehearse && r.kept_live === true ? { kept_live: true } : {}),
      });
    } else if (r.kind === "download" && str(r.id) && str(r.node_id)) {
      out.push({
        kind: "download",
        id: str(r.id).slice(0, 80),
        node_id: str(r.node_id).slice(0, 120),
        model: str(r.model).slice(0, 200),
        name: (str(r.name) || str(r.model)).slice(0, 120),
        server: str(r.server).slice(0, 80),
        source: str(r.source).slice(0, 40),
        size_words: str(r.size_words).slice(0, 60),
        free_after_words: str(r.free_after_words).slice(0, 120),
        bytes_total: typeof r.bytes_total === "number" && Number.isFinite(r.bytes_total) ? r.bytes_total : null,
        ...(/^[A-Za-z0-9_-]{1,80}$/.test(str(r.pairing)) ? { pairing: str(r.pairing) } : {}),
      });
    } else if (
      r.kind === "try" &&
      /^[A-Za-z0-9_-]{1,80}$/.test(str(r.id)) &&
      /^[A-Za-z0-9_-]{1,80}$/.test(str(r.thread_id)) &&
      str(r.choice).includes("::")
    ) {
      out.push({
        kind: "try",
        id: str(r.id),
        thread_id: str(r.thread_id),
        model: str(r.model).slice(0, 200),
        name: (str(r.name) || str(r.model)).slice(0, 120),
        server: str(r.server).slice(0, 80),
        choice: str(r.choice).slice(0, 300),
        total: typeof r.total === "number" && Number.isFinite(r.total) ? Math.max(0, Math.min(5, r.total)) : 0,
      });
    } else if (r.kind === "secret" && str(r.name) && str(r.request_id)) {
      out.push({
        kind: "secret",
        name: str(r.name),
        label: str(r.label) || str(r.name),
        help: str(r.help),
        why: str(r.why),
        request_id: str(r.request_id),
        ...(r.saved === "stored" || r.saved === "replaced" ? { saved: r.saved } : {}),
        ...(str(r.action_id) ? { action_id: str(r.action_id) } : {}),
        ...(r.undone === true ? { undone: true } : {}),
      });
    } else if (r.kind === "rehearsal" && /^[A-Za-z0-9_-]{1,64}$/.test(str(r.rehearsal_id))) {
      out.push({
        kind: "rehearsal",
        rehearsal_id: str(r.rehearsal_id),
        subject_kind: ["schedule", "workflow", "goal"].includes(str(r.subject_kind)) ? str(r.subject_kind) : "rule",
        name: str(r.name).slice(0, 120),
      });
    } else if (r.kind === "stack") {
      // v1.564.0 (idea 31-a): a sorting plan's card, whitelisted by its own decoder.
      const stack = decodeStackCard(r);
      if (stack) out.push(stack);
    } else if (r.kind === "folder_sort") {
      // Idea 31-b: a FOLDER's sorting plan, whitelisted by its own decoder.
      const folder = decodeFolderSortCard(r);
      if (folder) out.push(folder);
    } else if (r.kind === "recording") {
      // Idea 33-a: a recording's card, whitelisted by its own decoder.
      const rec = decodeRecordingCard(r);
      if (rec) out.push(rec);
    } else if (r.kind === "sign_in" && /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(str(r.name))) {
      // Next leaps 45-c: an extension added from chat that signs in on its
      // company's own page.
      out.push({
        kind: "sign_in",
        name: str(r.name),
        company: str(r.company).replace(/\s+/g, " ").trim().slice(0, 60),
        address: signInPage(r.address),
        ...(r.opened === true ? { opened: true } : {}),
      });
    }
  }
  return out;
}

/** Wave 3 group G review: a record Undo's own answer (``POST /undo``'s
 *  ``output``, "undo: archived the project 'Brown' (work was already filed in
 *  it, so it was kept)") as one sentence — ONLY when it says the Undo kept
 *  something or found it already back ("" otherwise: the card's own "is back
 *  to how it was" is then true). */
export function undoAnswerNote(output: unknown): string {
  const text = typeof output === "string" ? output.replace(/^undo:\s*/i, "").trim() : "";
  if (!text || !/\b(?:kept|already)\b/i.test(text)) return "";
  const s = text.charAt(0).toUpperCase() + text.slice(1);
  return (/[.!?]$/.test(s) ? s : `${s}.`).slice(0, 300);
}

/** Wave 3 group G review: an Undo the daemon REFUSED in words (a 409 —
 *  "the project was changed again after this change…") says why; "" for any
 *  other failure (the card keeps its own "try again" line). */
export function undoRefusalWords(err: unknown): string {
  const e = err as { status?: unknown; message?: unknown } | null;
  if (!e || e.status !== 409 || typeof e.message !== "string") return "";
  const text = e.message.replace(/^undo failed:\s*/i, "").trim();
  if (!text) return "";
  const s = text.charAt(0).toUpperCase() + text.slice(1);
  return (/[.!?]$/.test(s) ? s : `${s}.`).slice(0, 300);
}

/** A setting's value, in words. v1.448.0 (Wave A, A3): `label` — the
 *  option's display name the daemon sent beside the value — wins when it is
 *  there ("Ask before commands", never "approve_for_me"); a dict with no
 *  label reads as its keys, never a JSON dump. */
export function showValue(v: unknown, label?: string): string {
  if (label && label.trim()) return label.trim();
  if (v === null || v === undefined || v === "") return "(not set)";
  if (v === true) return "On";
  if (v === false) return "Off";
  if (Array.isArray(v)) return v.length ? v.map((x) => String(x)).join(", ") : "(not set)";
  if (typeof v === "object") {
    const keys = Object.keys(v as Record<string, unknown>);
    return keys.length ? keys.join(", ") : "(not set)";
  }
  return String(v);
}

/** v1.448.0 (Wave A, A3): the Settings link on a change card opens the
 *  setting's OWN row (`SettingsHome` reads `?focus=<key>`), not the top of
 *  Settings. A record's card (a schedule, a workflow…) has no row there and
 *  keeps the plain address. */
export function settingsHrefFor(card: Pick<ConfigChangeCard, "key" | "title">): string {
  if (card.title || !card.key) return "/settings";
  return `/settings?focus=${encodeURIComponent(card.key)}`;
}

/**
 * Text that looks like a credential (redesign S4, AUDIT Q9): the shapes the
 * daemon's own masking knows (detections/redact.py) — provider keys, GitHub
 * and Slack tokens, AWS key ids, a bearer header. A message that matches is
 * held and the secure card offered instead of sending it into the chat.
 */
const SECRET_SHAPES: RegExp[] = [
  /\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}/,
  /\bgh[pousr]_[A-Za-z0-9]{20,}/,
  /\bxox[abprs]-[A-Za-z0-9-]{10,}/,
  /\bAKIA[0-9A-Z]{16}\b/,
  /\bBearer\s+[A-Za-z0-9._-]{20,}/,
  /\b\d{8,10}:[A-Za-z0-9_-]{30,}\b/, // a Telegram bot token
  // v1.433.0 (A4): a Discord webhook address IS its secret — anyone holding
  // it can post as the hook (discord.com, the older discordapp.com, the
  // www/ptb/canary hosts, an /api/v10 path; pasted with or without
  // https://). Matched from the host's own name, so any of those prefixes
  // holds it; "mydiscord.com" does not.
  /\bdiscord(?:app)?\.com\/api(?:\/v\d+)?\/webhooks\/\d{5,}\/[A-Za-z0-9_-]{20,}/i,
  // v1.433.0 (A4): a database connection string that carries a password
  // (postgres://user:pass@host, postgresql+driver://…, mysql, MariaDB,
  // MongoDB incl. mongodb+srv, Redis, SQL Server). The password may hold a
  // "/" (a generated one often does), but no "?" or "#" after one — so a
  // query string holding an "@" is not read as a password. A string with no
  // password ("postgres://host/db", "mysql://me@host") is not held.
  /\b(?:postgres(?:ql)?|mysql|mariadb|mongodb|rediss?|mssql|sqlserver)(?:\+[a-z0-9]+)?:\/\/[^\s:/@]*:[^\s@/]+(?:\/[^\s@/?#]*)*@[^\s/]/i,
];

export function looksLikeSecret(text: string): boolean {
  return SECRET_SHAPES.some((rx) => rx.test(text || ""));
}

/** A card's identity: the change it records, or the credential it asks for. */
export function cardId(c: ConfigCard): string {
  if (c.kind === "download") return `download:${c.id}`;
  if (c.kind === "try") return `try:${c.id}`;
  if (c.kind === "rehearsal") return `rehearsal:${c.rehearsal_id}`;
  if (c.kind === "stack") return `stack:${c.plan_id}`;
  if (c.kind === "folder_sort") return `folder_sort:${c.plan_id}`;
  if (c.kind === "recording") return `recording:${c.recording_id}`;
  if (c.kind === "sign_in") return `sign_in:${c.name}:${c.address}`;
  return c.kind === "change" ? `change:${c.change_id}` : `secret:${c.request_id}`;
}

/**
 * Cards settled in this window (Undo pressed, a credential saved), applied to
 * every later save — a turn that began before the press still holds the
 * unsettled card in its history and would otherwise write it back.
 */
export function applySettledCards<M extends { configCards?: ConfigCard[] }>(
  msgs: M[],
  settled: ReadonlyMap<string, ConfigCard>,
): M[] {
  if (settled.size === 0) return msgs;
  let changed = false;
  const out = msgs.map((m) => {
    if (!m.configCards?.length) return m;
    let touched = false;
    const cards = m.configCards.map((c) => {
      const done = settled.get(cardId(c));
      if (!done || JSON.stringify(done) === JSON.stringify(c)) return c;
      touched = true;
      return done;
    });
    if (!touched) return m;
    changed = true;
    return { ...m, configCards: cards };
  });
  return changed ? out : msgs;
}

/** The first credential-shaped run in `text` ("" when none). */
export function extractSecret(text: string): string {
  for (const rx of SECRET_SHAPES) {
    const m = rx.exec(text || "");
    if (m) return m[0].replace(/^Bearer\s+/, "");
  }
  return "";
}

/** A best guess at which credential a pasted value is, from its shape. */
export function guessSecretName(value: string): { key: string; arg: string } {
  if (/^sk-ant-/.test(value)) return { key: "connection.{provider}", arg: "anthropic" };
  if (/^sk-/.test(value)) return { key: "connection.{provider}", arg: "openai" };
  if (/^gh[pousr]_/.test(value)) return { key: "app.{name}", arg: "github" };
  if (/^xox[abprs]-/.test(value)) return { key: "channel.{name}", arg: "slack" };
  if (/^\d{8,10}:/.test(value)) return { key: "channel.{name}", arg: "telegram" };
  return { key: "secret.{name}", arg: "" };
}
