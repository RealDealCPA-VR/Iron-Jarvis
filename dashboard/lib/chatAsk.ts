/**
 * Where a question goes: Chat, with the text waiting in the composer
 * (`/chat?ask=`; the page fills the box and never sends it — the consent
 * rule). v1.355.0: lifted out of components/onboarding/FirstRunStrip so a
 * light surface (the chat home's line) can link a question without pulling
 * the onboarding card and its motion code into its bundle.
 * FirstRunStrip.chatAskHref IS this function (a re-export since the v1.355.0
 * integrate step), so the URL keeps ONE definition.
 * dashboard/__tests__/background-names-v13550 pins the two equal.
 */
export function chatAskHref(text: string): string {
  return `/chat?ask=${encodeURIComponent(text)}`;
}

/**
 * The same door, for a link drawn ON the chat surface (`here` = the page's
 * pathname). "/" and "/chat" are two addresses of the ONE chat page
 * (app/page.tsx renders it at "/"). The page reads `?ask=` ONCE, when it
 * mounts, and a link to the route you are already on only changes the
 * query: the page stays mounted and the box stays empty. So from "/chat" the
 * link goes to "/?ask=…" (and from "/" to "/chat?ask=…", which is
 * `chatAskHref`): a fresh chat mounts with the question waiting, exactly as
 * it does from any other page.
 */
export function chatAskHrefFrom(here: string, text: string): string {
  const path = (here || "").replace(/\/+$/, "") || "/";
  if (path === "/chat") return `/?ask=${encodeURIComponent(text)}`;
  return chatAskHref(text);
}

/**
 * v1.506.0 (north-star fix plan 6.5, decision D11): the desktop's hotkey
 * quick window goes through CHAT. desktop/main.js opens the main window on
 * `/chat?new=1&quick=1` and keeps the typed words in the MAIN process; the
 * page takes them ONCE over the shell's bridge and sends them as the first
 * message of a fresh chat. The Enter the user pressed in the quick window is
 * the send, so this is the one landing that sends — and that is exactly why
 * the words never ride in the URL: a link anywhere (a reply, a page door)
 * could carry `?ask=` words, and `?ask=` only fills the box.
 */
export const QUICK_ASK_PARAM = "quick";

/**
 * Next leaps 36-b: a file the Quick Ask box added ("What I copied", "My
 * screen", "Add a file", a dropped file). The desktop's MAIN process read and
 * uploaded it (desktop/main.js quickAttach); this is where Iron Jarvis on this
 * PC keeps it, the same shape a file added in the chat has.
 */
export interface QuickAskFile {
  name: string;
  path: string;
  bytes: number;
}

/** What one Quick Ask hands the chat page: the words, and the files the box
 *  added (sent as the turn's attachments, never inside the words). */
export interface QuickAskTurn {
  text: string;
  attachments: QuickAskFile[];
}

/** At most this many files go with one Quick Ask (the chat's own limit, and
 *  desktop/main.js QUICK_ATTACH_MAX). */
export const QUICK_ASK_MAX_FILES = 4;

function nothingWaiting(): QuickAskTurn {
  return { text: "", attachments: [] };
}

function quickFileOf(raw: unknown): QuickAskFile | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as { name?: unknown; path?: unknown; bytes?: unknown };
  if (typeof r.path !== "string" || !r.path || r.path.length > 4096) return null;
  if (typeof r.name !== "string" || !r.name) return null;
  const bytes = typeof r.bytes === "number" && Number.isFinite(r.bytes) && r.bytes >= 0 ? r.bytes : 0;
  return { name: r.name, path: r.path, bytes };
}

/** The quick window's words and files, or nothing — read only for
 *  `?quick=1`, only inside the desktop app, and never throws (the shell
 *  refusing the sender, or an older shell without the bridge, is simply
 *  nothing waiting). An older shell answers the words alone, as a string.
 *  Files never go without words: the box sends only when words were typed.
 *  36-b: this replaced `takeQuickAsk` (the words alone): the take is
 *  one-shot, so the one reader must keep the files too. */
export async function takeQuickAskTurn(search: string): Promise<QuickAskTurn> {
  try {
    if (new URLSearchParams(search).get(QUICK_ASK_PARAM) !== "1") return nothingWaiting();
    const bridge = (window as unknown as { ironjarvis?: { quickAsk?: { take?: unknown } } }).ironjarvis
      ?.quickAsk;
    if (!bridge || typeof bridge.take !== "function") return nothingWaiting();
    const got = await (bridge.take as () => Promise<unknown>)();
    if (typeof got === "string") return { text: got.trim(), attachments: [] };
    if (!got || typeof got !== "object") return nothingWaiting();
    const g = got as { text?: unknown; attachments?: unknown };
    const text = typeof g.text === "string" ? g.text.trim() : "";
    if (!text) return nothingWaiting();
    const files = Array.isArray(g.attachments)
      ? g.attachments.map(quickFileOf).filter((f): f is QuickAskFile => f !== null)
      : [];
    return { text, attachments: files.slice(0, QUICK_ASK_MAX_FILES) };
  } catch {
    return nothingWaiting();
  }
}
