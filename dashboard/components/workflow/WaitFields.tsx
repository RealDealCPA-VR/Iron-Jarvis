"use client";

// Idea 09 (09-c): the fields of a "Wait until" step in the step panel. What
// it waits for (ONE of a time, a new file in a folder, something arriving, a
// check that passes), the most it waits (30 days at most, and by default)
// and what happens if that passes. The save check (workflows/waits.problem)
// says what is still missing, in its own words, beside the step.

import { useEffect, useId, useRef, useState } from "react";
import { jsonProblem } from "@/lib/workflowStepProblems";
import type { StepNodeData } from "./agents";
import { WF_LABEL } from "./calm";
import {
  blankUntil,
  START_WORDS,
  UNTIL_KINDS,
  UNTIL_LABEL,
  untilKind,
  WAIT_CALM_NOTE,
  WAIT_CHECK_EVERY_MIN,
  WAIT_LIMIT_UNITS,
  WAIT_MAX_DAYS,
  WAIT_MAX_MINUTES,
  waitLeastLimit,
  waitLimitUnit,
  waitWhatWords,
  type UntilKind,
  type WaitLimitUnit,
} from "./wait";

type Obj = Record<string, unknown>;

function obj(v: unknown): Obj {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {};
}

export function WaitFields({
  data,
  onChange,
}: {
  data: StepNodeData;
  onChange: (patch: Partial<StepNodeData>) => void;
}) {
  const until = obj(data.until);
  const kind: UntilKind = untilKind(until) ?? "time";
  const part = obj(until[kind]);
  const setPart = (patch: Obj) => onChange({ until: { [kind]: { ...part, ...patch } } });
  // The limit the step really has (a chat draft may keep 120 minutes): shown
  // in the largest unit it is a whole number of, never rounded to days.
  const raw = Math.trunc(Number(data.timeout_minutes ?? WAIT_MAX_MINUTES));
  const limitMinutes = Number.isFinite(raw) && raw > 0 ? raw : WAIT_MAX_MINUTES;
  const [unitPick, setUnitPick] = useState<WaitLimitUnit | null>(null);
  const unit: WaitLimitUnit =
    unitPick && limitMinutes % WAIT_LIMIT_UNITS[unitPick] === 0 ? unitPick : waitLimitUnit(limitMinutes);
  const unitSize = WAIT_LIMIT_UNITS[unit];
  const unitMax = Math.floor(WAIT_MAX_MINUTES / unitSize);
  const limitValue = limitMinutes / unitSize;
  // A file or a check looks at most every 15 minutes (a check: every
  // every_minutes), so its limit is never shorter (waits.least_limit).
  const least = waitLeastLimit(until);
  const unitMin = Math.max(1, Math.ceil(least / unitSize));
  // A change that would leave the limit under its new least raises it.
  const raised = (next: Obj): Partial<StepNodeData> => {
    const need = waitLeastLimit(next);
    return limitMinutes < need ? { until: next, timeout_minutes: need } : { until: next };
  };
  const argsId = useId();
  const [argsProblem, setArgsProblem] = useState<string | null>(null);
  const prevIndexRef = useRef(data.index);
  useEffect(() => {
    if (prevIndexRef.current === data.index) return;
    prevIndexRef.current = data.index;
    setArgsProblem(null);
    setUnitPick(null);
  }, [data.index]);
  const cond = obj(part.condition);
  const timeMode = String(part.at ?? "").trim() ? "at" : "after";

  return (
    <div data-testid="wait-fields" className="space-y-3">
      <div>
        <label className={WF_LABEL} htmlFor={`${argsId}-kind`}>
          Wait until
        </label>
        <select
          id={`${argsId}-kind`}
          value={kind}
          onChange={(e) => onChange(raised(blankUntil(e.target.value as UntilKind)))}
          className="field"
        >
          {UNTIL_KINDS.map((k) => (
            <option key={k} value={k}>
              {UNTIL_LABEL[k]}
            </option>
          ))}
        </select>
      </div>

      {kind === "time" && (
        <div className="space-y-2">
          <select
            aria-label="When"
            value={timeMode}
            onChange={(e) =>
              onChange({
                until: { time: e.target.value === "at" ? { at: "" } : { after_minutes: 60 } },
              })
            }
            className="field"
          >
            <option value="after">After a while</option>
            <option value="at">At a date and time</option>
          </select>
          {timeMode === "after" ? (
            <label className="flex items-center gap-2 text-[12px] text-zinc-400">
              <input
                type="number"
                min={1}
                max={WAIT_MAX_MINUTES}
                aria-label="Minutes to wait"
                value={Number(part.after_minutes ?? 60)}
                onChange={(e) => setPart({ after_minutes: Math.max(1, Number(e.target.value) || 1) })}
                className="field w-24"
              />
              minutes
            </label>
          ) : (
            <input
              aria-label="Date and time"
              value={String(part.at ?? "")}
              onChange={(e) => setPart({ at: e.target.value })}
              placeholder="e.g. 2026-12-06 15:00"
              className="field"
            />
          )}
        </div>
      )}

      {kind === "file" && (
        <div className="space-y-2">
          <input
            aria-label="Folder"
            value={String(part.folder ?? "")}
            onChange={(e) => setPart({ folder: e.target.value })}
            placeholder="The folder's full path"
            className="field"
          />
          <input
            aria-label="File name"
            value={String(part.glob ?? "*")}
            onChange={(e) => setPart({ glob: e.target.value })}
            placeholder="File name, e.g. *.pdf"
            className="field"
          />
          <p className="text-[11px] text-zinc-500">Only a file new since the wait began counts.</p>
        </div>
      )}

      {kind === "start" && (
        <div className="space-y-2">
          <select
            aria-label="What arrives"
            value={String(part.kind ?? "email")}
            onChange={(e) => setPart({ kind: e.target.value })}
            className="field"
          >
            {Object.entries(START_WORDS).map(([k, words]) => (
              <option key={k} value={k}>
                {words.charAt(0).toUpperCase() + words.slice(1)}
              </option>
            ))}
          </select>
          <input
            aria-label="That says"
            value={String(part.match ?? "")}
            onChange={(e) => setPart({ match: e.target.value })}
            placeholder="That says (optional), e.g. invoice"
            className="field"
          />
          <p className="text-[11px] text-zinc-500">
            Only while Iron Jarvis is running: something that arrives while it is closed is missed.
          </p>
        </div>
      )}

      {kind === "check" && (
        <div className="space-y-2">
          <input
            aria-label="Tool that checks"
            value={String(part.tool ?? "")}
            onChange={(e) => setPart({ tool: e.target.value })}
            placeholder="Tool that checks, e.g. read_file"
            className="field font-mono"
          />
          <textarea
            key={`wait-args-${String(data.index ?? data.name)}`}
            aria-label="Its arguments (JSON)"
            defaultValue={JSON.stringify(obj(part.args), null, 2)}
            onBlur={(e) => {
              const checked = jsonProblem(e.target.value);
              if (checked.ok && checked.value) {
                setArgsProblem(null);
                setPart({ args: checked.value });
              } else setArgsProblem(checked.words);
            }}
            rows={3}
            spellCheck={false}
            aria-invalid={argsProblem ? true : undefined}
            className="field resize-y font-mono text-[12px]"
          />
          {argsProblem ? (
            <p role="alert" className="text-[11px] text-tone-danger">
              {argsProblem}
            </p>
          ) : null}
          <input
            aria-label="Passes when its answer contains"
            value={String(cond.right ?? "")}
            onChange={(e) =>
              setPart({ condition: { left: "{{result}}", op: "contains", right: e.target.value } })
            }
            placeholder="Passes when its answer contains, e.g. done"
            className="field"
          />
          <label className="flex items-center gap-2 text-[12px] text-zinc-400">
            Every
            <input
              type="number"
              min={WAIT_CHECK_EVERY_MIN}
              max={1440}
              aria-label="Minutes between checks"
              value={Number(part.every_minutes ?? WAIT_CHECK_EVERY_MIN)}
              onChange={(e) =>
                onChange(
                  raised({
                    check: {
                      ...part,
                      every_minutes: Math.max(WAIT_CHECK_EVERY_MIN, Number(e.target.value) || WAIT_CHECK_EVERY_MIN),
                    },
                  }),
                )
              }
              className="field w-20"
            />
            minutes
          </label>
          <p className="text-[11px] text-zinc-500">Only a tool that changes nothing can check.</p>
        </div>
      )}

      <div>
        <label className={WF_LABEL} htmlFor={`${argsId}-days`}>
          Stop waiting after
        </label>
        <div className="flex items-center gap-2 text-[12px] text-zinc-400">
          <input
            id={`${argsId}-days`}
            type="number"
            min={unitMin}
            max={unitMax}
            value={limitValue}
            onChange={(e) => {
              const d = Math.min(unitMax, Math.max(unitMin, Math.trunc(Number(e.target.value)) || unitMin));
              onChange({ timeout_minutes: d * unitSize });
            }}
            className="field w-20"
          />
          <select
            aria-label="Stop waiting after, in"
            value={unit}
            onChange={(e) => {
              const next = e.target.value as WaitLimitUnit;
              const size = WAIT_LIMIT_UNITS[next];
              const n = Math.min(
                Math.floor(WAIT_MAX_MINUTES / size),
                Math.max(Math.ceil(least / size), Math.round(limitValue)),
              );
              setUnitPick(next);
              onChange({ timeout_minutes: n * size });
            }}
            className="field w-28"
          >
            {(Object.keys(WAIT_LIMIT_UNITS) as WaitLimitUnit[]).map((u) => (
              <option key={u} value={u}>
                {u}
              </option>
            ))}
          </select>
          (at most {WAIT_MAX_DAYS} days)
        </div>
      </div>

      <div>
        <label className={WF_LABEL} htmlFor={`${argsId}-never`}>
          If it never happens
        </label>
        <select
          id={`${argsId}-never`}
          value={data.on_timeout === "continue" ? "continue" : "fail"}
          onChange={(e) => onChange({ on_timeout: e.target.value })}
          className="field"
        >
          <option value="fail">Fail the run</option>
          <option value="continue">Carry on</option>
        </select>
      </div>

      <p data-testid="wait-what" className="text-[12px] text-zinc-300">
        Waits until {waitWhatWords(data.until)}.
      </p>
      <p data-testid="wait-calm-note" className="text-[11px] leading-snug text-zinc-500">
        {WAIT_CALM_NOTE}
      </p>
    </div>
  );
}
