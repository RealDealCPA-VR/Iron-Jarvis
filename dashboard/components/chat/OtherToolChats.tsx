"use client";

// v1.518.0 — "Other tools": the owner's chats in Claude Code and Codex, one
// quiet row at the foot of a list.
//
// CALM BY DESIGN. Closed, it is one line per tool: its mark, its name, and
// "3 new" when chats were written since the owner last looked. With nothing to
// show the part is not drawn at all. The list is read once, three seconds
// after the part appears (never part of a page's first paint).
//
// v1.528.0 — CLAUDE CHAT AND THE CONNECTOR. Claude desktop's Chat tab keeps
// its chats on claude.ai, so they reach Iron Jarvis only once the owner
// CONNECTS Claude desktop: one press adds Iron Jarvis to Claude's own tools,
// and Claude then records each chat. Those rows (and Claude's Cowork
// sessions) are carried on in Claude: a press shows what is known (Claude's
// own summary, a link back) instead of opening anything. Connect and
// Disconnect each say what they do first and need a second press; an app that
// is not on this PC is not offered. Nothing else changes another app.
//
// v1.530.0 — TWO PLACES, BY WHAT THE ROWS ARE (the owner: "the other tools are
// more applicable on Chat › Code … if the user is using the IJ harness while
// using other harnesses in the background, they can monitor it").
//
//  * mode "chat" (the chat list): Claude Chat only — conversations.
//  * mode "code" (Chat › Code's session list, beside the IJ harness): Claude
//    Code and Codex — coding sessions to WATCH. A session its tool wrote to a
//    moment ago is "working", with its newest step under its title; while one
//    is working the list is read again every 15 s, and nothing is read while
//    none is. Pressing a session opens its watch view (its newest steps, read
//    again every 4 s while it works). "Continue here" (a coding session on that
//    tool in Build › Code) is offered at once only for a session that has been
//    quiet for 10 minutes; for one written to since, the owner must say it is
//    closed in its own app first, because two programs writing one
//    conversation garble it (the daemon refuses it without that word too).
//
// Next leaps 44-a — "LET <APP> HAND JARVIS TASKS". A connected app's row
// carries one switch, off until the owner turns it on (D-44.2): turning it on
// says first what it means (G10) and takes a second press; turning it off is
// one press. The words are lib/appTasks'.
//
// The words follow lib/otherTools; theme tokens only, the sidebar's own ghost
// rows (SidebarChats' "Archived chats" is the pattern).

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Blocks, ChevronDown, ChevronRight, ExternalLink, Plug, Terminal } from "lucide-react";

import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { TASKS_SWITCH_FAILED, appTasksPath, tasksOnWords, tasksSwitchWords } from "@/lib/appTasks";
import { DockPart } from "@/components/SidebarDock";
import { failureOf } from "@/lib/loadFailed";
import { formatAge } from "@/lib/threadStatus";
import {
  APP_TOOL,
  CONNECT_WORDS,
  DISCONNECT_WORDS,
  REMOVE_AGAIN,
  REMOVE_PRESS,
  FIRST_READ_MS,
  FOLDER_LIMIT,
  LIVE_ELSEWHERE_S,
  MODE_APPS,
  MODE_TOOLS,
  OPEN_SAVED_PATH,
  OTHER_TOOLS_PATH,
  STALE_MS,
  TOOL_LABEL,
  WATCH_REREAD_MS,
  WORKING_REREAD_MS,
  anyWorking,
  appConnectPath,
  appDisconnectPath,
  appForTool,
  appStatusWords,
  decodeOtherApps,
  decodeOtherTools,
  decodeWatch,
  entryLeftWords,
  madeSessionId,
  newCount,
  newestOf,
  openSavedBody,
  quietWords,
  readSeen,
  stepsPath,
  withFirstSight,
  withoutChat,
  writeSeen,
  type OtherApp,
  type OtherChat,
  type OtherTool,
  type OtherToolsMode,
  type Seen,
  type Watch,
  TEACH_FAILED,
  TEACH_LABEL,
  TEACH_PATH,
  teachNote,
} from "@/lib/otherTools";

/** Where a coding session on a real tool opens (lib/buildApp.buildCodeHref;
 *  spelled here so the sidebar does not load that module; a test ties them). */
export function codeSessionHref(id: string): string {
  return `/terminals?view=code&code=${encodeURIComponent(id)}`;
}

export const OPEN_FAILED = "That chat could not be opened.";
export const CHANGE_FAILED = "That did not work. Nothing was changed.";
export const WATCH_FAILED = "Its steps could not be read just now.";
export const WAITING_WORDS: Record<string, string> = {
  "claude-chat":
    "Connected. Restart Claude desktop if you have not. Each chat appears here when Claude records it.",
  codex: "Connected. New Codex chats add a summary here.",
  "claude-code": "Connected. New Claude Code sessions add a summary here.",
};

const ROW =
  "flex h-7 w-full items-center gap-1.5 rounded-[10px] px-2.5 text-left text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";
const SMALL_BUTTON =
  "rounded-md px-2 py-0.5 text-[11px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-60";

// Simple Icons `siClaude` SVG path inlined directly so RootLayout (via
// AppSidebar -> OtherToolChats) never pulls the entire `simple-icons` bundle
// into every route just for one 12px icon.
const CLAUDE_MARK_PATH =
  "m4.7144 15.9555 4.7174-2.6471.079-.2307-.079-.1275h-.2307l-.7893-.0486-2.6956-.0729-2.3375-.0971-2.2646-.1214-.5707-.1215-.5343-.7042.0546-.3522.4797-.3218.686.0608 1.5179.1032 2.2767.1578 1.6514.0972 2.4468.255h.3886l.0546-.1579-.1336-.0971-.1032-.0972L6.973 9.8356l-2.55-1.6879-1.3356-.9714-.7225-.4918-.3643-.4614-.1578-1.0078.6557-.7225.8803.0607.2246.0607.8925.686 1.9064 1.4754 2.4893 1.8336.3643.3035.1457-.1032.0182-.0728-.164-.2733-1.3539-2.4467-1.445-2.4893-.6435-1.032-.17-.6194c-.0607-.255-.1032-.4674-.1032-.7285L6.287.1335 6.6997 0l.9957.1336.419.3642.6192 1.4147 1.0018 2.2282 1.5543 3.0296.4553.8985.2429.8318.091.255h.1579v-.1457l.1275-1.706.2368-2.0947.2307-2.6957.0789-.7589.3764-.9107.7468-.4918.5828.2793.4797.686-.0668.4433-.2853 1.8517-.5586 2.9021-.3643 1.9429h.2125l.2429-.2429.9835-1.3053 1.6514-2.0643.7286-.8196.85-.9046.5464-.4311h1.0321l.759 1.1293-.34 1.1657-1.0625 1.3478-.8804 1.1414-1.2628 1.7-.7893 1.36.0729.1093.1882-.0183 2.8535-.607 1.5421-.2794 1.8396-.3157.8318.3886.091.3946-.3278.8075-1.967.4857-2.3072.4614-3.4364.8136-.0425.0304.0486.0607 1.5482.1457.6618.0364h1.621l3.0175.2247.7892.522.4736.6376-.079.4857-1.2142.6193-1.6393-.3886-3.825-.9107-1.3113-.3279h-.1822v.1093l1.0929 1.0686 2.0035 1.8092 2.5075 2.3314.1275.5768-.3218.4554-.34-.0486-2.2039-1.6575-.85-.7468-1.9246-1.621h-.1275v.17l.4432.6496 2.3436 3.5214.1214 1.0807-.17.3521-.6071.2125-.6679-.1214-1.3721-1.9246L14.38 17.959l-1.1414-1.9428-.1397.079-.674 7.2552-.3156.3703-.7286.2793-.6071-.4614-.3218-.7468.3218-1.4753.3886-1.9246.3157-1.53.2853-1.9004.17-.6314-.0121-.0425-.1397.0182-1.4328 1.9672-2.1796 2.9446-1.7243 1.8456-.4128.164-.7164-.3704.0667-.6618.4008-.5889 2.386-3.0357 1.4389-1.882.929-1.0868-.0062-.1579h-.0546l-6.3385 4.1164-1.1293.1457-.4857-.4554.0608-.7467.2307-.2429 1.9064-1.3114Z";

/** The tool's own mark where the app ships one, else a terminal. */
function ToolMark({ tool }: { tool: string }) {
  const isClaude = tool === "claude-code" || tool === "claude-chat";
  if (!isClaude) return <Terminal size={12} aria-hidden="true" className="shrink-0" />;
  return (
    <svg viewBox="0 0 24 24" width={12} height={12} aria-hidden="true" className="shrink-0 fill-current">
      <path d={CLAUDE_MARK_PATH} />
    </svg>
  );
}

/** Leave for another page without the app router (the chat page mounts this
 *  part and is drawn in places that have none: a pop-out window). */
function leaveFor(href: string): void {
  window.location.assign(href);
}

/** The lines to draw: every tool with chats, and a connected app's tool that
 *  has none yet (so the owner sees the connection took). */
function linesOf(tools: OtherTool[], apps: OtherApp[]): OtherTool[] {
  const out = [...tools];
  for (const a of apps) {
    const tool = APP_TOOL[a.app];
    if (!a.connected || !tool || out.some((t) => t.tool === tool)) continue;
    out.push({ tool, label: TOOL_LABEL[tool] ?? a.label, total: 0, openable: tool !== "claude-chat", folders: [] });
  }
  return out;
}

type Confirm = { app: string; connect: boolean } | null;

export default function OtherToolChats({
  onNavigate,
  go = leaveFor,
  mode = "chat",
  className = "mt-1 min-w-0",
}: {
  onNavigate?: () => void;
  /** How to go to the opened session: the sidebar passes its router's push. */
  go?: (href: string) => void;
  /** v1.530.0: the chat list ("chat") or Chat › Code's session list ("code"). */
  mode?: OtherToolsMode;
  /** The part's frame (Chat › Code gives it a border of its own). */
  className?: string;
}) {
  const daemonEpoch = useDaemonEpoch();
  const visible = useDocumentVisible();
  const [tools, setTools] = useState<OtherTool[] | null>(null);
  const [apps, setApps] = useState<OtherApp[]>([]);
  const [seen, setSeen] = useState<Seen>({});
  const [openTool, setOpenTool] = useState<string | null>(null);
  const [more, setMore] = useState<Set<string>>(() => new Set());
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<{ id: string; words: string } | null>(null);
  const [shownChat, setShownChat] = useState<string | null>(null);
  const [watch, setWatch] = useState<{ id: string; got: Watch | null; failed: boolean } | null>(null);
  // v1.538.0 (OT4): the app whose Remove was pressed once (a second press sends).
  const [removeArmed, setRemoveArmed] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<Confirm>(null);
  const [appNote, setAppNote] = useState<{ app: string; words: string } | null>(null);
  // Next leaps 44-a: the app whose "hand Jarvis tasks" switch was pressed
  // while off: what turning it on means is said first, then a second press.
  const [tasksAsk, setTasksAsk] = useState<string | null>(null);
  const readAt = useRef(0);
  const alive = useRef(true);
  const busyRef = useRef(false);
  const readSeqRef = useRef(0);
  const stepsSeqRef = useRef(0);
  const initialReadDoneRef = useRef(false);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      readSeqRef.current += 1;
      stepsSeqRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (!removeArmed) return;
    const t = setTimeout(() => setRemoveArmed(null), 3500);
    return () => clearTimeout(t);
  }, [removeArmed]);

  const read = useCallback(async () => {
    const seq = ++readSeqRef.current;
    try {
      const raw = await get<unknown>(OTHER_TOOLS_PATH);
      const wanted = MODE_TOOLS[mode];
      const got = decodeOtherTools(raw).filter((t) => wanted.includes(t.tool));
      if (!alive.current || seq !== readSeqRef.current) return;
      readAt.current = Date.now();
      setTools(got);
      setApps(decodeOtherApps(raw).filter((a) => MODE_APPS[mode].includes(a.app)));
      // The first sight of a tool marks everything in it as seen.
      const before = readSeen();
      const after = withFirstSight(got, before);
      if (after !== before) writeSeen(after);
      setSeen(after);
    } catch {
      // A list that could not be read draws nothing: the part is an extra,
      // and the list above it is never held up or replaced by it.
    }
  }, [mode]);

  useEffect(() => {
    initialReadDoneRef.current = false;
  }, [mode]);

  useEffect(() => {
    if (!visible || initialReadDoneRef.current) return;
    const timer = setTimeout(() => {
      initialReadDoneRef.current = true;
      void read();
    }, FIRST_READ_MS);
    return () => clearTimeout(timer);
  }, [visible, read]);

  const seenEpochRef = useRef(daemonEpoch);
  useEffect(() => {
    if (daemonEpoch === seenEpochRef.current) return;
    seenEpochRef.current = daemonEpoch;
    if (visible) {
      initialReadDoneRef.current = true;
      void read();
    } else {
      initialReadDoneRef.current = false;
    }
  }, [daemonEpoch, visible, read]);

  // Chat › Code: while a session works, read the list again (its dot and
  // its newest step move); while none does, nothing is read.
  const working = mode === "code" && tools !== null && anyWorking(tools);
  const wasHiddenWorkingRef = useRef(false);
  useEffect(() => {
    if (!working) {
      wasHiddenWorkingRef.current = false;
      return;
    }
    if (!visible) {
      wasHiddenWorkingRef.current = true;
      return;
    }
    if (wasHiddenWorkingRef.current) {
      wasHiddenWorkingRef.current = false;
      void read();
      return;
    }
    const timer = setTimeout(() => void read(), WORKING_REREAD_MS);
    return () => clearTimeout(timer);
  }, [working, visible, tools, read]);

  const readSteps = useCallback(async (tool: string, id: string) => {
    const seq = ++stepsSeqRef.current;
    try {
      const got = decodeWatch(await get<unknown>(stepsPath(tool, id)));
      if (!alive.current || seq !== stepsSeqRef.current) return;
      setWatch((prev) => (prev && prev.id === id ? { id, got, failed: got === null } : prev));
    } catch {
      if (alive.current && seq === stepsSeqRef.current) {
        setWatch((prev) => (prev && prev.id === id ? { ...prev, failed: true } : prev));
      }
    }
  }, []);

  // The watch view reads its steps again while it is open and working.
  const watchedWorking = watch?.got?.working === true;
  const wasHiddenWatchRef = useRef(false);
  useEffect(() => {
    if (!watch || !watchedWorking || !openTool) {
      wasHiddenWatchRef.current = false;
      return;
    }
    if (!visible) {
      wasHiddenWatchRef.current = true;
      return;
    }
    const id = watch.id;
    if (wasHiddenWatchRef.current) {
      wasHiddenWatchRef.current = false;
      void readSteps(openTool, id);
      return;
    }
    const timer = setTimeout(() => void readSteps(openTool, id), WATCH_REREAD_MS);
    return () => clearTimeout(timer);
  }, [watch, watchedWorking, openTool, visible, readSteps]);

  const toggle = useCallback(
    (tool: OtherTool) => {
      setNote(null);
      setShownChat(null);
      stepsSeqRef.current += 1;
      setWatch(null);
      if (openTool === tool.tool) {
        setOpenTool(null);
        return;
      }
      setOpenTool(tool.tool);
      // Looked at: nothing in it is "new" any more.
      const newest = newestOf(tool);
      if (newest) {
        const next = { ...readSeen(), [tool.tool]: newest };
        writeSeen(next);
        setSeen(next);
      }
      if (Date.now() - readAt.current > STALE_MS) void read();
    },
    [openTool, read],
  );

  const toggleWatch = useCallback(
    (tool: string, id: string) => {
      setNote(null);
      if (watch?.id === id) {
        stepsSeqRef.current += 1;
        setWatch(null);
        return;
      }
      setWatch({ id, got: null, failed: false });
      void readSteps(tool, id);
    },
    [watch, readSteps],
  );

  const open = useCallback(
    async (tool: string, folder: string, id: string, closedThere = false) => {
      if (busyRef.current || busy) return;
      busyRef.current = true;
      setBusy(id);
      setNote(null);
      try {
        const made = madeSessionId(await post<unknown>(OPEN_SAVED_PATH, openSavedBody(tool, folder, id, closedThere)));
        if (!made) throw new Error(OPEN_FAILED);
        if (!alive.current) return;
        setTools((prev) => (prev ? withoutChat(prev, tool, id) : prev));
        onNavigate?.();
        go(codeSessionHref(made));
      } catch (e) {
        if (alive.current) setNote({ id, words: failureOf(e).message || OPEN_FAILED });
      } finally {
        busyRef.current = false;
        if (alive.current) setBusy(null);
      }
    },
    [busy, go, onNavigate],
  );

  // Release D1: teach a skill from this chat (the night review writes and
  // tries it). The daemon's own words say what happens next.
  const teach = useCallback(
    async (tool: string, id: string) => {
      if (busyRef.current || busy) return;
      busyRef.current = true;
      setBusy(`teach:${id}`);
      setNote(null);
      try {
        const answer = await post<unknown>(TEACH_PATH, { tool, id });
        if (alive.current) setNote({ id, words: teachNote(answer) || TEACH_FAILED });
      } catch (e) {
        if (alive.current) setNote({ id, words: failureOf(e).message || TEACH_FAILED });
      } finally {
        busyRef.current = false;
        if (alive.current) setBusy(null);
      }
    },
    [busy],
  );

  const change = useCallback(
    async (app: string, connect: boolean) => {
      if (busyRef.current || busy) return;
      busyRef.current = true;
      setBusy(`app:${app}`);
      setAppNote(null);
      try {
        const got = await post<unknown>(connect ? appConnectPath(app) : appDisconnectPath(app));
        const words = got && typeof got === "object" ? (got as { words?: unknown }).words : "";
        if (!alive.current) return;
        setAppNote({ app, words: typeof words === "string" && words ? words : CHANGE_FAILED });
        setConfirm(null);
        await read();
      } catch (e) {
        if (alive.current) setAppNote({ app, words: failureOf(e).message || CHANGE_FAILED });
      } finally {
        busyRef.current = false;
        if (alive.current) setBusy(null);
      }
    },
    [busy, read],
  );

  // Next leaps 44-a (D-44.2): "Let <app> hand Jarvis tasks", off until the
  // owner turns it on. ON is said first (G10) and takes a second press; OFF
  // is one press. The daemon's own words come back as the row's note.
  const setTasks = async (app: string, on: boolean) => {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(`tasks:${app}`);
    setAppNote(null);
    try {
      const got = await post<unknown>(appTasksPath(app), { on });
      const words = got && typeof got === "object" ? (got as { words?: unknown }).words : "";
      if (!alive.current) return;
      setAppNote({ app, words: typeof words === "string" && words ? words : TASKS_SWITCH_FAILED });
      setTasksAsk(null);
      await read();
    } catch (e) {
      if (alive.current) setAppNote({ app, words: failureOf(e).message || TASKS_SWITCH_FAILED });
    } finally {
      busyRef.current = false;
      if (alive.current) setBusy(null);
    }
  };

  if (tools === null) return null;
  const lines = linesOf(tools, apps);
  // v1.538.0 (MS2): an entry naming an older Iron Jarvis is offered Connect too.
  const offers = apps.filter((a) => a.installed && (!a.connected || a.entryMissing || a.entryStale));
  if (lines.length === 0 && offers.length === 0 && !appNote) return null;
  const shown = lines.find((t) => t.tool === openTool) ?? null;

  const confirmBlock = (app: OtherApp, connect: boolean) => (
    <div data-testid={`other-app-confirm-${app.app}`} className="mx-2.5 mb-1.5 mt-0.5 rounded-lg bg-white/[0.04] p-2">
      <p className="text-[11px] leading-relaxed text-zinc-400">
        {connect ? CONNECT_WORDS[app.app] : `Disconnect ${app.label}? ${DISCONNECT_WORDS}`}
      </p>
      <div className="mt-1.5 flex gap-1.5">
        <button
          type="button"
          data-testid={`other-app-${connect ? "connect" : "disconnect"}-yes-${app.app}`}
          disabled={busy !== null}
          onClick={() => void change(app.app, connect)}
          className={`${SMALL_BUTTON} bg-accent/20 text-zinc-100 hover:bg-accent/30`}
        >
          {busy === `app:${app.app}` ? "Working…" : connect ? "Connect" : "Disconnect"}
        </button>
        <button
          type="button"
          data-testid={`other-app-cancel-${app.app}`}
          onClick={() => setConfirm(null)}
          className={`${SMALL_BUTTON} text-zinc-400 hover:bg-white/[0.06]`}
        >
          {connect ? "Not now" : "Keep"}
        </button>
      </div>
    </div>
  );

  const appNoteLine = (app: string) =>
    appNote?.app === app ? (
      <p role="status" data-testid={`other-app-note-${app}`} className="px-2.5 pb-1 text-[11px] leading-relaxed text-zinc-500">
        {appNote.words}
      </p>
    ) : null;

  const noteLine = (c: OtherChat) =>
    note?.id === c.id ? (
      <p role="status" data-testid="other-chat-note" className="px-2.5 pb-1 text-[11px] leading-relaxed text-zinc-500">
        {note.words}
      </p>
    ) : null;

  /** A coding session to watch (Chat › Code). */
  const codeRow = (t: OtherTool, c: OtherChat) => {
    const isShown = watch?.id === c.id;
    const live = watch?.id === c.id && watch.got ? watch.got : null;
    const quiet = live ? live.quietS : c.quietS;
    const stillInUse = quiet >= 0 && quiet < LIVE_ELSEWHERE_S;
    return (
      <div key={c.id} className="min-w-0">
        <button
          type="button"
          data-testid={`other-chat-${c.id}`}
          aria-expanded={isShown}
          title={`${c.title}${c.summary ? `\n${c.summary}` : ""}`}
          onClick={() => toggleWatch(t.tool, c.id)}
          className={`${ROW} h-auto min-h-7 py-1 text-zinc-400`}
        >
          {c.working ? (
            <span data-testid={`other-chat-working-${c.id}`} className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" aria-hidden="true" />
          ) : null}
          <span className="min-w-0 flex-1">
            <span className="block truncate">{c.title}</span>
            {c.working && c.doing ? (
              <span data-testid={`other-chat-doing-${c.id}`} className="block truncate text-[11px] text-zinc-600">
                {c.doing}
              </span>
            ) : null}
          </span>
          <span className={`shrink-0 text-[11px] ${c.working ? "text-accent-soft" : "text-zinc-600"}`}>
            {c.working ? "working" : formatAge(c.ended)}
          </span>
        </button>
        {isShown ? (
          <div data-testid={`other-chat-watch-${c.id}`} className="mx-2.5 mb-1.5 rounded-lg bg-white/[0.03] p-2 text-[11px] leading-relaxed">
            {watch?.failed ? (
              <p className="text-zinc-500">{WATCH_FAILED}</p>
            ) : !live ? (
              <p className="text-zinc-600">Reading its steps…</p>
            ) : live.steps.length === 0 ? (
              <p className="text-zinc-600">No steps to show yet.</p>
            ) : (
              <ol className="space-y-0.5">
                {live.steps.slice(-8).map((s, i) => (
                  <li key={`${s.at}-${i}`} className={`truncate ${s.kind === "said" ? "text-zinc-400" : "text-zinc-500"}`} title={s.words}>
                    {s.words}
                  </li>
                ))}
              </ol>
            )}
            {c.summary ? <p className="mt-1 whitespace-pre-line text-zinc-400">{c.summary}</p> : null}
            <div className="mt-1.5">
              {stillInUse ? (
                <>
                  <p data-testid={`other-chat-in-use-${c.id}`} className="text-zinc-500">
                    {t.label} wrote to it {quietWords(quiet)} ago, so it may still be open there. Continue it here only
                    once it is closed in {t.label}.
                  </p>
                  <button
                    type="button"
                    data-testid={`other-chat-closed-there-${c.id}`}
                    disabled={busy !== null}
                    onClick={() => void open(t.tool, c.folder, c.id, true)}
                    className={`${SMALL_BUTTON} mt-1 text-zinc-300 hover:bg-white/[0.06]`}
                  >
                    {busy === c.id ? "Opening…" : `It's closed in ${t.label}, continue here`}
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  data-testid={`other-chat-continue-${c.id}`}
                  disabled={busy !== null}
                  onClick={() => void open(t.tool, c.folder, c.id)}
                  className={`${SMALL_BUTTON} text-zinc-300 hover:bg-white/[0.06]`}
                >
                  {busy === c.id ? "Opening…" : "Continue here"}
                </button>
              )}
              <button
                type="button"
                data-testid={`other-chat-teach-${c.id}`}
                disabled={busy !== null}
                onClick={() => void teach(t.tool, c.id)}
                className={`${SMALL_BUTTON} mt-1 block text-zinc-300 hover:bg-white/[0.06]`}
              >
                {busy === `teach:${c.id}` ? "Keeping…" : TEACH_LABEL}
              </button>
            </div>
          </div>
        ) : null}
        {noteLine(c)}
      </div>
    );
  };

  /** A Claude Chat conversation (the chat list): read-only. */
  const chatRow = (t: OtherTool, c: OtherChat) => {
    if (t.openable) return codeRow(t, c);
    const isShown = shownChat === c.id;
    return (
      <div key={c.id} className="min-w-0">
        <button
          type="button"
          data-testid={`other-chat-${c.id}`}
          aria-expanded={isShown}
          title={c.title}
          onClick={() => setShownChat(isShown ? null : c.id)}
          className={`${ROW} text-zinc-400`}
        >
          <span className="min-w-0 flex-1 truncate">{c.title}</span>
          <span className="shrink-0 text-[11px] text-zinc-600">{formatAge(c.ended)}</span>
        </button>
        {isShown ? (
          <div data-testid={`other-chat-detail-${c.id}`} className="px-2.5 pb-1.5 text-[11px] leading-relaxed text-zinc-500">
            {c.summary ? (
              <p className="whitespace-pre-line text-zinc-400">{c.summary}</p>
            ) : (
              <p>{c.id.startsWith("c:") ? "A Cowork session in Claude desktop." : "Claude recorded no summary."}</p>
            )}
            <p className="mt-0.5">Carry it on in Claude desktop.</p>
            {c.link ? (
              <a
                href={c.link}
                target="_blank"
                rel="noopener noreferrer"
                data-testid={`other-chat-link-${c.id}`}
                className="mt-0.5 inline-flex items-center gap-1 text-accent-soft hover:underline"
              >
                <ExternalLink size={11} aria-hidden="true" />
                Open in Claude
              </a>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  };

  const workingCount = (t: OtherTool) => t.folders.reduce((n, f) => n + f.chats.filter((c) => c.working).length, 0);

  const workingAll = mode === "code" ? lines.reduce((n, t) => n + workingCount(t), 0) : 0;
  const freshAll = lines.reduce((n, t) => n + newCount(t, seen), 0);
  // 2026-12-17 (the owner: "icons only at the bottom"): an icon in the
  // sidebar dock that says what is working or new; picked, the list fills the
  // dock's panel (components/SidebarDock). It replaces v1.531.0's fold. With
  // no dock in the window (a pop-out) the list is drawn here, open.
  const dockNote = workingAll > 0 ? `${workingAll} working` : freshAll > 0 ? `${freshAll} new` : "";
  const testId = `other-tools${mode === "code" ? "-code" : ""}`;

  return (
    <DockPart
      info={{
        key: "other-tools",
        label: "Other tools",
        icon: Blocks,
        note: dockNote,
        count: workingAll > 0 ? workingAll : freshAll,
        tone: workingAll > 0 || freshAll > 0 ? "news" : "quiet",
      }}
      inline={(list) => (
        <div className={className}>
          <p className="px-2.5 pb-0.5 pt-1 text-[11px] text-zinc-600">Other tools</p>
          {list}
        </div>
      )}
    >
    <DockList testId={testId}>
      {lines.map((t) => {
        const fresh = newCount(t, seen);
        const busyNow = mode === "code" ? workingCount(t) : 0;
        const isOpen = shown?.tool === t.tool;
        const app = appForTool(apps, t.tool);
        return (
          <div key={t.tool} className="min-w-0">
            <button
              type="button"
              data-testid={`other-tool-${t.tool}`}
              aria-expanded={isOpen}
              onClick={() => toggle(t)}
              className={ROW}
            >
              <ToolMark tool={t.tool} />
              <span className="min-w-0 flex-1 truncate">{t.label}</span>
              {busyNow > 0 && !isOpen ? (
                <span data-testid={`other-tool-working-${t.tool}`} className="shrink-0 text-[11px] text-accent-soft">
                  {busyNow} working
                </span>
              ) : fresh > 0 && !isOpen ? (
                <span data-testid={`other-tool-new-${t.tool}`} className="shrink-0 text-[11px] text-accent-soft/90">
                  {fresh} new
                </span>
              ) : null}
              {isOpen ? (
                <ChevronDown size={12} aria-hidden="true" className="shrink-0" />
              ) : (
                <ChevronRight size={12} aria-hidden="true" className="shrink-0" />
              )}
            </button>
            {isOpen ? (
              <div data-testid={`other-tool-list-${t.tool}`} className="mb-1 min-w-0">
                {t.folders.length === 0 ? (
                  <p data-testid={`other-tool-waiting-${t.tool}`} className="px-2.5 py-1 text-[11px] leading-relaxed text-zinc-500">
                    {WAITING_WORDS[t.tool] ?? "Connected."}
                  </p>
                ) : null}
                {t.folders.map((f) => {
                  const key = `${t.tool}\n${f.folder}`;
                  const all = more.has(key);
                  const chats = all ? f.chats : f.chats.slice(0, FOLDER_LIMIT);
                  return (
                    <div key={f.folder || "none"} className="min-w-0">
                      <p title={f.folder} className="truncate px-2.5 pb-0.5 pt-1.5 text-[11px] text-zinc-600">
                        {f.name}
                      </p>
                      {chats.map((c) => chatRow(t, c))}
                      {!all && f.chats.length > FOLDER_LIMIT ? (
                        <button
                          type="button"
                          data-testid="other-folder-more"
                          onClick={() => setMore((prev) => new Set(prev).add(key))}
                          className={`${ROW} text-[11px]`}
                        >
                          Show {f.chats.length - FOLDER_LIMIT} more
                        </button>
                      ) : null}
                    </div>
                  );
                })}
                {app && app.connected ? (
                  <>
                    <div className="flex items-center gap-1.5 px-2.5 pt-1 text-[11px] text-zinc-600">
                      <span
                        data-testid={`other-app-connected-${app.app}`}
                        className={`min-w-0 flex-1 ${app.entryStale || app.waitingForApp ? "leading-relaxed" : "truncate"}`}
                      >
                        {appStatusWords(app)}
                      </span>
                      <button
                        type="button"
                        data-testid={`other-app-disconnect-${app.app}`}
                        onClick={() => setConfirm({ app: app.app, connect: false })}
                        className={`${SMALL_BUTTON} text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-300`}
                      >
                        Disconnect
                      </button>
                    </div>
                    {confirm?.app === app.app && !confirm.connect ? confirmBlock(app, false) : null}
                    <div className="flex items-center gap-1.5 px-2.5 pt-1 text-[11px] text-zinc-600">
                      <span className="min-w-0 flex-1 leading-relaxed">{tasksSwitchWords(app.label)}</span>
                      <button
                        type="button"
                        role="switch"
                        aria-checked={app.work}
                        aria-label={tasksSwitchWords(app.label)}
                        data-testid={`other-app-tasks-${app.app}`}
                        disabled={busy !== null}
                        onClick={() => {
                          if (app.work) {
                            void setTasks(app.app, false);
                            return;
                          }
                          setTasksAsk(tasksAsk === app.app ? null : app.app);
                        }}
                        className={`${SMALL_BUTTON} shrink-0 ${app.work ? "bg-accent/20 text-zinc-100" : "text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-300"}`}
                      >
                        {busy === `tasks:${app.app}` ? "Working…" : app.work ? "On" : "Off"}
                      </button>
                    </div>
                    {tasksAsk === app.app && !app.work ? (
                      <div data-testid={`other-app-tasks-confirm-${app.app}`} className="mx-2.5 mb-1.5 mt-0.5 rounded-lg bg-white/[0.04] p-2">
                        <p className="text-[11px] leading-relaxed text-zinc-400">{tasksOnWords(app.label)}</p>
                        <div className="mt-1.5 flex flex-wrap gap-1.5">
                          <button
                            type="button"
                            data-testid={`other-app-tasks-yes-${app.app}`}
                            disabled={busy !== null}
                            onClick={() => void setTasks(app.app, true)}
                            className={`${SMALL_BUTTON} bg-accent/20 text-zinc-100 hover:bg-accent/30`}
                          >
                            {busy === `tasks:${app.app}` ? "Working…" : "Turn on"}
                          </button>
                          <button
                            type="button"
                            data-testid={`other-app-tasks-cancel-${app.app}`}
                            onClick={() => setTasksAsk(null)}
                            className={`${SMALL_BUTTON} text-zinc-400 hover:bg-white/[0.06]`}
                          >
                            Not now
                          </button>
                        </div>
                      </div>
                    ) : null}
                  </>
                ) : null}
                {app ? appNoteLine(app.app) : null}
              </div>
            ) : null}
          </div>
        );
      })}
      {offers.map((a) => (
        <div key={a.app} className="min-w-0">
          <button
            type="button"
            data-testid={`other-app-connect-${a.app}`}
            onClick={() => setConfirm(confirm?.app === a.app && confirm.connect ? null : { app: a.app, connect: true })}
            className={`${ROW} text-[11px]`}
          >
            <Plug size={12} aria-hidden="true" className="shrink-0" />
            <span className="min-w-0 flex-1 truncate">
              {a.entryMissing || a.entryStale ? `Connect ${a.label} again` : `Connect ${a.label}`}
            </span>
          </button>
          {/* Said once: the open tool's own line says it there. */}
          {a.entryStale && APP_TOOL[a.app] !== openTool ? (
            <p data-testid={`other-app-stale-${a.app}`} className="px-2.5 pb-1 text-[11px] leading-relaxed text-zinc-500">
              {appStatusWords(a)}
            </p>
          ) : null}
          {a.entryLeft ? (
            <div className="flex items-center gap-1.5 px-2.5 pb-1 text-[11px] text-zinc-500">
              <span data-testid={`other-app-left-${a.app}`} className="min-w-0 flex-1 leading-relaxed">
                {entryLeftWords(a.label)}
              </span>
              <button
                type="button"
                data-testid={`other-app-remove-${a.app}`}
                disabled={busy !== null}
                onClick={() => {
                  if (removeArmed !== a.app) {
                    setRemoveArmed(a.app);
                    return;
                  }
                  setRemoveArmed(null);
                  void change(a.app, false);
                }}
                className={`${SMALL_BUTTON} shrink-0 text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200`}
              >
                {busy === `app:${a.app}` ? "Working…" : removeArmed === a.app ? REMOVE_AGAIN : REMOVE_PRESS}
              </button>
            </div>
          ) : null}
          {confirm?.app === a.app && confirm.connect ? confirmBlock(a, true) : null}
          {!lines.some((t) => t.tool === APP_TOOL[a.app] && t.tool === openTool) ? appNoteLine(a.app) : null}
        </div>
      ))}
      {appNote && !offers.some((a) => a.app === appNote.app) && !lines.some((t) => appForTool(apps, t.tool)?.app === appNote.app && t.tool === openTool)
        ? appNoteLine(appNote.app)
        : null}
    </DockList>
    </DockPart>
  );
}

/** The list, in the dock's panel or inline under its heading. */
function DockList({ testId, children }: { testId: string; children: ReactNode }) {
  return <div data-testid={testId} className="min-w-0">{children}</div>;
}
