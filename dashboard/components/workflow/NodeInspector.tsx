"use client";

// Side panel for editing a selected step node: name, agent type, and task
// (with a voice-dictation mic). Overlays the right edge of the canvas.

import { useEffect, useId, useState, type ReactNode } from "react";
import { X, Trash2, SlidersHorizontal, BadgeCheck } from "lucide-react";
import { jsonProblem } from "@/lib/workflowStepProblems";
import { VoiceInput, appendDictation } from "@/components/VoiceInput";
import { useApi } from "@/lib/useApi";
import type { AgentsResponse } from "@/lib/types";
import {
  AGENT_TYPES,
  agentMeta,
  agentLabel,
  KIND_META,
  ON_FAILURE_OPTIONS,
  STEP_KINDS,
  type StepExpect,
  type StepKind,
  type StepNodeData,
} from "./agents";
import { WF_ICON_GHOST, WF_LABEL, WF_POPOVER } from "./calm";
import { WaitFields } from "./WaitFields";

/** Parse a lines-textarea into a trimmed, non-empty string list. */
function parseLines(value: string): string[] {
  return value
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
}

export function NodeInspector({
  data,
  onChange,
  onDelete,
  onClose,
  problem = null,
  children = null,
}: {
  data: StepNodeData;
  onChange: (patch: Partial<StepNodeData>) => void;
  onDelete: () => void;
  onClose: () => void;
  /** v1.449.0: why the last save refused this step, in the daemon's words. */
  problem?: string | null;
  /** Idea 09 (09-b): where the step sits, and the presses that move it. */
  children?: ReactNode;
}) {
  const [argsProblem, setArgsProblem] = useState<string | null>(null);
  const argsProblemId = useId();
  // Another step opened in the same panel starts without the old problem.
  useEffect(() => setArgsProblem(null), [data.index]);
  // Live agent roster: built-ins + user/agent-authored dynamic agents. Merge in
  // the step's CURRENT agent so an unknown/dynamic value stays selectable (and
  // isn't silently coerced to Builder) even before /agents resolves.
  const { data: agentsData } = useApi<AgentsResponse>("/agents");
  const builtin = agentsData?.builtin ?? AGENT_TYPES;
  const dynamic = (agentsData?.dynamic ?? []).map((d) => d.name);
  const agentOptions = Array.from(
    new Set([...builtin, ...dynamic, data.agent].filter(Boolean)),
  );

  return (
    // v1.329.0 (calm chat wave 9, K3): an opaque floating panel with one
    // hairline (calm.tsx WF_POPOVER), sentence-case labels, a ghost close.
    <div className={`${WF_POPOVER} absolute right-3 top-3 bottom-3 z-20 flex w-[300px] max-w-[calc(100%-1.5rem)] flex-col overflow-hidden`}>
      <header className="flex items-center justify-between gap-3 border-b hairline px-4 py-2.5">
        <h3 className="flex items-center gap-2 text-[13px] font-medium text-zinc-200">
          <SlidersHorizontal size={14} className="text-zinc-500" />
          Edit step
        </h3>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close inspector"
          className={WF_ICON_GHOST}
        >
          <X size={14} />
        </button>
      </header>

      <div className="flex-1 space-y-4 overflow-y-auto p-4">
        {/* v1.449.0 (Wave D item 42): the save refused THIS step — the
            daemon's own words ("no tool named …"), here beside it. */}
        {problem ? (
          <p role="alert" data-testid="step-problem" className="rounded-lg bg-tone-danger/10 px-2.5 py-2 text-[12px] text-tone-danger">
            {problem}
          </p>
        ) : null}
        <div>
          <label className={WF_LABEL}>
            Step name
          </label>
          <input
            value={data.name}
            onChange={(e) => onChange({ name: e.target.value })}
            placeholder="e.g. Gather"
            className="field"
          />
        </div>

        <div>
          <label className={WF_LABEL}>
            What is this step?
          </label>
          <div className="space-y-1.5">
            {STEP_KINDS.map((k) => {
              const meta = KIND_META[k];
              const active = (data.kind ?? "agent") === k;
              return (
                <button
                  key={k}
                  type="button"
                  onClick={() =>
                    // 09-c: a new Wait until starts waiting for an hour, for
                    // at most 30 days; its group and "Retry" do not apply.
                    onChange(
                      k === "wait_until" && !data.until
                        ? { kind: k, until: { time: { after_minutes: 60 } }, group: null,
                            on_failure: data.on_failure === "retry" ? "halt" : data.on_failure }
                        : { kind: k },
                    )
                  }
                  className={`flex w-full items-start gap-2 rounded-xl border px-2.5 py-2 text-left transition-colors ${
                    active
                      ? `${meta.chip} ring-1 ring-inset ring-white/10`
                      : "border-transparent text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"
                  }`}
                >
                  <span className="min-w-0">
                    <span className="block text-xs font-medium">{meta.label}</span>
                    <span className="mt-0.5 block text-[11px] leading-snug opacity-70">
                      {meta.blurb}
                    </span>
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {(data.kind ?? "agent") === "agent" && (
        <div>
          <label className={WF_LABEL}>
            Agent type
          </label>
          <div className="grid grid-cols-2 gap-2">
            {agentOptions.map((a) => {
              const meta = agentMeta(a);
              const Icon = meta.icon;
              const active = data.agent === a;
              return (
                <button
                  key={a}
                  type="button"
                  onClick={() => onChange({ agent: a })}
                  className={`flex items-center gap-2 rounded-xl border px-2.5 py-2 text-xs font-medium transition-all ${
                    active
                      ? `${meta.chip} ring-1 ring-inset ring-white/10`
                      : "border-transparent text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"
                  }`}
                >
                  <Icon size={14} />
                  <span className="truncate">{agentLabel(a)}</span>
                </button>
              );
            })}
          </div>
        </div>
        )}

        {(data.kind ?? "agent") === "agent" && (
        <div>
          <div className="mb-1.5 flex items-center justify-between">
            <label className="text-[12px] font-medium text-zinc-400">
              Task
            </label>
            <VoiceInput
              size="sm"
              onTranscript={(chunk) =>
                onChange({ task: appendDictation(data.task ?? "", chunk) })
              }
            />
          </div>
          <textarea
            value={data.task}
            onChange={(e) => onChange({ task: e.target.value })}
            rows={6}
            placeholder="What should this agent do? {{Earlier Step}} pastes its result."
            className="field resize-y"
          />
        </div>
        )}

        {(data.kind ?? "agent") === "tool" && (
          <>
            <div>
              <label className={WF_LABEL}>
                Tool to call
              </label>
              <input
                value={data.tool ?? ""}
                onChange={(e) => onChange({ tool: e.target.value || null })}
                placeholder="e.g. list_folder"
                aria-invalid={problem ? true : undefined}
                className="field font-mono"
              />
            </div>
            <div>
              <label className={WF_LABEL}>
                Arguments (JSON)
              </label>
              <textarea
                key={`args-${String(data.index ?? data.name)}`}
                defaultValue={JSON.stringify(data.args ?? {}, null, 2)}
                onBlur={(e) => {
                  // v1.449.0 (Wave D item 42): a box that is not JSON is SAID
                  // (with the line and column the parser names) — it used to
                  // keep the last valid value in silence.
                  const checked = jsonProblem(e.target.value);
                  if (checked.ok && checked.value) {
                    setArgsProblem(null);
                    onChange({ args: checked.value });
                  } else setArgsProblem(checked.words);
                }}
                rows={4}
                spellCheck={false}
                aria-invalid={argsProblem ? true : undefined}
                aria-describedby={argsProblem ? argsProblemId : undefined}
                className="field resize-y font-mono text-[12px]"
              />
              {argsProblem ? (
                <p id={argsProblemId} role="alert" data-testid="step-args-problem" className="mt-1.5 text-[11px] text-tone-danger">
                  {argsProblem}
                </p>
              ) : null}
              <p className="mt-1.5 text-[11px] text-zinc-500">
                Must be valid JSON (checked when you click away).
                {" {{Earlier Step}}"} in a value pastes that step&apos;s result.
              </p>
            </div>
          </>
        )}

        {((data.kind ?? "agent") === "ask" || (data.kind ?? "agent") === "notify") && (
          <div>
            <label className={WF_LABEL}>
              {(data.kind ?? "agent") === "ask" ? "The question" : "The message"}
            </label>
            <textarea
              value={data.message ?? ""}
              onChange={(e) => onChange({ message: e.target.value })}
              rows={4}
              placeholder={
                (data.kind ?? "agent") === "ask"
                  ? "e.g. Send the draft ({{Draft}})? The run waits for your answer."
                  : "e.g. Weekly report done: {{Report}}"
              }
              className="field resize-y"
            />
            <p className="mt-1.5 text-[11px] text-zinc-500">
              {(data.kind ?? "agent") === "ask"
                ? "Delivered to your destinations. The run waits until you answer, in chat or on this page."
                : "Sent to every notification destination."}
            </p>
          </div>
        )}

        {(data.kind ?? "agent") === "wait_until" && <WaitFields data={data} onChange={onChange} />}

        {((data.kind ?? "agent") === "agent" || (data.kind ?? "agent") === "tool") && (
          <ExpectSection data={data} onChange={onChange} />
        )}

        <div>
          <label className={WF_LABEL}>
            If this step fails
          </label>
          <select
            aria-label="If this step fails"
            value={data.on_failure ?? "halt"}
            onChange={(e) => onChange({ on_failure: e.target.value })}
            className="field"
          >
            {/* 09-c: a wait is never tried again (the save check refuses it). */}
            {ON_FAILURE_OPTIONS.filter((o) => (data.kind ?? "agent") !== "wait_until" || o.key !== "retry").map((o) => (
              <option key={o.key} value={o.key}>
                {o.label}
              </option>
            ))}
          </select>
        </div>

        {(data.kind ?? "agent") !== "wait_until" && (
        <div>
          <label className={WF_LABEL}>
            Parallel group (optional)
          </label>
          <input
            value={data.group ?? ""}
            onChange={(e) => onChange({ group: e.target.value.trim() || null })}
            placeholder="e.g. research"
            className="field"
          />
          <p className="mt-1.5 text-[11px] text-zinc-500">
            Neighbouring steps with the same group run at the same time.
          </p>
        </div>
        )}
        {children}
      </div>

      <footer className="border-t hairline p-3">
        <button
          type="button"
          onClick={onDelete}
          className="flex h-9 w-full items-center justify-center gap-2 rounded-lg text-[13px] font-medium text-tone-danger transition-colors hover:bg-tone-danger/10 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
        >
          <Trash2 size={15} /> Delete step
        </button>
      </footer>
    </div>
  );
}

/** "Prove it" (v1.170.0, agent + tool steps): optional deterministic checks
 *  the engine runs after the step — files it must have produced, substrings
 *  its summary must contain. One line per entry; parsed on blur (the args-JSON
 *  idiom — parsing per keystroke would eat the newline being typed). Both
 *  lists empty ⇒ `expect` is null and never serialized. */
function ExpectSection({
  data,
  onChange,
}: {
  data: StepNodeData;
  onChange: (patch: Partial<StepNodeData>) => void;
}) {
  const expect = data.expect ?? undefined;
  const setExpect = (patch: Partial<StepExpect>) => {
    const merged: StepExpect = { ...(data.expect ?? {}), ...patch };
    const files = (merged.files ?? []).filter(Boolean);
    const contains = (merged.summary_contains ?? []).filter(Boolean);
    onChange({
      expect:
        files.length || contains.length
          ? {
              ...(files.length ? { files } : {}),
              ...(contains.length ? { summary_contains: contains } : {}),
            }
          : null,
    });
  };
  const hasChecks = !!(expect?.files?.length || expect?.summary_contains?.length);

  return (
    <details open={hasChecks} data-testid="expect-section">
      <summary className="flex cursor-pointer items-center gap-1.5 text-[12px] font-medium text-zinc-400 transition-colors hover:text-zinc-200">
        <BadgeCheck size={13} className="text-accent-soft/80" />
        Prove it (optional)
        {hasChecks && (
          <span className="rounded-full bg-accent/10 px-1.5 py-px text-[11px] text-accent-soft">
            on
          </span>
        )}
      </summary>
      <div className="mt-2 space-y-3">
        <p className="text-[11px] leading-snug text-zinc-500">
          Checked after the step runs. Any miss fails the step and says which check missed.
        </p>
        <div>
          <label className={WF_LABEL}>
            Files it must produce
          </label>
          <textarea
            key={`expect-files-${String(data.index ?? data.name)}`}
            defaultValue={(expect?.files ?? []).join("\n")}
            onBlur={(e) => setExpect({ files: parseLines(e.target.value) })}
            rows={2}
            spellCheck={false}
            placeholder={"one path per line, e.g.\nreports/summary.md"}
            aria-label="Files this step must produce"
            className="field resize-y font-mono text-[12px]"
          />
        </div>
        <div>
          <label className={WF_LABEL}>
            Summary must contain
          </label>
          <textarea
            key={`expect-contains-${String(data.index ?? data.name)}`}
            defaultValue={(expect?.summary_contains ?? []).join("\n")}
            onBlur={(e) =>
              setExpect({ summary_contains: parseLines(e.target.value) })
            }
            rows={2}
            spellCheck={false}
            placeholder={"one phrase per line (case-insensitive)"}
            aria-label="Phrases the step summary must contain"
            className="field resize-y text-[12px]"
          />
        </div>
      </div>
    </details>
  );
}
