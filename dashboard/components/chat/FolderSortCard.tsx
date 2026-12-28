"use client";

/**
 * "Sort this stack" for a FOLDER (idea 31, phase 31-b): the plan card under
 * the reply.
 *
 *   Sort Downloads                 40 files · 36 to move · 2 copies set aside · 2 stay
 *   statement_03.txt → Bank statements/2026-03 Bank statement.txt   [Change]
 *   statement_01 (1).txt → Set aside, the same as statement_01.txt [Keep]
 *   todo.txt → Stays here
 *   … Show all 40
 *   scan.pdf has 60 pages and may hold several documents.  [Sort it into documents]
 *   Nothing moves until you confirm. Nothing is deleted.            [Confirm]
 *
 * One main button (Confirm). Confirm posts the rows the user changed to
 * POST /documents/stack/{id}/move, which moves every file in ONE files_move
 * call through the tool registry; one Undo (POST /documents/stack/{id}/undo,
 * the ordinary Undo of that call) puts every file back. The daemon checks
 * every change again before anything moves. At 390 px every row wraps and
 * nothing pans sideways.
 */

import { useEffect, useRef, useState } from "react";
import { Check, FolderOpen, FolderTree, RotateCcw } from "lucide-react";
import { get, post } from "@/lib/api";
import { Button } from "@/components/ui";
import { FilePickerModal } from "@/components/FilePickerModal";
import { StackPlanCard } from "@/components/chat/StackPlanCard";
import { openPlace } from "@/lib/sourceLink";
import { folderInside, decodeStackCard, type StackCard, type StackScope } from "@/lib/stackPlan";
import {
  decodeFolderSortCard,
  folderSummary,
  folderUndoNote,
  leaveHere,
  moveBody,
  movedWords,
  placeAt,
  splitPlace,
  type FolderRow,
  type FolderSortCard as Card,
} from "@/lib/folderSort";

/** Rows shown before "Show all". */
const FIRST_ROWS = 12;

function errorWords(err: unknown, fallback: string): string {
  const msg = (err as { message?: string })?.message;
  return typeof msg === "string" && msg.trim() ? msg : fallback;
}

function joinRoot(root: string, rel: string): string {
  const sep = root.includes("\\") ? "\\" : "/";
  return `${root.replace(/[\\/]+$/, "")}${sep}${rel.split("/").join(sep)}`;
}

function RowLine({
  row,
  editing,
  onEdit,
  onLeave,
}: {
  row: FolderRow;
  editing: boolean;
  onEdit: () => void;
  onLeave: () => void;
}) {
  const stays = !row.trash && row.to === row.from;
  return (
    <div className="flex min-w-0 flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
      <span className="min-w-0 text-zinc-300 [overflow-wrap:anywhere]">{row.from}</span>
      <span className="text-zinc-600" aria-hidden>
        →
      </span>
      <span
        className={`min-w-0 [overflow-wrap:anywhere] ${row.trash ? "text-tone-warn" : stays ? "text-zinc-500" : "text-zinc-100"}`}
      >
        {row.trash ? `Set aside, the same as ${row.same_as}` : stays ? "Stays here" : row.to}
      </span>
      {!editing && (
        <span className="ml-auto inline-flex gap-1">
          {row.trash ? (
            <button
              type="button"
              onClick={onLeave}
              data-testid={`folder-keep-${row.from}`}
              className="rounded-md px-1.5 py-0.5 text-[12px] text-accent-soft hover:bg-accent/[0.08]"
            >
              Keep
            </button>
          ) : (
            <button
              type="button"
              onClick={onEdit}
              data-testid={`folder-change-${row.from}`}
              className="rounded-md px-1.5 py-0.5 text-[12px] text-zinc-400 hover:text-zinc-100"
            >
              Change
            </button>
          )}
        </span>
      )}
      {row.reason && !stays && (
        <span className="basis-full text-[11px] text-zinc-500 [overflow-wrap:anywhere]">{row.reason}</span>
      )}
    </div>
  );
}

export function FolderSortCard({
  card,
  onSettle,
  scope,
}: {
  card: Card;
  onSettle: (next: Card) => void;
  /** The chat this card is in, read at the press (its id and Local only). */
  scope?: () => StackScope;
}) {
  const [stateForPlan, setStateForPlan] = useState(card.plan_id);
  const [rowsState, setRowsState] = useState<{ planId: string; rows: FolderRow[] }>({
    planId: card.plan_id,
    rows: card.rows,
  });
  const [all, setAll] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState<{ folder: string; name: string }>({ folder: "", name: "" });
  const [picker, setPicker] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);
  const prevPlanIdRef = useRef(card.plan_id);
  useEffect(() => {
    if (prevPlanIdRef.current === card.plan_id) return;
    prevPlanIdRef.current = card.plan_id;
    genRef.current += 1;
    busyRef.current = false;
    setStateForPlan(card.plan_id);
    setRowsState({ planId: card.plan_id, rows: card.rows });
    setAll(false);
    setEditing(null);
    setDraft({ folder: "", name: "" });
    setPicker(false);
    setBusy(false);
    setError("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [card.plan_id]);

  const samePlan = stateForPlan === card.plan_id;
  const rows = rowsState.planId === card.plan_id ? rowsState.rows : card.rows;
  const activeAll = samePlan ? all : false;
  const activeEditing = samePlan ? editing : null;
  const activeDraft = samePlan ? draft : { folder: "", name: "" };
  const activePicker = samePlan ? picker : false;
  const activeBusy = samePlan ? busy : false;
  const activeError = samePlan ? error : "";

  const setRows = (updater: (cur: FolderRow[]) => FolderRow[]) => {
    setRowsState((prev) => ({
      planId: card.plan_id,
      rows: updater(prev.planId === card.plan_id ? prev.rows : card.rows),
    }));
  };

  const settlePile = (path: string, next: StackCard) =>
    onSettle({ ...card, piles: { ...(card.piles ?? {}), [path]: next } });

  function startEdit(row: FolderRow) {
    const [folder, name] = splitPlace(row.to || row.from);
    setStateForPlan(card.plan_id);
    setDraft({ folder, name });
    setEditing(row.from);
  }

  function saveEdit() {
    if (activeEditing == null) return;
    setRows((cur) => placeAt(cur, activeEditing, activeDraft.folder, activeDraft.name));
    setEditing(null);
  }

  // confirmPlan, never a bare `confirm`: a call of `confirm()` reads as the
  // browser's own prompt, and settings-panel-words G68 pins that none exists.
  async function confirmPlan() {
    if (busyRef.current || activeBusy) return;
    const mine = genRef.current;
    const snap = card;
    const snapRows = rows;
    busyRef.current = true;
    setStateForPlan(snap.plan_id);
    setBusy(true);
    setError("");
    try {
      const res = await post<{ card?: unknown }>(
        `/documents/stack/${encodeURIComponent(snap.plan_id)}/move`,
        moveBody(snapRows, snap.rows),
        { timeoutMs: 180_000 },
      );
      if (!mountedRef.current || genRef.current !== mine) return;
      const fresh = decodeFolderSortCard(res.card) ?? snap;
      onSettle({ ...fresh, piles: snap.piles, undone: false });
    } catch (err) {
      if (!mountedRef.current || genRef.current !== mine) return;
      // The wait may have run out while the daemon moved the files: the card
      // as it is now says what really happened, never "Nothing was moved"
      // over files that moved.
      let fresh: Card | null = null;
      try {
        const now = await get<{ card?: unknown }>(`/documents/stack/${encodeURIComponent(snap.plan_id)}`);
        fresh = decodeFolderSortCard(now.card);
      } catch {
        fresh = null;
      }
      if (!mountedRef.current || genRef.current !== mine) return;
      const refused = typeof (err as { status?: unknown })?.status === "number" && (err as { status: number }).status >= 400;
      if (fresh?.applied) {
        onSettle({ ...fresh, piles: snap.piles, undone: false });
      } else if (fresh && refused) {
        setError(errorWords(err, "The files were not moved. Nothing was changed."));
      } else {
        setError("No answer came back, so the files may still be moving. Open this chat again to see the plan as it is now.");
      }
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function undo() {
    if (busyRef.current || activeBusy) return;
    const mine = genRef.current;
    const snap = card;
    busyRef.current = true;
    setStateForPlan(snap.plan_id);
    setBusy(true);
    setError("");
    try {
      const res = await post<{ output?: string; card?: unknown }>(
        `/documents/stack/${encodeURIComponent(snap.plan_id)}/undo`,
        {},
      );
      if (!mountedRef.current || genRef.current !== mine) return;
      const said = folderUndoNote(res.output);
      onSettle({ ...snap, applied: false, undone: true, ...(said ? { undo_note: said } : {}) });
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        setError(errorWords(err, "Couldn't undo that. Try again, or use Activity."));
      }
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function sortPile(path: string) {
    if (busyRef.current || activeBusy) return;
    const mine = genRef.current;
    const snap = card;
    const sc = scope?.() ?? null;
    busyRef.current = true;
    setStateForPlan(snap.plan_id);
    setBusy(true);
    setError("");
    try {
      const res = await post<{ card?: unknown }>(
        `/documents/stack/${encodeURIComponent(snap.plan_id)}/pile`,
        { path, thread_id: sc?.threadId ?? "", local_only: sc?.localOnly === true },
        { timeoutMs: 600_000 },
      );
      if (!mountedRef.current || genRef.current !== mine) return;
      const pile = decodeStackCard(res.card);
      if (pile) settlePile(path, pile);
      else setError("No plan came back for that file.");
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        setError(errorWords(err, "That file could not be sorted. Nothing was written."));
      }
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  const piles = card.piles ?? {};
  const pileCards = card.offers
    .filter((o) => piles[o.path])
    .map((o) => (
      <StackPlanCard key={`pile:${o.path}`} card={piles[o.path]} onSettle={(n) => settlePile(o.path, n)} scope={scope} />
    ));

  if (card.undone) {
    return (
      <div className="space-y-2">
        <div data-testid="folder-card-undone" className="min-w-0 text-[12px] text-zinc-500 [overflow-wrap:anywhere]">
          <RotateCcw size={11} className="mr-1 inline align-[-1px]" aria-hidden />
          {card.undo_note ? `Undone — ${card.undo_note}` : `Undone — every file is back where it was in ${card.root_name}.`}
        </div>
        {pileCards}
      </div>
    );
  }

  if (card.applied) {
    const moved = card.rows.filter((r) => r.trash || r.to !== r.from);
    const shown = activeAll ? moved : moved.slice(0, FIRST_ROWS);
    return (
      <div className="space-y-2">
        <div
          data-testid="folder-card-moved"
          className="w-full max-w-2xl space-y-2 rounded-xl border border-white/[0.08] bg-white/[0.02] px-3 py-2 text-[13px]"
        >
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="inline-flex min-w-0 items-center gap-1.5 font-medium text-tone-success [overflow-wrap:anywhere]">
              <Check size={13} className="shrink-0" aria-hidden /> {movedWords(card)}
            </span>
            <button
              type="button"
              onClick={() => void undo()}
              disabled={activeBusy}
              className="ml-auto rounded-lg border border-white/10 px-2.5 py-1 text-[12px] text-zinc-200 hover:border-white/20 disabled:opacity-50"
            >
              Undo
            </button>
          </div>
          <ul className="space-y-0.5">
            {shown.map((r) => (
              <li key={r.from} className="min-w-0 text-[12px]">
                {r.trash ? (
                  <span className="text-zinc-400 [overflow-wrap:anywhere]">
                    {r.from} — set aside in Iron Jarvis&apos;s trash
                  </span>
                ) : (
                  <button
                    type="button"
                    onClick={() => openPlace(joinRoot(card.root, r.to), {})}
                    title={joinRoot(card.root, r.to)}
                    className="max-w-full text-left text-accent-soft [overflow-wrap:anywhere] hover:underline"
                  >
                    {r.to}
                  </button>
                )}
              </li>
            ))}
          </ul>
          {moved.length > FIRST_ROWS && !activeAll && (
            <button type="button" onClick={() => setAll(true)} className="text-[12px] text-zinc-400 hover:text-zinc-100">
              Show all {moved.length}
            </button>
          )}
          <p className="text-[11px] text-zinc-500 [overflow-wrap:anywhere]">One Undo puts every file back where it was.</p>
          {activeError && (
            <p role="alert" className="text-[12px] text-tone-danger">
              {activeError}
            </p>
          )}
        </div>
        {pileCards}
      </div>
    );
  }

  const shown = activeAll ? rows : rows.slice(0, FIRST_ROWS);
  return (
    <div className="space-y-2">
      <div
        data-testid="folder-card"
        className="w-full max-w-2xl space-y-2.5 rounded-xl border border-white/[0.1] bg-white/[0.02] p-3 text-[13px]"
      >
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <span className="inline-flex min-w-0 max-w-full items-center gap-1.5 font-semibold text-zinc-100">
            <FolderTree size={14} className="shrink-0 text-accent-soft" aria-hidden />
            <span className="min-w-0 [overflow-wrap:anywhere]">Sort {card.root_name}</span>
          </span>
          <span data-testid="folder-summary" className="text-[12px] text-zinc-500">
            {folderSummary(rows)}
          </span>
        </div>
        <ul className="space-y-1.5">
          {shown.map((r) => (
            <li key={r.from} className="text-[12px]">
              <RowLine
                row={r}
                editing={activeEditing === r.from}
                onEdit={() => startEdit(r)}
                onLeave={() => setRows((cur) => leaveHere(cur, r.from))}
              />
              {activeEditing === r.from && (
                <div className="mt-1 flex flex-wrap items-center gap-1.5" data-testid="folder-edit">
                  <label className="sr-only" htmlFor={`folder-dir-${card.plan_id}`}>
                    Folder of {r.from}
                  </label>
                  <input
                    id={`folder-dir-${card.plan_id}`}
                    value={activeDraft.folder}
                    placeholder={`${card.root_name} itself`}
                    onChange={(e) => setDraft((d) => ({ ...d, folder: e.target.value }))}
                    onKeyDown={(e) => e.stopPropagation()}
                    spellCheck={false}
                    className="field min-w-0 flex-1 basis-32 text-[12px]"
                  />
                  {card.root && (
                    <button
                      type="button"
                      onClick={() => setPicker(true)}
                      className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-zinc-400 hover:text-zinc-100"
                    >
                      <FolderOpen size={12} aria-hidden /> Choose…
                    </button>
                  )}
                  <label className="sr-only" htmlFor={`folder-name-${card.plan_id}`}>
                    New name of {r.from}
                  </label>
                  <input
                    id={`folder-name-${card.plan_id}`}
                    value={activeDraft.name}
                    onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value }))}
                    onKeyDown={(e) => {
                      e.stopPropagation();
                      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                      if (e.key === "Enter") saveEdit();
                    }}
                    spellCheck={false}
                    className="field min-w-0 flex-1 basis-40 text-[12px]"
                  />
                  <button
                    type="button"
                    onClick={saveEdit}
                    className="rounded-md px-1.5 py-0.5 text-accent-soft hover:bg-accent/[0.08]"
                  >
                    Done
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setRows((cur) => leaveHere(cur, r.from));
                      setEditing(null);
                    }}
                    className="rounded-md px-1.5 py-0.5 text-zinc-400 hover:text-zinc-100"
                  >
                    Leave it here
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
        {rows.length > FIRST_ROWS && !activeAll && (
          <button
            type="button"
            data-testid="folder-show-all"
            onClick={() => setAll(true)}
            className="text-[12px] text-zinc-400 hover:text-zinc-100"
          >
            Show all {rows.length}
          </button>
        )}
        {card.not_read > 0 && (
          <p className="text-[12px] text-zinc-400" data-testid="folder-not-read">
            {card.not_read === 1 ? "1 file" : `${card.not_read} files`} could not be read on this PC, so{" "}
            {card.not_read === 1 ? "it keeps its name" : "they keep their names"}.
          </p>
        )}
        {card.skipped > 0 && (
          <p className="text-[12px] text-zinc-500 [overflow-wrap:anywhere]" data-testid="folder-skipped">
            Left as {card.skipped === 1 ? "it is" : "they are"}:{" "}
            {card.skipped_some.map((s) => `${s.rel} (${s.reason})`).join("; ")}
            {card.skipped > card.skipped_some.length ? `; and ${card.skipped - card.skipped_some.length} more` : ""}.
          </p>
        )}
        {card.offers
          .filter((o) => !piles[o.path])
          .map((o) => (
            <div key={o.path} className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-zinc-400" data-testid="folder-offer">
              <span className="min-w-0 [overflow-wrap:anywhere]">
                {o.rel} has {o.pages} pages and may hold several documents.
              </span>
              <button
                type="button"
                onClick={() => void sortPile(o.path)}
                disabled={activeBusy}
                className="rounded-md px-1.5 py-0.5 text-accent-soft hover:bg-accent/[0.08] disabled:opacity-50"
              >
                Sort it into documents
              </button>
            </div>
          ))}
        {activeError && (
          <p role="alert" className="text-[12px] text-tone-danger">
            {activeError}
          </p>
        )}
        <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-2">
          <span className="mr-auto min-w-0 text-[11px] text-zinc-500 [overflow-wrap:anywhere]">
            Nothing moves until you confirm. Nothing is deleted: copies go to Iron Jarvis&apos;s trash.
          </span>
          <Button variant="primary" size="sm" onClick={() => void confirmPlan()} disabled={activeBusy} data-testid="folder-confirm">
            Confirm
          </Button>
        </div>
        <FilePickerModal
          open={activePicker}
          pickFolders
          start={card.root}
          title={`Choose a folder inside ${card.root_name}`}
          onClose={() => setPicker(false)}
          onPick={(abs) => {
            setPicker(false);
            const rel = folderInside(card.root, abs);
            if (rel == null) {
              setError(`Pick a folder inside ${card.root}.`);
              return;
            }
            setError("");
            setDraft((d) => ({ ...d, folder: rel }));
          }}
        />
      </div>
      {pileCards}
    </div>
  );
}
