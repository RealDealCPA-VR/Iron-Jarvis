"use client";

// "Set up agents" — the management surface, collapsed into one card so the
// threads stay the star. Two columns on lg: your (dynamic) agents and remote
// agents. Collapsed by default; the open state persists in localStorage.

import Link from "next/link";
import { AccountChoice } from "@/components/AccountChoice";
import {
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  Pause,
  Pencil,
  Play,
  Plus,
  Save,
  Settings2,
  Sparkles,
  Wrench,
  X,
} from "lucide-react";
import { API_BASE, ApiError, del, get, ijToken, patch, post, put } from "@/lib/api";
import { safeDaemonAvatarPath } from "@/lib/safeExternalUrl";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { testWords, type ConnectionTestWords } from "@/lib/connectionTestWords";
import { DETAILS_WORDS } from "@/lib/failureActions";
import type { AgentApprovalMode, DynamicAgent, ModelOption } from "@/lib/types";
import { PERMISSION_LEVELS, permissionLevel, readsLevelLine } from "@/lib/permissionLevels";
import { refreshReadFacts, useReadFacts } from "@/lib/readFacts";
import { AllowanceMeter } from "./RosterStrip";
import {
  Badge,
  ConfirmButton,
  ErrorNote,
  LoaderInline,
  SuccessNote,
} from "@/components/ui";
import AgentFace, {
  EYE_STYLES,
  FACE_COLORS,
  FACE_SHAPES,
  type FaceOverride,
} from "./AgentFace";
import { AgentPortrait } from "./AgentPortrait";
import { GHOST_BTN, QUIET_FIELD, SECTION_LABEL, SUB_LABEL, primaryBtn } from "./teamLook";
import { agentLabel } from "@/lib/agentWorlds";
import type { RemoteAgentInfo } from "./identity";
import { TASK_DOOR_PATH } from "@/lib/anotherJarvis";
import { OTHER_COMPUTERS_HREF, PAIRED_REMOTE_NOTE } from "@/lib/otherComputers";
import { modelPickTitle, modelPickWords } from "@/lib/onboarding";
import { cleanRoles, roleWords } from "@/lib/teamRoles";
import { TeamRoleChecks } from "./TeamRoleChecks";

/** v1.357.0 (G61): is this base URL another computer's Iron Jarvis task door?
 *  (The daemon's `task_door.is_task_door_url`: the path is exactly the door.) */
export function isTaskDoorUrl(url: string): boolean {
  try {
    const u = new URL(url.trim());
    return (u.protocol === "http:" || u.protocol === "https:") &&
      u.pathname.replace(/\/+$/, "") === TASK_DOOR_PATH;
  } catch {
    return false;
  }
}

/** An agent's model on its row (v1.330.0): quiet mono words beside the calm
 *  Badge, not a second bordered chip. */
const MODEL_CHIP = "inline-flex shrink-0 items-center gap-1 font-mono text-[11px] text-zinc-400";

// The disclosure key lives on the PAGE now (v1.185.0) — one owner, one write,
// one read. See the `open` prop on SetupCard for what that replaced.

/** Dynamic-agent rows carry their editable config (GET /agents includes it).
 *  `system_prompt` / `tools` / `effective_tools` / `base_type` all live on
 *  `DynamicAgent` now (lib/types.ts); only the portrait is row-local. */
export type DynamicAgentFull = DynamicAgent & {
  /** v1.171.0 additive: the stored portrait's serve path, or null/absent. */
  avatar?: string | null;
  /** v1.180.0 additive: the chosen face, or null/absent to derive from the
   *  name. Absent on a daemon older than v1.180.0 — which is the derived
   *  face, i.e. exactly what that daemon has always drawn. */
  face?: FaceOverride | null;
};

/** Every stored override, keyed by agent name (GET /agents/faces). `null`
 *  means "not loaded yet"; a LOADED map is authoritative — a name missing from
 *  it has no override, which is how a Reset stops showing a stale face. */
export type FaceMap = Record<string, FaceOverride> | null;

/**
 * The override to draw an agent with.
 *
 * A LOADED map wins outright, including when it has no entry for this name:
 * that is what makes a Reset visible immediately instead of waiting for the
 * agents list to be refetched (the row's own `face` field would still carry
 * the removed override until then, which would show the user a face that is
 * no longer stored). Before the map lands — and on a daemon that has no
 * /agents/faces at all — the row's own field is used, and absent means
 * derived, which is exactly the pre-v1.180.0 behaviour.
 */
export function faceFor(
  faces: FaceMap,
  name: string,
  rowFace?: FaceOverride | null,
): FaceOverride | null {
  if (faces) return faces[name] ?? null;
  return rowFace ?? null;
}

/** <img> can't send the Authorization header — token rides as a query param
 *  (the creative-gallery pattern). `rev` busts the browser cache after an
 *  upload/generate/remove, since the URL itself never changes.
 *  The upload CAP and the file→base64 step moved to `AgentPortrait`
 *  (v1.214.0) along with the controls; this card only renders portraits. */
function avatarSrc(rel: string, rev: number): string {
  const safe = safeDaemonAvatarPath(rel);
  if (!safe) return "";
  const token = ijToken();
  return `${API_BASE}${safe}?v=${rev}${token ? `&token=${encodeURIComponent(token)}` : ""}`;
}

/* ------------------------------------------------------- tools, truthfully --- */

/**
 * The two tool fields and why the card must read BOTH (v1.178.0).
 *
 * MEASURED: this form POSTed `tools: []` hardcoded — there was no tools control
 * at all — and the daemon stored that as a literal empty allowlist, so every
 * agent created here advertised NOTHING to its model and read as a dumb agent
 * rather than an empty roster. The daemon now reads an empty STORED list as
 * "not specified" and resolves it to the base type's roster, and returns both:
 *
 *   `tools`            the stored list, exactly as saved — the field we PATCH
 *   `effective_tools`  what the agent actually holds, inheritance resolved
 *
 * Render `effective_tools`; PATCH `tools`. Rendering the stored list alone says
 * "no tools" about an agent that works (the bug this closes), and PATCHing the
 * effective list back would freeze inheritance into an explicit allowlist on
 * the first save the user made for an entirely unrelated reason.
 *
 * `effective_tools` is ABSENT on a daemon older than v1.178.0 — `null` here
 * means "this daemon does not report it", which is NOT the same as "the roster
 * is empty" and must never be rendered as one.
 */
function effectiveOrNull(agent: DynamicAgentFull): string[] | null {
  return Array.isArray(agent.effective_tools) ? agent.effective_tools : null;
}

/** How the agent's roster is decided right now — drives every label below. */
type ToolOrigin = "explicit" | "inherited" | "unreported";

function toolOrigin(agent: DynamicAgentFull): ToolOrigin {
  if ((agent.tools ?? []).length > 0) return "explicit";
  return effectiveOrNull(agent) ? "inherited" : "unreported";
}

/** "the builder base type" when the daemon named it, a generic phrase when it
 *  did not — `base_type` is optional on the wire and inventing one would be a
 *  small lie in the one place the user is deciding what an agent can do. */
function baseTypePhrase(agent: DynamicAgentFull): string {
  const base = (agent.base_type ?? "").trim();
  return base ? `the ${base} base type` : "its base type";
}

/* ------------------------------------------------------------ face picker --- */

/**
 * One row of face choices — a radiogroup whose FIRST option is "from the
 * name". Module-level on purpose: declared inside `FacePicker` it would be a
 * NEW component type on every keystroke of state, so React would unmount and
 * remount the whole row after each click and throw keyboard focus away.
 */
function FaceRow({
  label,
  agentName,
  options,
  current,
  onChoose,
  render,
  testId,
}: {
  label: string;
  agentName: string;
  options: readonly string[];
  /** The pinned value, or null for "derive this field from the name". */
  current: string | null;
  onChoose: (value: string | null) => void;
  render: (value: string | null) => ReactNode;
  testId: string;
}) {
  return (
    <div data-testid={testId}>
      {/* v1.329.0 (calm chat wave 9, K4): a quiet sentence-case label. */}
      <div className={`mb-1 ${SUB_LABEL}`}>{label}</div>
      <div
        role="radiogroup"
        aria-label={`${label} for ${agentName}`}
        className="flex flex-wrap gap-1"
      >
        {[null, ...options].map((value) => {
          const active = current === value;
          return (
            <button
              key={value ?? "__derived__"}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => onChoose(value)}
              title={
                value === null
                  ? `${label}: from the name “${agentName}”`
                  : `${label}: ${value}`
              }
              // Every control accessibly named — the swatches and mini faces
              // carry no text of their own.
              aria-label={
                value === null ? `${label} from the name` : `${label} ${value}`
              }
              // The open choice keeps a thin accent ring (it is a selection,
              // and a ring is how a swatch says so); the rest are ghosts
              // that fill on hover.
              className={`grid h-8 min-w-8 place-items-center rounded-lg px-1.5 transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 ${
                active
                  ? "bg-accent/[0.10] ring-1 ring-inset ring-accent/60"
                  : "bg-white/[0.03] hover:bg-white/[0.07]"
              }`}
            >
              {render(value)}
            </button>
          );
        })}
      </div>
    </div>
  );
}

/**
 * Choose an agent's face: shape, eyes, colour (v1.180.0).
 *
 * The face has been DERIVED from the agent's name since v1.171.0 — pretty, and
 * fixed. This is the control that makes the seed a default instead of a
 * ceiling, and it is deliberately PER FIELD: leaving one on "From the name"
 * keeps it deriving, so picking a colour does not silently freeze the shape as
 * well. That matters because the derived face is the thing that stays
 * consistent everywhere; the fewer fields pinned, the less there is to drift.
 *
 * Nothing is written until Apply. The preview updates instantly (it is the
 * real `AgentFace`, resolved through the same `resolveFace` every surface
 * uses, so what is previewed is exactly what the roster will draw), while the
 * stored record changes once, on purpose — a PUT per swatch click would make a
 * casual browse of the palette into twenty writes.
 *
 * Apply with nothing pinned sends DELETE, not an empty PUT: an override with
 * no fields is not a state the daemon stores, and "reset" is what the user
 * means by it.
 */
export function FacePicker({
  name,
  avatarUrl,
  face,
  onChanged,
}: {
  name: string;
  /** A stored portrait still WINS over any chosen face — shown, and said. */
  avatarUrl?: string;
  face: FaceOverride | null;
  onChanged: () => void;
}) {
  const [draft, setDraft] = useState<FaceOverride>(face ?? {});
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevNameRef = useRef(name);
  const faceKey = `${face?.shape ?? ""}|${face?.color ?? ""}|${face?.eyes ?? ""}`;
  const prevFaceKeyRef = useRef(faceKey);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  // Re-sync when the daemon's stored face values genuinely change or when the
  // picker switches to a different agent — never when a parent poll passes a
  // fresh object identity with the same values or on React 19 initial mount.
  useEffect(() => {
    const nameChanged = prevNameRef.current !== name;
    const faceChanged = prevFaceKeyRef.current !== faceKey;
    if (!nameChanged && !faceChanged) return;
    prevNameRef.current = name;
    prevFaceKeyRef.current = faceKey;
    if (nameChanged) {
      genRef.current += 1;
      busyRef.current = false;
      setBusy(false);
      setError(null);
      setOk(null);
    }
    setDraft(face ?? {});
  }, [faceKey, name, face]);

  const pinned = Boolean(draft.shape || draft.color || draft.eyes);
  // v1.315.0 (UX wave 3): "Apply face" is quiet (btn-ghost) until the draft
  // actually differs from the STORED face, then accent — the bright button
  // on an untouched picker out-shouted the agent's real work ("Queue for …").
  // Never disabled: Apply with nothing chosen still resets, in one press.
  const changed = (["shape", "color", "eyes"] as const).some(
    (k) => (draft[k] ?? null) !== (face?.[k] ?? null),
  );

  function choose(field: keyof FaceOverride, value: string | null) {
    setOk(null);
    // A previous failure described the previous attempt — keeping it on screen
    // while the user picks something else says the new choice already failed.
    setError(null);
    setDraft((prev) => ({ ...prev, [field]: value }));
  }

  async function apply() {
    if (busyRef.current || busy) return;
    const gen = ++genRef.current;
    const targetName = name;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    setOk(null);
    try {
      if (pinned) {
        await put(`/agents/${encodeURIComponent(targetName)}/face`, {
          shape: draft.shape ?? null,
          color: draft.color ?? null,
          eyes: draft.eyes ?? null,
        });
      } else {
        await del(`/agents/${encodeURIComponent(targetName)}/face`);
      }
      if (!mountedRef.current || genRef.current !== gen) return;
      onChanged();
      // TELL THE REST OF THE APP (v1.180.0). `onChanged` refreshes THIS
      // card's map; every other AgentFace in the app reads the shared
      // provider, which would otherwise keep drawing the old face until a
      // reload — a chosen face that appears only where it was chosen is
      // the defect this release exists to fix.
      window.dispatchEvent(new CustomEvent("ij:agent-face-changed"));
      // Set LAST in the handler: this note is what a test (and the user) can
      // safely read as "the write landed" — an earlier signal would be true
      // before the request finished (the v1.177.1 / v1.178.0 lesson).
      setOk(pinned ? "Face saved." : "Back to the face this name draws.");
    } catch (err) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function reset() {
    if (busyRef.current || busy) return;
    const gen = ++genRef.current;
    const targetName = name;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    setOk(null);
    try {
      await del(`/agents/${encodeURIComponent(targetName)}/face`);
      if (!mountedRef.current || genRef.current !== gen) return;
      setDraft({});
      onChanged();
      window.dispatchEvent(new CustomEvent("ij:agent-face-changed"));
      setOk("Back to the face this name draws.");
    } catch (err) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    // v1.329.0 (calm chat wave 9, K4): no box. The picker is part of its
    // Appearance section; Apply face is the section's one primary (quiet
    // until the face changes, v1.315.0) and Reset a ghost.
    <div data-testid={`face-picker-${name}`} className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <AgentFace
          name={name}
          mood="idle"
          size={34}
          face={draft}
          avatarUrl={avatarUrl}
          title={`${name}, the face as chosen`}
        />
        <span className="text-[12px] font-medium text-zinc-300">Face</span>
        <span className="text-[12px] text-zinc-500">
          {pinned ? "chosen" : "drawn from the name"}
        </span>
        <span className="ml-auto flex items-center gap-1">
          <button
            type="button"
            onClick={reset}
            disabled={busy}
            title={`Reset ${name}'s face to the one its name draws`}
            className={GHOST_BTN}
          >
            Reset
          </button>
          <button
            type="button"
            onClick={apply}
            disabled={busy}
            className={`${changed ? "btn-accent" : "bg-white/[0.06] text-zinc-400 hover:bg-white/[0.09] hover:text-zinc-100"} inline-flex h-[30px] items-center rounded-full px-3 text-[12px] font-medium transition-colors`}
          >
            {busy ? <LoaderInline label="Saving…" /> : "Apply face"}
          </button>
        </span>
      </div>

      {avatarUrl && (
        <p className="text-[12px] leading-relaxed text-tone-warn">
          A stored portrait is shown instead of the drawn face wherever this
          agent appears. Remove it to see this one.
        </p>
      )}

      {/* Each option previews the face it would actually produce — the real
          AgentFace, resolved through the same rule the roster uses, so the
          swatch cannot promise a face the app then draws differently. */}
      <FaceRow
        testId={`face-row-shape-${name}`}
        label="Shape"
        agentName={name}
        options={FACE_SHAPES}
        current={draft.shape ?? null}
        onChoose={(v) => choose("shape", v)}
        render={(value) =>
          value === null ? (
            <Sparkles size={12} className="text-zinc-500" aria-hidden />
          ) : (
            <AgentFace
              name={name}
              size={18}
              title=""
              face={{ shape: value, color: draft.color, eyes: draft.eyes }}
            />
          )
        }
      />
      <FaceRow
        testId={`face-row-eyes-${name}`}
        label="Eyes"
        agentName={name}
        options={EYE_STYLES}
        current={draft.eyes ?? null}
        onChoose={(v) => choose("eyes", v)}
        render={(value) =>
          value === null ? (
            <Sparkles size={12} className="text-zinc-500" aria-hidden />
          ) : (
            <AgentFace
              name={name}
              size={18}
              title=""
              face={{ shape: draft.shape, color: draft.color, eyes: value }}
            />
          )
        }
      />
      <FaceRow
        testId={`face-row-color-${name}`}
        label="Colour"
        agentName={name}
        options={FACE_COLORS}
        current={draft.color ?? null}
        onChoose={(v) => choose("color", v)}
        render={(value) =>
          value === null ? (
            <Sparkles size={12} className="text-zinc-500" aria-hidden />
          ) : (
            <span
              aria-hidden
              // A faint ring in the theme's overlay ink, so a pale colour
              // still reads on the light Daylight theme (the swatch lost its
              // border in v1.329.0).
              className="block h-4 w-4 rounded-full ring-1 ring-inset ring-white/15"
              style={{ backgroundColor: value }}
            />
          )
        }
      />

      {ok && <SuccessNote>{ok}</SuccessNote>}
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

type RemoteKind = "http-task" | "openai-chat" | "openai-responses";
/** The two OpenAI dialects both carry a model id; they differ only in the
 *  request field (`messages` vs `input`). */
const OPENAI_KINDS: string[] = ["openai-chat", "openai-responses"];

const modelKey = (m: ModelOption) => `${m.provider}|${m.model}`;

/* ------------------------------------------------------- employee details --- */
/*
 * v1.295.0 — A CUSTOM AGENT IS AN EMPLOYEE: a job card (base type, approval
 * posture, who it reports to, what it may not touch), a monthly allowance,
 * a step budget, and a day off (pause/resume). The daemon serves every one
 * of these as an OPTIONAL field on GET /agents and takes them by the same
 * names on POST/PATCH; a daemon older than v1.295.0 omits them all, and the
 * card then looks exactly as it did before — nothing here invents a value.
 */

/** The base types offered when the daemon's own list is not at hand (an
 *  older daemon, or a card rendered before /agents answered). The daemon's
 *  list is preferred whenever it is non-empty; "supervisor" is never a base
 *  type for an employee — it is the one that hands work out. */
export const BASE_TYPE_FALLBACK: readonly string[] = [
  "builder",
  "planner",
  "researcher",
  "reviewer",
  "memory",
  "automation",
  "maintainer",
  "guide",
];

/** The base types an employee can be built on: the daemon's builtins minus
 *  the supervisor, else the fallback. */
export function baseTypeChoices(builtin: readonly string[]): string[] {
  const own = builtin.filter((b) => b && b !== "supervisor");
  return own.length > 0 ? own : [...BASE_TYPE_FALLBACK];
}

/** Every employee field as the FORM holds it: strings, so "" is a real
 *  value ("unlimited", "the default", "the user") and a number input that
 *  coerces blank to 0 cannot post a budget nobody typed. */
export interface EmployeeDraft {
  baseType: string;
  approval: AgentApprovalMode;
  allowanceTokens: string;
  allowanceUsd: string;
  maxSteps: string;
  reportsTo: string;
}

export const EMPTY_DRAFT: EmployeeDraft = {
  baseType: "",
  approval: "",
  allowanceTokens: "",
  allowanceUsd: "",
  maxSteps: "",
  reportsTo: "",
};

/** The draft an edit opens on — the truth as STORED, so an untouched save
 *  can be told from a change by comparing against it. */
export function draftFromAgent(agent: DynamicAgent): EmployeeDraft {
  const a = agent.allowance ?? null;
  return {
    baseType: agent.base_type ?? "",
    approval: agent.approval_mode ?? "",
    allowanceTokens: a && a.tokens > 0 ? String(a.tokens) : "",
    allowanceUsd: a && a.usd > 0 ? String(a.usd) : "",
    maxSteps: typeof agent.max_steps === "number" ? String(agent.max_steps) : "",
    reportsTo: agent.reports_to ?? "",
  };
}

/** A typed allowance → the wire number. Blank, zero, or anything that is
 *  not a non-negative number is 0, the daemon's "unlimited". */
export function allowanceValue(raw: string): number {
  const n = Number((raw ?? "").trim());
  return Number.isFinite(n) && n > 0 ? n : 0;
}

/** A typed step budget → a whole positive number, or null for "the default".
 *  Blank sends NO key on create (the daemon's default is not 0) and `null`
 *  on an edit that clears it. */
export function stepsValue(raw: string): number | null {
  const text = (raw ?? "").trim();
  if (!/^\d+$/.test(text)) return null;
  const n = Number(text);
  return Number.isInteger(n) && n > 0 ? n : null;
}

/** The POST body's employee fields. `max_steps` is OMITTED when blank;
 *  `skills` is always sent (an empty list when none). */
export function createEmployeeFields(
  draft: EmployeeDraft,
  defaultBase: string,
  skills: readonly string[] = [],
): Record<string, unknown> {
  const body: Record<string, unknown> = {
    base_type: draft.baseType || defaultBase,
    skills: [...skills],
    approval_mode: draft.approval,
    allowance_tokens: allowanceValue(draft.allowanceTokens),
    allowance_usd: allowanceValue(draft.allowanceUsd),
    reports_to: draft.reportsTo,
  };
  const steps = stepsValue(draft.maxSteps);
  if (steps !== null) body.max_steps = steps;
  return body;
}

/** The PATCH body's employee fields — ONLY what differs from the draft the
 *  edit opened on. The same discipline as `toolsDirty`: a save made to fix
 *  a typo in the description must not re-send an allowance the daemon
 *  already holds, and must never send one the daemon never reported. */
export function patchEmployeeFields(
  initial: EmployeeDraft,
  draft: EmployeeDraft,
): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  if (draft.baseType !== initial.baseType && draft.baseType) body.base_type = draft.baseType;
  if (draft.approval !== initial.approval) body.approval_mode = draft.approval;
  if (draft.allowanceTokens.trim() !== initial.allowanceTokens.trim()) {
    body.allowance_tokens = allowanceValue(draft.allowanceTokens);
  }
  if (draft.allowanceUsd.trim() !== initial.allowanceUsd.trim()) {
    body.allowance_usd = allowanceValue(draft.allowanceUsd);
  }
  if (draft.maxSteps.trim() !== initial.maxSteps.trim()) {
    // The route cannot clear a budget with null (null = keep) and refuses 0:
    // a BLANKED box sends `clear_max_steps: true` and no `max_steps`; a typed
    // whole number sends `max_steps`; anything else (a number input lets
    // through "e", "-") sends neither, rather than guessing a budget.
    const steps = stepsValue(draft.maxSteps);
    if (draft.maxSteps.trim() === "") body.clear_max_steps = true;
    else if (steps !== null) body.max_steps = steps;
  }
  if (draft.reportsTo !== initial.reportsTo) body.reports_to = draft.reportsTo;
  return body;
}

/** "builder" → "builder", "custom:skeptic" → "skeptic", "" → "". */
function reportsToLabel(value: string): string {
  // v1.316.0 (UX wave 4, agent names): a stored "custom:<name>" is a custom
  // agent — its typed name, as is; anything else is a built-in id (the
  // daemon's own marker, no list kept here) and reads as a name ("Builder").
  if (value.startsWith("custom:")) return value.slice("custom:".length);
  return agentLabel(value, { builtin: !value.includes(":") });
}

/** v1.352.0 (G24): the chat chip's own words for the approval levels
 *  (lib/permissionLevels), strictest first like the chip's menu. An agent's
 *  record stores "" (the usual: what the door that starts it asks for, else
 *  Ask when risky), "always_ask" or "approve_for_me". "Don't ask" is shown
 *  for the same three words and cannot be picked: it is consent to one
 *  watched chat turn, never a standing posture for an agent working on its
 *  own (the daemon lands it as Ask when risky at every door). */
const APPROVAL_OPTIONS: {
  value: AgentApprovalMode | "yolo";
  label: string;
  title: string;
  disabled?: boolean;
}[] = [
  {
    value: "",
    label: `As usual (${PERMISSION_LEVELS.approve_for_me.label})`,
    title: "Follows the chat or task that starts it; on its own it asks when risky.",
  },
  {
    value: "always_ask",
    label: PERMISSION_LEVELS.always_ask.label,
    title: PERMISSION_LEVELS.always_ask.description,
  },
  {
    value: "approve_for_me",
    label: PERMISSION_LEVELS.approve_for_me.label,
    title: PERMISSION_LEVELS.approve_for_me.description,
  },
  {
    value: "yolo",
    label: `${PERMISSION_LEVELS.yolo.label} (chat only)`,
    title: "Only a chat turn you are watching can skip the asks. An agent always asks when risky.",
    disabled: true,
  },
];

/** An option's title: the chip's own sentence for a real level, read with
 *  what Jarvis may read (v1.360.0 integrate, lane 10C note B). */
function approvalTitle(o: (typeof APPROVAL_OPTIONS)[number], readsLine: string): string {
  if (o.value === "always_ask" || o.value === "approve_for_me") {
    return permissionLevel(o.value, readsLine).description;
  }
  return o.title;
}

/**
 * The employee fields, shared by the create form and the row editor so the
 * two cannot drift. `scope` suffixes every accessible name ("Base type for
 * skeptic") — the create form and every open row sit on one page.
 * `unknownBase` adds an "as stored" option when the daemon did not report a
 * base type, so an untouched select keeps saying nothing.
 */
function EmployeeFields({
  draft,
  onChange,
  baseTypes,
  reportsTo,
  scope = "",
  unknownBase = false,
}: {
  draft: EmployeeDraft;
  onChange: (next: EmployeeDraft) => void;
  baseTypes: readonly string[];
  /** Everyone this agent could report to: the user first, then builtins,
   *  then the OTHER custom agents as "custom:<name>". */
  reportsTo: { value: string; label: string }[];
  scope?: string;
  unknownBase?: boolean;
}) {
  // v1.360.0 integrate (lane 10C note B): a level's title says what the
  // chat chip's says — "only in the folders you chose" once reading is
  // limited (lib/permissionLevels.readsLevelLine, one decision).
  const readsLine = readsLevelLine(useReadFacts());
  const label = (text: string) => (scope ? `${text} for ${scope}` : text);
  const set = (patchDraft: Partial<EmployeeDraft>) => onChange({ ...draft, ...patchDraft });
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-2">
        <label className="block">
          <span className="mb-0.5 block text-[12px] font-medium text-zinc-500">
            Base type
          </span>
          <select
            value={draft.baseType}
            onChange={(e) => set({ baseType: e.target.value })}
            aria-label={label("Base type")}
            className="field text-xs"
          >
            {unknownBase && <option value="">as stored</option>}
            {/* v1.316.0: every base type is a built-in (the daemon's list or
                the fallback), so its option TEXT reads as a name ("File
                manager"); the VALUE posted as base_type stays the raw id. */}
            {baseTypes.map((b) => (
              <option key={b} value={b}>
                {agentLabel(b, { builtin: true })}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="mb-0.5 block text-[12px] font-medium text-zinc-500">
            Approvals
          </span>
          <select
            value={draft.approval}
            onChange={(e) => set({ approval: e.target.value as AgentApprovalMode })}
            // v1.360.0 integrate (lane 10C note B): the chip's own read of
            // GET /settings/access, only when the user reaches for the list.
            onFocus={() => refreshReadFacts()}
            aria-label={label("Approval posture")}
            className="field text-xs"
          >
            {APPROVAL_OPTIONS.map((o) => (
              <option
                key={o.value || "usual"}
                value={o.value}
                title={approvalTitle(o, readsLine)}
                disabled={o.disabled}
              >
                {o.label}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="grid grid-cols-3 gap-2">
        <label className="block">
          <span className="mb-0.5 block text-[12px] font-medium text-zinc-500">
            Tokens / month
          </span>
          <input
            type="number"
            min={0}
            inputMode="numeric"
            value={draft.allowanceTokens}
            onChange={(e) => set({ allowanceTokens: e.target.value })}
            placeholder="unlimited"
            aria-label={label("Monthly token allowance")}
            className="field text-xs"
          />
        </label>
        <label className="block">
          <span className="mb-0.5 block text-[12px] font-medium text-zinc-500">
            $ / month
          </span>
          <input
            type="number"
            min={0}
            step="0.01"
            inputMode="decimal"
            value={draft.allowanceUsd}
            onChange={(e) => set({ allowanceUsd: e.target.value })}
            placeholder="unlimited"
            aria-label={label("Monthly dollar allowance")}
            className="field text-xs"
          />
        </label>
        <label className="block">
          <span className="mb-0.5 block text-[12px] font-medium text-zinc-500">
            Steps / run
          </span>
          <input
            type="number"
            min={1}
            inputMode="numeric"
            value={draft.maxSteps}
            onChange={(e) => set({ maxSteps: e.target.value })}
            placeholder="default"
            aria-label={label("Step budget")}
            className="field text-xs"
          />
        </label>
      </div>
      <label className="block">
        <span className="mb-0.5 block text-[12px] font-medium text-zinc-500">
          Reports to
        </span>
        <select
          value={draft.reportsTo}
          onChange={(e) => set({ reportsTo: e.target.value })}
          aria-label={label("Reports to")}
          className="field text-xs"
        >
          {reportsTo.map((o) => (
            <option key={o.value || "you"} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}

/** Who an employee can report to: the user, every builtin, then the OTHER
 *  custom agents by name (never itself — a loop reports to nobody). */
function reportsToChoices(
  builtin: readonly string[],
  siblings: readonly string[],
  self: string,
): { value: string; label: string }[] {
  return [
    { value: "", label: "You" },
    // v1.316.0: built-ins read as names ("Supervisor", "File manager"); the
    // VALUE posted as reports_to stays the raw id. Custom agents below keep
    // the name the user typed.
    ...builtin.filter(Boolean).map((b) => ({ value: b, label: agentLabel(b, { builtin: true }) })),
    ...siblings
      .filter((s) => s && s !== self)
      .map((s) => ({ value: `custom:${s}`, label: s })),
  ];
}

/** The two name lists on the job card and their words. A deny is the
 *  OPPOSITE edge of the tools picker — it holds whatever the allowlist
 *  resolves to; a skill is something the agent always carries into a run. */
const CHIP_KINDS = {
  deny: {
    label: "Never uses",
    placeholder: "Tool name, then Enter (for example shell)",
    add: (scope: string) => `Deny a tool for ${scope}`,
    remove: (t: string, scope: string) => `Stop denying ${t} for ${scope}`,
    chip: "border-tone-danger/25 bg-tone-danger/10 text-tone-danger",
    x: "text-tone-danger/80 hover:text-tone-danger",
  },
  skills: {
    label: "Skills it always carries",
    placeholder: "skill name, then Enter",
    add: (scope: string) => `Add a skill for ${scope}`,
    remove: (t: string, scope: string) => `Remove skill ${t} for ${scope}`,
    chip: "border-accent/30 bg-accent/[0.08] text-accent-soft",
    x: "text-accent-soft/80 hover:text-accent-soft",
  },
} as const;

/**
 * A list of names as chips (v1.295.0): type one, Enter adds it, × takes it
 * off. Each list is its own control and PATCHes its own field, only when
 * touched — the same discipline as the tools picker.
 */
function NameChips({
  kind,
  scope,
  testId,
  value,
  onChange,
}: {
  kind: keyof typeof CHIP_KINDS;
  /** The agent's name, for the accessible names ("the new agent" on create). */
  scope: string;
  testId: string;
  value: string[];
  onChange: (next: string[]) => void;
}) {
  const words = CHIP_KINDS[kind];
  const [text, setText] = useState("");
  function add() {
    const t = text.trim();
    if (!t) return;
    if (!value.includes(t)) onChange([...value, t]);
    setText("");
  }
  return (
    <div data-testid={testId} className="space-y-1">
      <span className="block text-[12px] font-medium text-zinc-500">
        {words.label}
      </span>
      {value.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {value.map((t) => (
            <span
              key={t}
              className={`inline-flex items-center gap-1 rounded border px-1 py-px font-mono text-[10px] ${words.chip}`}
            >
              {t}
              <button
                type="button"
                onClick={() => onChange(value.filter((v) => v !== t))}
                aria-label={words.remove(t, scope)}
                className={`grid h-3 w-3 place-items-center rounded ${words.x}`}
              >
                <X size={9} />
              </button>
            </span>
          ))}
        </div>
      )}
      <input
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing || e.keyCode === 229) return;
          if (e.key === "Enter") {
            e.preventDefault();
            add();
          }
        }}
        placeholder={words.placeholder}
        aria-label={words.add(scope)}
        className="field text-xs"
      />
    </div>
  );
}

/* ------------------------------------------------------------ your agents --- */

function DynamicRow({
  agent,
  face,
  facesSupported,
  builtin,
  siblings,
  models,
  onChanged,
  onFaceChanged,
}: {
  agent: DynamicAgentFull;
  /** The daemon's builtin names (base types + report-to targets). */
  builtin: string[];
  /** Every custom agent's name — the report-to list minus this one. */
  siblings: string[];
  /** The model catalog, for the row's own model select (v1.295.0). */
  models: ModelOption[];
  /** The stored face override, or null to derive from the name (v1.180.0). */
  face: FaceOverride | null;
  /** False on a daemon with no face routes — the picker is hidden rather than
   *  shown and always failing. The face still renders (derived), which is
   *  exactly what that daemon has always drawn. */
  facesSupported: boolean;
  onChanged: () => void;
  onFaceChanged: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // --- employee details (v1.295.0) ---------------------------------------
  // `draft` is what the form shows; `initial` is what the edit OPENED on, so
  // save can send only the fields that differ (see patchEmployeeFields).
  const [draft, setDraft] = useState<EmployeeDraft>(EMPTY_DRAFT);
  const initialDraft = useRef<EmployeeDraft>(EMPTY_DRAFT);
  // "provider|model", or "" for the default — PATCHed only when it changed.
  const [modelPick, setModelPick] = useState("");
  const initialModelPick = useRef("");
  // The deny list, with the same touched-or-not discipline as the picker.
  const [deny, setDeny] = useState<string[]>([]);
  const [denyDirty, setDenyDirty] = useState(false);
  const [skills, setSkills] = useState<string[]>([]);
  const [skillsDirty, setSkillsDirty] = useState(false);
  // v1.394.0 (the model team): the agent's team ROLES — sent only when the
  // user touched them, like the deny list and the skills.
  const [roles, setRoles] = useState<string[]>([]);
  const [rolesDirty, setRolesDirty] = useState(false);
  // v1.424.0 (D6): the Iron-Proxy account its runs use ("" = Iron-Proxy's
  // pick) — any custom agent's now, not only a team member's; sent only
  // when the user touched it.
  const [accountPick, setAccountPick] = useState("");
  const [accountDirty, setAccountDirty] = useState(false);
  // The day off: Pause opens a one-line reason box; Resume needs no words.
  const [pausing, setPausing] = useState(false);
  const [pauseReason, setPauseReason] = useState("");
  const [pauseBusy, setPauseBusy] = useState(false);
  const storedModelPick = agent.model ? `${agent.provider ?? ""}|${agent.model}` : "";
  // --- tools (v1.178.0) --------------------------------------------------
  // `mode` is what the user has CHOSEN in this editing session; `toolsDirty`
  // is whether they touched the control at all. Both matter: an untouched
  // picker must send NO `tools` field, so a save made to fix a typo in the
  // description cannot convert an inheriting agent into an explicit allowlist.
  const [toolMode, setToolMode] = useState<"inherit" | "explicit">("inherit");
  const [chosen, setChosen] = useState<string[]>([]);
  const [toolsDirty, setToolsDirty] = useState(false);
  const [toolFilter, setToolFilter] = useState("");
  const [catalog, setCatalog] = useState<string[] | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const catalogFetched = useRef(false);
  const catalogLoadingRef = useRef(false);
  const pauseBusyRef = useRef(false);
  const busyRef = useRef(false);
  const removingRef = useRef(false);
  const epoch = useDaemonEpoch();
  const prevEpochRef = useRef(epoch);

  const storedTools = useMemo(() => agent.tools ?? [], [agent.tools]);
  const effectiveTools = effectiveOrNull(agent);
  const origin = toolOrigin(agent);
  // What the row DISPLAYS as the agent's roster. `effective_tools` already
  // equals the stored list when one is set, so this is one branch, not two —
  // but on an older daemon (no effective_tools) a non-empty stored list is
  // still honest truth and worth showing.
  const shownTools = effectiveTools ?? (storedTools.length > 0 ? storedTools : null);

  /** The tool registry (GET /tools) — the daemon's own list of what exists.
   *  Fetched lazily, once, the first time a picker is opened: ~60 specs is a
   *  wasteful payload for a card most sessions never expand. */
  const loadCatalog = useCallback(async () => {
    if (catalogFetched.current || catalogLoadingRef.current) return;
    catalogLoadingRef.current = true;
    setCatalogError(null);
    try {
      const r = await get<{ tools?: { name?: string }[] }>("/tools");
      const names = (r?.tools ?? [])
        .map((t) => String(t?.name ?? "").trim())
        .filter(Boolean);
      setCatalog(Array.from(new Set(names)).sort());
      catalogFetched.current = true;
    } catch (err) {
      // No catalog is NOT no tools: the picker falls back to the agent's own
      // roster below, so narrowing still works and nothing is claimed absent.
      catalogFetched.current = false;
      setCatalogError(err instanceof ApiError ? err.message : String(err));
    } finally {
      catalogLoadingRef.current = false;
    }
  }, []);

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (editing && toolMode === "explicit" && catalogError) {
      void loadCatalog();
    }
  }, [epoch, editing, toolMode, catalogError, loadCatalog]);

  /** Everything checkable. The registry's list UNIONed with what this agent
   *  already holds — a tool it holds whose provider has since disconnected
   *  (an MCP pack, a deleted custom tool) would otherwise vanish from the
   *  picker and be silently dropped by the very next save. */
  const pickable = useMemo(() => {
    const set = new Set<string>(catalog ?? []);
    for (const t of effectiveTools ?? []) set.add(t);
    for (const t of storedTools) set.add(t);
    return Array.from(set).sort();
  }, [catalog, effectiveTools, storedTools]);

  const visibleTools = useMemo(() => {
    const q = toolFilter.trim().toLowerCase();
    return q ? pickable.filter((n) => n.toLowerCase().includes(q)) : pickable;
  }, [pickable, toolFilter]);

  function chooseExplicit() {
    // Start from what the agent actually holds, so "narrow it" is unchecking
    // rather than rebuilding the roster from memory. This is deliberately
    // dirty-on-click: pressing a button named "Choose specific tools" IS the
    // decision to stop inheriting, and the note under the list says so.
    setChosen(storedTools.length > 0 ? [...storedTools] : [...(effectiveTools ?? [])]);
    setToolMode("explicit");
    setToolsDirty(true);
    void loadCatalog();
  }

  function backToInherited() {
    setToolMode("inherit");
    setToolsDirty(true); // save will PATCH `tools: []` — the "not specified" value
  }

  function toggleTool(name: string) {
    setChosen((prev) =>
      prev.includes(name) ? prev.filter((t) => t !== name) : [...prev, name],
    );
    setToolsDirty(true);
  }
  // Portrait cache-buster (v1.171.0). `rev` ONLY busts the <img> cache —
  // whether a portrait EXISTS always comes from the daemon via agent.avatar,
  // so a failed write can never leave the row pretending one is stored. The
  // controls themselves moved to `AgentPortrait` (v1.214.0), which every kind
  // of agent now shares; this row keeps `rev` because the FACE PICKER below
  // renders the portrait too, and it has to stop showing the old bytes the
  // moment a new picture lands.
  const [rev, setRev] = useState(0);
  const avatarUrl = (agent.avatar ? avatarSrc(agent.avatar, rev) : "") || undefined;

  /** A portrait write landed: bust this row's cache AND refetch the list, so
   *  `agent.avatar` (presence) and the rendered bytes agree. */
  function portraitChanged() {
    setRev((v) => v + 1);
    onChanged();
  }

  function startEdit() {
    setPrompt(agent.system_prompt ?? "");
    setDescription(agent.description ?? "");
    setError(null);
    // Open on the truth as stored, and UNTOUCHED — see `toolsDirty`.
    setToolMode(storedTools.length > 0 ? "explicit" : "inherit");
    setChosen([...storedTools]);
    setToolsDirty(false);
    setToolFilter("");
    // Employee details open on the truth as stored, and UNTOUCHED (v1.295.0).
    const opened = draftFromAgent(agent);
    initialDraft.current = opened;
    setDraft(opened);
    initialModelPick.current = storedModelPick;
    setModelPick(storedModelPick);
    setDeny([...(agent.deny_tools ?? [])]);
    setDenyDirty(false);
    setSkills([...(agent.skills ?? [])]);
    setSkillsDirty(false);
    setRoles([...(agent.roles ?? [])]);
    setRolesDirty(false);
    setAccountPick(agent.account ?? "");
    setAccountDirty(false);
    setEditing(true);
    if (storedTools.length > 0) void loadCatalog();
  }

  /** Pause: POST the typed reason (empty is allowed — a day off needs no
   *  excuse), then refetch so the badge comes from the daemon's row. The
   *  box closes LAST, after the request landed. */
  async function pause() {
    if (pauseBusyRef.current || pauseBusy) return;
    pauseBusyRef.current = true;
    setPauseBusy(true);
    setError(null);
    try {
      await post(`/agents/${encodeURIComponent(agent.name)}/pause`, {
        reason: pauseReason.trim(),
      });
      onChanged();
      setPausing(false);
      setPauseReason("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      pauseBusyRef.current = false;
      setPauseBusy(false);
    }
  }

  async function resume() {
    if (pauseBusyRef.current || pauseBusy) return;
    pauseBusyRef.current = true;
    setPauseBusy(true);
    setError(null);
    try {
      await post(`/agents/${encodeURIComponent(agent.name)}/resume`, {});
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      pauseBusyRef.current = false;
      setPauseBusy(false);
    }
  }

  async function save() {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      // An empty prompt keeps the current one (PATCH only changes sent fields),
      // and so does an UNCHANGED one (v1.295.0): a save that only picked a
      // model must not re-send the persona it did not touch.
      const body: Record<string, unknown> = {};
      if (prompt.trim() && prompt.trim() !== (agent.system_prompt ?? "").trim()) {
        body.system_prompt = prompt.trim();
      }
      if (description.trim() !== (agent.description ?? "").trim()) {
        body.description = description.trim();
      }
      // TOOLS ARE SENT ONLY WHEN THE USER TOUCHED THE PICKER (v1.178.0), and
      // what is sent is the STORED shape, never `effective_tools`:
      //   explicit -> the chosen allowlist verbatim
      //   inherit  -> [] , the daemon's "not specified" -> base type's roster
      // An untouched picker sends nothing at all, so an edit to the persona or
      // the description leaves inheritance exactly as it was. Writing the
      // effective roster here instead would look identical in the UI and
      // silently pin the agent to today's tool list forever.
      if (toolsDirty) body.tools = toolMode === "explicit" ? [...chosen] : [];
      // EMPLOYEE DETAILS (v1.295.0): the same rule, field by field — only
      // what differs from the draft the edit opened on is sent, and the
      // model goes as the provider+model PAIR only when the pick changed.
      Object.assign(body, patchEmployeeFields(initialDraft.current, draft));
      if (modelPick !== initialModelPick.current) {
        const [provider, modelName] = modelPick ? modelPick.split("|") : ["", ""];
        body.provider = provider;
        body.model = modelName;
      }
      if (denyDirty) body.deny_tools = [...deny];
      if (skillsDirty) body.skills = [...skills];
      if (rolesDirty) body.roles = [...roles];
      if (accountDirty) body.account = accountPick;
      await patch(`/agents/${encodeURIComponent(agent.name)}`, body);
      setEditing(false);
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function remove() {
    if (removingRef.current) return;
    removingRef.current = true;
    try {
      await del(`/agents/${encodeURIComponent(agent.name)}`);
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      removingRef.current = false;
    }
  }

  return (
    <li className="px-1 py-2.5">
      <div className="flex items-center gap-2">
        <AgentFace
          name={agent.name}
          mood="idle"
          size={20}
          avatarUrl={avatarUrl}
          face={face}
        />
        <span className="min-w-0 truncate text-[13px] font-medium text-zinc-100">
          {agent.name}
        </span>
        {agent.model && (
          <span
            className={MODEL_CHIP}
            title={agent.provider ? modelPickTitle({ provider: agent.provider, model: agent.model }) : undefined}
          >
            <Cpu size={10} />
            {agent.provider
              ? modelPickWords({ provider: agent.provider, model: agent.model }, models)
              : agent.model}
          </span>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1.5">
          {/* THE DAY OFF (v1.295.0). Pause opens a one-line reason; Resume is
              one press. Both refetch the list so the badge is the daemon's. */}
          {agent.paused ? (
            <button
              type="button"
              data-testid={`agent-resume-${agent.name}`}
              onClick={resume}
              disabled={pauseBusy}
              title={`Resume "${agent.name}"`}
              aria-label={`Resume "${agent.name}"`}
              className="grid h-6 w-6 place-items-center rounded-md text-tone-warn transition-colors hover:bg-white/[0.06] hover:text-accent-soft disabled:opacity-50"
            >
              <Play size={12} aria-hidden />
            </button>
          ) : (
            <button
              type="button"
              data-testid={`agent-pause-${agent.name}`}
              onClick={() => {
                setError(null);
                setPausing((v) => !v);
              }}
              disabled={pauseBusy}
              aria-expanded={pausing}
              title={`Give "${agent.name}" a day off`}
              aria-label={`Give "${agent.name}" a day off`}
              className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-accent-soft disabled:opacity-50"
            >
              <Pause size={12} aria-hidden />
            </button>
          )}
          {!editing && (
            <button
              type="button"
              onClick={startEdit}
              title={`Edit the persona of "${agent.name}"`}
              aria-label={`Edit the persona of "${agent.name}"`}
              className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-accent-soft"
            >
              <Pencil size={12} aria-hidden />
            </button>
          )}
          <ConfirmButton variant="calm" onConfirm={remove} label="Delete" title={`Delete agent "${agent.name}"`} />
        </span>
      </div>
      {agent.description && !editing && (
        <p className="mt-0.5 truncate pl-7 text-[11px] text-zinc-500">{agent.description}</p>
      )}

      {/* THE EMPLOYEE FACTS (v1.295.0), always visible: on a day off (and
          why), who it reports to, and how much of the month is spent. Each
          renders ONLY when the daemon said so — an older daemon shows none. */}
      {(agent.paused || agent.reports_to || (agent.roles?.length ?? 0) > 0) && (
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 pl-7">
          {(agent.roles?.length ?? 0) > 0 && (
            <span data-testid={`agent-roles-${agent.name}`} className="text-[10px] text-zinc-400">
              Model team · {roleWords(cleanRoles(agent.roles))}
            </span>
          )}
          {agent.paused && (
            <span
              data-testid={`agent-paused-${agent.name}`}
              className="inline-flex items-center gap-1 rounded-md bg-tone-warn/10 px-1.5 py-px text-[11px] font-medium text-tone-warn"
            >
              <Pause size={9} aria-hidden />
              Paused{agent.paused.reason ? `: ${agent.paused.reason}` : ""}
            </span>
          )}
          {agent.reports_to && (
            <span
              data-testid={`agent-reports-to-${agent.name}`}
              className="text-[10px] text-zinc-500"
            >
              Reports to {reportsToLabel(agent.reports_to)}
            </span>
          )}
        </div>
      )}
      <div className="pl-7">
        <AllowanceMeter
          allowance={agent.allowance}
          bare={agent.name}
          testId={`agent-allowance-${agent.name}`}
        />
      </div>
      {pausing && !agent.paused && (
        <div className="mt-1.5 flex items-center gap-1.5 pl-7">
          <input
            value={pauseReason}
            onChange={(e) => setPauseReason(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Enter") {
                e.preventDefault();
                void pause();
              }
            }}
            data-testid={`agent-pause-reason-${agent.name}`}
            placeholder="Reason (optional), for example budget review"
            aria-label={`Why ${agent.name} is paused`}
            className="field min-w-0 flex-1 text-xs"
          />
          <button
            type="button"
            data-testid={`agent-pause-confirm-${agent.name}`}
            onClick={pause}
            disabled={pauseBusy}
            className="btn-accent px-2.5 py-1 text-[11px]"
          >
            {pauseBusy ? <LoaderInline label="Pausing…" /> : "Pause"}
          </button>
          <button
            type="button"
            onClick={() => {
              setPausing(false);
              setPauseReason("");
            }}
            className="btn-ghost px-2 py-1 text-[11px]"
          >
            Cancel
          </button>
        </div>
      )}

      {/* WHAT THIS AGENT ACTUALLY HOLDS (v1.178.0), always visible — the row
          used to say nothing at all about tools, which is how every agent
          created here shipped with an empty allowlist unnoticed. */}
      <div data-testid={`tools-summary-${agent.name}`} className="mt-1 pl-7">
        <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
          <Wrench size={11} className="shrink-0 text-tone-warn" aria-hidden />
          {origin === "explicit" && (
            <span className="text-[10px] text-zinc-400">
              Tools · {storedTools.length} chosen, an explicit set
            </span>
          )}
          {origin === "inherited" && (
            <span className="text-[10px] text-zinc-400">
              Tools · {(effectiveTools ?? []).length} inherited from{" "}
              {baseTypePhrase(agent)}
            </span>
          )}
          {/* The older-daemon degrade: it does not report the resolved roster,
              so say the rule (it inherits) and show NO list. An empty chip row
              here would read as "this agent can do nothing", which is exactly
              the lie this feature exists to stop telling. */}
          {origin === "unreported" && (
            <span className="text-[10px] text-zinc-500">
              Tools · inherits {baseTypePhrase(agent)}. This version of Iron Jarvis doesn’t
              report which ones
            </span>
          )}
        </div>
        {shownTools && shownTools.length > 0 && (
          <div className="mt-1 flex max-h-16 flex-wrap gap-1 overflow-y-auto">
            {shownTools.map((t) => (
              <span
                key={t}
                className="rounded border border-white/[0.07] bg-white/[0.03] px-1 py-px font-mono text-[10px] text-zinc-400"
              >
                {t}
              </span>
            ))}
          </div>
        )}
      </div>

      {editing && (
        <div className="mt-2 space-y-2 border-t hairline pt-2">
          <textarea
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            rows={3}
            placeholder={
              agent.system_prompt
                ? "Edit the persona prompt…"
                : "Leave blank to keep the current prompt…"
            }
            aria-label={`Persona prompt for ${agent.name}`}
            className="field resize-y text-xs"
          />
          <input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="short description (optional)"
            aria-label={`Description for ${agent.name}`}
            className="field text-xs"
          />

          {/* THE JOB CARD (v1.295.0): model, base type, approvals, allowance,
              step budget, who it reports to, and the deny list. The model is
              the row's own select now — it was create-only before, and an
              agent whose preferred model was retired had to be deleted and
              remade to change it. */}
          <div
            data-testid={`employee-editor-${agent.name}`}
            className="space-y-2 border-t hairline pt-2.5"
          >
            <div className="flex items-center gap-2">
              <Cpu size={12} className="shrink-0 text-accent-soft" aria-hidden />
              <span className="text-[11px] font-medium text-zinc-300">Job card</span>
            </div>
            <label className="block">
              <span className="mb-0.5 block text-[12px] font-medium text-zinc-500">
                Model
              </span>
              <select
                value={modelPick}
                onChange={(e) => setModelPick(e.target.value)}
                aria-label={`Preferred model for ${agent.name}`}
                className="field text-xs"
              >
                <option value="">Default model</option>
                {/* The stored pick stays selectable even when the catalog no
                    longer lists it — a select that cannot show the truth
                    would silently read "Default model" about a pinned agent. */}
                {storedModelPick && !models.some((m) => modelKey(m) === storedModelPick) && (
                  <option value={storedModelPick}>
                    {agent.provider
                      ? modelPickWords({ provider: agent.provider, model: agent.model ?? "" }, models)
                      : agent.model}
                  </option>
                )}
                {models.map((m) => (
                  <option key={modelKey(m)} value={modelKey(m)} title={modelPickTitle(m)}>
                    {modelPickWords(m, models)}
                  </option>
                ))}
              </select>
            </label>
            {/* v1.424.0 (D6): the account its runs use, for a model on
                Claude Code, Codex or Grok (drawn only then). */}
            <AccountChoice
              provider={modelPick ? modelPick.split("|")[0] : ""}
              models={models}
              value={accountPick}
              onChange={(next) => {
                setAccountPick(next);
                setAccountDirty(true);
              }}
              testId={`agent-account-${agent.name}`}
              ariaLabel={`Account for ${agent.name}`}
            />
            <EmployeeFields
              draft={draft}
              onChange={setDraft}
              baseTypes={baseTypeChoices(builtin)}
              reportsTo={reportsToChoices(builtin, siblings, agent.name)}
              scope={agent.name}
              unknownBase={!initialDraft.current.baseType}
            />
            <NameChips
              kind="skills"
              scope={agent.name}
              testId={`skills-${agent.name}`}
              value={skills}
              onChange={(next) => {
                setSkills(next);
                setSkillsDirty(true);
              }}
            />
            <NameChips
              kind="deny"
              scope={agent.name}
              testId={`deny-tools-${agent.name}`}
              value={deny}
              onChange={(next) => {
                setDeny(next);
                setDenyDirty(true);
              }}
            />
            {/* v1.394.0: the model team. A role or more makes this agent a
                member a coding session or an objective can hand work to, on
                its own model (Settings › Model team lists them). */}
            <div data-testid={`team-roles-${agent.name}`} className="space-y-1">
              <span className="block text-[12px] font-medium text-zinc-500">
                Team roles (none = not on the model team)
              </span>
              <TeamRoleChecks
                scope={agent.name}
                value={roles}
                disabled={busy}
                onChange={(next) => {
                  setRoles(next);
                  setRolesDirty(true);
                }}
              />
            </div>
          </div>

          {/* THE TOOLS PICKER. Two states, one decision: inherit the base
              type's roster (the default, stored as an empty list) or pin an
              explicit allowlist. Only what is touched here is ever sent. */}
          <div
            data-testid={`tools-editor-${agent.name}`}
            className="space-y-2 border-t hairline pt-2.5"
          >
            <div className="flex flex-wrap items-center gap-2">
              <Wrench size={12} className="shrink-0 text-tone-warn" aria-hidden />
              <span className="text-[11px] font-medium text-zinc-300">Tools</span>
              <span className="ml-auto">
                {toolMode === "inherit" ? (
                  <button
                    type="button"
                    onClick={chooseExplicit}
                    className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
                  >
                    Choose specific tools
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={backToInherited}
                    className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
                  >
                    Use inherited tools
                  </button>
                )}
              </span>
            </div>

            {toolMode === "inherit" ? (
              <p className="text-[10px] leading-relaxed text-zinc-500">
                {effectiveTools
                  ? `Inherits ${baseTypePhrase(agent)}: ${effectiveTools.length} tools today, and it follows that roster as it changes.`
                  : `Inherits ${baseTypePhrase(agent)}. This version of Iron Jarvis doesn’t report the resolved list.`}
              </p>
            ) : (
              <>
                <input
                  value={toolFilter}
                  onChange={(e) => setToolFilter(e.target.value)}
                  placeholder="filter tools…"
                  aria-label={`Filter tools for ${agent.name}`}
                  className="field text-xs"
                />
                <div className="max-h-40 space-y-0.5 overflow-y-auto pr-1">
                  {visibleTools.map((t) => (
                    <label
                      key={t}
                      className="flex cursor-pointer items-center gap-2 rounded px-1 py-0.5 hover:bg-white/[0.04]"
                    >
                      <input
                        type="checkbox"
                        checked={chosen.includes(t)}
                        onChange={() => toggleTool(t)}
                        className="accent-accent"
                      />
                      <span className="min-w-0 truncate font-mono text-[11px] text-zinc-300">
                        {t}
                      </span>
                    </label>
                  ))}
                  {visibleTools.length === 0 && (
                    <p className="px-1 py-1 text-[10px] text-zinc-500">
                      no tool matches “{toolFilter.trim()}”
                    </p>
                  )}
                </div>
                <p className="text-[12px] leading-relaxed text-tone-warn">
                  {chosen.length} chosen. An explicit set stops this agent
                  picking up later changes to {baseTypePhrase(agent)}
                  {chosen.length === 0
                    ? ". With nothing checked, saving clears it back to inherited."
                    : "."}
                </p>
                {catalogError && (
                  <p role="alert" className="text-[10px] text-zinc-500">
                    Couldn’t load the full tool list ({catalogError}). Showing
                    what this agent already holds.{" "}
                    <button
                      type="button"
                      onClick={() => void loadCatalog()}
                      className="rounded text-accent-soft underline-offset-2 hover:underline"
                    >
                      Try again
                    </button>
                  </p>
                )}
              </>
            )}
          </div>

          {/* PORTRAIT (v1.171.0, shared since v1.214.0). The controls used to
              live inline here, which is the only reason a portrait was
              something an agent the user CREATED could have — the daemon's
              storage was never kind-specific. `AgentPortrait` is that row
              taking a NAME, so built-in and remote agents reach the same
              implementation, and an upload now goes through the square
              cropper on its way. */}
          <AgentPortrait
            name={agent.name}
            avatar={agent.avatar}
            face={face}
            onChanged={portraitChanged}
          />

          {/* THE FACE PICKER (v1.180.0) — shape, eyes, colour, live preview,
              reset. It writes on its own Apply, independent of this form's
              Save, because a face is not part of the persona edit and should
              not need one to stick. */}
          {facesSupported && (
            <FacePicker
              name={agent.name}
              avatarUrl={avatarUrl}
              face={face}
              onChanged={onFaceChanged}
            />
          )}
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={save}
              disabled={busy}
              className="btn-accent py-1 text-xs"
            >
              {busy ? <LoaderInline label="Saving…" /> : <><Save size={13} /> Save</>}
            </button>
            <button
              type="button"
              onClick={() => setEditing(false)}
              className="btn-ghost py-1 text-xs"
            >
              <X size={13} /> Cancel
            </button>
          </div>
        </div>
      )}
      {error && <div className="mt-2"><ErrorNote>{error}</ErrorNote></div>}
    </li>
  );
}

export function YourAgentsSection({
  dynamic,
  models,
  builtin = [],
  faces,
  facesSupported,
  onChanged,
  onFaceChanged,
}: {
  dynamic: DynamicAgentFull[];
  models: ModelOption[];
  /** The daemon's builtin names (v1.295.0) — base types and report-to
   *  targets. Empty → the fallback list of base types. */
  builtin?: string[];
  /** Loaded override map, or null while it is still loading. A LOADED map is
   *  authoritative (see FaceMap); until it lands, the row's own `face` field
   *  from GET /agents is used so a face never flickers to derived. */
  faces: FaceMap;
  facesSupported: boolean;
  onChanged: () => void;
  onFaceChanged: () => void;
}) {
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  const [description, setDescription] = useState("");
  const [model, setModel] = useState(""); // "provider|model"
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const createBusyRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      createBusyRef.current = false;
    };
  }, []);
  // Employee details (v1.295.0), behind a collapsed disclosure: the four
  // fields above are still the whole form for someone who wants an agent in
  // ten seconds; the job card is there for someone hiring an employee.
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [draft, setDraft] = useState<EmployeeDraft>(EMPTY_DRAFT);
  const [skills, setSkills] = useState<string[]>([]);
  const baseTypes = baseTypeChoices(builtin);
  const defaultBase = baseTypes.includes("builder") ? "builder" : baseTypes[0];
  const siblingNames = dynamic.map((a) => a.name);

  async function create(e: React.FormEvent) {
    e.preventDefault();
    if (createBusyRef.current || busy || !name.trim() || !prompt.trim()) return;
    const trimmedName = name.trim();
    createBusyRef.current = true;
    setBusy(true);
    setError(null);
    setOk(null);
    const [provider, modelName] = model ? model.split("|") : ["", ""];
    try {
      await post("/agents", {
        name: trimmedName,
        system_prompt: prompt.trim(),
        // `[]` is "not specified", NOT "no tools" — since v1.178.0 the daemon
        // resolves an empty stored list to the base type's roster, so a new
        // agent starts able to work and is narrowed afterwards with the
        // picker on its row. This line used to mean the opposite: it stored a
        // literal empty allowlist and every agent created here held nothing.
        tools: [],
        description: description.trim(),
        provider,
        model: modelName,
        // The job card (v1.295.0). Sent whether or not the disclosure was
        // opened: the defaults ARE the employee's terms (builder, ask as
        // usual, unlimited, the default step budget, reports to you), and a
        // blank allowance goes as 0 — the daemon's "unlimited" — while a
        // blank step budget sends no key at all (its default is not 0).
        ...createEmployeeFields(draft, defaultBase, skills),
      });
      if (!mountedRef.current) return;
      setOk(
        `"${trimmedName}" is ready. It inherits its base type's tools; open it to narrow them.`,
      );
      setName("");
      setPrompt("");
      setDescription("");
      setModel("");
      setDraft(EMPTY_DRAFT);
      setSkills([]);
      onChanged();
    } catch (err) {
      if (mountedRef.current) setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      createBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    // v1.329.0 (calm chat wave 9, K4): a plain section with a quiet
    // sentence-case label; the create form is not a box, and Create agent is
    // its one primary (quiet until a name and a persona are typed).
    <section data-testid="your-agents-section" className="space-y-3">
      <h3 className={`px-1 ${SECTION_LABEL}`}>
        Your agents{dynamic.length ? ` · ${dynamic.length}` : ""}
      </h3>
      <p className="px-1 text-[12px] leading-relaxed text-zinc-500">
        An agent of your own is a persona prompt plus an optional preferred
        model. It carries both into every thread it joins.
      </p>

      {dynamic.length > 0 && (
        <ul className="divide-y divide-white/[0.06] border-t hairline">
          {dynamic.map((a) => (
            <DynamicRow
              key={a.name}
              agent={a}
              face={faceFor(faces, a.name, a.face)}
              facesSupported={facesSupported}
              builtin={builtin}
              siblings={siblingNames}
              models={models}
              onChanged={onChanged}
              onFaceChanged={onFaceChanged}
            />
          ))}
        </ul>
      )}

      <form
        onSubmit={create}
        data-testid="create-agent-form"
        className="space-y-2.5 border-t hairline pt-3"
      >
        <h4 className={`px-1 ${SUB_LABEL}`}>Create an agent</h4>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {/* The deterministic face previews LIVE as the name is typed — the
              same seed every other surface uses, so what you see here is
              exactly the face this agent will wear everywhere (v1.171.0). */}
          <div className="flex min-w-0 items-center gap-2">
            <AgentFace
              name={name.trim() || "?"}
              mood="idle"
              size={24}
              title={
                name.trim()
                  ? `${name.trim()}, the face this name draws`
                  : "the face appears as you type a name"
              }
            />
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Name, for example skeptic"
              aria-label="Agent name"
              className={`${QUIET_FIELD} min-w-0 flex-1`}
            />
          </div>
          <select
            value={model}
            onChange={(e) => setModel(e.target.value)}
            aria-label="Preferred model"
            className={`${QUIET_FIELD} cursor-pointer`}
          >
            <option value="">Default model</option>
            {models.map((m) => (
              <option key={modelKey(m)} value={modelKey(m)} title={modelPickTitle(m)}>
                {modelPickWords(m, models)}
              </option>
            ))}
          </select>
        </div>
        <textarea
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          rows={2}
          placeholder="Persona, for example “You are a security-minded skeptic who challenges every assumption…”"
          aria-label="Persona prompt"
          className={`${QUIET_FIELD} resize-y`}
        />
        <input
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Short description (optional)"
          aria-label="Description"
          className={QUIET_FIELD}
        />

        {/* EMPLOYEE DETAILS (v1.295.0), collapsed: the job card for a new
            hire. Closed, the form is exactly the four-field form it was.
            v1.329.0: a ghost disclosure row, not a box. */}
        <div>
          <button
            type="button"
            data-testid="employee-details-toggle"
            onClick={() => setDetailsOpen((v) => !v)}
            aria-expanded={detailsOpen}
            className="flex w-full items-center gap-1.5 rounded-md px-1 py-1.5 text-left text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.04] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            {detailsOpen ? (
              <ChevronDown size={12} className="shrink-0" aria-hidden />
            ) : (
              <ChevronRight size={12} className="shrink-0" aria-hidden />
            )}
            Employee details
            <span className="ml-auto truncate pl-2 text-[11px] font-normal text-zinc-500">
              base type · approvals · allowance · reports to
            </span>
          </button>
          {detailsOpen && (
            <div data-testid="employee-details" className="px-1 pb-1 pt-2">
              <EmployeeFields
                draft={{ ...draft, baseType: draft.baseType || defaultBase }}
                onChange={setDraft}
                baseTypes={baseTypes}
                reportsTo={reportsToChoices(builtin, siblingNames, name.trim())}
              />
              <div className="mt-2">
                <NameChips
                  kind="skills"
                  scope={name.trim() || "the new agent"}
                  testId="skills-new"
                  value={skills}
                  onChange={setSkills}
                />
              </div>
            </div>
          )}
        </div>
        <div className="flex justify-end">
          <button
            type="submit"
            disabled={busy || !name.trim() || !prompt.trim()}
            className={primaryBtn(!busy && Boolean(name.trim()) && Boolean(prompt.trim()))}
          >
            {busy ? <LoaderInline label="Creating…" /> : <><Plus size={14} /> Create agent</>}
          </button>
        </div>
        {ok && <SuccessNote>{ok}</SuccessNote>}
        {error && <ErrorNote>{error}</ErrorNote>}
      </form>
    </section>
  );
}

/* ---------------------------------------------------------- remote agents --- */

/**
 * Edit an already-connected remote agent (v1.164.0).
 *
 * Exists because the row only offered Test and Delete, so one mistyped
 * character in a base URL meant re-entering the whole record — including a
 * bearer token the user may not still have.
 *
 * THE SECRET BOX IS EMPTY AND STAYS EMPTY. The token is stored encrypted and
 * never returned, so it CANNOT be prefilled; leaving the field alone keeps
 * whatever is stored, and removing a credential takes the explicit checkbox.
 * (The backend enforces the same three-way split — an empty box is "I didn't
 * type one", never "delete it".)
 *
 * The NAME is shown read-only: panels and threads refer to a remote by name, so
 * renaming here would orphan those references without saying so.
 */
function RemoteEditForm({
  agent,
  onDone,
  onCancel,
}: {
  agent: RemoteAgentInfo;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [baseUrl, setBaseUrl] = useState(agent.base_url);
  const [kind, setKind] = useState<RemoteKind>((agent.kind as RemoteKind) || "http-task");
  const [model, setModel] = useState(agent.model || "");
  const [secret, setSecret] = useState("");
  const [clearToken, setClearToken] = useState(false);
  const [enabled, setEnabled] = useState(agent.enabled !== false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const saveBusyRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      saveBusyRef.current = false;
    };
  }, []);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (saveBusyRef.current || busy || !baseUrl.trim()) return;
    saveBusyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const body: Record<string, unknown> = {
        base_url: baseUrl.trim(),
        kind,
        model: OPENAI_KINDS.includes(kind) ? model.trim() : "",
        enabled,
      };
      // Only ever SEND a token when one was typed — an absent field is what
      // tells the daemon to keep the stored credential.
      if (clearToken) body.clear_token = true;
      else if (secret.trim()) body.token = secret.trim();
      await patch(`/agents/remote/${encodeURIComponent(agent.name)}`, body);
      if (!mountedRef.current) return;
      onDone();
    } catch (err) {
      if (mountedRef.current) setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      saveBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <form
      onSubmit={save}
      data-testid={`remote-edit-${agent.name}`}
      className="mt-2 space-y-2.5 border-t hairline pt-2.5"
    >
      <div className="grid grid-cols-2 gap-2">
        <div className="flex items-center gap-1.5 rounded-md bg-white/[0.03] px-2.5 py-1.5 text-[12px] text-zinc-500">
          <span className="truncate" title="A remote's name is how threads refer to it. Delete and add it again to rename it.">
            {agent.name}
          </span>
        </div>
        <select
          value={kind}
          onChange={(e) => setKind(e.target.value as RemoteKind)}
          aria-label="Remote kind"
          className="field text-xs"
        >
          <option value="http-task">http-task (task API)</option>
          <option value="openai-chat">openai-chat (chat/completions)</option>
          <option value="openai-responses">openai-responses (Responses API)</option>
        </select>
      </div>
      <input
        value={baseUrl}
        onChange={(e) => setBaseUrl(e.target.value)}
        placeholder="base URL"
        aria-label="Base URL"
        autoComplete="off"
        className="field font-mono text-xs"
      />
      {OPENAI_KINDS.includes(kind) && (
        <input
          value={model}
          onChange={(e) => setModel(e.target.value)}
          placeholder="Model, for example gpt-4o-mini or llama3"
          aria-label="Model"
          autoComplete="off"
          className="field font-mono text-xs"
        />
      )}
      <input
        type="password"
        value={secret}
        onChange={(e) => setSecret(e.target.value)}
        disabled={clearToken}
        placeholder={
          agent.has_credential
            ? "Secret (leave it blank to keep the current one)"
            : "Secret (optional)"
        }
        aria-label="Bearer secret"
        autoComplete="off"
        className="field font-mono text-xs disabled:opacity-40"
      />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
        <label className="inline-flex items-center gap-1.5 text-[11px] text-zinc-400">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => setEnabled(e.target.checked)}
            className="accent-accent"
          />
          enabled
        </label>
        {agent.has_credential && (
          <label className="inline-flex items-center gap-1.5 text-[11px] text-zinc-400">
            <input
              type="checkbox"
              checked={clearToken}
              onChange={(e) => setClearToken(e.target.checked)}
              className="accent-tone-danger"
            />
            remove the stored secret
          </label>
        )}
        <span className="ml-auto flex items-center gap-1.5">
          <button
            type="button"
            onClick={onCancel}
            className="rounded-md px-2 py-1 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={busy || !baseUrl.trim()}
            className="btn-accent px-2.5 py-1 text-[11px]"
          >
            {busy ? <LoaderInline label="Saving…" /> : "Save"}
          </button>
        </span>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </form>
  );
}

function RemoteRow({
  agent,
  face,
  facesSupported,
  onChanged,
  onFaceChanged,
}: {
  agent: RemoteAgentInfo;
  face: FaceOverride | null;
  facesSupported: boolean;
  onChanged: () => void;
  onFaceChanged: () => void;
}) {
  const [testing, setTesting] = useState(false);
  // v1.449.0 (readiness item 19): the daemon's Test answers `title` + `fix`
  // beside the unchanged `detail` and the masked `technical` text — the same
  // shape every connection Test answers (lib/connectionTestWords).
  const [test, setTest] = useState<ConnectionTestWords | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  // MESSAGE BACK (v1.285.0): the inbound token is shown ONCE, right here,
  // right after it is minted — the daemon never returns it again.
  const [inboundBusy, setInboundBusy] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [minted, setMinted] = useState<{ token: string; url: string; note: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const mountedRef = useRef(true);
  const inboundBusyRef = useRef(false);
  const testingRef = useRef(false);
  const removingRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      inboundBusyRef.current = false;
      testingRef.current = false;
      removingRef.current = false;
    };
  }, []);

  async function enableInbound() {
    if (inboundBusyRef.current || inboundBusy) return;
    inboundBusyRef.current = true;
    setInboundBusy(true);
    setError(null);
    setCopied(false);
    try {
      const r = await post<{
        token?: string;
        url?: string;
        reachable?: { host_allowed?: boolean; note?: string };
      }>(`/agents/remote/${encodeURIComponent(agent.name)}/inbound/enable`, {});
      if (!mountedRef.current) return;
      setMinted({
        token: r.token ?? "",
        url: r.url ?? "",
        // The daemon says out loud when a remote on another machine could not
        // reach this address yet — and what it takes. Never a bare 403 later.
        note: r.reachable && r.reachable.host_allowed === false ? r.reachable.note ?? "" : "",
      });
      onChanged();
    } catch (err) {
      if (mountedRef.current) setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      inboundBusyRef.current = false;
      if (mountedRef.current) setInboundBusy(false);
    }
  }

  async function disableInbound() {
    if (inboundBusyRef.current || inboundBusy) return;
    inboundBusyRef.current = true;
    setInboundBusy(true);
    setError(null);
    try {
      await post(`/agents/remote/${encodeURIComponent(agent.name)}/inbound/disable`);
      if (!mountedRef.current) return;
      setMinted(null);
      onChanged();
    } catch (err) {
      if (mountedRef.current) setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      inboundBusyRef.current = false;
      if (mountedRef.current) setInboundBusy(false);
    }
  }

  async function copyToken() {
    if (!minted?.token) return;
    try {
      await navigator.clipboard.writeText(minted.token);
      if (mountedRef.current) setCopied(true); // only when writeText resolved — never a fake check
    } catch {
      if (mountedRef.current) setCopied(false);
    }
  }

  async function runTest() {
    if (testingRef.current || testing) return;
    testingRef.current = true;
    setTesting(true);
    setError(null);
    setTest(null);
    try {
      const r = await post<{ ok?: boolean; detail?: string; title?: string; fix?: string; technical?: string }>(
        `/agents/remote/${encodeURIComponent(agent.name)}/test`,
      );
      if (!mountedRef.current) return;
      setTest({
        ok: r.ok !== false,
        detail: r.detail ?? (r.ok !== false ? "Reachable." : "Unreachable."),
        title: typeof r.title === "string" ? r.title : undefined,
        fix: typeof r.fix === "string" ? r.fix : undefined,
        technical: typeof r.technical === "string" ? r.technical : undefined,
      });
    } catch (err) {
      if (mountedRef.current) setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      testingRef.current = false;
      if (mountedRef.current) setTesting(false);
    }
  }

  async function remove() {
    if (removingRef.current || removing) return;
    removingRef.current = true;
    setRemoving(true);
    setError(null);
    try {
      await del(`/agents/remote/${encodeURIComponent(agent.name)}`);
      if (!mountedRef.current) return;
      onChanged();
    } catch (err) {
      if (mountedRef.current) setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      removingRef.current = false;
      if (mountedRef.current) setRemoving(false);
    }
  }

  return (
    <li className="px-1 py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <AgentFace name={agent.name} mood="idle" size={20} face={face} />
        <span className="min-w-0 truncate text-[13px] font-medium text-zinc-100">
          {agent.name}
        </span>
        <Badge variant="calm" value={agent.kind} tone="cyan" keepCase />
        {agent.model && (
          <span className={MODEL_CHIP}>
            <Cpu size={10} /> {agent.model}
          </span>
        )}
        {agent.enabled === false && <Badge variant="calm" value="disabled" tone="slate" keepCase />}
        {agent.inbound_enabled && (
          <span
            data-testid="inbound-on"
            className="rounded-md bg-tone-success/10 px-1.5 py-0.5 text-[11px] font-medium text-tone-success"
            title={agent.inbound_url ? `Posts to ${agent.inbound_url}` : undefined}
          >
            messages back
          </span>
        )}
        {agent.paired && (
          <Link
            href={OTHER_COMPUTERS_HREF}
            data-testid="remote-paired"
            title={PAIRED_REMOTE_NOTE}
            className="rounded-md bg-accent/10 px-1.5 py-0.5 text-[11px] font-medium text-accent hover:underline"
          >
            paired
          </Link>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1.5">
          {!agent.paired && (
          <button
            type="button"
            onClick={agent.inbound_enabled ? disableInbound : enableInbound}
            disabled={inboundBusy}
            data-testid="inbound-toggle"
            title={
              agent.inbound_enabled
                ? `Stop "${agent.name}" from messaging back (forgets its token)`
                : `Let "${agent.name}" message back. Progress, questions, results and files land in your chats`
            }
            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
          >
            {inboundBusy ? (
              <LoaderInline label="…" />
            ) : agent.inbound_enabled ? (
              <>Turn off message-back</>
            ) : (
              <>Let it message back</>
            )}
          </button>
          )}
          {agent.inbound_enabled && !agent.paired && (
            <button
              type="button"
              onClick={enableInbound}
              disabled={inboundBusy}
              data-testid="inbound-rotate"
              title="Mint a new inbound token. The old one stops working at once"
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
            >
              Rotate token
            </button>
          )}
          <button
            type="button"
            onClick={runTest}
            disabled={testing}
            title={`Check that "${agent.name}" is reachable`}
            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
          >
            {testing ? <LoaderInline label="…" /> : <><CheckCircle2 size={12} /> Test</>}
          </button>
          {!agent.paired && (
            <>
              <button
                type="button"
                onClick={() => setEditing((v) => !v)}
                aria-expanded={editing}
                title={`Fix "${agent.name}" without re-entering it`}
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
              >
                <Pencil size={12} /> Edit
              </button>
              <ConfirmButton
                variant="calm"
                disabled={removing}
                onConfirm={remove}
                label={removing ? "…" : "Delete"}
                title={`Remove remote agent "${agent.name}"`}
              />
            </>
          )}
        </span>
      </div>
      {minted && isTaskDoorUrl(agent.base_url) && (
        // v1.357.0 (G61): another computer running Iron Jarvis is handed this
        // token with each task, so there is nothing to copy — the same box,
        // without the token or the wire details.
        <div
          data-testid="inbound-minted"
          className="mt-2 rounded-lg bg-tone-success/[0.06] px-3 py-2 text-[12px] text-zinc-200"
        >
          <div className="font-medium">
            {agent.name} can answer back now. It is another computer running Iron Jarvis, so the
            new token goes to it with its next task. There is nothing to copy.
          </div>
          {minted.note && (
            <p
              data-testid="inbound-reach-note"
              className="mt-1.5 rounded-md bg-tone-warn/[0.08] px-2.5 py-1.5 leading-relaxed text-tone-warn"
            >
              {minted.note}
            </p>
          )}
          <button
            type="button"
            onClick={() => setMinted(null)}
            className="btn-ghost mt-1 py-0.5 text-[11px]"
          >
            Done
          </button>
        </div>
      )}
      {minted && !isTaskDoorUrl(agent.base_url) && (
        <div
          data-testid="inbound-minted"
          className="mt-2 rounded-lg bg-tone-success/[0.06] px-3 py-2 text-[12px] text-zinc-200"
        >
          <div className="font-medium">
            {agent.name} can message back now. Copy the token. It is shown once.
          </div>
          <div className="mt-1.5 flex flex-wrap items-center gap-2">
            {/* H-33: the token is a secret, never read into a chat's page
                capture or a Point (data-no-page-context). */}
            <code
              data-no-page-context
              data-testid="inbound-minted-token"
              className="min-w-0 truncate rounded-md bg-ink-900/80 px-2 py-1 font-mono text-[12px] text-zinc-100"
            >
              {minted.token}
            </code>
            <button
              type="button"
              onClick={() => void copyToken()}
              className="rounded-md px-2 py-1 text-[12px] font-medium text-tone-success transition-colors hover:bg-tone-success/10"
            >
              {copied ? "Copied" : "Copy token"}
            </button>
          </div>
          <p className="mt-1.5 leading-relaxed text-zinc-400">
            Have {agent.name} POST JSON to <code className="font-mono">{minted.url}</code> with{" "}
            <code className="font-mono">Authorization: Bearer &lt;token&gt;</code> and a body of{" "}
            <code className="font-mono">
              {"{"}conversation_id, message, kind: message|progress|question|done, files{"}"}
            </code>
            . Its outward calls now carry <code className="font-mono">conversation_id</code>,{" "}
            <code className="font-mono">history</code> and <code className="font-mono">reply_to</code>;
            answering <code className="font-mono">202</code> means &ldquo;working, I&apos;ll message
            back&rdquo;. Message-back is its own switch: disabling the agent above silences it in
            both directions.
          </p>
          {minted.note && (
            <p
              data-testid="inbound-reach-note"
              className="mt-1.5 rounded-md bg-tone-warn/[0.08] px-2.5 py-1.5 leading-relaxed text-tone-warn"
            >
              {minted.note}
            </p>
          )}
          <button
            type="button"
            onClick={() => setMinted(null)}
            className="btn-ghost mt-1 py-0.5 text-[11px]"
          >
            Done
          </button>
        </div>
      )}
      {editing && (
        <>
          <RemoteEditForm
            agent={agent}
            onDone={() => {
              setEditing(false);
              setTest(null); // a stale "Reachable." would describe the OLD config
              onChanged();
            }}
            onCancel={() => setEditing(false)}
          />
          {/* A remote wears a face on every panel too — same picker, same
              store, keyed by the same name (v1.180.0). */}
          {facesSupported && (
            <div className="mt-2">
              <FacePicker name={agent.name} face={face} onChanged={onFaceChanged} />
            </div>
          )}
        </>
      )}
      <div className="mt-1 overflow-x-auto pl-7">
        <code className="whitespace-pre font-mono text-[10px] text-zinc-500">
          {agent.base_url}
        </code>
      </div>
      {test &&
        (() => {
          // v1.449.0: the plain words (title + fix) with the probe's own text
          // folded under Details — the Connections page's own fold; an older
          // daemon's raw detail exactly as before.
          const w = testWords(test);
          return (
            <div
              data-testid={`remote-test-${agent.name}`}
              className={`mt-1.5 pl-7 text-[11px] ${test.ok ? "text-tone-success" : "text-tone-danger"}`}
            >
              <p>{w.text}</p>
              {w.technical && (
                <details data-testid="remote-test-technical" className="mt-1 opacity-80">
                  <summary className="cursor-pointer">{DETAILS_WORDS}</summary>
                  <p className="mt-1 break-words font-mono">{w.technical}</p>
                </details>
              )}
            </div>
          );
        })()}
      {error && <div className="mt-2"><ErrorNote>{error}</ErrorNote></div>}
    </li>
  );
}

export function RemoteAgentsSection({
  remotes,
  faces,
  facesSupported,
  onChanged,
  onFaceChanged,
}: {
  remotes: RemoteAgentInfo[];
  faces: FaceMap;
  facesSupported: boolean;
  onChanged: () => void;
  onFaceChanged: () => void;
}) {
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [kind, setKind] = useState<RemoteKind>("http-task");
  const [model, setModel] = useState("");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const connectBusyRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      connectBusyRef.current = false;
    };
  }, []);
  // v1.357.0 (G61): when the remote is another computer running Iron Jarvis,
  // ITS answers come back through this computer — the daemon says whether
  // that computer could reach this one yet (the same sentence as everywhere).
  const [reachNote, setReachNote] = useState<string | null>(null);
  const doorUrl = isTaskDoorUrl(baseUrl);
  // v1.358.0 (integrate, G61): another computer running Iron Jarvis has ONE
  // kind (its task door), so the form picks it — a new user is never asked
  // to choose "http-task" (the daemon refuses a chat kind for a door anyway).
  const sendKind: RemoteKind = doorUrl ? "http-task" : kind;

  async function connect(e: React.FormEvent) {
    e.preventDefault();
    if (connectBusyRef.current || busy || !name.trim() || !baseUrl.trim()) return;
    const trimmedName = name.trim();
    connectBusyRef.current = true;
    setBusy(true);
    setError(null);
    setOk(null);
    setReachNote(null);
    try {
      const r = await post<{
        another_jarvis?: boolean;
        reachable?: { host_allowed?: boolean; note?: string };
      }>("/agents/remote", {
        name: trimmedName,
        base_url: baseUrl.trim(),
        kind: sendKind,
        model: OPENAI_KINDS.includes(sendKind) ? model.trim() : "",
        token: secret.trim(), // stored encrypted in the vault, never returned
        enabled: true,
      });
      if (!mountedRef.current) return;
      if (r && r.another_jarvis) {
        setOk(
          `"${trimmedName}" is connected. It is another computer running Iron Jarvis: ` +
            `"@${trimmedName}" in a chat hands it a task, and its answer comes back to that chat.`,
        );
        setReachNote(
          r.reachable && r.reachable.host_allowed === false ? r.reachable.note ?? "" : null,
        );
      } else {
        setOk(`"${trimmedName}" is connected. Jarvis can hand it work now.`);
      }
      setName("");
      setBaseUrl("");
      setModel("");
      setSecret("");
      setKind("http-task");
      onChanged();
    } catch (err) {
      if (mountedRef.current) setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      connectBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    // v1.329.0 (calm chat wave 9, K4): the same calm shape as Your agents.
    <section data-testid="remote-agents-section" className="space-y-3">
      <h3 className={`px-1 ${SECTION_LABEL}`}>
        Remote agents{remotes.length ? ` · ${remotes.length}` : ""}
      </h3>
      <p className="px-1 text-[12px] leading-relaxed text-zinc-500">
        Reach an agent you run elsewhere, such as a Hermes on another machine
        or an OpenAI-compatible endpoint. Connect it once and Jarvis can hand it
        work.
      </p>

      {remotes.length > 0 && (
        <ul className="divide-y divide-white/[0.06] border-t hairline">
          {remotes.map((r) => (
            <RemoteRow
              key={r.name}
              agent={r}
              face={faceFor(faces, r.name)}
              facesSupported={facesSupported}
              onChanged={onChanged}
              onFaceChanged={onFaceChanged}
            />
          ))}
        </ul>
      )}

      <form
        onSubmit={connect}
        data-testid="connect-remote-form"
        className="space-y-2.5 border-t hairline pt-3"
      >
        <h4 className={`px-1 ${SUB_LABEL}`}>Connect a remote agent</h4>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Name, for example my-hermes"
            aria-label="Remote agent name"
            className={QUIET_FIELD}
          />
          <select
            value={sendKind}
            onChange={(e) => setKind(e.target.value as RemoteKind)}
            aria-label="Remote kind"
            disabled={doorUrl}
            title={doorUrl ? "Picked for you: another computer running Iron Jarvis takes tasks" : undefined}
            className={`${QUIET_FIELD} cursor-pointer disabled:cursor-default disabled:opacity-70`}
          >
            <option value="http-task">http-task (task API)</option>
            <option value="openai-chat">openai-chat (chat/completions)</option>
            <option value="openai-responses">openai-responses (Responses API)</option>
          </select>
        </div>
        <input
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
          placeholder="Base URL, for example http://192.168.1.20:8080"
          aria-label="Base URL"
          autoComplete="off"
          className={`${QUIET_FIELD} font-mono`}
        />
        {doorUrl && (
          <p data-testid="connect-remote-jarvis-hint" className="px-1 text-[11px] leading-relaxed text-zinc-500">
            This is another computer running Iron Jarvis, so the task API is picked for you.
            Paste the token from its Another computer running Jarvis card as the secret; its
            answers will come back to the chat that asked.
          </p>
        )}
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <input
            type="password"
            value={secret}
            onChange={(e) => setSecret(e.target.value)}
            placeholder="Secret (optional)"
            aria-label="Bearer secret"
            autoComplete="off"
            className={`${QUIET_FIELD} font-mono`}
          />
          {OPENAI_KINDS.includes(sendKind) ? (
            <input
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder="Model, for example gpt-4o-mini or llama3"
              aria-label="Model"
              autoComplete="off"
              className={`${QUIET_FIELD} font-mono`}
            />
          ) : (
            <span className="self-center px-1 text-[11px] text-zinc-500">
              The secret is stored encrypted and never shown again.
            </span>
          )}
        </div>
        <div className="flex justify-end">
          <button
            type="submit"
            disabled={busy || !name.trim() || !baseUrl.trim()}
            className={primaryBtn(!busy && Boolean(name.trim()) && Boolean(baseUrl.trim()))}
          >
            {busy ? <LoaderInline label="Connecting…" /> : <><Plus size={14} /> Connect remote</>}
          </button>
        </div>
        {ok && <SuccessNote>{ok}</SuccessNote>}
        {reachNote && (
          <p
            data-testid="connect-remote-reach-note"
            className="rounded-md bg-tone-warn/[0.08] px-2.5 py-1.5 text-[12px] leading-relaxed text-tone-warn"
          >
            {reachNote}
          </p>
        )}
        {error && <ErrorNote>{error}</ErrorNote>}
      </form>

      {/* Phase 4B (v1.793.0): pairing and manual tunnel both live under
          Settings › Connections › Your other computers. */}
      <p className="text-[12px] text-zinc-500">
        Want another computer&apos;s Iron Jarvis to reach this one? Set up pairing or a manual tunnel in{" "}
        <Link
          href={OTHER_COMPUTERS_HREF}
          data-testid="remote-agents-other-computers-link"
          className="text-accent-soft underline-offset-2 hover:underline"
        >
          Settings › Connections › Your other computers
        </Link>
        .
      </p>
    </section>
  );
}

/* ------------------------------------------------- built-ins, with faces --- */

/**
 * The built-in specialists (v1.180.0: their faces are customizable too).
 *
 * They used to be a row of flat badges. They still are a row — same list, same
 * "always available" label, nothing lost — but each chip now wears the agent's
 * actual face and opens the same picker the dynamic rows use, because "the
 * faces for each agent should be customizable" includes the eight agents the
 * user never created and cannot edit anywhere else.
 *
 * On a daemon with no face routes the chips fall back to the original badges:
 * a control that could only fail is worse than the plain list it replaced.
 */
export function BuiltinFaces({
  builtin,
  faces,
  facesSupported,
  onFaceChanged,
}: {
  builtin: string[];
  faces: FaceMap;
  facesSupported: boolean;
  onFaceChanged: () => void;
}) {
  const [openName, setOpenName] = useState<string | null>(null);
  return (
    <div className="mb-5 space-y-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-1 text-[12px] font-medium text-zinc-400">
          Built-in · always available
        </span>
        {builtin.map((b) =>
          facesSupported ? (
            <button
              key={b}
              type="button"
              onClick={() => setOpenName((cur) => (cur === b ? null : b))}
              aria-expanded={openName === b}
              title={`Customize ${b}'s face`}
              className={`inline-flex items-center gap-1.5 rounded-md border px-1.5 py-0.5 text-[11px] transition-colors ${
                openName === b
                  ? "border-accent/60 bg-accent/[0.10] text-accent-soft"
                  : "border-accent/30 bg-accent/[0.06] text-accent-soft hover:border-accent/50"
              }`}
            >
              {/* Decorative: the chip's own text is the name (title="" +
                  aria-hidden, the v1.171.0 rule). */}
              <AgentFace name={b} size={14} title="" face={faceFor(faces, b)} />
              {b}
            </button>
          ) : (
            <Badge key={b} variant="calm" value={b} tone="cyan" />
          ),
        )}
      </div>
      {openName && (
        // `key` so switching chips MOUNTS a fresh picker rather than handing
        // the next agent the previous one's draft (reviewer, v1.180.0). The
        // effect above also keys off `name`; this is the belt to that braces —
        // a draft is per-agent and must never outlive the agent it was made for.
        <FacePicker
          key={openName}
          name={openName}
          face={faceFor(faces, openName)}
          onChanged={onFaceChanged}
        />
      )}
    </div>
  );
}

/* ------------------------------------------------------------------- card --- */

export function SetupCard({
  builtin,
  dynamic,
  remotes,
  models,
  onAgentsChanged,
  onRemotesChanged,
  open,
  onOpenChange,
}: {
  builtin: string[];
  dynamic: DynamicAgentFull[];
  remotes: RemoteAgentInfo[];
  models: ModelOption[];
  onAgentsChanged: () => void;
  onRemotesChanged: () => void;
  /**
   * Whether the card's body is disclosed. OWNED BY THE PAGE (v1.185.0).
   *
   * This used to be internal state hydrated from `OPEN_KEY`, while the page
   * WROTE that same key before mounting the card — two independent states over
   * one string. They agreed, but only because of the ordering: the page had to
   * write storage first so the card's hydration would come up open (see the
   * page's SETUP_OPEN_KEY comment, which documents that handshake as a race
   * fix). A handshake is not a source of truth; it is a thing that holds until
   * somebody reorders two lines. Now the page holds the value and the card
   * renders it, so there is nothing left to keep in step.
   */
  open: boolean;
  /** The card's own chevron. Visibility stays the page's call, not this one's. */
  onOpenChange: (open: boolean) => void;
}) {

  // --- stored faces (v1.180.0) -------------------------------------------
  // ONE fetch for every agent's override instead of one per row: this card
  // draws a face for every built-in, dynamic and remote agent, and it is
  // collapsed by default, so the load waits until it is opened.
  const [faces, setFaces] = useState<FaceMap>(null);
  const [facesSupported, setFacesSupported] = useState(true);

  const loadFaces = useCallback(async () => {
    try {
      const r = await get<{ faces?: Record<string, FaceOverride> }>("/agents/faces");
      setFaces(r?.faces ?? {});
      setFacesSupported(true);
    } catch (err) {
      // A daemon older than v1.180.0 has no such route. DEGRADE: every face
      // derives from its name (what that daemon has always drawn) and the
      // pickers hide themselves — never an error, never a broken control. An
      // empty map is the TRUTH there: that daemon stores no overrides at all.
      if (err instanceof ApiError && err.status === 404) {
        setFacesSupported(false);
        setFaces({});
        return;
      }
      // ANY OTHER FAILURE TELLS US NOTHING about what is stored (reviewer,
      // v1.180.0). A loaded map is AUTHORITATIVE, so writing `{}` here would
      // claim "no agent has an override" on the strength of a timeout: every
      // customized face would silently redraw as derived, and the refetch that
      // follows an Apply would reset the open picker to "drawn from the name"
      // one line under "Face saved." Keep the last confirmed answer (or "not
      // loaded", which falls back to each row's own `face` field from
      // GET /agents) and let the next load correct it.
    }
  }, []);

  useEffect(() => {
    if (open) void loadFaces();
  }, [open, loadFaces]);

  function toggle() {
    onOpenChange(!open);
  }

  return (
    <section className="card-surface">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        className="flex w-full items-center gap-3 px-5 py-3.5 text-left"
      >
        <Settings2 size={15} className="shrink-0 text-accent-soft/80" />
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] font-semibold tracking-wide text-zinc-200">
            Set up agents
          </span>
          <span className="block truncate text-[11px] text-zinc-500">
            Create agents of your own and connect remote ones. Jarvis can hand
            any of them work.
          </span>
        </span>
        <span className="hidden shrink-0 text-[11px] text-zinc-500 sm:block">
          {dynamic.length} yours · {remotes.length} remote
        </span>
        <ChevronDown
          size={16}
          className={`shrink-0 text-zinc-500 transition-transform duration-200 ${
            open ? "rotate-180" : ""
          }`}
        />
      </button>

      {open && (
        <div className="border-t hairline p-5">
          {builtin.length > 0 && (
            <BuiltinFaces
              builtin={builtin}
              faces={faces}
              facesSupported={facesSupported}
              onFaceChanged={loadFaces}
            />
          )}
          <div className="grid gap-8 lg:grid-cols-2">
            <YourAgentsSection
              dynamic={dynamic}
              models={models}
              builtin={builtin}
              faces={faces}
              facesSupported={facesSupported}
              onChanged={onAgentsChanged}
              onFaceChanged={loadFaces}
            />
            <RemoteAgentsSection
              remotes={remotes}
              faces={faces}
              facesSupported={facesSupported}
              onChanged={onRemotesChanged}
              onFaceChanged={loadFaces}
            />
          </div>
        </div>
      )}
    </section>
  );
}
