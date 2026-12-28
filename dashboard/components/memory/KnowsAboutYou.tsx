"use client";

// v1.279.0 — WHAT JARVIS KNOWS ABOUT YOU, at the top of the Memory page.
//
// The page opened on a search box over a store that is empty on most installs,
// so it never answered the one question a person opening it has: what do you
// actually remember about me? This card answers it from `/memory/overview`:
// the profile, the preferences Jarvis keeps (and reads into every
// conversation), how many notes and conversations it can search, and — when
// there is nothing yet — how to give it something, in one sentence typed in
// chat. Task reflections are counted but named for what they are: notes about
// past jobs, not knowledge about the user (they no longer reach the prompt).
//
// Silent on a daemon that cannot answer (an older daemon, a fetch failure):
// an empty card claiming "nothing known" would be a verdict nobody reached.
//
// v1.305.0: every preference has a status. With `GET /memory/preferences`
// the list becomes three sections — Kept, Suggested (a correction the user
// repeated, with their own words as evidence) and Never ask again — plus the
// opt-in look through Claude Code / Codex sessions (PreferenceSections). An
// older daemon (404) or any unreadable answer keeps exactly today's list.
//
// v1.306.0: a quiet "Share with Build" row at the foot (ProfileShareRow) —
// one switch per Claude Code / Codex found on this PC, OFF by default, that
// keeps the profile + kept preferences in that CLI's own instructions file.
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { BrainCircuit, UserRound } from "lucide-react";
import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { Card } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { decodePreferences, type PreferencesView } from "@/lib/preferences";
import { PreferenceSections } from "./PreferenceSections";
import { ProfileShareRow } from "./ProfileShareRow";

export interface MemoryOverview {
  profile: {
    filled: boolean;
    enabled: boolean;
    about_line: string;
    tone: string;
    writing_style: string;
  };
  preferences: { id: string; text: string; source: string; weight: number; created_at: string }[];
  lessons: { total: number; reflections: number; by_source: Record<string, number> };
  bases: { name: string; kind: string; notes: number | null }[];
  working: Record<string, number>;
  history: { docs: number; available: boolean };
  empty: boolean;
}

/** The word for a lesson's origin, as the user would say it. */
export function sourceWord(source: string): string {
  switch (source) {
    case "preference":
      return "you said so";
    case "feedback":
      return "from your feedback";
    case "distilled":
      return "learned over time";
    case "user":
      return "you wrote it";
    default:
      return source || "lesson";
  }
}

/** One line of counts, only the parts that are non-zero. */
export function countsLine(o: MemoryOverview): string {
  const parts: string[] = [];
  const notes = o.bases.reduce((n, b) => n + (b.notes ?? 0), 0);
  const uncounted = o.bases.filter((b) => b.notes === null).length;
  if (notes > 0) parts.push(`${notes} note${notes === 1 ? "" : "s"}`);
  if (uncounted > 0) parts.push(`${uncounted} remote base${uncounted === 1 ? "" : "s"}`);
  const working = Object.values(o.working).reduce((n, v) => n + v, 0);
  if (working > 0) parts.push(`${working} working ${working === 1 ? "memory" : "memories"}`);
  if (o.history.available && o.history.docs > 0) {
    parts.push(`${o.history.docs} past conversation${o.history.docs === 1 ? "" : "s"} searchable`);
  }
  if (o.lessons.reflections > 0) {
    parts.push(
      `${o.lessons.reflections} task reflection${o.lessons.reflections === 1 ? "" : "s"} (notes about past tasks — not read into conversations)`,
    );
  }
  return parts.join(" · ");
}

export function KnowsAboutYou({ onSettled }: { onSettled?: () => void } = {}) {
  const [overview, setOverview] = useState<MemoryOverview | null>(null);
  // v1.316.0: tell the page when this card has stopped growing (every read
  // answered, or failed quietly) — a Memory deep link re-lands its scroll
  // then, because the card sits ABOVE the section the link names. Three
  // reads: the overview, the preference sections, and the Share row (which
  // only mounts once there is an overview).
  const [overviewDone, setOverviewDone] = useState(false);
  const [prefsDone, setPrefsDone] = useState(false);
  const [shareDone, setShareDone] = useState(false);
  const [loadError, setLoadError] = useState<{ status: number; message: string } | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);
  const failedRef = useRef(false);
  const overviewRef = useRef<MemoryOverview | null>(null);
  overviewRef.current = overview;
  const onShareSettled = useCallback(() => setShareDone(true), []);
  const told = useRef(false);
  // null = the daemon has no status-aware list (older daemon, failed read):
  // the card keeps the v1.279.0 list from the overview.
  const [prefs, setPrefs] = useState<PreferencesView | null>(null);

  const loadPrefs = useCallback(async (live: () => boolean = () => true) => {
    try {
      const view = decodePreferences(await get<unknown>("/memory/preferences"));
      if (live() && view) setPrefs(view);
    } catch {
      /* 404 on an older daemon, or a failed read: keep today's list */
    }
  }, []);

  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (failedRef.current && !overviewRef.current) setRetryNonce((n) => n + 1);
  }, [epoch]);

  useEffect(() => {
    let live = true;
    setLoadError(null);
    void (async () => {
      try {
        const data = await get<MemoryOverview>("/memory/overview");
        if (live && data && typeof data === "object" && Array.isArray(data.preferences)) {
          failedRef.current = false;
          setOverview(data);
        }
      } catch (err) {
        if (!live) return;
        failedRef.current = true;
        const status =
          err && typeof err === "object" && "status" in err && typeof (err as { status?: unknown }).status === "number"
            ? (err as { status: number }).status
            : null;
        if (status !== null && status !== 404 && status !== 405 && status !== 0) {
          setLoadError({ status, message: err instanceof Error ? err.message : String(err) });
        }
      } finally {
        if (live) setOverviewDone(true);
      }
    })();
    void loadPrefs(() => live).finally(() => {
      if (live) setPrefsDone(true);
    });
    return () => {
      live = false;
    };
  }, [loadPrefs, retryNonce]);

  // The bell's scan row links to #prefs-suggested; the section arrives after
  // the fetch, so the browser's own jump found nothing — do it once it exists.
  useEffect(() => {
    if (!prefs || prefs.suggested.length === 0) return;
    try {
      if (window.location.hash !== "#prefs-suggested") return;
      document.getElementById("prefs-suggested")?.scrollIntoView?.({ block: "center" });
    } catch {
      /* no window (SSR) — nothing to scroll */
    }
  }, [prefs]);

  useEffect(() => {
    if (told.current || !overviewDone || !prefsDone) return;
    // No overview = no card and no Share row to wait for.
    if (overview && !shareDone) return;
    told.current = true;
    onSettled?.();
  }, [overviewDone, prefsDone, shareDone, overview, onSettled]);

  if (!overview) {
    if (!loadError) return null;
    return (
      <Card title="What Jarvis knows about you" icon={<BrainCircuit size={14} />}>
        <LoadFailedLine
          thing="What Jarvis knows about you"
          error={loadError}
          onRetry={() => setRetryNonce((n) => n + 1)}
        />
      </Card>
    );
  }

  const { profile, preferences } = overview;
  const counts = countsLine(overview);

  return (
    <Card title="What Jarvis knows about you" icon={<BrainCircuit size={14} />}>
      <div data-testid="knows-about-you" className="space-y-3">
        {/* The profile: the one paragraph that governs HOW every answer is written. */}
        {/* v1.316.0: no flex-wrap, and the text takes the room — on a phone
            the icon used to sit alone on its own line with the sentence
            wrapped underneath. The profile line is the headline fact. */}
        <div className="flex items-start gap-2 text-[12.5px]">
          <UserRound size={14} className="mt-[3px] shrink-0 text-zinc-500" />
          {profile.filled ? (
            <p className="min-w-0 flex-1 text-zinc-300">
              <span className="text-[13px] text-zinc-100">{profile.about_line || "Your profile is set."}</span>
              {(profile.tone || profile.writing_style) && (
                <span className="text-zinc-500">
                  {" "}
                  · {[profile.tone, profile.writing_style].filter(Boolean).join(", ")}
                </span>
              )}
              {!profile.enabled && <span className="text-amber-300"> · profile is switched off</span>}
              <Link href="/you" className="ml-2 text-accent-soft hover:underline">
                Edit
              </Link>
            </p>
          ) : (
            <p className="min-w-0 flex-1 text-zinc-400">
              No profile yet.{" "}
              <Link href="/you" className="text-accent-soft hover:underline">
                Tell Jarvis who you are and how you like answers
              </Link>
              .
            </p>
          )}
        </div>

        {/* The preferences: read into every conversation, forgettable one by one. */}
        {prefs ? (
          <PreferenceSections
            view={prefs}
            apply={(fn) => setPrefs((v) => (v ? fn(v) : v))}
            onChanged={() => void loadPrefs()}
          />
        ) : preferences.length > 0 ? (
          <ul data-testid="knows-preferences" className="space-y-1">
            {preferences.map((p) => (
              <li key={p.id} className="flex items-start gap-2 text-[12.5px] text-zinc-300">
                <span className="mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full bg-accent/70" />
                <span className="min-w-0">
                  {p.text}
                  <span className="ml-1.5 text-[10.5px] uppercase tracking-wide text-zinc-600">
                    {sourceWord(p.source)}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p data-testid="knows-onramp" className="text-[12.5px] leading-relaxed text-zinc-400">
            Jarvis has not learned a preference yet. Say it in chat the way you would to a
            colleague — <span className="text-zinc-300">&ldquo;From now on, keep answers short&rdquo;</span>,{" "}
            <span className="text-zinc-300">&ldquo;Always give me numbered steps&rdquo;</span> — and it is kept
            here and used in every conversation. Forget any of them from the What I&apos;ve learned tab.
          </p>
        )}

        {counts && <p className="text-[11.5px] text-zinc-500">{counts}</p>}

        {/* v1.306.0: the profile follows the user into Build panes — opt-in. */}
        <ProfileShareRow onSettled={onShareSettled} />
      </div>
    </Card>
  );
}
