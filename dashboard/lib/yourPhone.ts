/**
 * Your phone (next leaps 11-a): the words and the reading of the card
 * Settings › Connections › Your phone (components/settings/YourPhone.tsx).
 *
 * The daemon's side is `daemon/routes/phone.py` (GET /phone and its presses)
 * and `phone/door.py` (the door a paired phone opens, through Tailscale
 * only). One name for the thing: "paired phone" (VOCABULARY.md).
 */

import { API_BASE, ijToken } from "./api";
import { safeExternalUrl } from "./safeExternalUrl";

function safeHttpsAddress(raw: unknown): string {
  if (typeof raw !== "string") return "";
  const trimmed = raw.trim();
  const safe = safeExternalUrl(trimmed);
  if (!safe || !safe.startsWith("https://")) return "";
  try {
    const u = new URL(safe);
    if (!trimmed.endsWith("/") && u.pathname === "/" && !u.search && !u.hash) {
      return safe.slice(0, -1);
    }
  } catch {
    return "";
  }
  return safe;
}

/** The section this card is (SettingsHome, the doors, the loop row). */
export const YOUR_PHONE_SECTION = "connections-phone";
/** The setting the card turns on and off (settings/schema.py). */
export const PHONE_SETTING_KEY = "phone_access";

export const TITLE = "Your phone";
export const TOGGLE_LABEL = "Let a paired phone reach this PC";
export const INTRO =
  "Open Iron Jarvis on your phone, with its chat, cards and live progress. Your phone reaches this PC through Tailscale only.";
export const OFF_LINE = "Off. No phone can open Iron Jarvis.";
export const OPENING = "Opening the door for your phone…";
export const ADD = "Add your phone";
export const STOP_CODE = "Stop showing the code";
export const SWITCH_OFF = "Switch off";
export const SWITCH_OFF_CONFIRM = "Switch it off?";
export const REMOVE = "Remove";
export const REMOVE_CONFIRM = "Remove it?";
export const RENAME = "Rename";
export const SAVE = "Save";
export const NO_PHONES = "No phone is paired yet.";
export const PHONES_HEADING = "Paired phones";
export const CODE_LABEL = "Type this on your phone";
export const CODE_TRIED_OUT = "That code was typed wrong too many times. Press Add your phone for a new one.";
export const SAVED_ON = "On. A paired phone can reach this PC now.";
export const SAVED_OFF = "Off. No phone can open Iron Jarvis now.";
export const TAILSCALE_STEPS: readonly string[] = [
  "Install Tailscale on this PC and on your phone.",
  "Sign in to both with the same account.",
  "Press Add your phone again.",
];
export const ADD_STEPS: readonly string[] = [
  "On your phone, open the address below (or scan the code with its camera).",
  "Type the six digits and give the phone a name.",
];

/** A page or view not yet checked at phone width answers this on a paired
 *  phone (the door's own page says the same, phone/allowed.ON_YOUR_PC). */
export const ON_YOUR_PC = "Open this on your PC";

/** The events that change what the card shows (core/events.py). */
export const PHONE_EVENT_TYPES = ["phone.paired", "phone.changed", "phone.code_ended", "phone.secure_address"];

/** Next leaps 11-c: "Add to Home Screen", said once under the address.
 *  Review round 2: the code is typed in the phone's browser FIRST (an
 *  alert's link opens there, so that browser must hold the sign-in), then
 *  Add to Home Screen from Iron Jarvis. An iPhone keeps a home-screen app's
 *  sign-in apart from Safari's, so that app is added again with a new code
 *  (POST /pair with no cookie pairs a new phone: it is listed beside it). */
export const HOME_SCREEN_TIP =
  "Type the code in the phone's browser first: links in alerts open there. Then use Add to Home Screen in that browser (on an iPhone: Share, then Add to Home Screen) to put Iron Jarvis there with its icon. An iPhone keeps the icon's sign-in apart from Safari's: open Iron Jarvis from the icon, press Add your phone here again and type the new code there (it is listed as a second phone).";

/** Next leaps 11-c: the secure address (phone/secure.py; GET /phone/secure). */
export const SECURE_LABEL = "Use a secure address";
export const SECURE_YES = "Use it";
export const SECURE_NO = "Not now";
export const SECURE_STOP = "Stop using the secure address";
export const SECURE_STOP_CONFIRM = "Stop it?";
export const SECURE_HINT = "An https address on your Tailscale network. It asks first.";

export interface SecureView {
  /** The tailscale program is on this PC. */
  program: boolean;
  /** Tailscale runs and is signed in. */
  running: boolean;
  /** This PC's name on the Tailscale network ("" when Tailscale gave none). */
  name: string;
  /** The Tailscale network gives this PC https certificates. */
  https: boolean;
  /** "https://<name>" while the door has its secure address, else "". */
  address: string;
  /** Something to say (it no longer serves the address), or "". */
  words: string;
  /** What the card says before anything is run, or "". */
  ask: string;
  /** Tailscale's entry (Iron Jarvis's own, by its record) still leads to
   *  the door's old port: the card offers Stop, never Use. */
  stale: boolean;
}

/** GET /phone/secure (and its presses), read safely: anything missing reads
 *  as nothing to offer. */
export function decodeSecure(raw: unknown): SecureView {
  const r = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  return {
    program: r.program === true,
    running: r.running === true,
    name: str(r.name),
    https: r.https === true,
    address: safeHttpsAddress(r.address),
    words: str(r.words),
    ask: str(r.ask),
    stale: r.stale === true,
  };
}

/** Is "Use a secure address" offered? Whenever the tailscale program is on
 *  this PC and no address is in use (or left at the door's old port): a
 *  Tailscale that is stopped, has no name for this PC or no https
 *  certificates is said in words by the press, which runs nothing. Chat names
 *  the press on the same terms (settings/records_phone.SECURE_OFFER; the
 *  shared table is __tests__/fixtures/secure-offer-11c.json). */
export function canOfferSecure(s: SecureView | null): boolean {
  return !!s && s.program && !s.address && !s.stale;
}

/** The line while the secure address is in use. */
export function secureLine(address: string): string {
  return `Phones open Iron Jarvis at ${address}.`;
}

export interface PairedPhone {
  id: string;
  name: string;
  createdAt: string;
  lastSeenAt: string | null;
  lastAddress: string;
  switchedOffAt: string | null;
  idle: boolean;
  userAgent: string;
  /** 11-b (D-11.2): until when the cards that always ask (a push, a spend,
   *  something that cannot be taken back) may be answered on it. */
  cardsUntil: string;
  cardsHere: boolean;
}

export interface PhoneView {
  on: boolean;
  running: boolean;
  port: number;
  error: string;
  addresses: string[];
  pairUrls: string[];
  /** 11-c: "https://<name>" while the door has its secure address. */
  secureAddress: string;
  code: { shown: string; expiresAt: string } | null;
  phones: PairedPhone[];
  tailscale: boolean;
  words: string;
  /** H-24: which destinations' alerts end with the link, and why each other
   *  one does not (the same sentences chat says); [] while no link opens. */
  linkLines: string[];
}

function str(v: unknown): string {
  return typeof v === "string" ? v : "";
}

function strs(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
}

/** GET /phone (and every press, which answers the same view), read safely. */
export function decodeView(raw: unknown): PhoneView {
  const r = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const c = r.code && typeof r.code === "object" ? (r.code as Record<string, unknown>) : null;
  const phones = Array.isArray(r.phones) ? r.phones : [];
  return {
    on: r.on === true,
    running: r.running === true,
    port: typeof r.port === "number" ? r.port : 8789,
    error: str(r.error),
    addresses: strs(r.addresses),
    pairUrls: strs(r.pair_urls),
    secureAddress: safeHttpsAddress(r.secure_address),
    code: c && str(c.shown) ? { shown: str(c.shown), expiresAt: str(c.expires_at) } : null,
    phones: phones
      .filter((p): p is Record<string, unknown> => !!p && typeof p === "object" && typeof (p as { id?: unknown }).id === "string")
      .map((p) => ({
        id: str(p.id),
        name: str(p.name) || "Phone",
        createdAt: str(p.created_at),
        lastSeenAt: str(p.last_seen_at) || null,
        lastAddress: str(p.last_address),
        switchedOffAt: str(p.switched_off_at) || null,
        idle: p.idle === true,
        userAgent: str(p.user_agent),
        cardsUntil: str(p.cards_until),
        cardsHere: p.cards_here === true,
      })),
    tailscale: r.tailscale === true,
    words: str(r.words),
    linkLines: strs(r.link_lines),
  };
}

/** The one line under a phone's name. */
export function phoneLine(p: PairedPhone, ago: (iso: string) => string): string {
  if (p.switchedOffAt) return "Switched off. It can no longer open Iron Jarvis.";
  if (p.idle) return "Signed out: not used for 30 days.";
  if (!p.lastSeenAt) return "Paired.";
  const from = p.lastAddress ? ` from ${p.lastAddress}` : "";
  return `Last used ${ago(p.lastSeenAt)}${from}.`;
}

/** 11-b (D-11.2): the second line under a phone that is on: until when it
 *  may answer the cards that always ask, or that those cards wait for this PC
 *  and how to sign it in again. "" for a phone switched off or signed out. */
export const CARDS_WAIT =
  "Cards that always ask wait for this PC: it signed in more than a day ago. To answer them on the phone again, press Add your phone and type the new code on it.";

export function cardsLine(p: PairedPhone, when: (iso: string) => string): string {
  if (p.switchedOffAt || p.idle) return "";
  if (p.cardsHere && p.cardsUntil) return `Cards that always ask can be answered on it until ${when(p.cardsUntil)}.`;
  return CARDS_WAIT;
}

/** What the card says about the door, or "" when there is nothing to say. */
export function doorLine(v: PhoneView): string {
  if (!v.on) return OFF_LINE;
  if (v.error) return v.error;
  if (v.words) return v.words;
  if (!v.running) return OPENING;
  return "";
}

/** "Switch off Pocket" / "Remove Pocket": the buttons' names. */
export function switchOffTitle(name: string): string {
  return `Switch off ${name}: it can no longer open Iron Jarvis`;
}

export function removeTitle(name: string): string {
  return `Remove ${name} from this PC`;
}

/** The QR code of one address's pairing page, as a picture the page can
 *  show (the route needs this PC's own sign-in, which an <img> cannot send).
 *  Returns "" when it cannot be had. */
export async function qrPicture(address: string): Promise<string> {
  try {
    const t = ijToken();
    const res = await fetch(`${API_BASE}/phone/qr.svg?address=${encodeURIComponent(address)}`, {
      headers: t ? { Authorization: `Bearer ${t}` } : {},
    });
    if (!res.ok) return "";
    const blob = await res.blob();
    return typeof URL !== "undefined" && typeof URL.createObjectURL === "function" ? URL.createObjectURL(blob) : "";
  } catch {
    return "";
  }
}
