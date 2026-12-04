/**
 * Next leaps 11-a: is this page open on a paired phone, through the phone's
 * door (`src/iron_jarvis/phone/door.py`), and where is the daemon then?
 *
 * Kept apart from lib/api.ts (which re-exports both) because many tests mock
 * that module whole; a component that only asks "am I on a paired phone?"
 * imports this one.
 */

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]", "::1"]);

function isLoopbackHost(host: string): boolean {
  const h = host.toLowerCase();
  return LOOPBACK_HOSTS.has(h) || h.startsWith("127.") || h.endsWith(".localhost");
}

/** Next leaps 11-a: is this page open on a paired phone, through the
 *  phone's door (`phone/door.py`)? True when the page's own host is not this
 *  PC's loopback and the build points at no other daemon (unset, or the
 *  loopback the desktop build bakes in). The door then answers `/api` with
 *  the phone's own cookie: no token is read, sent or put in a URL. */
export function onPhoneDoor(
  built: string = process.env.NEXT_PUBLIC_IJ_API || "",
  loc: { hostname: string } | undefined = typeof window !== "undefined" ? window.location : undefined,
): boolean {
  if (!loc || !loc.hostname || isLoopbackHost(loc.hostname)) return false;
  if (!built) return true;
  try {
    return isLoopbackHost(new URL(built).hostname);
  } catch {
    return false;
  }
}

/** The daemon's address: `<this page's origin>/api` on a paired phone,
 *  the build's address everywhere else. */
export function apiBase(
  built: string = process.env.NEXT_PUBLIC_IJ_API || "",
  loc: { hostname: string; origin: string } | undefined = typeof window !== "undefined" ? window.location : undefined,
): string {
  if (loc && onPhoneDoor(built, loc)) return `${loc.origin.replace(/\/$/, "")}/api`;
  return (built || "http://127.0.0.1:8787").replace(/\/$/, "");
}
