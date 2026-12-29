"use client";

/**
 * v1.557.0 + v1.801.0: a coding tool's `/` list (native commands + all
 * discovered skills) for Build › Code's two boxes (the start box, before a
 * session exists, and a session's own box).
 *
 * The owner: "In the build > code area, the / commands for skills dont work.
 * These should be available at any point within this prompting window."
 *
 * WHY a hook: Claude Code's list is read per folder in the background by the
 * daemon (`hosted/claude_catalog`), so the first answer can be only its
 * built-in commands, or nothing, with `reading: true`. A box that asked once
 * and kept that answer never showed the user's own skills. This reads the
 * list each time the menu OPENS and looks again, a few times, while the
 * daemon says it is still reading.
 *
 * v1.801.0: also fetches `/build/app/skills?harness=<id>&folder=<folder>` in
 * parallel (gracefully tolerating 404/errors on older daemons or unit-test
 * mocks that only stub `/commands`) and merges + deduplicates by lowercase
 * name and Pi `skill:<name>` vs `<name>`, keeping native tool commands first.
 */

import { useEffect, useState } from "react";

import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { decodeBuildSkills, decodeCommands, type ToolCommand } from "@/lib/buildApp";
import { commandHints } from "@/lib/buildAppHistory";

/** How long between two looks while the list is still being read. */
export const COMMANDS_LOOK_AGAIN_MS = 700;
/** How many more looks one opening of the menu may make. */
export const COMMANDS_LOOKS = 12;

export interface ToolCommandsOptions {
  /** Coding tool id (`claude-code`, `codex`, `pi`, …) for `/build/app/skills`. */
  harness?: string | null;
  /** Optional workspace folder for project-level skills. */
  folder?: string | null;
}

export interface ToolCommandsState {
  /** Native commands merged with discovered skills (null: not answered yet). */
  commands: ToolCommand[] | null;
  /** Native commands alone from `path` (null: not answered yet; []: empty or unavailable). */
  nativeCommands: ToolCommand[] | null;
  /** Discovered skills from `/build/app/skills`. */
  skills: ToolCommand[];
  /** Each command's argument hint. */
  hints: Record<string, string>;
  /** The daemon is still reading the native command list (and this is still looking). */
  reading: boolean;
}

const NOTHING: ToolCommandsState = {
  commands: null,
  nativeCommands: null,
  skills: [],
  hints: {},
  reading: false,
};
/** Asked, and no answer yet: still reading (never "listed no commands"). */
const ASKED: ToolCommandsState = {
  commands: null,
  nativeCommands: null,
  skills: [],
  hints: {},
  reading: true,
};

function saysReading(raw: unknown): boolean {
  return !!raw && typeof raw === "object" && (raw as { reading?: unknown }).reading === true;
}

/** Build the `/build/app/skills` URL for a coding tool and optional folder. */
export function buildSkillsPath(harness?: string | null, folder?: string | null): string | null {
  const h = (harness ?? "").trim();
  if (!h) return null;
  const f = (folder ?? "").trim();
  return `/build/app/skills?harness=${encodeURIComponent(h)}${f ? `&folder=${encodeURIComponent(f)}` : ""}`;
}

/** Merge native tool commands with discovered skills:
 *  - Native tool commands stay first in their original order.
 *  - Discovered skills are appended after, deduplicated case-insensitively by
 *    exact name AND by Pi `skill:<name>` vs bare `<name>`.
 *  - Preserves `source: "skill"`, `origin`, and `prefix` (`"$"` for Codex). */
export function mergeCommandsAndSkills(
  nativeCommands: readonly ToolCommand[],
  skills: readonly ToolCommand[],
): ToolCommand[] {
  const out: ToolCommand[] = [];
  const seenExact = new Set<string>();
  const seenBare = new Set<string>();

  for (const c of nativeCommands) {
    const lower = c.name.trim().toLowerCase();
    if (!lower || seenExact.has(lower)) continue;
    seenExact.add(lower);
    seenBare.add(lower.startsWith("skill:") ? lower.slice(6).trim() : lower);
    out.push(c);
  }

  for (const s of skills) {
    const lower = s.name.trim().toLowerCase();
    if (!lower) continue;
    const bare = lower.startsWith("skill:") ? lower.slice(6).trim() : lower;
    if (seenExact.has(lower) || (bare && seenBare.has(bare))) continue;
    seenExact.add(lower);
    if (bare) seenBare.add(bare);
    out.push(s.source ? s : { ...s, source: "skill" });
  }

  return out;
}

/** v1.802.0: filter and order commands/skills for `/` vs Codex `$`.
 *  - For `/`: returns all commands and skills in their existing order.
 *  - For `$` (Codex): returns Codex `$`-prefixed skills first, followed by
 *    other coding tools' and Iron Jarvis skills (`source === "skill"`). */
export function slashPoolForTrigger(
  commands: readonly ToolCommand[],
  trigger: "$" | undefined,
): readonly ToolCommand[] {
  if (trigger !== "$") return commands;
  const dollar: ToolCommand[] = [];
  const otherSkills: ToolCommand[] = [];
  for (const c of commands) {
    if (c.prefix === "$") dollar.push(c);
    else if (c.source === "skill") otherSkills.push(c);
  }
  return [...dollar, ...otherSkills];
}

/** The words under the box when the `/` menu has no row to show: the list is
 *  still being read, or the tool listed nothing. null = say nothing. */
export function slashStatusWords(label: string, reading: boolean, listed: number): string | null {
  if (listed > 0) return null;
  if (reading) return `Reading ${label}'s commands…`;
  return `${label} listed no commands. A command you type is still sent to ${label} as typed.`;
}

/**
 * `wanted`: the `/` menu is open. `path`: the GET that lists the commands
 * (null = nothing to ask). `scope`: anything else the list belongs to (the
 * session's tool: a list read for another tool is never shown). `opts`:
 * coding tool id + optional folder for parallel `/build/app/skills` discovery.
 */
export function useToolCommands(
  wanted: boolean,
  path: string | null,
  scope: string = "",
  opts?: ToolCommandsOptions,
): ToolCommandsState {
  const skillsPath = buildSkillsPath(opts?.harness, opts?.folder);
  const key = path === null && skillsPath === null ? null : `${scope}|${path ?? ""}|${skillsPath ?? ""}`;
  const epoch = useDaemonEpoch();
  const [state, setState] = useState<{ key: string | null } & ToolCommandsState>({ key: null, ...NOTHING });

  useEffect(() => {
    if (!wanted || key === null) return;
    let gone = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let looks = 0;

    let nativeRows: ToolCommand[] | null = path ? null : [];
    let hints: Record<string, string> = {};
    let cmdReading = Boolean(path);
    let cmdSettled = !path;
    let cmdFailed = false;
    let skillRows: ToolCommand[] = [];
    let skillsSettled = !skillsPath;

    const commit = () => {
      if (gone) return;
      // Do not clear ASKED/reading prematurely when /skills finished empty
      // while /commands is still in flight.
      if (!cmdSettled && skillRows.length === 0) return;
      setState((cur) => {
        const sameKey = cur.key === key;
        const baseNative = cmdFailed
          ? sameKey && cur.nativeCommands !== null
            ? cur.nativeCommands
            : []
          : (nativeRows ?? (sameKey ? cur.nativeCommands : null));
        const baseHints = cmdFailed ? (sameKey ? cur.hints : {}) : hints;
        const nextSkills = skillsSettled ? skillRows : sameKey ? cur.skills : [];
        const merged = mergeCommandsAndSkills(baseNative ?? [], nextSkills);
        return {
          key,
          commands: baseNative === null && nextSkills.length === 0 ? null : merged,
          nativeCommands: baseNative,
          skills: nextSkills,
          hints: baseHints,
          reading: cmdReading,
        };
      });
    };

    if (skillsPath) {
      get<unknown>(skillsPath)
        .then((raw) => {
          if (gone) return;
          skillRows = decodeBuildSkills(raw) ?? [];
          skillsSettled = true;
          commit();
        })
        .catch(() => {
          // Older daemon or test mocks that only stub /commands: tolerate silently.
          if (gone) return;
          skillRows = [];
          skillsSettled = true;
          commit();
        });
    }

    const readCommands = () => {
      if (!path) return;
      get<unknown>(path)
        .then((raw) => {
          if (gone) return;
          const rows = decodeCommands(raw);
          const again = rows !== null && saysReading(raw) && looks < COMMANDS_LOOKS;
          nativeRows = rows ?? [];
          hints = commandHints(raw);
          cmdReading = again;
          cmdSettled = true;
          cmdFailed = false;
          commit();
          if (again) {
            looks += 1;
            timer = setTimeout(readCommands, COMMANDS_LOOK_AGAIN_MS);
          }
        })
        .catch(() => {
          if (gone) return;
          cmdReading = false;
          cmdSettled = true;
          cmdFailed = true;
          commit();
        });
    };

    if (path) {
      readCommands();
    } else if (!skillsPath) {
      commit();
    }

    return () => {
      gone = true;
      if (timer) clearTimeout(timer);
    };
  }, [wanted, path, skillsPath, key, epoch]);

  if (key === null) return NOTHING;
  if (state.key === key) return state;
  return wanted && (path || skillsPath) ? ASKED : NOTHING;
}
