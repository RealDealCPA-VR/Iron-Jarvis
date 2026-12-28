"use client";

/**
 * Next leaps 28-a: THE RECORD FOR THIS FOLDER, in the model menu of a coding
 * session (Chat › Code's ModelMenu, Build › Code's ModelPicker). Under each
 * tool and model, one muted line from the daemon's own record
 * (`GET /build/scoreboard?folder=`, `harness/scoreboard`): "In this folder:
 * kept 7 of 9, passed its checks 8 of 9". The daemon writes the words (every
 * figure with its count, "(too few to judge)" under five decided pieces, work
 * not decided yet said apart); this file only decodes them and finds the
 * row's line. Nothing on record: no line at all. The record chooses nothing
 * (D-28.1).
 *
 * READ ONCE PER MENU OPENING (`useCodingRecord(folder, open)`): never while
 * the menu is closed, never on a timer (G7). A read that fails shows nothing.
 */

import { useEffect, useRef, useState } from "react";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";

/** Chat › Code's own coding tool on the record. */
export const JARVIS_TOOL = "jarvis";

export interface CodingRecordRow {
  surface: string;
  tool: string;
  provider: string;
  model: string;
  kept: number;
  thrown: number;
  undecided: number;
  passed: number;
  failed: number;
  samples: number;
  words: string;
}

export interface CodingRecord {
  folder: string;
  rows: CodingRecordRow[];
}

function count(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0;
}

function str(v: unknown, cap = 400): string {
  return typeof v === "string" ? v.slice(0, cap) : "";
}

/** The daemon's answer, defensively: anything malformed reads as no rows. */
export function decodeCodingRecord(raw: unknown): CodingRecord {
  const o = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const rows = Array.isArray(o.rows) ? o.rows : [];
  return {
    folder: str(o.folder, 4096),
    rows: rows
      .filter((r): r is Record<string, unknown> => !!r && typeof r === "object")
      .map((r) => ({
        surface: str(r.surface, 20),
        tool: str(r.tool, 60),
        provider: str(r.provider, 120),
        model: str(r.model, 200),
        kept: count(r.kept),
        thrown: count(r.thrown),
        undecided: count(r.undecided),
        passed: count(r.passed),
        failed: count(r.failed),
        samples: count(r.samples),
        words: str(r.words),
      }))
      .filter((r) => r.words.trim() !== ""),
  };
}

/** The line for one menu row: Chat › Code's `provider::model` value, or a
 *  Build › Code tool and model id (""= the tool's own default). "" when the
 *  record holds nothing for it. */
export function recordLine(
  record: CodingRecord | null,
  tool: string,
  model: string,
  provider = "",
  alias?: (model: string) => string | null,
): string {
  if (!record || !tool) return "";
  const hit = record.rows.find((r) => {
    if (r.tool !== tool) return false;
    if (tool === JARVIS_TOOL && r.provider !== provider) return false;
    return r.model === model || (!!alias && !!r.model && alias(r.model) === model);
  });
  return hit?.words ?? "";
}

/** Chat › Code's menu value ("provider::model") as the record keys it. */
export function jarvisLine(record: CodingRecord | null, value: string): string {
  const at = value.indexOf("::");
  if (at <= 0) return "";
  return recordLine(record, JARVIS_TOOL, value.slice(at + 2), value.slice(0, at));
}

/** The folder's record, read each time `open` turns true (and the folder is
 *  known); null until it arrives, or when the read fails. */
export function useCodingRecord(folder: string | null | undefined, open: boolean): CodingRecord | null {
  // Kept with the folder it is for: another folder's record is never shown.
  const [got, setGot] = useState<{ folder: string; record: CodingRecord | null } | null>(null);
  const where = (folder || "").trim();
  useEffect(() => {
    if (!open || !where) return;
    let live = true;
    // (A read that cannot even start is a read that failed: nothing shown.)
    Promise.resolve()
      .then(() => get<unknown>(`/build/scoreboard?folder=${encodeURIComponent(where)}`))
      .then((raw) => {
        if (live) setGot({ folder: where, record: decodeCodingRecord(raw) });
      })
      .catch(() => {
        if (live) setGot({ folder: where, record: null });
      });
    return () => {
      live = false;
    };
  }, [open, where]);
  return where && got?.folder === where ? got.record : null;
}

/* ------------------------------------------------------------------------ *
 * Next leaps 28-b: THIS FOLDER'S RECORD, the panel a quiet press in either
 * model menu opens (`GET /build/scoreboard/panel?folder=`,
 * `harness/scoreboard_panel`). Each tool and model split by the kind of
 * work, the usual time and cost of a kept piece (pay per use, your plan and
 * free kept apart, never added), one comparison sentence when the counts
 * allow it, and the model team's members beside it. The daemon writes every
 * word (each figure with its count); this file only decodes them. Read once
 * per opening of the panel, never on a timer (G7).
 * ------------------------------------------------------------------------ */

/** The press in both menus, and the panel's heading (VOCABULARY.md). */
export const RECORD_PANEL_TITLE = "This folder's record";

export interface RecordPanelRow {
  label: string;
  words: string;
  kinds: string[];
  time: string;
  cost: string[];
  /** 28-c: "Nightly test: passed 4 of 6" ("" = none), apart from the real work. */
  nightly: string;
}

/** 28-c: the folder's nightly test switch, as the daemon words it.
 *  `offered` false: nothing here can be tested at night, and `why` says so
 *  instead of the switch (the switch stays while it is on, so it can be
 *  turned off). `last`: why the newest night tested nothing here ("" none). */
export interface NightlySwitch {
  on: boolean;
  label: string;
  note: string;
  offered: boolean;
  why: string;
  last: string;
}

export interface RecordPanelMember {
  name: string;
  model: string;
  roles: { label: string; words: string }[];
}

export interface RecordPanel {
  folder: string;
  rows: RecordPanelRow[];
  sentence: string;
  team: RecordPanelMember[];
  teamNote: string;
  note: string;
  /** 28-c: null when the daemon sent no switch. */
  nightly: NightlySwitch | null;
}

function strings(v: unknown, cap = 400): string[] {
  return Array.isArray(v) ? v.map((x) => str(x, cap)).filter((x) => x.trim() !== "") : [];
}

/** The daemon's answer, defensively: anything malformed reads as nothing. */
export function decodeRecordPanel(raw: unknown): RecordPanel {
  const o = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const rows = Array.isArray(o.rows) ? o.rows : [];
  const team = Array.isArray(o.team) ? o.team : [];
  return {
    folder: str(o.folder, 4096),
    rows: rows
      .filter((r): r is Record<string, unknown> => !!r && typeof r === "object")
      .map((r) => ({
        label: str(r.label, 400),
        words: str(r.words),
        kinds: (Array.isArray(r.kinds) ? r.kinds : [])
          .map((k) => (k && typeof k === "object" ? str((k as Record<string, unknown>).words) : ""))
          .filter((k) => k.trim() !== ""),
        time: str(r.time),
        cost: strings(r.cost),
        nightly: str(r.nightly),
      }))
      .filter((r) => r.words.trim() !== ""),
    sentence: str(o.sentence),
    team: team
      .filter((m): m is Record<string, unknown> => !!m && typeof m === "object")
      .map((m) => ({
        name: str(m.name, 120),
        model: str(m.model, 320),
        roles: (Array.isArray(m.roles) ? m.roles : [])
          .filter((x): x is Record<string, unknown> => !!x && typeof x === "object")
          .map((x) => ({ label: str(x.label, 120), words: str(x.words, 200) }))
          .filter((x) => x.label !== "" && x.words !== ""),
      }))
      .filter((m) => m.name !== ""),
    teamNote: str(o.team_note),
    note: str(o.note),
    nightly: decodeNightlySwitch(o.nightly),
  };
}

function decodeNightlySwitch(raw: unknown): NightlySwitch | null {
  if (!raw || typeof raw !== "object") return null;
  const o = raw as Record<string, unknown>;
  const label = str(o.label, 200);
  return label
    ? {
        on: o.on === true,
        label,
        note: str(o.note, 800),
        offered: o.offered === true,
        why: str(o.why, 400),
        last: str(o.last, 800),
      }
    : null;
}

/** 28-c: the answer of the switch's press: whether it is on now, and the
 *  change's Undo (`POST /undo/{action_id}`; "" when nothing changed). */
export interface NightlyPress {
  on: boolean;
  actionId: string;
}

export function decodeNightlyPress(raw: unknown): NightlyPress {
  const o = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  return { on: o.on === true, actionId: str(o.action_id, 200) };
}

/** 28-c: turn the nightly test on or off for one folder (the settings row
 *  `nightly_test_folders`, journaled with its Undo). */
export async function setNightlyTest(folder: string, on: boolean): Promise<NightlyPress> {
  return decodeNightlyPress(await post<unknown>("/build/scoreboard/nightly", { folder, on }));
}

/** 28-c: Undo the switch's last press. */
export async function undoNightlyTest(actionId: string): Promise<void> {
  await post<unknown>(`/undo/${encodeURIComponent(actionId)}`, {});
}

/** The panel's answer: "loading", the record, or "failed". Read each time
 *  `open` turns true (and the folder is known), once; another folder's
 *  answer, or the answer of an earlier opening, is never shown. */
export function useRecordPanel(
  folder: string | null | undefined,
  open: boolean,
  refreshKey = 0,
): RecordPanel | "loading" | "failed" {
  const epoch = useDaemonEpoch();
  const [got, setGot] = useState<{ folder: string; panel: RecordPanel | "failed" } | null>(null);
  const [epochRetry, setEpochRetry] = useState(0);
  const where = (folder || "").trim();
  const prevEpochRef = useRef(epoch);
  const panelRef = useRef<RecordPanel | "failed" | null>(null);
  panelRef.current = got && got.folder === where ? got.panel : null;

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (open && where && (panelRef.current === null || panelRef.current === "failed")) {
      setEpochRetry((n) => n + 1);
    }
  }, [epoch, open, where]);

  useEffect(() => {
    if (!open || !where) return;
    let live = true;
    setGot(null);
    Promise.resolve()
      .then(() => get<unknown>(`/build/scoreboard/panel?folder=${encodeURIComponent(where)}`))
      .then((raw) => {
        if (live) setGot({ folder: where, panel: decodeRecordPanel(raw) });
      })
      .catch(() => {
        if (live) setGot({ folder: where, panel: "failed" });
      });
    return () => {
      live = false;
    };
  }, [open, where, refreshKey, epochRetry]);
  if (!where) return "failed";
  return got && got.folder === where ? got.panel : "loading";
}
