"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  Boxes,
  Bot,
  ArrowRight,
  CheckCircle2,
  Eye,
  Smartphone,
  MessageCircle,
  MessageSquare,
  GraduationCap,
  LifeBuoy,
  KeyRound,
  ShieldCheck,
  BookOpen,
  Keyboard,
  X,
  type LucideIcon,
} from "lucide-react";
import { ApiError, get } from "@/lib/api";
import { couldntLoad, failureDetail } from "@/lib/loadFailed";
import { OFFLINE_WORDS } from "@/lib/offlineWords";
import { STATUS_HREF } from "@/lib/loopWords";
import { useApi } from "@/lib/useApi";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { guideChatPath } from "@/lib/mission";
import { BUILD_BLURB, CODING_SESSION, CODING_VIEW_NAME } from "@/lib/buildWords";
import { HELP_GUIDE_EVENT, announceHelpLink, headingSlug, readGuideLink, sectionMatches, textOf } from "@/lib/helpLinks";
import { FEATURE_ROWS } from "@/lib/featureRows";
import { HELP_PLACES, HELP_PROJECTS, HELP_SETTINGS } from "@/lib/helpPlaces";
import { CODE_VIEW_HREF } from "@/lib/chatSurface";
import { RELOCATED, relocatedHref } from "@/lib/relocated";
import { SURFACES, surfaceFor } from "@/lib/surfaces";
import { Card, ErrorNote, LoaderInline, SkeletonRows } from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { GlobalHotkeys } from "@/components/help/GlobalHotkeys";
import { MarkdownMedia, mediaUrlTransform } from "@/components/Markdown";
import { safeExternalUrl } from "@/lib/safeExternalUrl";

interface Subsystem {
  href: string;
  title: string;
  icon: LucideIcon;
  desc: string;
}

/** The question the "Something not working?" card types into a new chat. */
const HEALTH_QUESTION = "Something is broken. Can you check what's wrong?";

function canonicalHref(href: string): string {
  const to = RELOCATED[href];
  return to ? relocatedHref(to.base, {}, to.extra) : href;
}

function surfaceCard(href: string, opts?: { desc?: string }): Subsystem | null {
  const s = surfaceFor(href);
  if (!s) return null;
  return {
    href: canonicalHref(s.href),
    title: s.label,
    icon: s.icon,
    desc: opts?.desc ?? s.blurb,
  };
}

const HERO_HREFS = new Set(["/chat", "/projects", "/terminals", "/creative"]);

// Meta routes, composer feature rows (already shown in "Ways of working you
// might miss"), and sub-views folded into another page are excluded so Help's
// subsystem grid stays focused while still deriving directly from SURFACES.
const HELP_EXCLUDED_HREFS = new Set<string>([
  "/",
  "/everything",
  "/help",
  "/settings",
  CODE_VIEW_HREF,
  "/templates",
  "/autonomy",
  "/sentinels",
  "/webhooks",
  "/artifacts",
  "/train",
  "/kanban",
  "/activity",
  "/usage",
  "/updates",
  "/marketplace",
  "/secrets",
  "/tools",
  ...HERO_HREFS,
  ...FEATURE_ROWS.map((f) => f.href),
]);

// Derived from the single surface manifest (lib/surfaces.ts + lib/relocated.ts)
// so Help stays in lock-step with canonical routes, labels and blurbs. The four
// hero surfaces lead (pinned by help-v1198.test.tsx).
const SUBSYSTEMS: Subsystem[] = [
  ...[
    surfaceCard("/chat", {
      desc: "One surface for everything — ask, attach files, type / for skills; big tasks escalate themselves.",
    }),
    surfaceCard("/projects", {
      desc: "A home for each piece of work: a brief, instructions, a real folder and saved knowledge that every chat and task inside it starts from.",
    }),
    surfaceCard("/terminals", {
      desc: BUILD_BLURB,
    }),
    surfaceCard("/creative", {
      desc: "Generate images, video, music and speech; browse it all in a library.",
    }),
    ...SURFACES.filter((s) => !HELP_EXCLUDED_HREFS.has(s.href)).map((s) => surfaceCard(s.href)),
  ].filter((x): x is Subsystem => x !== null),
  {
    // v1.353.0 (G66): self-care was never mentioned anywhere a new user looks.
    // Since v1.344.0 chat can read Jarvis's own health (app_health,
    // pack_status, run_doctor) and offer a restart/rescan you approve; this
    // opens a chat with the question typed, never sent. The sentence is one
    // the failure vocabulary ARMS (tests/test_help_selfcare_v13530.py drives
    // select_auto_tools on the exact words read from this file).
    href: `/chat?ask=${encodeURIComponent(HEALTH_QUESTION)}`,
    title: "Something not working?",
    icon: LifeBuoy,
    desc: "Ask Jarvis what's wrong. It checks its own health, add-ons and recent errors, and any fix it offers waits for your OK.",
  },
];

/** Inline monospace snippet, matching the daemon-offline hint styling. */
function Code({ children }: { children: ReactNode }) {
  return (
    <code className="rounded bg-ink-900/80 px-1.5 py-0.5 font-mono text-[11px] text-accent-soft/90">
      {children}
    </code>
  );
}

/** A keycap-style token for names you type or click. */
function Kbd({ children }: { children: ReactNode }) {
  return (
    <kbd className="rounded border border-white/10 bg-white/[0.04] px-1.5 py-0.5 font-mono text-[11px] text-zinc-300">
      {children}
    </kbd>
  );
}

interface GlossaryTerm {
  term: string;
  def: ReactNode;
}

const GLOSSARY: GlossaryTerm[] = [
  {
    term: "Session",
    def: "One task you hand an agent — it plans, uses tools, and returns a result.",
  },
  {
    term: "Agent",
    def: "A specialized worker with its own focus, like Builder, Planner, or Reviewer.",
  },
  {
    term: "Workflow",
    def: "A saved, repeatable series of steps that runs start to finish as one piece of work.",
  },
  {
    term: "Skill",
    def: "A reusable instruction set an agent can pull in when a task needs it.",
  },
  {
    term: "Long-term memory",
    def: "Durable notes it can search and add to — a local folder, Notion, or a remote SSH folder.",
  },
  {
    term: "Watchers",
    def: "Background watchers that suggest tasks based on what they notice. Off by default.",
  },
  {
    term: "Autonomy",
    def: "Lets Iron Jarvis act on its own within limits you set. Off by default.",
  },
  {
    term: "Browser",
    def: "Your own Chrome or Edge, paired with Iron Jarvis through the browser add-on, so it can see your open tabs, read the page in front of you and, with your OK, click and type there.",
  },
  {
    term: "Connections",
    def: "Your model accounts — Claude, OpenAI, and others — used to run agents.",
  },
  {
    term: "Two-way destination",
    def: "A Notifications destination you can talk back to — messages you send it become real conversations with Iron Jarvis, shared with the desktop Chat page.",
  },
  {
    term: "Terminals",
    def: "Real shells on your machine that agents can run commands in.",
  },
  {
    // Harness gaps (fix 4): Build's second view had no Help entry at all.
    term: CODING_VIEW_NAME,
    // v1.406.0 (part 1): it is the chat page's Code switch now.
    def: `The chat page's other view (the Chat | Code switch at its top): tell Jarvis what to build or change in a folder, and it writes, runs and checks the code there — one conversation per ${CODING_SESSION}, which keeps working when you leave and can be rewound.`,
  },
];

interface LoopStep {
  icon: LucideIcon;
  title: string;
  desc: string;
}

// Chat-first (v1.198.0): the product thesis is ONE chat surface that escalates
// itself — the loop used to describe the advanced Sessions lane instead.
const LOOP: LoopStep[] = [
  {
    icon: MessageSquare,
    title: "Ask in Chat",
    desc: "Describe what you want in plain language — quick answers come straight back.",
  },
  {
    icon: Bot,
    title: "It escalates itself",
    desc: "Real multi-step work hands itself to a full agent — visibly, and with a reason.",
  },
  {
    icon: CheckCircle2,
    title: "Review & approve",
    desc: "Risky changes wait for your sign-off before anything lands.",
  },
];

/* ------------------------------------------------------------------ guides */

/** One entry of GET /helpdocs — the catalog of in-app guides. */
interface HelpDocMeta {
  slug: string;
  title: string;
  description: string;
}

/** GET /helpdocs/{slug} — one guide's full markdown. */
interface HelpDocBody {
  slug: string;
  title: string;
  markdown: string;
}

// Dark-theme element overrides for the guide viewer (the app has no typography
// plugin — same hand-rolled "prose-invert" approach as the Chat page, sized a
// notch roomier because a handbook is read top to bottom, not in bubbles).
// v1.436.0 (Wave 5, B3): every heading carries its slug (lib/helpLinks
// headingSlug) so a `/help?guide=…&section=…` door from chat can bring it into
// view. A data attribute, not an id: the Handbook repeats headings ("Also in
// …"), and duplicate ids would be invalid.
const GUIDE_MD: Components = {
  h1: ({ children }) => (
    <h1 data-heading={headingSlug(textOf(children))} className="mb-2 mt-5 text-lg font-semibold text-zinc-100 first:mt-0">
      {children}
    </h1>
  ),
  h2: ({ children }) => (
    <h2 data-heading={headingSlug(textOf(children))} className="mb-1.5 mt-4 text-base font-semibold text-zinc-100 first:mt-0">
      {children}
    </h2>
  ),
  h3: ({ children }) => (
    <h3 data-heading={headingSlug(textOf(children))} className="mb-1 mt-3 text-sm font-semibold text-zinc-100 first:mt-0">
      {children}
    </h3>
  ),
  h4: ({ children }) => (
    <h4 data-heading={headingSlug(textOf(children))} className="mb-1 mt-2.5 text-[13px] font-semibold text-zinc-200 first:mt-0">
      {children}
    </h4>
  ),
  p: ({ children }) => (
    <p className="my-1.5 leading-relaxed first:mt-0 last:mb-0">{children}</p>
  ),
  ul: ({ children }) => <ul className="my-1.5 list-disc space-y-1 pl-5">{children}</ul>,
  ol: ({ children }) => <ol className="my-1.5 list-decimal space-y-1 pl-5">{children}</ol>,
  li: ({ children }) => <li className="leading-relaxed [&>p]:my-0">{children}</li>,
  table: ({ children }) => (
    <div className="my-2 overflow-x-auto">
      <table className="w-full border-collapse text-[13px]">{children}</table>
    </div>
  ),
  th: ({ children }) => (
    <th className="border border-white/10 bg-white/[0.05] px-2.5 py-1.5 text-left font-medium text-zinc-100">
      {children}
    </th>
  ),
  td: ({ children }) => (
    <td className="border border-white/10 px-2.5 py-1.5 align-top text-zinc-300">
      {children}
    </td>
  ),
  img: MarkdownMedia,
  a: ({ children, href }) => {
    if (typeof href !== "string" || /[\u0000-\u001f\u007f]/.test(href)) {
      return <>{children}</>;
    }
    const raw = href.trim();
    if (!raw) return <>{children}</>;
    if (
      raw.startsWith("#") ||
      (/^\/(?![/\\])/.test(raw) && !raw.includes("\\") && !/%5c/i.test(raw))
    ) {
      return (
        <a
          href={raw}
          className="text-accent-soft underline decoration-accent/40 underline-offset-2 transition-colors hover:decoration-accent"
        >
          {children}
        </a>
      );
    }
    const ext = safeExternalUrl(raw);
    const safeHref = /^mailto:[^\s]+$/i.test(raw) ? raw : ext === `${raw}/` ? raw : ext;
    if (!safeHref) return <>{children}</>;
    return (
      <a
        href={safeHref}
        target="_blank"
        rel="noopener noreferrer"
        className="text-accent-soft underline decoration-accent/40 underline-offset-2 transition-colors hover:decoration-accent"
      >
        {children}
      </a>
    );
  },
  blockquote: ({ children }) => (
    <blockquote className="my-2 border-l-2 border-accent/40 pl-3 text-zinc-400 [&>p]:my-0.5">
      {children}
    </blockquote>
  ),
  hr: () => <hr className="my-3 border-white/10" />,
  strong: ({ children }) => (
    <strong className="font-semibold text-zinc-100">{children}</strong>
  ),
  // The pre override resets the inline-code styling for fenced blocks so code
  // inside a block is mono-on-dark, not pill-highlighted per line.
  pre: ({ children }) => (
    <pre className="my-2 overflow-x-auto rounded-xl border border-white/[0.06] bg-black/40 p-3 font-mono text-[11.5px] leading-relaxed text-zinc-300 [&>code]:rounded-none [&>code]:bg-transparent [&>code]:p-0 [&>code]:text-inherit">
      {children}
    </pre>
  ),
  code: ({ children, className }) => (
    <code
      className={`rounded bg-white/[0.08] px-1.5 py-0.5 font-mono text-[0.85em] text-accent-soft ${className ?? ""}`}
    >
      {children}
    </code>
  ),
};

/**
 * The deep docs (Handbook, Recommended Settings, Local Models), served by the
 * daemon and read WITHOUT leaving the app — packaged users have no repo to
 * browse (v1.198.0). Clicking a card expands an in-page viewer below the list;
 * clicking the open card again (or the ✕) closes it. Deliberately local state,
 * not a ?doc= search param: useSearchParams forces a Suspense boundary and
 * risks the static build.
 *
 * v1.436.0 (Wave 5, B3): a chat door may open the page on one guide and one
 * of its sections (`/help?guide=handbook&section=…`, lib/helpLinks). The
 * address is read ONCE, from window.location, when the guides list arrives;
 * the guide opens as if its card were pressed, and the section's heading is
 * brought into view when the guide has drawn. After that it is ordinary local
 * state again.
 */
function GuidesCard() {
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const { data, error, loading, reload } = useApi<{ docs: HelpDocMeta[] }>("/helpdocs");
  const [openSlug, setOpenSlug] = useState<string | null>(null);
  const [doc, setDoc] = useState<HelpDocBody | null>(null);
  const [docLoading, setDocLoading] = useState(false);
  const [docError, setDocError] = useState<string | null>(null);
  // Monotonic sequence guards stale responses across switch, close, reopen (ABA), and unmount.
  const docSeqRef = useRef(0);
  const mountedRef = useRef(true);
  // The door's guide link, read once (undefined = not read yet, null = none
  // or already used) and the section still to bring into view.
  const link = useRef<{ guide: string; section: string } | null | undefined>(undefined);
  const pendingSection = useRef<string>("");
  const viewer = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      docSeqRef.current += 1;
    };
  }, []);

  const close = useCallback(() => {
    docSeqRef.current += 1;
    setOpenSlug(null);
    setDoc(null);
    setDocError(null);
    setDocLoading(false);
  }, []);

  const loadGuide = useCallback((slug: string) => {
    const seq = ++docSeqRef.current;
    setOpenSlug(slug);
    setDoc(null);
    setDocError(null);
    setDocLoading(true);
    get<HelpDocBody>(`/helpdocs/${encodeURIComponent(slug)}`)
      .then((d) => {
        if (!mountedRef.current || docSeqRef.current !== seq) return;
        setDoc(d);
        setDocLoading(false);
      })
      .catch((e: unknown) => {
        if (!mountedRef.current || docSeqRef.current !== seq) return;
        // The daemon 404s honestly when a doc is missing from the install —
        // show its message, never a blank panel.
        setDocError(e instanceof ApiError ? e.message : String(e));
        setDocLoading(false);
      });
  }, []);

  const openGuide = (slug: string) => {
    if (openSlug === slug) {
      close(); // second click on the open guide toggles it shut
      return;
    }
    loadGuide(slug);
  };

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (openSlug && docError && !doc) {
      loadGuide(openSlug);
    }
  }, [epoch, openSlug, docError, doc, loadGuide]);

  const docs = data?.docs ?? [];
  const openMeta = docs.find((d) => d.slug === openSlug);

  // v1.436.0: the door's guide opens once the list says the guide exists.
  useEffect(() => {
    if (link.current === undefined) {
      try {
        link.current = readGuideLink(window.location.search);
      } catch {
        link.current = null;
      }
    }
    const l = link.current;
    if (!l || docs.length === 0) return;
    link.current = null;
    if (!docs.some((d) => d.slug === l.guide)) return;
    pendingSection.current = l.section;
    openGuide(l.guide);
    // openGuide is a plain function of this render; the list is what matters.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docs]);

  // v1.455.0: a guide link pressed while Help is already open (its own
  // feature rows, Ctrl K) — lib/helpLinks announceHelpLink.
  const fromEvent = useRef<(l: { guide: string; section: string }) => void>(() => {});
  fromEvent.current = (l) => {
    if (!docs.some((d) => d.slug === l.guide)) return;
    pendingSection.current = l.section;
    if (openSlug === l.guide && doc) {
      const heading = Array.from(viewer.current?.querySelectorAll<HTMLElement>("[data-heading]") ?? []).find(
        (el) => sectionMatches(el.dataset.heading ?? "", l.section),
      );
      pendingSection.current = "";
      heading?.scrollIntoView?.({ block: "start" });
      return;
    }
    if (openSlug !== l.guide) openGuide(l.guide);
  };
  useEffect(() => {
    const on = (e: Event) => {
      const d = (e as CustomEvent<{ guide?: unknown; section?: unknown }>).detail;
      if (d && typeof d.guide === "string") fromEvent.current({ guide: d.guide, section: String(d.section ?? "") });
    };
    window.addEventListener(HELP_GUIDE_EVENT, on);
    return () => window.removeEventListener(HELP_GUIDE_EVENT, on);
  }, []);

  // …and its section comes into view when the guide has drawn.
  useEffect(() => {
    const section = pendingSection.current;
    if (!doc || !section || !viewer.current) return;
    pendingSection.current = "";
    const heading = Array.from(viewer.current.querySelectorAll<HTMLElement>("[data-heading]")).find((el) =>
      sectionMatches(el.dataset.heading ?? "", section),
    );
    heading?.scrollIntoView?.({ block: "start" });
  }, [doc]);

  return (
    <Card title="Guides" icon={<GraduationCap size={15} />}>
      <p className="text-[13px] leading-relaxed text-zinc-400">
        The deep documentation, readable right here — no repo or website needed.
      </p>

      {loading && (
        <div className="mt-4">
          <SkeletonRows rows={2} />
        </div>
      )}
      {!loading && error && (
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <div className="min-w-0 flex-1">
            <ErrorNote>
              {/* v1.354.0 (G59): the panels' one "couldn't load" sentence;
                  the code rides the hover title. */}
              <span title={failureDetail(error)}>{couldntLoad("The guides", error)}</span>
            </ErrorNote>
          </div>
          <button
            type="button"
            data-testid="help-guides-retry"
            onClick={reload}
            className="btn-ghost btn-sm shrink-0"
          >
            Retry
          </button>
        </div>
      )}
      {!loading && !error && docs.length === 0 && (
        <p className="mt-4 text-[13px] text-zinc-500">No guides shipped with this build.</p>
      )}

      {docs.length > 0 && (
        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          {docs.map((d) => {
            const isOpen = d.slug === openSlug;
            return (
              <button
                key={d.slug}
                type="button"
                onClick={() => openGuide(d.slug)}
                aria-expanded={isOpen}
                className={`group flex flex-col gap-2 rounded-2xl border px-4 py-4 text-left transition-all duration-300 ${
                  isOpen
                    ? "border-accent/30 bg-accent/[0.06]"
                    : "border-white/[0.05] bg-white/[0.02] hover:-translate-y-0.5 hover:border-white/10"
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="grid h-9 w-9 place-items-center rounded-xl border border-white/[0.08] bg-white/[0.03] text-accent-soft">
                    <BookOpen size={16} />
                  </span>
                  <ArrowRight
                    size={14}
                    className={`transition-transform ${
                      isOpen ? "rotate-90 text-accent-soft" : "text-zinc-600 group-hover:text-accent-soft"
                    }`}
                  />
                </div>
                <div>
                  <div className="text-sm font-semibold text-zinc-100">{d.title}</div>
                  <p className="mt-1 text-[12px] leading-relaxed text-zinc-500">
                    {d.description}
                  </p>
                </div>
              </button>
            );
          })}
        </div>
      )}

      {openSlug && (
        <div className="mt-4 overflow-hidden rounded-2xl border border-white/[0.06] bg-white/[0.02]">
          <div className="flex items-center justify-between gap-3 border-b hairline px-4 py-2.5">
            <div className="flex items-center gap-2 text-sm font-semibold text-zinc-100">
              <BookOpen size={14} className="text-zinc-500" aria-hidden="true" />
              {doc?.title ?? openMeta?.title ?? openSlug}
            </div>
            <button
              type="button"
              onClick={close}
              aria-label="Close guide"
              className="grid h-7 w-7 place-items-center rounded-lg border border-white/10 bg-white/[0.04] text-zinc-400 transition-colors hover:text-zinc-100"
            >
              <X size={14} />
            </button>
          </div>
          <div
            ref={viewer}
            data-testid="help-guide-viewer"
            className="max-h-[36rem] overflow-y-auto px-5 py-4 text-[13px] leading-relaxed text-zinc-300"
          >
            {docLoading ? (
              <LoaderInline label="Loading guide…" />
            ) : docError ? (
              <div className="flex flex-wrap items-center gap-2">
                <div className="min-w-0 flex-1">
                  <ErrorNote>{docError}</ErrorNote>
                </div>
                <button
                  type="button"
                  data-testid="help-guide-retry"
                  onClick={() => loadGuide(openSlug)}
                  className="btn-ghost btn-sm shrink-0"
                >
                  Retry
                </button>
              </div>
            ) : doc ? (
              <ReactMarkdown remarkPlugins={[remarkGfm]} urlTransform={mediaUrlTransform} components={GUIDE_MD}>
                {doc.markdown}
              </ReactMarkdown>
            ) : null}
          </div>
        </div>
      )}
    </Card>
  );
}

/* --------------------------------------------------------- troubleshooting */

/** Settings opened on System › Maintenance (readiness item 41 / ease item 73:
 *  the link opened the top of Settings). */
const MAINTENANCE_HREF = "/settings?section=system-maintenance";

// Copy kept exact with README "If something looks wrong" + install/data notes —
// these are the app's real remedies, not new ones invented for this card.
const TROUBLE: { symptom: string; fix: ReactNode }[] = [
  {
    // v1.354.0 (G30): the banner's own words (lib/offlineWords OFFLINE_WORDS),
    // never "Daemon offline" — a new user does not know there is a daemon.
    symptom: `“${OFFLINE_WORDS}” in the dashboard`,
    // Same words as HANDBOOK.md "Troubleshooting in one minute" and the README
    // (v1.232.0) — tests/test_handbook_current_v1232.py pins the three together.
    fix: (
      <>
        The desktop app supervises and restarts its background service automatically, and the
        banner needs two missed polls before it shows — give it a moment. Your chats and files
        are saved. If it stays: quit from the tray and relaunch. (The tray adds a{" "}
        <Kbd>Restart Iron Jarvis</Kbd> item only once its own automatic restarts have given
        up; when you see it, use it instead.) Then{" "}
        <Link href={MAINTENANCE_HREF} className="text-accent-soft hover:text-accent">
          Settings › System › Maintenance
        </Link>{" "}
        → <Kbd>Copy diagnostics</Kbd> / <Kbd>Open logs folder</Kbd> to see why.
      </>
    ),
  },
  {
    symptom: "“Port 8787 already in use” on launch",
    fix: "Another program (or a second Iron Jarvis) owns the port; close it and relaunch.",
  },
  {
    symptom: "Windows SmartScreen on install",
    fix: (
      <>
        The installer is signed by RealDealCPA.Ai LLC. Windows may still show &ldquo;Windows
        protected your PC&rdquo; on a new release. Check that the publisher reads RealDealCPA.Ai
        LLC, then click <Kbd>More info</Kbd> then <Kbd>Run anyway</Kbd>. This happens once per
        download, not every launch.
      </>
    ),
  },
  {
    symptom: "Where is my data?",
    fix: (
      <>
        In <Code>%APPDATA%\Iron Jarvis</Code> — config, the database, encrypted secrets,
        memory, and backups. It survives every update and reinstall; delete that folder for a
        full wipe.
      </>
    ),
  },
  {
    symptom: "Something else?",
    // Readiness 12A (0d.6): this pointed at "the System health card on the
    // Overview (switch on Advanced at the bottom of the nav)" — the calm UI
    // (v1.321.0) retired both the card and the Simple/Advanced switch. What
    // is set up and what is not working now lives on Everything › Status
    // (lib/loopWords STATUS_HREF, the sidebar's own status link), and Jarvis
    // reads its own health when asked (tools/selfcare, v1.344.0).
    fix: (
      <>
        <Link href={STATUS_HREF} className="text-accent-soft hover:text-accent">
          Everything › Status
        </Link>{" "}
        shows what&apos;s set up and what isn&apos;t working right now, in plain words. You can
        also ask Jarvis in chat &ldquo;what&apos;s wrong?&rdquo; and it checks its own health.
        Errors are always shown honestly, never papered over.
      </>
    ),
  },
];

/* ------------------------------------------------------------ the Guide */

/** GET /guide/status — what the built-in Guide can draw on for this install. */
interface GuideStatus {
  docs: { slug: string; title: string; sections: number }[];
  missing: { slug: string; file: string }[];
  doc_sections: number;
  live_sections: number;
}

/** Ask the Iron Jarvis Guide (v1.224.0): one box that opens a Talk with the
 *  built-in Guide AGENT (since v1.308.0 in chat, as an @guide mention), the question prefilled (never
 *  auto-sent — the consent rule: side effects wait for Enter in the
 *  composer). The Guide answers grounded in the app's docs + this install's
 *  live catalogs and can search your own things in the app; the line under
 *  the box says how much reference material this install carries, naming a
 *  missing doc rather than implying the Guide knows a chapter it lacks. */
function AskGuideCard() {
  const [q, setQ] = useState("");
  const linkRef = useRef<HTMLAnchorElement>(null);
  const status = useApi<GuideStatus>("/guide/status");
  const s = status.data;
  // v1.308.0: the round table is gone — the question goes to CHAT as an
  // @guide mention (prefilled, never auto-sent), where the Guide answers
  // with its docs lookup.
  const href = guideChatPath(q);
  // v1.316.0: the counts are bookkeeping, not help — the line says what the
  // Guide knows in words and the exact counts move to its title (hover).
  const statusDocs = Array.isArray(s?.docs) ? s.docs : null;
  const statusMissing = Array.isArray(s?.missing) ? s.missing : [];
  const docSections = typeof s?.doc_sections === "number" ? s.doc_sections : 0;
  const liveSections = typeof s?.live_sections === "number" ? s.live_sections : 0;
  const knows = statusDocs
    ? `${statusDocs.length} reference doc${statusDocs.length === 1 ? "" : "s"} (${docSections} sections) plus ${liveSections} live catalogs of this install`
    : null;
  return (
    <Card title="Ask the Guide" icon={<Bot size={15} />}>
      <p className="text-[13px] text-zinc-400">
        The Guide is a built-in agent — the expert on Iron Jarvis itself — and it
        answers in chat. Ask how anything here works, or where something of yours is (a
        project, a workflow, a schedule): it looks it up in the app’s own docs and in
        this install, and says when it doesn’t know.
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Enter") {
              e.preventDefault();
              linkRef.current?.click();
            }
          }}
          // v1.316.0: one example, so it is never cut mid-word on a phone.
          placeholder="e.g. How do updates install?"
          aria-label="Ask the Guide"
          // v1.316.0: below sm the box takes the whole row and the button
          // wraps under it — at 390px `flex-1` next to a shrink-0 button
          // squeezed it to ~165px and cut the placeholder mid-word. From sm up
          // the basis goes back to 0 (flex-1's own), NOT `auto`: `.field` is
          // w-full, so an auto basis is still 100% and the button would wrap
          // under the box on a desktop too.
          className="field min-w-0 flex-1 basis-full text-sm sm:basis-0"
        />
        <Link
          ref={linkRef}
          href={href}
          className="btn-accent shrink-0"
          data-testid="ask-guide-link"
        >
          <Bot size={13} /> Ask the Guide <ArrowRight size={13} />
        </Link>
      </div>
      <p className="mt-2 text-[11px] text-zinc-500">
        {status.error ? (
          // v1.354.0 (G59): the panels' one "couldn't load" sentence.
          <span title={failureDetail(status.error)}>{couldntLoad("What the Guide knows", status.error)}</span>
        ) : !s ? (
          "Checking what the Guide knows…"
        ) : (
          <>
            <span
              title={knows ? `Knows ${knows}.` : undefined}
              className="cursor-help underline decoration-dotted decoration-zinc-600 underline-offset-2"
            >
              Knows this app&apos;s guides and what&apos;s in your install.
            </span>
            {statusMissing.length > 0 && (
              <span className="text-amber-300/90">
                {" "}
                Missing from this install: {statusMissing.map((m) => m.file).join(", ")} — those
                topics will be answered as unknown.
              </span>
            )}
          </>
        )}
      </p>
    </Card>
  );
}

export default function HelpPage() {
  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="What can Iron Jarvis do?"
          subtitle="Iron Jarvis is a local-first AI operating system: you give it a goal, an agent does the work on an isolated workspace, and you stay in control by reviewing what it changes."
        />
      </Reveal>

      {/* Ask the Guide — the built-in expert, first, because "how do I…"
          is the question most people arrive here with. */}
      <Reveal>
        <AskGuideCard />
      </Reveal>

      {/* v1.450.0: the sidebar's places, in its order (lib/helpPlaces); then
          where Projects and Settings are (the icons at the sidebar's foot,
          2026-12-18 and 2026-12-19). */}
      <Reveal>
        <Card title="Where things are" icon={<Boxes size={15} />}>
          <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" data-testid="help-places">
            {HELP_PLACES.map((p) => (
              <li key={p.href}>
                <Link
                  href={p.href}
                  className="block h-full rounded-2xl border border-white/[0.05] bg-white/[0.02] px-4 py-3 transition-colors hover:border-white/10"
                >
                  <div className="text-sm font-semibold text-zinc-100">{p.title}</div>
                  <p className="mt-1 text-[12px] leading-relaxed text-zinc-500">{p.desc}</p>
                </Link>
              </li>
            ))}
          </ul>
          <p className="mt-3 text-[12px] leading-relaxed text-zinc-500" data-testid="help-projects">
            <Link href={HELP_PROJECTS.href} className="font-medium text-zinc-300 underline-offset-2 hover:underline">
              {HELP_PROJECTS.title}
            </Link>{" "}
            {HELP_PROJECTS.desc}
          </p>
          <p className="mt-2 text-[12px] leading-relaxed text-zinc-500" data-testid="help-settings">
            <Link href={HELP_SETTINGS.href} className="font-medium text-zinc-300 underline-offset-2 hover:underline">
              {HELP_SETTINGS.title}
            </Link>{" "}
            {HELP_SETTINGS.desc}
          </p>
          <p className="mt-3 text-[12px] text-zinc-500">
            <Kbd>Ctrl+K</Kbd> finds any page, setting or chat from anywhere.
          </p>
        </Card>
      </Reveal>

      {/* v1.455.0 (readiness Wave G, item 25): the ways of working that live
          in a composer, each leading to its Handbook section (lib/featureRows;
          also on Everything and in Ctrl K). */}
      <Reveal>
        <Card title="Ways of working you might miss" icon={<Boxes size={15} />}>
          <ul className="grid gap-3 sm:grid-cols-3" data-testid="help-features">
            {FEATURE_ROWS.map((f) => (
              <li key={f.id}>
                <Link
                  href={f.href}
                  data-testid={`help-feature-${f.id}`}
                  onClick={(e) => {
                    if (announceHelpLink(f.href)) e.preventDefault();
                  }}
                  className="block h-full rounded-2xl border border-white/[0.05] bg-white/[0.02] px-4 py-3 transition-colors hover:border-white/10"
                >
                  <div className="text-sm font-semibold text-zinc-100">{f.title}</div>
                  <p className="mt-1 text-[12px] leading-relaxed text-zinc-500">{f.desc}</p>
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      </Reveal>

      {/* The core loop */}
      <Reveal>
        <Card title="The core loop" icon={<Eye size={15} />}>
          <div className="grid gap-4 sm:grid-cols-3">
            {LOOP.map((step, i) => {
              const Icon = step.icon;
              return (
                <div
                  key={step.title}
                  className="relative rounded-2xl border border-white/[0.05] bg-white/[0.02] px-4 py-4"
                >
                  <div className="flex items-center gap-3">
                    <span className="grid h-9 w-9 place-items-center rounded-xl border border-accent/25 bg-accent/[0.08] text-accent-soft">
                      <Icon size={17} />
                    </span>
                    <span className="text-[11px] font-medium uppercase tracking-[0.12em] text-zinc-400">
                      Step {i + 1}
                    </span>
                  </div>
                  <div className="mt-3 text-sm font-semibold text-zinc-100">{step.title}</div>
                  <p className="mt-1 text-[13px] leading-relaxed text-zinc-500">{step.desc}</p>
                </div>
              );
            })}
          </div>
          <p className="mt-4 flex items-center gap-2 text-[12px] text-zinc-500">
            <ArrowRight size={13} className="text-accent-soft/70" />
            Ready to try it? Head to{" "}
            <Link href="/chat" className="text-accent-soft hover:text-accent">
              Chat
            </Link>{" "}
            and ask your first question.
          </p>
          <p className="mt-1.5 text-[12px] text-zinc-600">
            Want to watch an agent run step by step?{" "}
            <Link href="/sessions" className="text-zinc-500 underline decoration-white/10 underline-offset-2 hover:text-zinc-300">
              Agent runs
            </Link>{" "}
            shows every run in detail.
          </p>
        </Card>
      </Reveal>

      {/* Subsystem grid */}
      <Reveal>
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {SUBSYSTEMS.map((s) => {
            const Icon = s.icon;
            return (
              <Link
                key={s.href}
                href={s.href}
                className="card-surface group flex flex-col gap-3 p-5 transition-all duration-300 hover:-translate-y-0.5 hover:shadow-card-hover"
              >
                <div className="flex items-center justify-between">
                  <span className="grid h-10 w-10 place-items-center rounded-xl border border-white/[0.08] bg-white/[0.03] text-accent-soft">
                    <Icon size={19} />
                  </span>
                  <ArrowRight
                    size={15}
                    className="text-zinc-600 transition-colors group-hover:text-accent-soft"
                  />
                </div>
                <div>
                  <div className="text-sm font-semibold text-zinc-100">{s.title}</div>
                  <p className="mt-1 text-[13px] leading-relaxed text-zinc-500">{s.desc}</p>
                </div>
              </Link>
            );
          })}
        </div>
      </Reveal>

      {/* Guides — the deep docs, in-app */}
      <Reveal>
        <GuidesCard />
      </Reveal>

      {/* On your phone or another device. v1.353.0 (G58): the supported way
          leads — message Iron Jarvis through a two-way destination, and answer
          its asks there. The dashboard on a phone is marked Advanced and says
          what it really takes: the desktop app keeps the daemon and this
          dashboard on 127.0.0.1 (desktop/main.js) and the dashboard calls
          http://127.0.0.1:8787 (lib/api.ts), so "open 100.x.y.z:8788 with
          nothing to change on the daemon" could not work on a packaged install. */}
      <Reveal>
        <Card title="On your phone or another device" icon={<Smartphone size={15} />}>
          <p className="text-[13px] leading-relaxed text-zinc-400" data-testid="help-phone-lead">
            The way to use Iron Jarvis from your phone is to{" "}
            <span className="text-zinc-300">message it</span>: a Telegram bot becomes a two-way
            conversation with the same Iron Jarvis, and when a task needs your OK it asks you there.
            A paired phone can also open Iron Jarvis itself, further down.
          </p>

          {/* Start here: a two-way destination (v1.136.0) */}
          <div
            className="relative mt-5 rounded-2xl border border-accent/20 bg-accent/[0.04] px-4 py-4"
            data-testid="help-phone-chat"
          >
            <div className="flex items-center gap-3">
              <span className="grid h-9 w-9 place-items-center rounded-xl border border-accent/25 bg-accent/[0.08] text-accent-soft">
                <MessageCircle size={17} />
              </span>
              <div>
                <div className="text-sm font-semibold text-zinc-100">
                  Chat over Telegram — a two-way destination
                </div>
                <div className="text-[11px] font-medium uppercase tracking-[0.12em] text-accent-soft/70">
                  Start here
                </div>
              </div>
            </div>
            <p className="mt-3 text-[13px] leading-relaxed text-zinc-400">
              Text your bot like a person — same assistant, same memory, and the conversation shows up
              in{" "}
              <Link href="/chat" className="text-accent-soft hover:text-accent">
                Chat
              </Link>{" "}
              on your desktop. Set it up once on the{" "}
              <Link href="/channels" className="text-accent-soft hover:text-accent">
                Notifications
              </Link>{" "}
              page:
            </p>
            <ol className="mt-3 space-y-2 text-[13px] leading-relaxed text-zinc-400">
              <li>
                <span className="text-zinc-300">1.</span> Add a{" "}
                <span className="text-zinc-200">Telegram</span> destination — create a bot with{" "}
                <Kbd>@BotFather</Kbd>, paste its token, and click{" "}
                <Kbd>Detect my chat ID</Kbd>.
              </li>
              <li>
                <span className="text-zinc-300">2.</span> Tick{" "}
                <span className="text-zinc-200">
                  &ldquo;Chat with Iron Jarvis from this destination&rdquo;
                </span>{" "}
                right under the chat ID. Your detected chat ID goes into the allowed senders list
                for you.
              </li>
              <li>
                <span className="text-zinc-300">3.</span> Message your bot. Replies come back on
                your phone, and the same conversation appears in Chat here — a desktop reply goes
                out to your phone too.
              </li>
            </ol>
            <p className="mt-3 text-[12px] leading-relaxed text-zinc-500">
              When a task needs your OK, the bot asks you: reply <Code>approve</Code> or{" "}
              <Code>deny</Code>. Send <Code>/new</Code> to start a fresh conversation (the old one
              stays in your desktop thread list). A waiting workflow can ask you a question there
              too — reply with a number or <Code>/answer</Code>.
            </p>
            <div className="mt-3 flex items-start gap-3 rounded-2xl border border-amber-500/25 bg-amber-500/[0.07] px-4 py-3.5">
              <ShieldCheck size={18} className="mt-0.5 shrink-0 text-amber-300" aria-hidden="true" />
              <div className="text-[13px] leading-relaxed text-amber-100/90">
                <span className="font-semibold text-amber-200">
                  The allowed senders list fails closed.
                </span>{" "}
                An empty list allows nobody — only the Telegram user ids on it can talk to Iron
                Jarvis, and everyone else is silently ignored.
              </div>
            </div>
          </div>

          {/* Next leaps 11-a: Iron Jarvis itself on a paired phone, through
              Tailscale. It replaced the four manual steps (two servers on the
              network, a rebuilt dashboard, two allow lists and a token typed
              on the phone): the phone's own door (phone/door.py) answers it
              with a key of its own, and the install token never leaves the PC. */}
          <div
            className="relative mt-4 rounded-2xl border border-white/[0.05] bg-white/[0.02] px-4 py-4"
            data-testid="help-phone-dashboard"
          >
            <div className="flex items-center gap-3">
              <span className="grid h-9 w-9 place-items-center rounded-xl border border-white/[0.08] bg-white/[0.03] text-accent-soft">
                <KeyRound size={17} />
              </span>
              <div className="text-sm font-semibold text-zinc-100">Your phone</div>
            </div>
            <p className="mt-3 text-[13px] leading-relaxed text-zinc-400">
              A paired phone opens Iron Jarvis itself: the chat, its cards and the live progress.
              It reaches this PC through Tailscale only, which is encrypted and works away from
              home. It is off until you turn it on.
            </p>
            <ol className="mt-3 space-y-2 text-[13px] leading-relaxed text-zinc-400">
              <li>
                <span className="text-zinc-300">1.</span> Install Tailscale on this PC and on your
                phone, and sign in to both with the same account.
              </li>
              <li>
                <span className="text-zinc-300">2.</span> Open{" "}
                <Link href="/settings?section=connections-phone" className="text-accent-soft hover:text-accent">
                  Settings › Connections › Your phone
                </Link>
                , turn on &ldquo;Let a paired phone reach this PC&rdquo; and press{" "}
                <span className="text-zinc-200">Add your phone</span>.
              </li>
              <li>
                <span className="text-zinc-300">3.</span> On your phone, open the address shown (or
                scan its QR code) and type the six digits.
              </li>
            </ol>
            <p className="mt-3 text-[12px] leading-relaxed text-zinc-500">
              Each paired phone has its own key, kept on that phone only. Switch it off on the same
              card and it is refused at its next tap. Secrets, terminals and adding accounts or apps
              stay on your PC: those pages say &ldquo;Open this on your PC&rdquo;.
            </p>
          </div>

          {/* Safety */}
          <div className="mt-4 flex items-start gap-3 rounded-2xl border border-amber-500/25 bg-amber-500/[0.07] px-4 py-3.5">
            <ShieldCheck size={18} className="mt-0.5 shrink-0 text-amber-300" aria-hidden="true" />
            <div className="text-[13px] leading-relaxed text-amber-100/90">
              <span className="font-semibold text-amber-200">Only over a trusted network.</span>{" "}
              Iron Jarvis can run tools on your machine, so expose it only over a network or VPN
              you trust — never the open internet. When in doubt, message your bot instead.
            </div>
          </div>
        </Card>
      </Reveal>

      {/* v1.439.0 (chat-first Wave 6): the desktop app's global hotkeys, read
          from what it really registered (never a key the OS refused). */}
      <Reveal>
        <Card title="Keyboard shortcuts" icon={<Keyboard size={15} />}>
          <GlobalHotkeys />
        </Card>
      </Reveal>

      {/* Troubleshooting */}
      <Reveal>
        <Card title="If something looks wrong" icon={<LifeBuoy size={15} />}>
          <ul className="space-y-3">
            {TROUBLE.map((t) => (
              <li key={t.symptom} className="border-l border-accent/20 pl-3">
                <div className="text-sm font-semibold text-zinc-100">{t.symptom}</div>
                <p className="mt-0.5 text-[13px] leading-relaxed text-zinc-500">{t.fix}</p>
              </li>
            ))}
          </ul>
        </Card>
      </Reveal>

      {/* Glossary */}
      <Reveal>
        <Card title="What the words mean" icon={<BookOpen size={15} />}>
          <p className="text-[13px] leading-relaxed text-zinc-400">
            New here? These are the terms you&apos;ll see around the app, in plain language.
          </p>
          <dl className="mt-4 grid gap-x-8 gap-y-4 sm:grid-cols-2">
            {GLOSSARY.map((g) => (
              <div key={g.term} className="border-l border-accent/20 pl-3">
                <dt className="text-sm font-semibold text-zinc-100">{g.term}</dt>
                <dd className="mt-0.5 text-[13px] leading-relaxed text-zinc-500">{g.def}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </Reveal>
    </PageShell>
  );
}
