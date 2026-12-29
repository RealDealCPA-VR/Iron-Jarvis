/**
 * Pure URL safety validators for external sign-in/docs links and localhost
 * plug-in page iframes (Cycle 17 Track 17D: C17-D1 & C17-D2).
 */

const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f]/;
const HTTP_SCHEME_RE = /^https?:\/\//i;

function hasAuthorityBackslash(raw: string): boolean {
  const afterScheme = raw.replace(HTTP_SCHEME_RE, "");
  const authorityEnd = afterScheme.search(/[/?#]/);
  const authority = authorityEnd === -1 ? afterScheme : afterScheme.slice(0, authorityEnd);
  return authority.includes("\\");
}

/**
 * Validate an external web address before handing it to `window.open` or
 * `<a href>`. Allows only `http:` and `https:` URLs with no ASCII control
 * characters, no authority backslashes, and no embedded credentials
 * (`user:pass@host`). Returns the normalized URL string or `""`.
 */
export function safeExternalUrl(raw: unknown): string {
  if (typeof raw !== "string") return "";
  if (CONTROL_CHARS_RE.test(raw)) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (!HTTP_SCHEME_RE.test(trimmed)) return "";
  if (hasAuthorityBackslash(trimmed)) return "";
  try {
    const u = new URL(trimmed);
    if (u.protocol !== "https:" && u.protocol !== "http:") return "";
    if (u.username || u.password) return "";
    return u.toString();
  } catch {
    return "";
  }
}

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]", "::1"]);

export interface SafePluginPage {
  url: string;
  origin: string;
}

/**
 * Validate a localhost `own_page` plug-in screen URL before mounting an
 * `<iframe src sandbox="allow-scripts allow-forms allow-same-origin">`.
 *
 * Only allows `http:` / `https:` URLs on loopback hosts (`localhost`,
 * `127.0.0.1`, `[::1]`) with no control chars, authority backslashes, or
 * embedded credentials, whose origin is strictly distinct from the dashboard's
 * own origin (preventing sandbox escape via `allow-scripts` +
 * `allow-same-origin` into `window.parent` / `localStorage`).
 */
export function safePluginPageUrl(
  raw: unknown,
  currentOrigin?: string,
): SafePluginPage | null {
  const safe = safeExternalUrl(raw);
  if (!safe) return null;
  try {
    const u = new URL(safe);
    if (!LOOPBACK_HOSTS.has(u.hostname.toLowerCase())) return null;
    if (!u.origin || u.origin === "null") return null;
    const ownOrigin =
      currentOrigin !== undefined
        ? currentOrigin
        : typeof window !== "undefined"
          ? window.location.origin
          : "";
    if (!ownOrigin || u.origin === ownOrigin) return null;
    return { url: u.toString(), origin: u.origin };
  } catch {
    return null;
  }
}
