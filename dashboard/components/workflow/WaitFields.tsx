"use client";

// Idea 09 (09-c): the fields of a "Wait until" step in the step panel. What
// it waits for (ONE of a time, a new file in a folder, something arriving, a
// check that passes), the most it waits (30 days at most, and by default)
// and what happens if that passes. The save check (workflows/waits.problem)
// says what is still missing, in its own words, beside the step.

import { useEffect, useId, useState } from "react";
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
  WAIT_MAX_DAYS,
  WAIT_MAX_MINUTES,
  waitWhatWords,
  type UntilKind,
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
  const minutes = Number(data.timeout_minutes ?? WAIT_MAX_MINUTES);
  const days = Number.isFinite(minutes) ? Math.max(1, Math.round(minutes / 1440)) : WAIT_MAX_DAYS;
  const argsId = useId();
  const [argsProblem, setArgsProblem] = useState<string | null>(null);
  useEffect(() => setArgsProblem(null), [data.index]);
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
          onChange={(e) => onChange({ until: blankUntil(e.target.value as UntilKind) })}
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
                setPart({ every_minutes: Math.max(WAIT_CHECK_EVERY_MIN, Number(e.target.value) || WAIT_CHECK_EVERY_MIN) })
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
        <label className="flex items-center gap-2 text-[12px] text-zinc-400">
          <input
            id={`${argsId}-days`}
            type="number"
            min={1}
            max={WAIT_MAX_DAYS}
            value={days}
            onChange={(e) => {
              const d = Math.min(WAIT_MAX_DAYS, Math.max(1, Number(e.target.value) || 1));
              onChange({ timeout_minutes: d * 1440 });
            }}
            className="field w-20"
          />
          days (at most {WAIT_MAX_DAYS})
        </label>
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
