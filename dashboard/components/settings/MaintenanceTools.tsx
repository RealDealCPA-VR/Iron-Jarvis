"use client";

/**
 * Settings → Maintenance: the three things a user needs when something is
 * wrong and they are about to ask for help (v1.229.0, audit Wave 3 — OBS5,
 * D8, CL7). Before this the logs path appeared only inside a crash toast,
 * "what went wrong recently" lived in a file, and restoring a backup meant
 * the `ironjarvis restore` CLI.
 *
 *  - Copy diagnostics: ONE JSON blob — /health (version + instance),
 *    /diagnostics, /diagnostics/reliability, /diagnostics/errors — on the
 *    clipboard. An endpoint that fails is recorded as `{ error }` in the blob
 *    rather than dropped, and a copy that did not happen is never reported as
 *    one (the DraftCard rule): when no clipboard is reachable the JSON is shown
 *    in a box to select by hand, under a sentence that says so.
 *  - Open logs folder: the desktop bridge's `shell.openLogs` (IPC
 *    `shell:openLogs`, sender-checked in main.js). The button renders ONLY when
 *    that bridge exists — a browser tab has no folder to open.
 *  - Restore from backup…: lists GET /maintenance/backups, confirms by NAME and
 *    says a restart follows, then POST /maintenance/restore. The daemon refuses
 *    (409) while sessions or workflow runs are in flight; that sentence is
 *    shown as-is.
 *  - Copy backups to another drive (v1.249.0, R-05): the `backup_mirror_dir`
 *    and `backup_mirror_media` settings, saved through PUT /settings (which
 *    refuses a folder that cannot hold the copies and says why), and ONE
 *    plain-words line from GET /maintenance/backups -> `mirror`: off, the drive
 *    is missing, no copy yet, the last copy, or why it failed.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { ArchiveRestore, ClipboardCopy, FolderOpen, HardDrive } from "lucide-react";
import { get, post, put, ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { requestTidyRestart } from "@/lib/desktopShell";
import { hasOpenModal } from "@/components/Modal";
import { ErrorNote, LoaderInline, SectionLabel } from "@/components/ui";

type OpenLogsResult = { ok: boolean; path: string; error?: string } | null;

type Bridge = {
  clipboardWriteText?: (text: string) => Promise<unknown>;
  shell?: { openLogs?: () => Promise<OpenLogsResult> };
};

function bridge(): Bridge | undefined {
  if (typeof window === "undefined") return undefined;
  return (window as unknown as { ironjarvis?: Bridge }).ironjarvis;
}

export interface BackupRow {
  name: string;
  bytes: number;
  modified_at: string;
}

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err);
}

/** One fetch that never throws: a failed endpoint becomes `{ error }` in the blob. */
async function section<T>(path: string, pick?: (v: T) => unknown): Promise<unknown> {
  try {
    const v = await get<T>(path);
    return pick ? pick(v) : v;
  } catch (err) {
    return { error: errorText(err) };
  }
}

/** The diagnostics bundle as pretty JSON. Exported so the test reads the same text the clipboard gets. */
export async function collectDiagnostics(): Promise<string> {
  const [app, diagnostics, reliability, errors] = await Promise.all([
    section<{ version?: string; instance?: string }>("/health", (h) => ({
      version: h?.version ?? null,
      instance: h?.instance ?? null,
    })),
    section("/diagnostics"),
    section("/diagnostics/reliability"),
    section<{ errors?: unknown[] }>("/diagnostics/errors", (e) => e?.errors ?? e),
  ]);
  return JSON.stringify(
    { collected_at: new Date().toISOString(), app, diagnostics, reliability, recent_errors: errors },
    null,
    2,
  );
}

/** Put `text` on the clipboard; "unavailable" when nothing could take it. */
export async function copyPlain(text: string): Promise<"copied" | "unavailable"> {
  const ij = bridge();
  if (ij?.clipboardWriteText) {
    try {
      await ij.clipboardWriteText(text);
      return "copied";
    } catch {
      /* fall through to the browser path */
    }
  }
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return "copied";
    } catch {
      /* permission-gated or no focus */
    }
  }
  return "unavailable";
}

function fmtBytes(n: number): string {
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

function fmtWhen(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/** GET /maintenance/backups -> `mirror` (v1.249.0, R-05). */
export interface MirrorStatus {
  dir: string;
  media: boolean;
  configured: boolean;
  missing: boolean;
  last: {
    ok?: boolean;
    at?: string;
    error?: string | null;
    archive?: string | null;
    media?: { copied?: number; unchanged?: number; failed?: number; truncated?: boolean } | null;
  } | null;
}

/** The one plain-words line under the backup-copy field. Exported so the test
 *  reads the same sentence the card shows. */
export function mirrorLine(m: MirrorStatus | null | undefined): {
  tone: "ok" | "warn" | "muted";
  text: string;
} {
  // v1.314.0 (UX wave 2): never "Off" — this line sat under the media
  // checkbox, which is ticked by default, so "Off" read as "that box is off".
  // What is actually unset is the FOLDER, so the line says that.
  if (!m || !m.configured) {
    return { tone: "muted", text: "No backup folder set — backups stay on this PC only." };
  }
  if (m.missing) {
    return {
      tone: "warn",
      text: `The folder ${m.dir} isn’t there right now — is the drive plugged in? Backups still run on this PC.`,
    };
  }
  const last = m.last;
  if (!last) {
    return { tone: "muted", text: "No copy yet — the next backup makes one, or press Back up now." };
  }
  if (!last.ok) {
    return { tone: "warn", text: `The last copy didn’t complete: ${last.error ?? "unknown error"}` };
  }
  let mediaText = "";
  if (last.media) {
    const n = last.media.copied ?? 0;
    mediaText = n > 0 ? ` · ${n} new media file${n === 1 ? "" : "s"} copied` : " · media up to date";
    if (last.media.truncated) mediaText += " (the rest follow with the next backup)";
  }
  const partial = last.error ? ` · ${last.error}` : "";
  return {
    tone: last.error ? "warn" : "ok",
    text: `Last copy ${last.at ? fmtWhen(last.at) : ""}${mediaText}${partial}`,
  };
}

const TONE_CLASS: Record<"ok" | "warn" | "muted", string> = {
  ok: "text-zinc-400",
  warn: "text-amber-300/80",
  muted: "text-zinc-500",
};

/** Settings -> Maintenance: a second copy of every backup, on another drive. */
/** GET /maintenance/storage (v1.256.0, R-01). */
export interface StorageCategory {
  label: string;
  dir: string;
  path: string;
  files: number;
  bytes: number;
  newest: string | null;
  /** True for the folders "Clear old media" will move (generated media only). */
  clearable: boolean;
}

export interface StorageReport {
  home: string;
  total_bytes: number;
  categories: StorageCategory[];
  older_than_days: number;
  candidates: { files: number; bytes: number; largest: { rel: string; bytes: number }[] };
}

/**
 * What Iron Jarvis is keeping on disk, and a way to clear the part that is safe
 * to clear (v1.256.0, R-01).
 *
 * WHY THIS EXISTS. Measured on the live install: 814 MB of state, of which
 * `artifacts/` was 783 MB — 186 files, 57 of them videos totalling 676 MB, none
 * newer than August. Nothing pruned it and no screen reported it, so the only
 * way to find out was a file manager.
 *
 * TWO PRESSES, ON PURPOSE. "Clear" MOVES old media into the app's own trash and
 * names what it moved, so the press is recoverable; "Delete permanently" is the
 * separate one that frees the disk. The daemon cannot undo a bulk media delete
 * through the journal (its two file kinds would need a pre-image of the very
 * bytes being freed, or would invert to unlinking), so recoverability is the
 * move itself rather than a promise the journal cannot keep.
 */
function StorageReportCard({ disabled, refreshKey }: { disabled: boolean; refreshKey?: number }) {
  const epoch = useDaemonEpoch();
  const [report, setReport] = useState<StorageReport | null>(null);
  const [busy, setBusy] = useState<"" | "clear" | "purge">("");
  const [confirming, setConfirming] = useState<"clear" | "purge" | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    try {
      const next = await get<StorageReport>("/maintenance/storage");
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setReport(next);
      setErr(null);
    } catch (e) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setErr(errorText(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, refreshKey, epoch]);

  const run = useCallback(
    async (action: "clear_media" | "purge_trash") => {
      setBusy(action === "clear_media" ? "clear" : "purge");
      setErr(null);
      setNote(null);
      setConfirming(null);
      try {
        if (action === "clear_media") {
          const r = await post<{ moved: number; bytes: number; trash: string; failed: number }>(
            "/diagnostics/repair",
            { action, older_than_days: report?.older_than_days ?? 30 },
          );
          setNote(
            r.moved === 0
              ? "Nothing was old enough to clear."
              : `Moved ${r.moved} file${r.moved === 1 ? "" : "s"} (${fmtBytes(r.bytes)}) out of the way. ` +
                `They are still recoverable until you delete them permanently.` +
                (r.failed ? ` ${r.failed} could not be moved.` : ""),
          );
        } else {
          // The daemon deletes only the media cleared here (never what other
          // features set aside in the trash) and counts what really left the
          // disk; a file it could not delete is said, never claimed freed.
          const r = await post<{ deleted: number; bytes: number; failed?: number }>("/diagnostics/repair", {
            action,
          });
          const failed = r.failed ?? 0;
          const done =
            r.deleted === 0
              ? failed
                ? "Nothing was deleted."
                : "There was nothing waiting to be deleted."
              : `Deleted ${r.deleted} file${r.deleted === 1 ? "" : "s"} for good, freeing ${fmtBytes(r.bytes)}.`;
          const left = failed
            ? ` ${failed} file${failed === 1 ? "" : "s"} could not be deleted, so ${
                failed === 1 ? "it is" : "they are"
              } still in the trash.`
            : "";
          setNote(done + left);
        }
        await load();
      } catch (e) {
        setErr(errorText(e));
      } finally {
        setBusy("");
      }
    },
    [load, report?.older_than_days],
  );

  const rows = (report?.categories ?? []).filter((c) => c.files > 0 || c.bytes > 0);
  const trash = (report?.categories ?? []).find((c) => c.dir === "trash");
  // Everything else in Iron Jarvis's trash: never deleted from this card.
  const kept = (report?.categories ?? []).find((c) => c.dir === "trash-kept");
  const candidates = report?.candidates;
  const days = report?.older_than_days ?? 30;

  return (
    <div className="border-t hairline pt-4" data-testid="storage-report">
      <SectionLabel>What Iron Jarvis is keeping</SectionLabel>
      <p className="mt-1 text-[12px] leading-relaxed text-zinc-500">
        Everything the app stores on this PC, largest first. Only generated pictures, video and
        audio can be cleared here — your backups, undo history and project files are never touched.
      </p>

      {!report && !err && <p className="mt-2 text-[11px] text-zinc-500">Measuring…</p>}

      {rows.length > 0 && (
        <ul className="mt-2.5 space-y-1">
          {[...rows]
            .sort((a, b) => b.bytes - a.bytes)
            .map((c) => (
              <li
                key={c.dir}
                data-testid={`storage-row-${c.dir}`}
                className="flex items-baseline justify-between gap-3 text-[12px]"
              >
                <span className="min-w-0 truncate text-zinc-300">{c.label}</span>
                <span className="shrink-0 tabular-nums text-zinc-500">
                  {fmtBytes(c.bytes)}
                  {c.files > 0 && ` · ${c.files} file${c.files === 1 ? "" : "s"}`}
                  {c.newest && ` · newest ${fmtWhen(c.newest)}`}
                </span>
              </li>
            ))}
        </ul>
      )}

      {kept && kept.files > 0 && (
        <p className="mt-2 text-[11px] leading-relaxed text-zinc-500" data-testid="storage-trash-kept-where">
          {fmtBytes(kept.bytes)} set aside by other parts of Iron Jarvis, kept so they can still be put
          back, is in {kept.path}. Delete for good never removes it; delete it there yourself once you
          no longer need it back.
        </p>
      )}

      {report && (
        <p className="mt-2 text-[11px] text-zinc-400" data-testid="storage-total">
          {fmtBytes(report.total_bytes)} in total, under {report.home}
        </p>
      )}

      {candidates && candidates.files > 0 && confirming !== "clear" && (
        <button
          type="button"
          onClick={() => setConfirming("clear")}
          disabled={disabled || busy !== ""}
          className="btn-ghost mt-2.5 w-full justify-center py-1.5 text-xs"
          data-testid="storage-clear"
        >
          <HardDrive size={14} /> Clear {candidates.files} old file
          {candidates.files === 1 ? "" : "s"} ({fmtBytes(candidates.bytes)})
        </button>
      )}

      {candidates && candidates.files === 0 && report && (
        <p className="mt-2 text-[11px] text-zinc-500" data-testid="storage-nothing-to-clear">
          Nothing is older than {days} days, so there is nothing to clear.
        </p>
      )}

      {confirming === "clear" && candidates && (
        <div
          className="mt-2.5 rounded-lg border border-amber-400/25 bg-amber-400/[0.06] p-2.5"
          data-testid="storage-clear-confirm"
        >
          <p className="text-[12px] leading-relaxed text-amber-100">
            Move {candidates.files} file{candidates.files === 1 ? "" : "s"} ({fmtBytes(candidates.bytes)})
            older than {days} days out of the way? They go to the app&rsquo;s own trash first, so you
            can still get them back until you delete them permanently.
          </p>
          {candidates.largest.length > 0 && (
            <ul className="mt-1.5 space-y-0.5">
              {candidates.largest.slice(0, 5).map((f) => (
                <li key={f.rel} className="truncate font-mono text-[10.5px] text-amber-100/70">
                  {f.rel} · {fmtBytes(f.bytes)}
                </li>
              ))}
              {candidates.files > 5 && (
                <li className="text-[10.5px] text-amber-100/60">
                  …and {candidates.files - 5} more
                </li>
              )}
            </ul>
          )}
          <div className="mt-2 flex gap-2">
            <button
              type="button"
              onClick={() => void run("clear_media")}
              disabled={busy !== ""}
              className="btn-ghost flex-1 justify-center py-1.5 text-xs"
              data-testid="storage-clear-go"
            >
              {busy === "clear" ? <LoaderInline label="Clearing…" /> : "Yes, clear them"}
            </button>
            <button
              type="button"
              onClick={() => setConfirming(null)}
              disabled={busy !== ""}
              className="btn-ghost flex-1 justify-center py-1.5 text-xs"
            >
              Keep them
            </button>
          </div>
        </div>
      )}

      {trash && trash.files > 0 && (
        <div className="mt-2.5" data-testid="storage-trash">
          <p className="text-[11px] text-zinc-400">
            {trash.files} cleared file{trash.files === 1 ? "" : "s"} ({fmtBytes(trash.bytes)}) are
            waiting to be deleted. The space is only freed once they are.
          </p>
          {confirming !== "purge" ? (
            <button
              type="button"
              onClick={() => setConfirming("purge")}
              disabled={disabled || busy !== ""}
              className="btn-ghost mt-1.5 w-full justify-center py-1.5 text-xs"
              data-testid="storage-purge"
            >
              <ArchiveRestore size={14} /> Delete permanently ({fmtBytes(trash.bytes)})
            </button>
          ) : (
            <div className="mt-1.5 flex gap-2" data-testid="storage-purge-confirm">
              <button
                type="button"
                onClick={() => void run("purge_trash")}
                disabled={busy !== ""}
                className="btn-ghost flex-1 justify-center py-1.5 text-xs"
                data-testid="storage-purge-go"
              >
                {busy === "purge" ? <LoaderInline label="Deleting…" /> : "Delete for good"}
              </button>
              <button
                type="button"
                onClick={() => setConfirming(null)}
                disabled={busy !== ""}
                className="btn-ghost flex-1 justify-center py-1.5 text-xs"
              >
                Cancel
              </button>
            </div>
          )}
        </div>
      )}

      {note && (
        <p className="mt-1.5 text-[11px] text-zinc-400" data-testid="storage-note">
          {note}
        </p>
      )}
      {err && (
        <ErrorNote>
          <span className="flex flex-wrap items-center gap-2">
            <span>{err}</span>
            <button
              type="button"
              data-testid="storage-retry"
              onClick={() => void load()}
              className="underline underline-offset-2 hover:text-zinc-100"
            >
              Try again
            </button>
          </span>
        </ErrorNote>
      )}
    </div>
  );
}

function BackupMirror({ disabled, refreshKey }: { disabled: boolean; refreshKey?: number }) {
  const epoch = useDaemonEpoch();
  const [dir, setDir] = useState("");
  const [media, setMedia] = useState(true);
  const [saved, setSaved] = useState<{ dir: string; media: boolean } | null>(null);
  const [status, setStatus] = useState<MirrorStatus | null>(null);
  const [statusErr, setStatusErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const busyRef = useRef(false);
  const settingsSeqRef = useRef(0);
  const statusSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      busyRef.current = false;
    };
  }, []);

  // What the user has typed is never overwritten by a load that lands late
  // (measured on the live check: the settings GET resolved AFTER the folder
  // was typed, blanked the box, and Save then stored an empty folder). The
  // baseline still updates, so "Save" stays enabled while the two differ.
  const touched = useRef(false);

  const loadSettings = useCallback(async () => {
    const seq = ++settingsSeqRef.current;
    try {
      const r = await get<{ settings?: Record<string, unknown> }>("/settings");
      if (!mountedRef.current || seq !== settingsSeqRef.current) return;
      const s = r?.settings ?? {};
      const d = typeof s.backup_mirror_dir === "string" ? s.backup_mirror_dir : "";
      const m = s.backup_mirror_media !== false;
      if (!touched.current) {
        setDir(d);
        setMedia(m);
      }
      setSaved({ dir: d, media: m });
    } catch {
      /* the field stays empty; Save still works */
    }
  }, []);

  const loadStatus = useCallback(async () => {
    const seq = ++statusSeqRef.current;
    try {
      const r = await get<{ mirror?: MirrorStatus }>("/maintenance/backups");
      if (!mountedRef.current || seq !== statusSeqRef.current) return;
      setStatus(r?.mirror ?? null);
      setStatusErr(null);
    } catch (e) {
      if (!mountedRef.current || seq !== statusSeqRef.current) return;
      setStatusErr(errorText(e));
    }
  }, []);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings, epoch]);
  useEffect(() => {
    void loadStatus();
  }, [loadStatus, refreshKey, epoch]);

  const trimmed = dir.trim();
  const dirty = !saved || saved.dir !== trimmed || saved.media !== media;

  async function save() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setErr(null);
    setNote(null);
    try {
      await put("/settings", { values: { backup_mirror_dir: trimmed, backup_mirror_media: media } });
      if (!mountedRef.current) return;
      setSaved({ dir: trimmed, media });
      setNote(
        trimmed
          ? `Saved — every backup is now also copied to ${trimmed}.`
          : "Saved — backups are kept on this PC only.",
      );
      await loadStatus();
    } catch (e) {
      if (mountedRef.current) setErr(errorText(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  const line = mirrorLine(status);
  return (
    <div className="border-t hairline pt-4" data-testid="backup-mirror">
      <SectionLabel>Copy backups to another drive</SectionLabel>
      <p className="mt-1 text-[12px] leading-relaxed text-zinc-500">
        After every backup, also save a copy in a folder on another drive — a USB drive or a second
        disk — so one failed disk can’t take your data and its backups with it.
      </p>
      <div className="mt-2.5 flex gap-2">
        <input
          id="backup-mirror-dir"
          aria-label="Backup copy folder"
          value={dir}
          onChange={(e) => {
            touched.current = true;
            setDir(e.target.value);
            setNote(null);
            setErr(null);
          }}
          placeholder="e.g. D:\Iron Jarvis backups"
          disabled={disabled || busy}
          spellCheck={false}
          className="min-w-0 flex-1 rounded-lg border hairline bg-ink-900/60 px-2 py-1.5 font-mono text-xs text-zinc-200"
        />
        <button
          type="button"
          onClick={save}
          disabled={disabled || busy || !dirty}
          className="btn-ghost justify-center px-3 py-1.5 text-xs"
        >
          {busy ? (
            <LoaderInline label="Saving…" />
          ) : (
            <>
              <HardDrive size={14} /> Save
            </>
          )}
        </button>
      </div>
      {/* v1.314.0: the status line sits right under the folder it describes,
          not under the media checkbox (it read as that box's state). */}
      {statusErr ? (
        <p
          data-testid="backup-mirror-status"
          className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-amber-300/80"
        >
          <span>Couldn’t read backup copy status: {statusErr}</span>
          <button
            type="button"
            data-testid="backup-mirror-retry"
            onClick={() => void loadStatus()}
            className="underline underline-offset-2 hover:text-amber-100"
          >
            Try again
          </button>
        </p>
      ) : (
        <p data-testid="backup-mirror-status" className={`mt-1.5 text-[11px] ${TONE_CLASS[line.tone]}`}>
          {line.text}
        </p>
      )}
      <label className="mt-2 flex items-center gap-2 text-[12px] text-zinc-400">
        <input
          id="backup-mirror-media"
          type="checkbox"
          checked={media}
          onChange={(e) => {
            touched.current = true;
            setMedia(e.target.checked);
            setNote(null);
          }}
          disabled={disabled || busy}
        />
        Also keep generated images, video and audio there (only new files are copied each time)
      </label>
      {note && <p className="mt-1 text-[11px] text-zinc-400">{note}</p>}
      {err && <ErrorNote>{err}</ErrorNote>}
      <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-500">
        The copy holds everything a restore needs — your database, settings and saved logins — so
        keep that drive somewhere safe.
      </p>
    </div>
  );
}

/** v1.446.0: the word the daemon puts in the name of a backup it wrote just
 *  before a restore (``maintenance.SAFETY_TAG``). */
export const SAFETY_TAG = "before-restore";
export const SAFETY_LABEL = "saved before a restore";

export function isSafetyBackup(name: string): boolean {
  return name.includes(`-${SAFETY_TAG}`);
}

/** The note shown while Iron Jarvis restarts after a restore. Names the backup
 *  of the replaced state when the daemon wrote one (an older daemon did not). */
export function restoredNote(r: { restored_from: string; files: number; saved_as?: string }): string {
  const undo = r.saved_as
    ? ` Your previous state was saved as ${r.saved_as}. Restore it to undo this.`
    : "";
  return `Restored ${r.files} file(s) from ${r.restored_from}.${undo} Iron Jarvis is restarting on that snapshot.`;
}

export function MaintenanceTools({
  disabled = false,
  onRestartRequested,
  refreshKey,
}: {
  disabled?: boolean;
  /** Called after a successful restore with the note to show while reconnecting. */
  onRestartRequested: (note: string) => void | Promise<void>;
  /** v1.249.0: bumped by the page after "Back up now" — re-reads the copy status. */
  refreshKey?: number;
}) {
  const epoch = useDaemonEpoch();
  const mountedRef = useRef(true);
  const copyTimerRef = useRef<number | null>(null);
  const copyBusyRef = useRef(false);
  const restoreBusyRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      copyBusyRef.current = false;
      restoreBusyRef.current = false;
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, []);

  // --- Copy diagnostics ----------------------------------------------------
  const [copyState, setCopyState] = useState<"idle" | "busy" | "copied" | "unavailable">("idle");
  const [fallbackText, setFallbackText] = useState<string | null>(null);

  const copyDiagnostics = useCallback(async () => {
    if (copyBusyRef.current) return;
    copyBusyRef.current = true;
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    setCopyState("busy");
    setFallbackText(null);
    try {
      const text = await collectDiagnostics();
      const outcome = await copyPlain(text);
      if (!mountedRef.current) return;
      if (outcome === "copied") {
        setCopyState("copied");
        copyTimerRef.current = window.setTimeout(() => {
          copyTimerRef.current = null;
          if (mountedRef.current) setCopyState("idle");
        }, 2500);
      } else {
        setFallbackText(text);
        setCopyState("unavailable");
      }
    } finally {
      copyBusyRef.current = false;
      if (mountedRef.current) {
        setCopyState((cur) => (cur === "busy" ? "idle" : cur));
      }
    }
  }, []);

  // --- Open logs folder (desktop only) ---------------------------------------
  const [canOpenLogs, setCanOpenLogs] = useState(false);
  const [logsNote, setLogsNote] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    setCanOpenLogs(typeof bridge()?.shell?.openLogs === "function");
  }, []);

  const openLogs = useCallback(async () => {
    setLogsNote(null);
    const fn = bridge()?.shell?.openLogs;
    if (!fn) return;
    try {
      const r = await fn();
      if (!mountedRef.current) return;
      if (!r) setLogsNote({ ok: false, text: "The desktop shell refused the request." });
      else if (r.ok) setLogsNote({ ok: true, text: `Opened ${r.path}` });
      else setLogsNote({ ok: false, text: `Couldn’t open ${r.path}: ${r.error ?? "unknown error"}` });
    } catch (err) {
      if (mountedRef.current) {
        setLogsNote({ ok: false, text: `Couldn’t open the logs folder: ${errorText(err)}` });
      }
    }
  }, []);

  // --- Restore from backup ---------------------------------------------------
  const [backups, setBackups] = useState<BackupRow[] | null>(null);
  const [backupsLoading, setBackupsLoading] = useState(false);
  const [backupsErr, setBackupsErr] = useState<string | null>(null);
  const backupsSeqRef = useRef(0);
  const [picked, setPicked] = useState<string>("");
  const [confirming, setConfirming] = useState(false);
  const [restoreBusy, setRestoreBusy] = useState(false);
  const [restoreErr, setRestoreErr] = useState<string | null>(null);

  useEffect(() => {
    if (!confirming) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing || e.keyCode === 229) return;
      if (hasOpenModal() || restoreBusy || restoreBusyRef.current) return;
      e.preventDefault();
      e.stopPropagation();
      setConfirming(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [confirming, restoreBusy]);

  const loadBackups = useCallback(async () => {
    const seq = ++backupsSeqRef.current;
    setBackupsLoading(true);
    try {
      const r = await get<{ backups: BackupRow[] }>("/maintenance/backups");
      if (!mountedRef.current || seq !== backupsSeqRef.current) return;
      const rows = Array.isArray(r?.backups) ? r.backups : [];
      setBackups(rows);
      setBackupsErr(null);
      setPicked((cur) => (cur && rows.some((b) => b.name === cur) ? cur : (rows[0]?.name ?? "")));
    } catch (err) {
      if (!mountedRef.current || seq !== backupsSeqRef.current) return;
      setBackupsErr(errorText(err));
    } finally {
      if (mountedRef.current && seq === backupsSeqRef.current) setBackupsLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadBackups();
  }, [loadBackups, refreshKey, epoch]);

  const pickedRow = backups?.find((b) => b.name === picked) ?? null;

  async function confirmRestore() {
    if (!pickedRow || restoreBusyRef.current) return;
    restoreBusyRef.current = true;
    setRestoreBusy(true);
    setRestoreErr(null);
    try {
      const r = await post<{
        ok: boolean;
        restored_from: string;
        files: number;
        /** v1.446.0: the backup of the state this restore replaced. */
        saved_as?: string;
      }>(
        "/maintenance/restore",
        { name: pickedRow.name },
      );
      if (!mountedRef.current) return;
      setConfirming(false);
      // v1.433.0 (A8): the restore stops Iron Jarvis itself (half a second
      // after it answers). Tell the desktop app first that this stop is a
      // restart it should expect, or its supervisor counts it as a crash. A
      // browser tab has no bridge: nothing to tell.
      await requestTidyRestart({ stopping: true });
      if (!mountedRef.current) return;
      await onRestartRequested(restoredNote(r));
    } catch (err) {
      if (mountedRef.current) setRestoreErr(errorText(err));
    } finally {
      restoreBusyRef.current = false;
      if (mountedRef.current) setRestoreBusy(false);
    }
  }

  return (
    <>
      <StorageReportCard disabled={disabled} refreshKey={refreshKey} />

      <BackupMirror disabled={disabled} refreshKey={refreshKey} />

      <div className="border-t hairline pt-4" data-testid="copy-diagnostics">
        <SectionLabel>Copy diagnostics</SectionLabel>
        <p className="mt-1 text-[12px] leading-relaxed text-zinc-500">
          Version, health, background loops, disk, provider failures and the last 50 warnings and
          errors, as one JSON blob to paste into a report.
        </p>
        <div className="mt-2.5 flex gap-2">
          <button
            type="button"
            onClick={copyDiagnostics}
            disabled={disabled || copyState === "busy"}
            className="btn-ghost flex-1 justify-center py-1.5 text-xs"
          >
            {copyState === "busy" ? (
              <LoaderInline label="Collecting…" />
            ) : (
              <>
                <ClipboardCopy size={14} />{" "}
                {copyState === "copied" ? "Copied" : "Copy diagnostics"}
              </>
            )}
          </button>
          {canOpenLogs && (
            <button
              type="button"
              onClick={openLogs}
              disabled={disabled}
              className="btn-ghost flex-1 justify-center py-1.5 text-xs"
              title="Opens the folder holding daemon.log, dashboard.log and desktop.log"
            >
              <FolderOpen size={14} /> Open logs folder
            </button>
          )}
        </div>
        {copyState === "unavailable" && fallbackText !== null && (
          <div className="mt-2">
            <p className="text-[11px] text-amber-300/80">
              Clipboard unavailable here — select and copy the text below.
            </p>
            <textarea
              readOnly
              value={fallbackText}
              aria-label="Diagnostics JSON"
              className="mt-1.5 h-32 w-full rounded-lg border hairline bg-ink-900/60 p-2 font-mono text-[10px] text-zinc-300"
            />
          </div>
        )}
        {logsNote &&
          (logsNote.ok ? (
            <p className="mt-2 text-[11px] text-zinc-400">{logsNote.text}</p>
          ) : (
            <p className="mt-2 text-[11px] text-amber-300/80">{logsNote.text}</p>
          ))}
      </div>

      <div className="border-t hairline pt-4" data-testid="restore-backup">
        <SectionLabel>Restore from backup</SectionLabel>
        <p className="mt-1 text-[12px] leading-relaxed text-zinc-500">
          Replace the database and settings with an earlier snapshot. Your current state is saved
          as a backup first, so you can undo it. Iron Jarvis restarts right after, and won’t
          restore while something is still running.
        </p>
        {backupsErr && (
          <p className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-amber-300/80">
            <span>Couldn’t list backups: {backupsErr}</span>
            <button
              type="button"
              data-testid="backups-retry"
              onClick={() => void loadBackups()}
              className="underline underline-offset-2 hover:text-amber-100"
            >
              Try again
            </button>
          </p>
        )}
        {!backupsLoading && backups && backups.length === 0 && !backupsErr && (
          <p className="mt-2 text-[11px] text-zinc-500">No backups yet — “Back up now” writes the first one.</p>
        )}
        {backups && backups.length > 0 && (
          <div className="mt-2.5 space-y-2">
            <select
              aria-label="Backup to restore"
              value={picked}
              onChange={(e) => {
                setPicked(e.target.value);
                setConfirming(false);
                setRestoreErr(null);
              }}
              disabled={disabled || restoreBusy}
              className="w-full rounded-lg border hairline bg-ink-900/60 px-2 py-1.5 text-xs text-zinc-200"
            >
              {backups.map((b) => (
                <option key={b.name} value={b.name}>
                  {fmtWhen(b.modified_at)} · {fmtBytes(b.bytes)} ·{" "}
                  {isSafetyBackup(b.name) ? `${SAFETY_LABEL} · ` : ""}
                  {b.name}
                </option>
              ))}
            </select>
            {!confirming ? (
              <button
                type="button"
                onClick={() => {
                  setRestoreErr(null);
                  setConfirming(true);
                }}
                disabled={disabled || restoreBusy || !pickedRow}
                className="btn-ghost w-full justify-center border-amber-500/30 py-1.5 text-xs text-amber-200 hover:border-amber-500/50 hover:text-amber-100"
              >
                <ArchiveRestore size={14} /> Restore from backup…
              </button>
            ) : (
              <div
                role="dialog"
                aria-modal="true"
                aria-label="Confirm restore"
                className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-2.5 text-[12px] text-zinc-300"
              >
                <p>
                  Restore <span className="font-mono text-amber-200">{pickedRow?.name}</span> (from{" "}
                  {pickedRow ? fmtWhen(pickedRow.modified_at) : ""})? Your current database and
                  settings will be replaced by that snapshot, and{" "}
                  <strong>Iron Jarvis restarts</strong> right after. Your current state is saved as
                  a new backup first, so you can restore it to undo this.
                </p>
                <div className="mt-2 flex gap-2">
                  <button
                    type="button"
                    onClick={confirmRestore}
                    disabled={restoreBusy}
                    className="btn-accent flex-1 justify-center py-1 text-xs"
                  >
                    {restoreBusy ? <LoaderInline label="Restoring…" /> : "Restore and restart"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirming(false)}
                    disabled={restoreBusy}
                    className="btn-ghost flex-1 justify-center py-1 text-xs"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
        {restoreErr && <ErrorNote>{restoreErr}</ErrorNote>}
      </div>
    </>
  );
}
