"use client";

/**
 * Settings › Permissions & ledger › Programs (next leaps 35-a, 35-b).
 *
 * The programs on this PC whose windows Jarvis asked to read, each with the
 * user's answer and a three-way switch, and the list Jarvis never touches.
 *
 *  - Jarvis asks once per program, by name, the first time it needs to read
 *    one (D-35.2): Allow keeps "May read", No keeps "Switched off". Acting is
 *    a separate answer, asked once the first time Jarvis needs to act in it:
 *    Allow keeps "May read and act". A program that was never asked about is
 *    not listed (there is nothing to switch).
 *  - The switch is No / Read only / Read and act (PATCH /desktop/programs
 *    with off, read or act). Choosing here is an answer: Read only means
 *    Jarvis does not ask about acting again. A program on the never list
 *    cannot be switched on: the daemon refuses and its words are shown.
 *  - 35-c: "May run with nobody there" (a recorded task's schedule may act in
 *    it with nobody there) is shown on a program that has it, with Turn off
 *    (two presses: PATCH /desktop/programs {path, unattended: false}). It is turned ON only
 *    by Allow on a schedule's row, never here.
 *  - Never touched (D-35.1): the fixed classes, in words, and the programs the
 *    user added. Adding is two presses, because there is no way to take one
 *    off again (no route, no tool, no button).
 *
 * Wire: GET /desktop/programs → {available, programs, never, never_yours};
 * PATCH /desktop/programs {path, access}; POST /desktop/never {name}. An
 * older install has no route: a 404 renders nothing.
 */

import { useEffect, useRef, useState } from "react";
import { AppWindow } from "lucide-react";
import { ApiError, patch, post } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { useEvents } from "@/lib/useEvents";
import { Card, ConfirmButton, ErrorNote } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";

export interface DesktopProgramRow {
  program_path: string;
  publisher: string;
  name: string;
  access: "off" | "read" | "act" | string;
  last_used_at: string | null;
  /** 35-c: a recorded task's schedule may act in it with nobody there. */
  unattended?: boolean;
}

export interface DesktopProgramsState {
  available: boolean;
  programs: DesktopProgramRow[];
  never: { key: string; words: string }[];
  never_yours: string[];
}

export { ACCESS_CHOICES, fileOf } from "@/lib/programWords";
import { ACCESS_CHOICES, fileOf } from "@/lib/programWords";

/** A program's answer in the section's words (kept inline here because
 *  tests/test_plugins_chat_p1a.py parses `export function accessWords(`
 *  directly; lightweight surfaces like /plugins import lib/programWords). */
export function accessWords(access: string): string {
  if (access === "act") return "May read and act";
  if (access === "read") return "May read";
  return "Switched off";
}

// The section reads again when Jarvis has just read or acted in a program (a
// card's answer lands as a row) — only these frames reach it.
const PROGRAM_EVENTS = { types: ["desktop.reading", "desktop.acting"] };

export function DesktopPrograms() {
  const state = useApi<DesktopProgramsState>("/desktop/programs");
  const { events } = useEvents(20, PROGRAM_EVENTS);
  const seenRef = useRef<string | null>(null);
  const mountedRef = useRef(false);
  const reload = state.reload;
  useEffect(() => {
    const newest = events[0];
    if (!mountedRef.current) {
      mountedRef.current = true;
      seenRef.current = newest?.id ?? "";
      return;
    }
    if (!newest?.id) return;
    if (seenRef.current !== newest.id) {
      seenRef.current = newest.id;
      reload();
    }
  }, [events, reload]);

  const [busyKeys, setBusyKeys] = useState<ReadonlySet<string>>(() => new Set());
  const busyKeysRef = useRef<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");

  if (state.error && (state.error.status === 404 || state.error.status === 0)) return null;
  if (!state.data && !state.error) return null;

  const data = state.data;
  const rows = (data?.programs ?? []).filter((r) => r && typeof r.program_path === "string");
  const yours = (data?.never_yours ?? []).filter((n) => typeof n === "string");

  async function choose(row: DesktopProgramRow, next: "off" | "read" | "act") {
    if (row.access === next || busyKeysRef.current.has(row.program_path)) return;
    busyKeysRef.current.add(row.program_path);
    setBusyKeys(new Set(busyKeysRef.current));
    setError(null);
    try {
      await patch("/desktop/programs", { path: row.program_path, access: next });
      reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyKeysRef.current.delete(row.program_path);
      setBusyKeys(new Set(busyKeysRef.current));
    }
  }

  async function nobodyOff(row: DesktopProgramRow) {
    if (busyKeysRef.current.has(row.program_path)) return;
    busyKeysRef.current.add(row.program_path);
    setBusyKeys(new Set(busyKeysRef.current));
    setError(null);
    try {
      await patch("/desktop/programs", { path: row.program_path, unattended: false });
      reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyKeysRef.current.delete(row.program_path);
      setBusyKeys(new Set(busyKeysRef.current));
    }
  }

  async function addNever() {
    const wanted = name.trim();
    if (!wanted || busyKeysRef.current.has("never")) return;
    busyKeysRef.current.add("never");
    setBusyKeys(new Set(busyKeysRef.current));
    setError(null);
    try {
      await post("/desktop/never", { name: wanted });
      setName("");
      reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyKeysRef.current.delete("never");
      setBusyKeys(new Set(busyKeysRef.current));
    }
  }

  return (
    <Card title={`Programs${rows.length ? ` · ${rows.length}` : ""}`} icon={<AppWindow size={15} />}>
      <div data-testid="desktop-programs" className="space-y-4">
        <p className="text-[11.5px] leading-relaxed text-zinc-500">
          Jarvis can read the windows of other programs on this PC, only from a chat here. It asks once for
          each program and keeps your answer. A thin border shows on the window while it reads. With Read and
          act, it may also press, type and choose in that program&apos;s own controls, never with the mouse: it
          asks first about acting, asks every time before anything like Delete, Pay, Send or Confirm, and an
          orange border with a Stop button shows while it acts. You can also say “stop reading Notes” in chat.
        </p>
        {data && !data.available && (
          <p data-testid="desktop-programs-not-here" className="text-sm text-zinc-400">
            Reading other programs&apos; windows needs Windows, so nothing here is used on this computer.
          </p>
        )}
        {state.error ? (
          <LoadFailedLine thing="Programs" error={state.error} onRetry={reload} testId="desktop-programs-failed" />
        ) : rows.length === 0 ? (
          <p className="text-sm text-zinc-500" data-testid="desktop-programs-empty">
            None yet. The first time Jarvis needs to read a program&apos;s window, it asks you, by name.
          </p>
        ) : (
          <ul className="space-y-1.5">
            {rows.map((r) => {
              const on = r.access === "read" || r.access === "act";
              const label = r.name || fileOf(r.program_path);
              return (
                <li
                  key={r.program_path}
                  data-testid={`desktop-program-${fileOf(r.program_path)}`}
                  data-access={r.access === "act" ? "act" : on ? "read" : "off"}
                  className="flex flex-wrap items-center gap-2 rounded-lg border border-white/[0.05] bg-white/[0.015] px-3 py-2 text-xs"
                >
                  <span className="min-w-0 flex-1">
                    <span className="block text-[13px] text-zinc-100">{r.name || fileOf(r.program_path)}</span>
                    <span className="block truncate text-[11px] text-zinc-500" title={r.program_path}>
                      {r.publisher ? `${r.publisher} · ` : ""}
                      {r.program_path}
                    </span>
                    {r.unattended === true && r.access === "act" ? (
                      <span
                        className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-zinc-400"
                        data-testid={`desktop-program-nobody-${fileOf(r.program_path)}`}
                      >
                        May run with nobody there (a recorded task on a schedule)
                        <ConfirmButton
                          label="Turn off"
                          confirmLabel="Stop that?"
                          title="Press twice to stop. Every schedule's yes to run a task in it goes too: each needs its own Allow (two presses) again."
                          disabled={busyKeys.has(r.program_path)}
                          testId={`desktop-program-nobody-off-${fileOf(r.program_path)}`}
                          onConfirm={() => nobodyOff(r)}
                        />
                      </span>
                    ) : null}
                  </span>
                  <span className={`shrink-0 text-[11px] ${on ? "text-tone-success" : "text-zinc-400"}`}>
                    {accessWords(r.access)}
                  </span>
                  <span
                    role="radiogroup"
                    aria-label={`What Jarvis may do in ${label}`}
                    className="inline-flex shrink-0 overflow-hidden rounded-md border border-white/[0.08]"
                  >
                    {ACCESS_CHOICES.map((c) => {
                      const picked = (r.access === "act" ? "act" : on ? "read" : "off") === c.access;
                      return (
                        <button
                          key={c.access}
                          type="button"
                          role="radio"
                          aria-checked={picked}
                          disabled={busyKeys.has(r.program_path)}
                          onClick={() => void choose(r, c.access)}
                          className={`px-2 py-1 text-[11.5px] ${
                            picked ? "bg-white/[0.08] text-zinc-100" : "text-zinc-400 hover:text-zinc-200"
                          }`}
                        >
                          {c.label}
                        </button>
                      );
                    })}
                  </span>
                </li>
              );
            })}
          </ul>
        )}

        <div data-testid="desktop-never" className="space-y-2">
          <h4 className="text-[12.5px] font-medium text-zinc-300">Never touched</h4>
          <p className="text-[11.5px] text-zinc-500">
            Jarvis never reads these, whatever you answered: you can add to this list, never take anything off it.
          </p>
          <ul className="list-disc space-y-0.5 pl-5 text-[12px] text-zinc-400">
            {(data?.never ?? []).map((n) => (
              <li key={n.key}>{n.words}</li>
            ))}
            {yours.map((n) => (
              <li key={`yours-${n}`} data-testid="desktop-never-yours">
                {n} <span className="text-zinc-500">(added by you)</span>
              </li>
            ))}
          </ul>
          <div className="flex flex-wrap items-center gap-2">
            <input
              aria-label="A program to add to never touched"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Its name or program file, like notes.exe"
              className="field min-w-[220px] flex-1 text-[12.5px]"
            />
            <ConfirmButton
              testId="desktop-never-add"
              disabled={!name.trim() || busyKeys.has("never")}
              onConfirm={addNever}
              label="Add to never touched"
              confirmLabel="Add for good?"
              title="There is no way to take a program off this list."
            />
          </div>
        </div>
        {error && <ErrorNote>{error}</ErrorNote>}
      </div>
    </Card>
  );
}

export default DesktopPrograms;
