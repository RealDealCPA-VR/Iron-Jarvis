/**
 * Pure URL safety validators for external sign-in/docs links and localhost
 * plug-in page iframes (Cycle 17 Track 17D: C17-D1 & C17-D2).
 */

const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f]/;
const HTTP_SCHEME_RE = /^https?:\/\//i;

function hasInvalidAuthority(raw: string): boolean {
  const afterScheme = raw.replace(HTTP_SCHEME_RE, "");
  // Reject empty authority, triple-slash (`https:///...`), leading backslash,
  // or immediately terminated authority (`https://?...`, `https://#...`).
  if (!afterScheme || /^[/\\?#]/.test(afterScheme)) return true;
  const authorityEnd = afterScheme.search(/[/?#]/);
  const authority = authorityEnd === -1 ? afterScheme : afterScheme.slice(0, authorityEnd);
  // Reject backslashes (parser confusion) and any `@` userinfo marker
  // (including empty credentials such as `https://@evil.com` or `https://:@evil.com`).
  return !authority || authority.includes("\\") || authority.includes("@");
}

function effectivePort(u: URL): string {
  if (u.port) return u.port;
  if (u.protocol === "https:") return "443";
  if (u.protocol === "http:") return "80";
  return "";
}

/**
 * Validate an external web address before handing it to `window.open` or
 * `<a href>`. Allows only `http:` and `https:` URLs with no ASCII control
 * characters, no leading extra slashes, no authority backslashes, and no
 * userinfo/credentials (`user:pass@host` or `@host`). Returns the normalized
 * URL string or `""`.
 */
export function safeExternalUrl(raw: unknown): string {
  if (typeof raw !== "string") return "";
  if (CONTROL_CHARS_RE.test(raw)) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (!HTTP_SCHEME_RE.test(trimmed)) return "";
  if (hasInvalidAuthority(trimmed)) return "";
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
 * userinfo, whose origin and loopback port are strictly distinct from the
 * dashboard's own origin (preventing sandbox escape via `allow-scripts` +
 * `allow-same-origin` or mounting the dashboard on a loopback alias port).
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
    if (!ownOrigin || ownOrigin === "null") return null;
    let ownUrl: URL;
    try {
      ownUrl = new URL(ownOrigin);
    } catch {
      return null;
    }
    if (!ownUrl.origin || ownUrl.origin === "null") return null;
    if (u.origin === ownUrl.origin) return null;
    if (
      LOOPBACK_HOSTS.has(ownUrl.hostname.toLowerCase()) &&
      effectivePort(u) === effectivePort(ownUrl)
    ) {
      return null;
    }
    return { url: u.toString(), origin: u.origin };
  } catch {
    return null;
  }
}
