"use client";

/**
 * A RECORDED TASK ON A SCHEDULE'S ROW (next leaps 07-b).
 *
 * A schedule whose knobs say `browser: "jarvis"` and `replay: <skill>` runs a
 * recording in the Jarvis browser with nobody there. Its row shows:
 *
 *  - the last run's proof: its words (Done only with every check passed, from
 *    the daemon's own run record) and a Picture link to where it finished;
 *  - Allow: the person's yes to running it with nobody there. The press names
 *    each site first (`GET /browser/jarvis/replays/{name}`), and the second
 *    press sends exactly those sites (`POST .../allow`): each site gets its
 *    "nobody there" yes and the schedule gets a standing OK for this exact
 *    recording. An edited recording asks again.
 *  - Check it: the pre-check (`POST /browser/jarvis/precheck`) opens the first
 *    page, says whether you are signed in, and changes nothing.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { pictureHref } from "@/lib/replayPicture";
import { ConfirmButton } from "@/components/ui";

export interface ReplayProof {
  status?: string;
  words?: string;
  picture_url?: string;
  picture_path?: string;
  checks?: { kind: string; value: string; passed: boolean }[];
}

export interface ReplayConsent {
  skill?: string;
  sites?: { host: string; allowed: boolean }[];
  allowed?: boolean;
  ok_live?: boolean;
}

/** The row's `proof`, kept to a well-formed object (an older daemon sends
 *  none, garbage reads as none). */
export function replayProofOf(raw: unknown): ReplayProof | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const p = raw as ReplayProof;
  return typeof p.words === "string" || typeof p.status === "string" ? p : null;
}

export { pictureHref };

const TONE: Record<string, string> = {
  done: "text-tone-success",
  needs_you: "text-tone-warn",
  not_proved: "text-tone-danger",
  failed: "text-tone-danger",
};

export function RecordedTaskRow({
  name,
  skill,
  browser,
  proof,
  onChanged,
}: {
  /** The schedule's name. */
  name: string;
  /** The recording it runs (the row's `replay` knob). */
  skill: unknown;
  /** The row's `browser` knob: only "jarvis" shows anything. */
  browser: unknown;
  proof: unknown;
  onChanged?: () => void;
}) {
  const epoch = useDaemonEpoch();
  const [consent, setConsent] = useState<ReplayConsent | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busy, setBusy] = useState<"allow" | "check" | null>(null);
  const recorded = browser === "jarvis" && typeof skill === "string" && skill.trim() !== "";
  const last = replayProofOf(proof);
  const seqRef = useRef(0);
  const genRef = useRef(0);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const prevNameRef = useRef(name);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevNameRef.current === name) return;
    prevNameRef.current = name;
    genRef.current += 1;
    seqRef.current += 1;
    busyRef.current = false;
    setBusy(null);
    setConsent(null);
    setNote(null);
    setLoadFailed(false);
  }, [name]);

  const load = useCallback(async () => {
    const seq = ++seqRef.current;
    const mine = genRef.current;
    try {
      const next = await get<ReplayConsent>(`/browser/jarvis/replays/${encodeURIComponent(name)}`);
      if (!mountedRef.current || seq !== seqRef.current || genRef.current !== mine) return;
      setConsent(next);
      setLoadFailed(false);
      setNote(null);
    } catch (err) {
      if (!mountedRef.current || seq !== seqRef.current || genRef.current !== mine) return;
      setConsent(null);
      setLoadFailed(true);
      setNote(err instanceof ApiError ? err.message : String(err));
    }
  }, [name]);

  useEffect(() => {
    if (recorded) void load();
  }, [recorded, load, last?.words, epoch]);

  if (!recorded) return null;
  const sites = consent?.sites ?? [];
  const href = pictureHref(last?.picture_url);

  async function allow() {
    if (busyRef.current) return;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy("allow");
    setNote(null);
    setLoadFailed(false);
    try {
      await post(`/browser/jarvis/replays/${encodeURIComponent(name)}/allow`, {
        sites: sites.map((s) => s.host),
      });
      if (!mountedRef.current || genRef.current !== mine) return;
      await load();
      if (mountedRef.current && genRef.current === mine) onChanged?.();
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        setNote(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(null);
      }
    }
  }

  async function check() {
    if (busyRef.current) return;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy("check");
    setNote(null);
    setLoadFailed(false);
    try {
      const out = await post<{ ok?: boolean; words?: string }>("/browser/jarvis/precheck", { skill });
      if (mountedRef.current && genRef.current === mine) setNote(out?.words || null);
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        setNote(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(null);
      }
    }
  }

  const siteWords = sites.map((s) => s.host).join(", ");
  return (
    <div data-testid={`recorded-task-${name}`} className="mt-1 space-y-1 text-[11px]">
      <span className="block text-zinc-500">
        Runs the recorded task “{String(skill)}” in the Jarvis browser.
      </span>
      {last?.words ? (
        <span className="flex flex-wrap items-center gap-2" data-testid={`recorded-task-proof-${name}`}>
          <span className={`min-w-0 break-words ${TONE[last.status ?? ""] ?? "text-zinc-300"}`}>{last.words}</span>
          {href ? (
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              className="underline text-zinc-300"
              title={last.picture_path || "Where it finished"}
              data-testid={`recorded-task-picture-${name}`}
            >
              Picture
            </a>
          ) : null}
        </span>
      ) : null}
      <span className="flex flex-wrap items-center gap-2">
        {consent && !consent.allowed && sites.length > 0 ? (
          <ConfirmButton
            onConfirm={allow}
            label={busy === "allow" ? "Allowing…" : "Allow"}
            confirmLabel={`Allow on ${siteWords}?`}
            disabled={busy !== null}
            testId={`recorded-task-allow-${name}`}
            title={`Once allowed, it may run with nobody there on ${siteWords}. A changed recording asks again.`}
          />
        ) : null}
        {consent?.allowed ? (
          <span className="text-zinc-500" data-testid={`recorded-task-allowed-${name}`}>
            May run with nobody there on {siteWords}
          </span>
        ) : null}
        <button
          type="button"
          className="rounded border border-zinc-700 px-2 py-0.5 text-zinc-300 hover:bg-zinc-800 disabled:opacity-50"
          onClick={() => void check()}
          disabled={busy !== null}
          data-testid={`recorded-task-check-${name}`}
          title="Open the first page and say whether it is ready. Changes nothing."
        >
          {busy === "check" ? "Checking…" : "Check it"}
        </button>
      </span>
      {note ? (
        <span className="flex flex-wrap items-center gap-2 break-words text-zinc-400" data-testid={`recorded-task-note-${name}`}>
          <span>{note}</span>
          {loadFailed ? (
            <button
              type="button"
              data-testid={`recorded-task-retry-${name}`}
              onClick={() => void load()}
              className="rounded text-accent-soft underline-offset-2 hover:underline"
            >
              Try again
            </button>
          ) : null}
        </span>
      ) : null}
    </div>
  );
}
