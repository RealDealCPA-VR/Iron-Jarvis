"use client";

/**
 * /you — the identity spine's control surface (v1.144.0).
 *
 * This is not a settings page for one feature: what is saved here is injected
 * into EVERY system prompt Iron Jarvis builds — chat, the streamed chat, your
 * phone, agent sessions, and the round table — so it is what makes the app
 * sound like one assistant regardless of which model answered.
 *
 * The preview panel is load-bearing, not decoration. It renders the EXACT
 * string the daemon appends (GET /profile returns it, produced by the same
 * renderer the seams call), because a preferences page whose effect you cannot
 * see is one people fill in once and then quietly stop trusting.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  UserRound,
  Save,
  RotateCcw,
  Accessibility,
  Languages,
  Eye,
  MessageSquareQuote,
} from "lucide-react";
import { useApi } from "@/lib/useApi";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { get, post, put, ApiError } from "@/lib/api";
import { PageShell, Reveal } from "@/components/motion";
import { PageHeader } from "@/components/PageHeader";
import {
  Button,
  Card,
  ErrorNote,
  OfflineHint,
  SuccessNote,
  Spinner,
  SectionLabel,
} from "@/components/ui";

interface Profile {
  enabled: boolean;
  about: string;
  tone: string;
  writing_style: string;
  formatting: string;
  formatting_rules: string;
  reading_level: string;
  response_length: string;
  accessibility: string;
  language: string;
  enforce_language: boolean;
  voice_card: string;
  voice_source: string;
  office_style?: string;
}

interface ProfilePayload {
  profile: Profile;
  preview: string;
  preview_chars: number;
  preview_limit: number;
}

interface PresetOption {
  key: string;
  label: string;
}

interface ProfileOptions {
  tone: PresetOption[];
  writing_style: PresetOption[];
  formatting: PresetOption[];
  reading_level: PresetOption[];
  response_length: PresetOption[];
  accessibility: PresetOption[];
  language: { code: string; label: string }[];
}

const EMPTY: Profile = {
  enabled: true,
  about: "",
  tone: "",
  writing_style: "",
  formatting: "",
  formatting_rules: "",
  reading_level: "",
  response_length: "",
  accessibility: "",
  language: "",
  enforce_language: true,
  voice_card: "",
  voice_source: "",
  office_style: "",
};

function Toggle({
  checked,
  onChange,
  label,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label?: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
      className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors ${
        checked ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
      }`}
    >
      <span
        className={`absolute top-1/2 h-4 w-4 -translate-y-1/2 rounded-full transition-all ${
          checked ? "left-[1.6rem] bg-accent shadow-glow-sm" : "left-1 bg-zinc-400"
        }`}
      />
    </button>
  );
}

/** A labelled select over one preset vocabulary. "" is always "No preference". */
function PresetSelect({
  label,
  hint,
  value,
  options,
  onChange,
}: {
  label: string;
  hint?: string;
  value: string;
  options: PresetOption[];
  onChange: (v: string) => void;
}) {
  // A saved FREE-TEXT value (the store accepts any string) must stay visible
  // and selected instead of silently reverting to "No preference".
  const custom = value && !options.some((o) => o.key === value) ? value : "";
  return (
    <label className="block">
      <span className="text-[12.5px] font-medium text-zinc-300">{label}</span>
      {hint && <span className="mt-0.5 block text-[11.5px] text-zinc-500">{hint}</span>}
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="field mt-1.5 py-1.5 text-[13px]"
      >
        <option value="">No preference</option>
        {options.map((o) => (
          <option key={o.key} value={o.key}>
            {o.label}
          </option>
        ))}
        {custom && <option value={custom}>{custom} (yours)</option>}
      </select>
    </label>
  );
}

function TextArea({
  label,
  hint,
  value,
  rows = 4,
  placeholder,
  onChange,
}: {
  label: string;
  hint?: string;
  value: string;
  rows?: number;
  placeholder?: string;
  onChange: (v: string) => void;
}) {
  return (
    <label className="block">
      <span className="text-[12.5px] font-medium text-zinc-300">{label}</span>
      {hint && <span className="mt-0.5 block text-[11.5px] text-zinc-500">{hint}</span>}
      <textarea
        value={value}
        rows={rows}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        className="field mt-1.5 resize-y text-[13px] leading-relaxed"
      />
    </label>
  );
}

export default function YouPage() {
  const loaded = useApi<ProfilePayload>("/profile");
  const options = useApi<ProfileOptions>("/profile/options");

  const [draft, setDraft] = useState<Profile>(EMPTY);
  const [preview, setPreview] = useState<ProfilePayload | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const draftRef = useRef<Profile>(EMPTY);
  draftRef.current = draft;
  const previewRef = useRef<ProfilePayload | null>(null);
  previewRef.current = preview;
  const savingRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  // v1.316.0: how many kept preferences and lessons Jarvis holds about the
  // user. They live in Memory, not in the profile, so the preview below never
  // showed them — the line under it says they exist and links there. The
  // count is `lessons.total - lessons.reflections`: the daemon's
  // counts_by_source over CONFIRMED user-scope rows, minus task reflections —
  // the same pool apply_to_prompt draws from (_PROMPT_EXCLUDED_SOURCES).
  // NOT `preferences.length`: overview.py caps that list at MAX_PREFERENCES
  // (12), so 30 kept lessons would read "12". And not "you told Jarvis":
  // the pool includes feedback and distilled rows the user never typed.
  // null = unknown (an older daemon, a failed read, a non-number): the line
  // is simply not shown, never guessed.
  const daemonEpoch = useDaemonEpoch();
  const [prefCount, setPrefCount] = useState<number | null>(null);

  useEffect(() => {
    let live = true;
    void (async () => {
      try {
        const o = await get<{ lessons?: { total?: unknown; reflections?: unknown } }>(
          "/memory/overview",
        );
        const total = o?.lessons?.total;
        const reflections = o?.lessons?.reflections ?? 0;
        if (live && typeof total === "number" && typeof reflections === "number") {
          const n = total - reflections;
          if (Number.isFinite(n) && n > 0) setPrefCount(n);
        }
      } catch {
        /* quiet: no line rather than a wrong one */
      }
    })();
    return () => {
      live = false;
    };
  }, [daemonEpoch]);

  useEffect(() => {
    if (loaded.data) {
      const normalized: Profile = { ...EMPTY, ...loaded.data.profile, office_style: loaded.data.profile.office_style ?? "" };
      const prev = previewRef.current;
      const hasUnsaved =
        prev !== null &&
        (Object.keys(EMPTY) as (keyof Profile)[]).some(
          (k) => (draftRef.current[k] ?? "") !== (prev.profile[k] ?? ""),
        );
      if (!hasUnsaved) {
        setDraft(normalized);
      }
      setPreview({ ...loaded.data, profile: normalized });
    }
  }, [loaded.data]);

  const dirty = useMemo(() => {
    if (!preview) return false;
    return (Object.keys(EMPTY) as (keyof Profile)[]).some(
      (k) => (draft[k] ?? "") !== (preview.profile[k] ?? ""),
    );
  }, [draft, preview]);

  function set<K extends keyof Profile>(key: K, value: Profile[K]) {
    setDraft((d) => ({ ...d, [key]: value }));
    setSaved(false);
  }

  /** Put the saved profile back — the header's Discard and the bar's. */
  function discard() {
    if (preview) setDraft(preview.profile);
  }

  async function save() {
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    setError(null);
    try {
      const res = await put<ProfilePayload>("/profile", { values: draftRef.current });
      if (!mountedRef.current) return;
      const normalized: Profile = { ...EMPTY, ...res.profile, office_style: res.profile.office_style ?? "" };
      setPreview({ ...res, profile: normalized });
      setDraft(normalized);
      setSaved(true);
    } catch (e) {
      if (mountedRef.current) setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      savingRef.current = false;
      if (mountedRef.current) setSaving(false);
    }
  }

  /** Accessibility modes go through their own endpoint: turning one on SEEDS
   *  the companion fields below (only the ones you left empty), which is why
   *  it saves immediately and refreshes the draft rather than staying local. */
  async function applyAccessibility(mode: string) {
    if (savingRef.current) return;
    savingRef.current = true;
    const prevServer = previewRef.current?.profile ?? EMPTY;
    setSaving(true);
    setError(null);
    try {
      const res = await post<ProfilePayload>("/profile/accessibility", { mode });
      if (!mountedRef.current) return;
      const normalized: Profile = { ...EMPTY, ...res.profile, office_style: res.profile.office_style ?? "" };
      const merged: Profile = { ...normalized };
      const currentDraft = draftRef.current;
      for (const k of Object.keys(EMPTY) as (keyof Profile)[]) {
        if (k === "accessibility") continue;
        if ((currentDraft[k] ?? "") !== (prevServer[k] ?? "")) {
          (merged as unknown as Record<string, unknown>)[k] = currentDraft[k];
        }
      }
      setPreview({ ...res, profile: normalized });
      setDraft(merged);
      setSaved(true);
    } catch (e) {
      if (mountedRef.current) setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      savingRef.current = false;
      if (mountedRef.current) setSaving(false);
    }
  }

  const opts = options.data;
  const overBudget = (preview?.preview_chars ?? 0) > (preview?.preview_limit ?? 1);

  /* THE PROFILE IS EITHER KNOWN OR IT IS NOT — there is no third face.
   *
   * `useApi` CAPTURES a failed GET (it never throws), and this page used to
   * read only `loaded.data`: a failed load left `preview` null, the spinner
   * gone, and the EMPTY form on screen over whatever is really saved. Worse,
   * `dirty` opens with `if (!preview) return false`, so Save stayed disabled
   * no matter what was typed — a fully interactive form whose only action was
   * dead, and everything typed lost on navigation. (The layout's DaemonBanner
   * and the global 5xx banner only partly signal this: both are transient, a
   * status-0 network error fires neither, and neither explains the dead Save.)
   *
   * So: when the profile is not known, the form does not render at all, and
   * the failure is stated here with a way to retry. */
  const known = preview !== null;
  const loadError = loaded.error;
  const offline = loadError?.status === 0;

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="You"
          subtitle="How Iron Jarvis writes to you — applied to every model it uses, local or cloud, in chat and in agent runs."
          actions={
            !known ? undefined : (
            <div className="flex items-center gap-2">
              {dirty && (
                <button
                  type="button"
                  onClick={discard}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm font-medium text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-100"
                >
                  <RotateCcw size={14} /> Discard
                </button>
              )}
              <button
                type="button"
                onClick={() => void save()}
                disabled={saving || !dirty}
                className="inline-flex items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.08] px-3 py-1.5 text-sm font-medium text-accent-soft transition-colors hover:bg-accent/[0.15] disabled:opacity-40"
              >
                <Save size={14} /> {saving ? "Saving…" : "Save"}
              </button>
            </div>
            )
          }
        />
      </Reveal>

      {loaded.loading && !known && <Spinner label="Loading your profile…" />}
      {loadError && !known && (
        <Reveal>
          <div className="space-y-3">
            {offline ? (
              <OfflineHint detail="your profile could not be loaded, so nothing here can be edited yet." />
            ) : (
              <ErrorNote>
                Could not load your profile — {loadError.message}. Nothing here is editable
                until it loads, so what is already saved is not overwritten by a blank form.
              </ErrorNote>
            )}
            <button
              type="button"
              onClick={() => {
                loaded.reload();
                options.reload();
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm font-medium text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-100"
            >
              <RotateCcw size={14} /> Try again
            </button>
          </div>
        </Reveal>
      )}
      {known && options.error && !options.data && (
        <ErrorNote>
          <span className="flex flex-wrap items-center gap-2">
            <span>Could not load profile options: {options.error.message}.</span>
            <button
              type="button"
              onClick={() => {
                loaded.reload();
                options.reload();
              }}
              className="underline underline-offset-2 hover:text-zinc-100"
            >
              Try again
            </button>
          </span>
        </ErrorNote>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
      {saved && !dirty && <SuccessNote>Saved — it applies from your next message.</SuccessNote>}

      {known && (
      <>
      <Reveal>
        <Card
          title="Use my profile"
          icon={<UserRound size={15} />}
          right={
            <Toggle
              checked={draft.enabled}
              onChange={(v) => set("enabled", v)}
              label="Use my profile"
            />
          }
        >
          <p className="text-[12.5px] leading-relaxed text-zinc-500">
            Off sends nothing at all — the models answer exactly as they did before you
            filled this in. Nothing here is deleted while it is off.
          </p>
        </Card>
      </Reveal>

      <Reveal>
        <Card title="About you" icon={<UserRound size={15} />}>
          <TextArea
            label="Who you are and what you work on"
            hint="Written into every prompt, so keep it to what changes an answer: your role, your field, what you are usually doing."
            rows={5}
            placeholder="I run a small CPA firm. Most questions are tax, bookkeeping, or the software I build for the practice."
            value={draft.about}
            onChange={(v) => set("about", v)}
          />
        </Card>
      </Reveal>

      <Reveal>
        <Card title="How you want answers" icon={<MessageSquareQuote size={15} />}>
          <div className="grid gap-4 sm:grid-cols-2">
            <PresetSelect
              label="Length"
              value={draft.response_length}
              options={opts?.response_length ?? []}
              onChange={(v) => set("response_length", v)}
            />
            <PresetSelect
              label="Reading level"
              value={draft.reading_level}
              options={opts?.reading_level ?? []}
              onChange={(v) => set("reading_level", v)}
            />
            <PresetSelect
              label="Formatting"
              value={draft.formatting}
              options={opts?.formatting ?? []}
              onChange={(v) => set("formatting", v)}
            />
            <PresetSelect
              label="Tone"
              hint="Not on the list? Type your own below — it is used word for word."
              value={draft.tone}
              options={opts?.tone ?? []}
              onChange={(v) => set("tone", v)}
            />
            <PresetSelect
              label="Writing style"
              value={draft.writing_style}
              options={opts?.writing_style ?? []}
              onChange={(v) => set("writing_style", v)}
            />
          </div>
          <div className="mt-4">
            <TextArea
              label="Your own rules"
              hint="One per line. Each becomes an instruction, exactly as written."
              rows={3}
              placeholder={"No emoji.\nPut the answer first, then the reasoning."}
              value={draft.formatting_rules}
              onChange={(v) => set("formatting_rules", v)}
            />
          </div>
          <div className="mt-4">
            <TextArea
              label="Office & deliverable style"
              hint="Optional. How you prefer spreadsheets, documents, and slide decks formatted (blank adds nothing)."
              rows={3}
              placeholder="Executive summary first, currency as $#,##0, blue inputs and black formulas."
              value={draft.office_style ?? ""}
              onChange={(v) => set("office_style", v)}
            />
          </div>
        </Card>
      </Reveal>

      <Reveal>
        <Card title="Accessibility" icon={<Accessibility size={15} />}>
          <p className="mb-3 text-[12.5px] leading-relaxed text-zinc-500">
            Turning a mode on also fills in the settings above that you left empty — so you
            can start from the mode and then change anything you want. Your existing choices
            are never overwritten.
          </p>
          <div className="flex flex-wrap gap-2">
            {[{ key: "", label: "Off" }, ...(opts?.accessibility ?? [])].map((m) => (
              <button
                key={m.key || "off"}
                type="button"
                disabled={saving}
                onClick={() => void applyAccessibility(m.key)}
                className={`rounded-lg border px-3 py-1.5 text-[12.5px] font-medium transition-colors disabled:opacity-50 ${
                  draft.accessibility === m.key
                    ? "border-accent/40 bg-accent/[0.10] text-accent-soft"
                    : "border-white/10 text-zinc-400 hover:border-white/20 hover:text-zinc-100"
                }`}
              >
                {m.label}
              </button>
            ))}
          </div>
        </Card>
      </Reveal>

      <Reveal>
        <Card title="Language" icon={<Languages size={15} />}>
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="block">
              <span className="text-[12.5px] font-medium text-zinc-300">Answer in</span>
              <select
                value={draft.language}
                onChange={(e) => set("language", e.target.value)}
                className="field mt-1.5 py-1.5 text-[13px]"
              >
                <option value="">Whatever I write in</option>
                {(opts?.language ?? []).map((l) => (
                  <option key={l.code} value={l.code}>
                    {l.label}
                  </option>
                ))}
              </select>
            </label>
            <div className="flex items-start gap-3 pt-1">
              <Toggle
                checked={draft.enforce_language}
                onChange={(v) => set("enforce_language", v)}
                label="Check and fix the reply"
              />
              <div>
                <div className="text-[12.5px] font-medium text-zinc-300">
                  Check and fix the reply
                </div>
                <p className="mt-0.5 text-[11.5px] leading-relaxed text-zinc-500">
                  When a reply comes back in another writing system, ask that model once to
                  rewrite it. If it still won&apos;t, you get the original with a note —
                  never a silent second guess. Off leaves it as an instruction only.
                </p>
              </div>
            </div>
          </div>
        </Card>
      </Reveal>

      <Reveal>
        <Card title="Your voice" icon={<MessageSquareQuote size={15} />}>
          <TextArea
            label="How you write"
            hint="Describe your own rhythm and vocabulary and Iron Jarvis will match it — without ever answering less of your question because of it."
            rows={4}
            placeholder="Short sentences. Plain words. No throat-clearing before the point."
            value={draft.voice_card}
            onChange={(v) => set("voice_card", v)}
          />
          {draft.voice_source && (
            <p className="mt-2 text-[11.5px] text-zinc-500">From: {draft.voice_source}</p>
          )}
          <p className="mt-2 text-[11.5px] text-zinc-500">
            Rather not describe it yourself?{" "}
            <Link href="/train" className="text-accent-soft hover:underline">
              Paste a few things you wrote
            </Link>{" "}
            and Iron Jarvis will work it out — you edit the result before it is saved.
          </p>
        </Card>
      </Reveal>

      <Reveal>
        <Card title="What the model sees" icon={<Eye size={15} />}>
          <SectionLabel>
            {preview?.preview_chars ?? 0} of {preview?.preview_limit ?? 0} characters
            {overBudget && " — trimmed to fit"}
          </SectionLabel>
          {preview?.preview ? (
            <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap rounded-lg border border-white/[0.06] bg-ink-850/60 p-3 text-[12px] leading-relaxed text-zinc-400">
              {preview.preview}
            </pre>
          ) : (
            <p className="mt-2 text-[12.5px] text-zinc-500">
              Nothing yet — an empty profile adds nothing to the prompt, so answers are
              exactly what the model would give on its own.
            </p>
          )}
          {dirty && (
            <p className="mt-2 text-[11.5px] text-amber-400/80">
              Unsaved changes — this preview updates when you save.
            </p>
          )}
          {prefCount !== null && prefCount > 0 && (
            <p className="mt-2 text-xs leading-relaxed text-zinc-500">
              Plus {prefCount} {prefCount === 1 ? "preference or lesson" : "preferences and lessons"}{" "}
              Jarvis keeps about you — not part of this preview; the strongest are added to
              each conversation.{" "}
              <Link href="/memory" className="text-accent-soft hover:underline">
                See them in Memory
              </Link>
            </p>
          )}
        </Card>
      </Reveal>

      {/* v1.316.0: Save in reach. The page is ~1800px tall and Save/Discard
          lived only in the header, so an edit near the bottom left the only
          way to keep it off-screen. While anything is unsaved this bar sticks
          to the bottom of the view with the SAME save() and discard() the
          header uses (the header keeps its buttons). No beforeunload guard:
          inside the desktop app it can silently block closing the window. */}
      {dirty && (
        <div
          data-testid="you-unsaved-bar"
          role="region"
          aria-label="Unsaved changes"
          className="sticky bottom-4 z-20 flex flex-wrap items-center gap-3 rounded-xl border border-accent/30 bg-ink-850/95 px-4 py-3 shadow-card-hover backdrop-blur-xl"
        >
          <span className="min-w-0 flex-1 text-[13px] text-zinc-200">You have unsaved changes</span>
          <Button variant="secondary" size="md" onClick={discard} disabled={saving}>
            <RotateCcw size={14} /> Discard
          </Button>
          <Button variant="soft" size="md" onClick={() => void save()} disabled={saving}>
            <Save size={14} /> {saving ? "Saving…" : "Save"}
          </Button>
        </div>
      )}
      </>
      )}
    </PageShell>
  );
}
