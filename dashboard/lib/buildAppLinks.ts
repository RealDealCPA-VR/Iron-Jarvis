/**
 * Zero-dependency Build › Code link & coding-tool label helpers.
 *
 * Extracted from `lib/buildApp.ts` so layout/shell modules (`NotificationBell`,
 * `loopWords`, `RunningNow`, boards, and cards) can build `/terminals?view=code`
 * links, announce in-page switches, and label coding tools without pulling the
 * full 138 KB `lib/buildApp.ts` + its 8 transitive modules into `/layout` on
 * every route. `lib/buildApp.ts` re-exports all of these for compatibility.
 */

/** `?view=code` is the Code view; `&code=<id>` opens one of its sessions.
 *  (`?session=` is taken: it is the OLD link to a chat Code session, which
 *  Build sends on to the chat page — lib/buildLinks.) */
export const BUILD_CODE_VIEW_PARAM = "code";
export const BUILD_CODE_SESSION_PARAM = "code";

/** The Build page's own path. */
export const BUILD_PATH = "/terminals";

/** A link to a Code view session pressed while Build is open: announced
 *  (Next keeps the page's state on a query-only navigation). */
export const BUILD_CODE_EVENT = "ij:open-build-code";

/** The Code view session an address names, else null. */
export function codeSessionFromSearch(search: string | null | undefined): string | null {
  try {
    const id = new URLSearchParams(search ?? "").get(BUILD_CODE_SESSION_PARAM);
    return id && id.trim() ? id.trim() : null;
  } catch {
    return null;
  }
}

/** Where a Code view session opens (the bell's row, a link). */
export function buildCodeHref(id?: string | null): string {
  const base = `${BUILD_PATH}?view=${BUILD_CODE_VIEW_PARAM}`;
  return id ? `${base}&${BUILD_CODE_SESSION_PARAM}=${encodeURIComponent(id)}` : base;
}

/** The session a Build Code link names (`/terminals?view=code&code=<id>`). */
export function codeSessionOfHref(href: string | null | undefined): string | null {
  const h = typeof href === "string" ? href.trim() : "";
  const q = h.indexOf("?");
  if (q < 0 || h.slice(0, q).replace(/\/+$/, "") !== BUILD_PATH) return null;
  return codeSessionFromSearch(h.slice(q + 1));
}

/** A Code view link pressed while Build is open: announce it. Answers
 *  whether it was announced (only on Build; elsewhere the navigation opens
 *  it). */
export function announceBuildCodeLink(href: string | null | undefined): boolean {
  if (typeof window === "undefined") return false;
  const id = codeSessionOfHref(href);
  if (!id) return false;
  if (window.location.pathname.replace(/\/+$/, "") !== BUILD_PATH) return false;
  window.dispatchEvent(new CustomEvent(BUILD_CODE_EVENT, { detail: { id } }));
  return true;
}

/** Minimal coding-tool shape needed by `toolLabel`. */
export interface CodingToolLabelLike {
  id: string;
  label?: string | null;
}

/** The plain name of a coding tool id (the daemon's label wins). */
export function toolLabel(id: string, tools?: readonly CodingToolLabelLike[] | null): string {
  const t = tools?.find((x) => x.id === id);
  if (t?.label) return t.label;
  if (id === "claude-code") return "Claude Code";
  if (id === "codex") return "Codex";
  if (id === "pi") return "Pi";
  if (id === "opencode") return "OpenCode";
  if (id === "grok") return "Grok";
  if (id === "antigravity") return "Antigravity";
  return id || "Coding tool";
}
