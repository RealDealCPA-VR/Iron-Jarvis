"use client";

/**
 * Next leaps 28-b (R4.32): THIS FOLDER'S RECORD — the panel the quiet press
 * of the same name opens from either model menu of a coding session
 * (Build › Code's ModelPicker, Chat › Code's ModelMenu). Read once each time
 * it opens (`useRecordPanel`), never on a timer.
 *
 * For each tool and model: its 28-a line, then the same split by the kind of
 * work ("Small fix: kept 3 of 4 (too few to judge)"), the usual time of a
 * kept piece and its usual cost (pay per use, your plan and free on their
 * own lines, never added). Above them, the one sentence the daemon says only
 * when the counts allow it; below them, the model team's members with each
 * role's record. Every word is the daemon's, every figure with its count.
 * It chooses nothing: the menu is where the model is picked.
 *
 * 28-c (R5.19): under a model's lines, its NIGHTLY TEST line ("Nightly test:
 * passed 4 of 6"), the daemon's own words from past kept changes given again
 * at night, never mixed into the real work above it. At the foot, the
 * folder's switch "Test models on this folder's past changes at night" (off
 * until pressed; the settings row `nightly_test_folders`), with Undo after a
 * press, and its note naming the models it will test. Where nothing can be
 * tested at night, one quiet line says why instead (the switch stays while
 * it is on, so it can be turned off); while on, why the newest night tested
 * nothing here.
 *
 * One column top to bottom (it reads the same at 390 px); one quiet Close.
 */

import { useEffect, useRef, useState } from "react";

import { Modal } from "@/components/Modal";
import {
  RECORD_PANEL_TITLE,
  setNightlyTest,
  undoNightlyTest,
  useRecordPanel,
  type NightlySwitch,
} from "@/lib/scoreboard";

/** 28-c: the switch's own lines (VOCABULARY.md). */
export const NIGHTLY_UNDO = "Undo";
export const NIGHTLY_FAILED = "The switch could not be changed just now.";

export function NightlyTestSwitch({ folder, start }: { folder: string; start: NightlySwitch }) {
  const [on, setOn] = useState(start.on);
  const [undoId, setUndoId] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [failed, setFailed] = useState(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const switchKey = `${folder}\0${String(start.on)}`;
  const prevKeyRef = useRef(switchKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevKeyRef.current === switchKey) return;
    prevKeyRef.current = switchKey;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setOn(start.on);
    setUndoId("");
    setFailed(false);
  }, [switchKey, start.on]);

  const press = async (want: boolean) => {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy(true);
    setFailed(false);
    try {
      const got = await setNightlyTest(folder, want);
      if (!mountedRef.current || genRef.current !== mine) return;
      setOn(got.on);
      setUndoId(got.actionId);
    } catch {
      if (!mountedRef.current || genRef.current !== mine) return;
      setFailed(true);
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  };
  const undo = async () => {
    if (busyRef.current || busy || !undoId) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy(true);
    setFailed(false);
    try {
      await undoNightlyTest(undoId);
      if (!mountedRef.current || genRef.current !== mine) return;
      setOn((v) => !v);
      setUndoId("");
    } catch {
      if (!mountedRef.current || genRef.current !== mine) return;
      setFailed(true);
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  };
  return (
    <div data-testid="record-panel-nightly-switch" className="min-w-0 border-t border-white/[0.06] pt-2.5">
      <label className="flex min-w-0 items-start gap-2 text-zinc-200">
        <input
          type="checkbox"
          data-testid="record-panel-nightly-toggle"
          checked={on}
          disabled={busy}
          onChange={(e) => void press(e.target.checked)}
          className="mt-0.5"
        />
        <span className="break-words">{start.label}</span>
      </label>
      {start.note ? <p className="mt-1 break-words text-[12px] text-zinc-500">{start.note}</p> : null}
      {on && start.why ? (
        <p data-testid="record-panel-nightly-why" className="mt-1 break-words text-[12px] text-zinc-500">
          {start.why}
        </p>
      ) : null}
      {on && start.last ? (
        <p data-testid="record-panel-nightly-last" className="mt-1 break-words text-[12px] text-zinc-400">
          {start.last}
        </p>
      ) : null}
      {undoId ? (
        <button
          type="button"
          data-testid="record-panel-nightly-undo"
          disabled={busy}
          onClick={() => void undo()}
          className="mt-1 rounded-lg px-2 py-1 text-[12px] text-zinc-300 hover:bg-white/[0.06]"
        >
          {NIGHTLY_UNDO}
        </button>
      ) : null}
      {failed ? (
        <p role="alert" data-testid="record-panel-nightly-failed" className="mt-1 text-[12px] text-zinc-500">
          {NIGHTLY_FAILED}
        </p>
      ) : null}
    </div>
  );
}

export function CodingRecordPanel({
  folder,
  open,
  onClose,
}: {
  folder: string | null | undefined;
  open: boolean;
  onClose: () => void;
}) {
  const [retryKey, setRetryKey] = useState(0);
  const got = useRecordPanel(folder, open, retryKey);
  if (!open) return null;
  return (
    <Modal label={RECORD_PANEL_TITLE} onClose={onClose} testId="record-panel" className="w-full max-w-xl">
      <div className="flex max-h-[85vh] min-w-0 flex-col gap-3 overflow-y-auto p-4 text-[13px] text-zinc-300">
        <h2 className="text-[14px] font-medium text-zinc-100">{RECORD_PANEL_TITLE}</h2>
        {got === "loading" ? (
          <p data-testid="record-panel-loading" className="text-zinc-500">
            Reading the record…
          </p>
        ) : got === "failed" ? (
          <div role="alert" className="flex flex-wrap items-center gap-2 text-zinc-500">
            <p data-testid="record-panel-failed">The record could not be read just now.</p>
            {folder && folder.trim() ? (
              <button
                type="button"
                data-testid="record-panel-retry"
                onClick={() => setRetryKey((k) => k + 1)}
                className="rounded text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
              >
                Try again
              </button>
            ) : null}
          </div>
        ) : (
          <>
            {got.sentence ? (
              <p data-testid="record-panel-sentence" className="break-words text-zinc-200">
                {got.sentence}
              </p>
            ) : null}
            {got.rows.length === 0 ? (
              <p data-testid="record-panel-empty" className="text-zinc-500">
                Nothing in this folder&apos;s record yet.
              </p>
            ) : (
              <ul className="flex min-w-0 flex-col gap-2.5">
                {got.rows.map((r, i) => (
                  <li key={`${r.label}:${i}`} data-testid="record-panel-row" className="min-w-0">
                    <p data-testid="record-panel-label" className="break-words font-medium text-zinc-200">
                      {r.label}
                    </p>
                    <p className="break-words text-[12px] text-zinc-400">{r.words}</p>
                    {[...r.kinds, ...(r.time ? [r.time] : []), ...r.cost].map((t) => (
                      <p key={t} data-testid="record-panel-line" className="break-words text-[12px] text-zinc-500">
                        {t}
                      </p>
                    ))}
                    {r.nightly ? (
                      <p data-testid="record-panel-nightly" className="break-words text-[12px] text-zinc-400">
                        {r.nightly}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
            {got.team.length > 0 ? (
              <div data-testid="record-panel-team" className="min-w-0 border-t border-white/[0.06] pt-2.5">
                {got.teamNote ? <p className="text-[12px] text-zinc-500">{got.teamNote}</p> : null}
                <ul className="mt-1 flex min-w-0 flex-col gap-1.5">
                  {got.team.map((m) => (
                    <li key={m.name} data-testid="record-panel-member" className="min-w-0">
                      <p data-testid="record-panel-member-name" className="break-words text-zinc-200">
                        {m.name}
                        {m.model ? <span className="text-zinc-500">{` · ${m.model}`}</span> : null}
                      </p>
                      {m.roles.map((x) => (
                        <p key={x.label} className="break-words text-[12px] text-zinc-500">
                          {`${x.label}: ${x.words}`}
                        </p>
                      ))}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            {got.nightly && got.rows.length > 0 && folder ? (
              got.nightly.on || got.nightly.offered ? (
                <NightlyTestSwitch folder={folder} start={got.nightly} />
              ) : got.nightly.why ? (
                <p
                  data-testid="record-panel-nightly-why"
                  className="min-w-0 break-words border-t border-white/[0.06] pt-2.5 text-[12px] text-zinc-500"
                >
                  {got.nightly.why}
                </p>
              ) : null
            ) : null}
            {got.note ? <p className="text-[12px] text-zinc-500">{got.note}</p> : null}
          </>
        )}
        <div className="flex justify-end">
          <button
            type="button"
            data-testid="record-panel-close"
            onClick={onClose}
            className="rounded-lg px-2.5 py-1.5 text-[12px] text-zinc-300 hover:bg-white/[0.06]"
          >
            Close
          </button>
        </div>
      </div>
    </Modal>
  );
}
