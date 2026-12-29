"use client";

/**
 * A RECORDED TASK IN A PROGRAM'S WINDOW, ON A SCHEDULE'S ROW (next leaps 35-c).
 *
 * A schedule whose knobs say `desktop: <task>` runs a task Jarvis did in a
 * program's window in a chat (saved there) with nobody there. Its row shows:
 *
 *  - the last run's proof: its words (Done only with every check passed, from
 *    the daemon's own run record) and a Picture link to the window as it
 *    finished;
 *  - Allow: the person's yes to running it with nobody there. The press names
 *    each program first (`GET /desktop/replays/{name}`), and the second press
 *    sends exactly those programs (`POST /desktop/replays/{name}/allow`): each
 *    program "may run with nobody there" and the schedule gets a standing OK
 *    for this exact task. A changed task asks again. Until it is allowed, the
 *    row says each typing step with the text it types every time (read from
 *    the saved task by the daemon), so that text is read before Allow. The
 *    press sends back the version of the task the row showed (`steps_hash`):
 *    a task changed since is refused, and the row reads it again.
 *  - Check it: the pre-check (`POST /desktop/precheck`) finds the first
 *    window and the control its first step needs, and changes nothing.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { pictureHref } from "@/lib/replayPicture";
import { ConfirmButton } from "@/components/ui";
import { replayProofOf } from "@/components/schedules/RecordedTaskRow";

export interface DesktopConsent {
  task?: string;
  /** The version of the task the steps were read from; Allow sends it back. */
  steps_hash?: string;
  programs?: { path: string; name: string; may_act?: boolean; allowed: boolean }[];
  /** Every step as it will run; a typing step's words carry its text. */
  steps?: { n: number; kind: string; words: string }[];
  allowed?: boolean;
  ok_live?: boolean;
}

const TONE: Record<string, string> = {
  done: "text-tone-success",
  needs_you: "text-tone-warn",
  not_proved: "text-tone-danger",
  failed: "text-tone-danger",
};

export function DesktopTaskRow({
  name,
  task,
  proof,
  onChanged,
}: {
  /** The schedule's name. */
  name: string;
  /** The recorded task it runs (the row's `desktop` knob). */
  task: unknown;
  proof: unknown;
  onChanged?: () => void;
}) {
  const epoch = useDaemonEpoch();
  const [consent, setConsent] = useState<DesktopConsent | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busy, setBusy] = useState<"allow" | "check" | null>(null);
  const recorded = typeof task === "string" && task.trim() !== "";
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
      const next = await get<DesktopConsent>(`/desktop/replays/${encodeURIComponent(name)}`);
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
  const programs = consent?.programs ?? [];
  const href = pictureHref(last?.picture_url);

  async function allow() {
    if (busyRef.current) return;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy("allow");
    setNote(null);
    setLoadFailed(false);
    try {
      await post(`/desktop/replays/${encodeURIComponent(name)}/allow`, {
        programs: programs.map((p) => p.path),
        steps_hash: consent?.steps_hash ?? "",
      });
      if (!mountedRef.current || genRef.current !== mine) return;
      await load();
      if (mountedRef.current && genRef.current === mine) onChanged?.();
    } catch (err) {
      // Refused (the task changed since the row showed it, say): the row
      // reads the task again, so what it shows is what the next Allow is for.
      if (!mountedRef.current || genRef.current !== mine) return;
      await load();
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
      const out = await post<{ ok?: boolean; words?: string }>("/desktop/precheck", { task });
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

  const programWords = programs.map((p) => p.name).join(", ");
  const typing = consent && !consent.allowed ? (consent.steps ?? []).filter((s) => s.kind === "type") : [];
  return (
    <div data-testid={`desktop-task-${name}`} className="mt-1 space-y-1 text-[11px]">
      <span className="block break-words text-zinc-500">
        Runs the recorded task “{String(task)}”{programWords ? ` in ${programWords}` : " in a program's window"}.
      </span>
      {typing.length > 0 ? (
        <span className="block break-words text-zinc-400" data-testid={`desktop-task-typing-${name}`}>
          {typing.map((s) => `Step ${s.n}: ${s.words}.`).join(" ")}
        </span>
      ) : null}
      {last?.words ? (
        <span className="flex flex-wrap items-center gap-2" data-testid={`desktop-task-proof-${name}`}>
          <span className={`min-w-0 break-words ${TONE[last.status ?? ""] ?? "text-zinc-300"}`}>{last.words}</span>
          {href ? (
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              className="underline text-zinc-300"
              title={last.picture_path || "Where it finished"}
              data-testid={`desktop-task-picture-${name}`}
            >
              Picture
            </a>
          ) : null}
        </span>
      ) : null}
      <span className="flex flex-wrap items-center gap-2">
        {consent && !consent.allowed && programs.length > 0 ? (
          <ConfirmButton
            onConfirm={allow}
            label={busy === "allow" ? "Allowing…" : "Allow"}
            confirmLabel={`Allow in ${programWords}?`}
            disabled={busy !== null}
            testId={`desktop-task-allow-${name}`}
            title={`Once allowed, it may run with nobody there in ${programWords}. Anything risky still stops and waits. A changed task asks again.`}
          />
        ) : null}
        {consent?.allowed ? (
          <span className="text-zinc-500" data-testid={`desktop-task-allowed-${name}`}>
            May run with nobody there in {programWords}
          </span>
        ) : null}
        <button
          type="button"
          className="rounded border border-zinc-700 px-2 py-0.5 text-zinc-300 hover:bg-zinc-800 disabled:opacity-50"
          onClick={() => void check()}
          disabled={busy !== null}
          data-testid={`desktop-task-check-${name}`}
          title="Find its program's window and the first thing it presses. Changes nothing."
        >
          {busy === "check" ? "Checking…" : "Check it"}
        </button>
      </span>
      {note ? (
        <span className="flex flex-wrap items-center gap-2 break-words text-zinc-400" data-testid={`desktop-task-note-${name}`}>
          <span>{note}</span>
          {loadFailed ? (
            <button
              type="button"
              data-testid={`desktop-task-retry-${name}`}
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
