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

export const DEFAULT_DAEMON_MEDIA_PREFIXES = [
  "/creative/",
  "/documents/file",
  "/artifacts/",
] as const;

function matchesDaemonPrefix(pathname: string, prefixes: readonly string[]): boolean {
  return prefixes.some((prefix) =>
    prefix.endsWith("/")
      ? pathname.startsWith(prefix)
      : pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

/**
 * Validate a daemon-relative media/file path before appending `${API_BASE}` and
 * `?token=`. Rejects non-strings, control chars, backslashes, fragments (`#`),
 * protocol-relative (`//`), userinfo/host injection (`@evil`, `https://evil`),
 * and raw or percent-encoded dot-segment traversal (`..`, `%2e%2e`).
 */
export function safeDaemonMediaPath(
  raw: unknown,
  allowedPrefixes: readonly string[] = DEFAULT_DAEMON_MEDIA_PREFIXES,
): string {
  if (typeof raw !== "string") return "";
  if (CONTROL_CHARS_RE.test(raw)) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (!trimmed.startsWith("/") || trimmed.startsWith("//")) return "";
  if (trimmed.includes("\\") || trimmed.includes("#")) return "";
  const qIdx = trimmed.indexOf("?");
  const rawPath = qIdx === -1 ? trimmed : trimmed.slice(0, qIdx);
  for (const seg of rawPath.split("/")) {
    if (seg === "." || seg === "..") return "";
    let decoded = "";
    try {
      decoded = decodeURIComponent(seg);
    } catch {
      return "";
    }
    if (
      decoded === "." ||
      decoded === ".." ||
      decoded.includes("/") ||
      decoded.includes("\\") ||
      CONTROL_CHARS_RE.test(decoded)
    ) {
      return "";
    }
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed, "http://local");
  } catch {
    return "";
  }
  if (parsed.origin !== "http://local" || parsed.username || parsed.password || parsed.hash) {
    return "";
  }
  if (
    !matchesDaemonPrefix(rawPath, allowedPrefixes) ||
    !matchesDaemonPrefix(parsed.pathname, allowedPrefixes)
  ) {
    return "";
  }
  return trimmed;
}

const DAEMON_AVATAR_PATH_RE = /^\/agents\/[^/?#\\@]+\/avatar$/;
const ENCODED_TRAVERSAL_RE = /%2e|%2f|%5c/i;

/**
 * Validate a daemon-relative agent portrait path (`/agents/<slug>/avatar`)
 * before building `${API_BASE}${rel}?v=...&token=...`.
 */
export function safeDaemonAvatarPath(raw: unknown): string {
  if (typeof raw !== "string") return "";
  if (CONTROL_CHARS_RE.test(raw)) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (!DAEMON_AVATAR_PATH_RE.test(trimmed)) return "";
  if (trimmed.includes("..") || ENCODED_TRAVERSAL_RE.test(trimmed)) return "";
  const slug = trimmed.slice("/agents/".length, -"/avatar".length);
  if (!slug || slug === "." || slug === ".." || slug.includes("..")) return "";
  let decoded = "";
  try {
    decoded = decodeURIComponent(slug);
  } catch {
    return "";
  }
  if (
    !decoded ||
    decoded === "." ||
    decoded === ".." ||
    decoded.includes("..") ||
    decoded.includes("/") ||
    decoded.includes("\\") ||
    decoded.includes("@") ||
    decoded.includes("?") ||
    decoded.includes("#") ||
    CONTROL_CHARS_RE.test(decoded)
  ) {
    return "";
  }
  try {
    const parsed = new URL(trimmed, "http://local");
    if (
      parsed.origin !== "http://local" ||
      parsed.search ||
      parsed.hash ||
      !DAEMON_AVATAR_PATH_RE.test(parsed.pathname)
    ) {
      return "";
    }
  } catch {
    return "";
  }
  return trimmed;
}

const RASTER_DATA_URL_RE = /^data:image\/(?:png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/= ]+$/i;

/**
 * Validate a base64 raster data URL (`png`, `jpeg`, `jpg`, `webp`, `gif`).
 * Rejects SVG (`image/svg+xml`), control chars, and external URLs.
 */
export function safeRasterDataUrl(raw: unknown): string {
  if (typeof raw !== "string") return "";
  if (CONTROL_CHARS_RE.test(raw)) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  return RASTER_DATA_URL_RE.test(trimmed) ? trimmed : "";
}

function stripOptionalApiPrefix(pathname: string): string {
  return pathname.startsWith("/api/") ? pathname.slice(4) : pathname;
}

/**
 * Validate an `<img src>` handed to `AgentFace`. Allows only:
 * - safe relative `/agents/<slug>/avatar` or `/api/agents/<slug>/avatar` (with optional query),
 * - `http(s):` URLs on loopback, `window.location.origin`, or the validated
 *   `allowedApiBase` origin+prefix whose remaining path passes `safeDaemonAvatarPath`,
 * - local `blob:` URLs (loopback, own origin, or opaque `null`),
 * - base64 raster `data:image/(png|jpeg|jpg|webp|gif);base64,...`.
 * Rejects SVG data URLs, external hosts, userinfo injection, hashes, and `javascript:`.
 */
export function safeAvatarSrc(raw: unknown, allowedApiBase?: string): string {
  if (typeof raw !== "string") return "";
  if (CONTROL_CHARS_RE.test(raw)) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (/^data:/i.test(trimmed)) {
    return safeRasterDataUrl(trimmed);
  }
  if (/^blob:/i.test(trimmed)) {
    try {
      const parsed = new URL(trimmed);
      if (parsed.protocol !== "blob:") return "";
      const inner = trimmed.slice(5);
      if (/^null\/[^/?#\\]+$/i.test(inner)) return trimmed;
      const safeInner = safeExternalUrl(inner);
      if (!safeInner) return "";
      const innerUrl = new URL(safeInner);
      const ownOrigin = typeof window !== "undefined" ? window.location.origin : "";
      if (
        LOOPBACK_HOSTS.has(innerUrl.hostname.toLowerCase()) ||
        (ownOrigin && ownOrigin !== "null" && innerUrl.origin === ownOrigin)
      ) {
        return trimmed;
      }
      return "";
    } catch {
      return "";
    }
  }
  if (trimmed.startsWith("/")) {
    if (trimmed.startsWith("//") || trimmed.includes("\\") || trimmed.includes("#")) return "";
    const qIdx = trimmed.indexOf("?");
    const pathPart = qIdx === -1 ? trimmed : trimmed.slice(0, qIdx);
    if (!safeDaemonAvatarPath(stripOptionalApiPrefix(pathPart))) return "";
    try {
      const parsed = new URL(trimmed, "http://local");
      if (
        parsed.origin !== "http://local" ||
        parsed.hash ||
        !safeDaemonAvatarPath(stripOptionalApiPrefix(parsed.pathname))
      ) {
        return "";
      }
    } catch {
      return "";
    }
    return trimmed;
  }
  if (HTTP_SCHEME_RE.test(trimmed)) {
    const safeExt = safeExternalUrl(trimmed);
    if (!safeExt) return "";
    try {
      const parsed = new URL(safeExt);
      if (parsed.hash) return "";
      if (allowedApiBase) {
        const safeBase = safeExternalUrl(allowedApiBase);
        if (safeBase) {
          const baseUrl = new URL(safeBase);
          const basePath = baseUrl.pathname.replace(/\/+$/, "");
          if (parsed.origin === baseUrl.origin) {
            const remaining =
              basePath === ""
                ? parsed.pathname
                : parsed.pathname.startsWith(`${basePath}/`)
                  ? parsed.pathname.slice(basePath.length)
                  : "";
            if (remaining && safeDaemonAvatarPath(remaining)) {
              return safeExt;
            }
          }
        }
      }
      const ownOrigin = typeof window !== "undefined" ? window.location.origin : "";
      const isOwnOrLoopback =
        LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase()) ||
        (Boolean(ownOrigin) && ownOrigin !== "null" && parsed.origin === ownOrigin);
      if (isOwnOrLoopback && safeDaemonAvatarPath(stripOptionalApiPrefix(parsed.pathname))) {
        return safeExt;
      }
      return "";
    } catch {
      return "";
    }
  }
  return "";
}

/**
 * Validate a relative in-app navigation path before passing it to `<a href>`
 * or `router.push(...)`. Accepts only single-leading-slash paths with no
 * backslashes or ASCII control characters.
 */
export function safeInternalHref(raw: unknown): string {
  if (typeof raw !== "string") return "";
  if (CONTROL_CHARS_RE.test(raw)) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || trimmed.includes("\\")) return "";
  try {
    const parsed = new URL(trimmed, "http://local");
    if (parsed.origin !== "http://local" || !parsed.pathname.startsWith("/")) return "";
  } catch {
    return "";
  }
  return trimmed;
}
