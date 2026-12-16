/**
 * A MEETING'S MINUTE, LINKED IN A LATER CHAT (idea 33, phase 33-c).
 *
 * A chat in a folder where a recording was handed to another chat is told
 * that chat's recap, the lines from the recording's notes under the
 * meeting's title, each with its time ("[01:10]"). The reply's `used` list
 * (lib/memoryUsed) says, for that recap, which recording each told time was
 * said in (`minutes`: `{recording, seconds}`, built by code from the notes
 * on record, never by the model). A time in brackets in the reply that is
 * one of those, and said in ONE recording only, is drawn as a press that
 * plays that recording beside the chat from that second (33-b's player).
 *
 * The model never makes one of these: any "#minute/" link in the reply's
 * own words is turned back into its words first. Code is never touched.
 * The saved words are not changed (the link is drawn, not written), so Copy
 * keeps the words as they were.
 */

import type { MemoryUsedItem } from "@/lib/memoryUsed";

/** The address of a linked minute: "#minute/<recording id>/<seconds>". */
export const MINUTE_LINK_PREFIX = "#minute/";

const REC_ID_RX = /^rec_[0-9a-f]{16}$/;
const HREF_RX = /^#minute\/(rec_[0-9a-f]{16})\/(\d{1,5})$/;
/** A time in brackets as the notes write it (twin of workmap/recap.BRACKET_TIME_RX). */
const TIME_RX = /\[(?:(\d{1,2}):)?(\d{1,3}):(\d{2})\]/g;
/** A link the model wrote to a minute: its words stay, the address goes. */
const MODEL_LINK_RX = /\[((?:[^[\]\n\\]|\\.|\[(?:[^[\]\n\\]|\\.)*\])*)\]\(\s*<?#minute\/[^)\n]*\)/g;

/** The seconds a "[mm:ss]" or "[h:mm:ss]" says, or null. */
export function secondsOf(h: string | undefined, m: string, s: string): number | null {
  const hours = h === undefined ? 0 : Number(h);
  const mins = Number(m);
  const secs = Number(s);
  if (secs >= 60 || (h !== undefined && mins >= 60)) return null;
  return hours * 3600 + mins * 60 + secs;
}

/** Each second told in a recap the reply was given, and the ONE recording
 *  it was said in (a second two recordings give is left out: which one
 *  would play is not known). */
export function minutesOf(items: readonly MemoryUsedItem[]): Map<number, string> {
  const seen = new Map<number, Set<string>>();
  for (const it of items) {
    if (it.kind !== "recap") continue;
    for (const m of it.minutes ?? []) {
      const have = seen.get(m.seconds) ?? new Set<string>();
      have.add(m.recording);
      seen.set(m.seconds, have);
    }
  }
  const out = new Map<number, string>();
  seen.forEach((ids, sec) => {
    if (ids.size === 1) out.set(sec, Array.from(ids)[0]);
  });
  return out;
}

/** The `minutes` of a recap item, whitelisted. */
export function decodeMinutes(raw: unknown): { recording: string; seconds: number }[] {
  if (!Array.isArray(raw)) return [];
  const out: { recording: string; seconds: number }[] = [];
  for (const r of raw.slice(0, 40)) {
    if (!r || typeof r !== "object") continue;
    const o = r as Record<string, unknown>;
    const rec = typeof o.recording === "string" ? o.recording : "";
    const sec = o.seconds;
    if (!REC_ID_RX.test(rec) || typeof sec !== "number" || !Number.isInteger(sec) || sec < 0 || sec >= 86400) continue;
    if (!out.some((x) => x.recording === rec && x.seconds === sec)) out.push({ recording: rec, seconds: sec });
  }
  return out;
}

/** A linked minute's address read back: `{recording, seconds}` or null. */
export function parseMinuteHref(href: string | undefined): { recording: string; seconds: number } | null {
  const m = HREF_RX.exec(String(href ?? ""));
  if (!m) return null;
  const seconds = Number(m[2]);
  return seconds < 86400 ? { recording: m[1], seconds } : null;
}

function linkLine(line: string, minutes: Map<number, string>): string {
  // Inline code is left as it is: split on backtick runs, link only the
  // stretches outside them.
  const parts = line.split(/(`+[^`]*`+)/);
  return parts
    .map((part, i) => {
      if (i % 2 === 1) return part;
      return part.replace(TIME_RX, (whole, h: string | undefined, m: string, s: string, at: number, all: string) => {
        // Already a link's words, or a link's own words ("[01:10](…)").
        if (all[at + whole.length] === "(" || all[at - 1] === "[" || all[at + whole.length] === "]") return whole;
        const sec = secondsOf(h, m, s);
        const rec = sec === null ? undefined : minutes.get(sec);
        return rec ? `[${whole}](${MINUTE_LINK_PREFIX}${rec}/${sec})` : whole;
      });
    })
    .join("");
}

/** The reply as it is drawn: a model-written minute link loses its address,
 *  then each time in brackets that `minutes` knows becomes a press. Fenced
 *  and indented code is never touched. The same string back when there is
 *  nothing to do (the drawn reply is not parsed again). */
export function linkMinutes(content: string, minutes: Map<number, string>): string {
  if (!content) return content;
  let text = content.includes(MINUTE_LINK_PREFIX) ? content.replace(MODEL_LINK_RX, "$1") : content;
  if (!minutes.size || !TIME_RX.test(text)) return text;
  TIME_RX.lastIndex = 0;
  const lines = text.split("\n");
  let fence: string | null = null;
  let prevBlank = true;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const open = /^\s{0,3}(`{3,}|~{3,})/.exec(line);
    if (fence !== null) {
      if (open && open[1][0] === fence[0] && open[1].length >= fence.length) fence = null;
      prevBlank = false;
      continue;
    }
    if (open) {
      fence = open[1];
      prevBlank = false;
      continue;
    }
    // An indented code block (four spaces or a tab after a blank line).
    if (prevBlank && /^( {4}|\t)/.test(line)) {
      continue;
    }
    lines[i] = linkLine(line, minutes);
    prevBlank = line.trim() === "";
  }
  text = lines.join("\n");
  return text;
}
