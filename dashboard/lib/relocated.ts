/**
 * Old addresses of relocated pages (calm UI redesign S10, AUDIT Q8): each
 * redirects to its new home and FORWARDS its query, so a deep link that worked
 * before (`/connections?focus=endpoints`, `/channels?focus=add`) still lands on
 * the same control.
 */
export type SearchParams = Record<string, string | string[] | undefined>;

/** `/settings?section=<section>&<the old query>` (section wins on a clash). */
export function relocatedHref(base: string, params: SearchParams, extra: Record<string, string> = {}): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params ?? {})) {
    if (k in extra) continue;
    if (Array.isArray(v)) v.forEach((x) => q.append(k, x));
    else if (typeof v === "string") q.append(k, v);
  }
  for (const [k, v] of Object.entries(extra)) q.set(k, v);
  const s = q.toString();
  return s ? `${base}?${s}` : base;
}

/** Dispatched when an in-page Settings hash/section changes via replaceState. */
export const LOCATION_CHANGE_EVENT = "ij:location-change";

/** Where each relocated route now lives. */
export const RELOCATED: Readonly<Record<string, { base: string; extra: Record<string, string> }>> = {
  "/connections": { base: "/settings", extra: { section: "connections-accounts" } },
  "/marketplace": { base: "/settings", extra: { section: "connections-apps" } },
  "/channels": { base: "/settings", extra: { section: "connections-notifications" } },
  "/secrets": { base: "/settings", extra: { section: "connections-secrets" } },
  "/computeruse": { base: "/settings", extra: { section: "connections-browser" } },
  "/tools": { base: "/settings", extra: { section: "permissions-tools" } },
  "/you": { base: "/settings", extra: { section: "memory-profile" } },
  "/train": { base: "/settings", extra: { section: "memory-train" } },
  "/updates": { base: "/settings", extra: { section: "system-updates" } },
  "/kanban": { base: "/sessions", extra: { view: "board" } },
  "/sentinels": { base: "/reflex", extra: { view: "watchers" } },
  "/webhooks": { base: "/reflex", extra: { view: "webhooks" } },
};

/**
 * True when the current `pathname` + `search` (or Settings `#section` hash)
 * matches the canonical target of a `RELOCATED` route — e.g. pinned
 * `/connections` while at `/settings?section=connections-accounts` (or
 * `/settings#connections-accounts`), or pinned `/kanban` while at
 * `/sessions?view=board`.
 */
export function matchesRelocated(
  href: string,
  pathname: string,
  search: string,
  hash = "",
): boolean {
  const target = RELOCATED[href];
  if (!target) return false;
  if (pathname !== target.base && !pathname.startsWith(`${target.base}/`)) return false;
  const params = new URLSearchParams(search);
  const allParamsMatch = Object.entries(target.extra).every(([k, v]) => params.get(k) === v);
  if (allParamsMatch) return true;
  if (target.base === "/settings" && target.extra.section && !params.get("section") && hash) {
    let cleanHash = hash.replace(/^#/, "");
    try {
      cleanHash = decodeURIComponent(cleanHash);
    } catch {
      /* malformed hash: compare raw */
    }
    return cleanHash === target.extra.section;
  }
  return false;
}
