/**
 * Synchronous scope flag telling `api.ts`'s `get()` to skip in-flight plain-GET
 * coalescing when `useApi` intentionally issues a fresh request (explicit
 * `reload()` or a stalled-poll recovery tick). Kept in its own leaf module so
 * test suites that mock `@/lib/api` need no extra exports.
 */
const freshPaths = new Set<string>();

export function withFreshGet<T>(path: string, fn: () => T): T {
  const already = freshPaths.has(path);
  freshPaths.add(path);
  try {
    return fn();
  } finally {
    if (!already) freshPaths.delete(path);
  }
}

export function isFreshGet(path: string): boolean {
  return freshPaths.has(path);
}
