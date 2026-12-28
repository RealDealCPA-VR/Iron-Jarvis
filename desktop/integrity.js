// Iron Jarvis — bundled-install integrity.
//
// WHY THIS EXISTS: the v1.124.0 auto-update once landed with
// resources/dashboard/node_modules cut off mid-extraction (the NSIS installer
// was interrupted — the downloaded installer itself was intact). The dashboard
// then crash-looped on "Cannot find module 'next'" for an hour with nothing
// telling the user the INSTALL was damaged, and recovery meant a manual
// reinstall. Existence-of-one-file checks can't catch this class of failure:
// today it was `next`, tomorrow it's an arbitrary file anywhere in the bundle.
//
// The fix is a full inventory: afterPack records every bundled file + its size
// into resources/install-manifest.json at build time; the packaged app verifies
// that inventory at boot BEFORE spawning anything, so a half-installed app
// repairs itself instead of crash-looping.
//
// Size + existence (no hashing): truncated extraction manifests as missing or
// short files, and hashing a multi-GB bundle on every boot is not acceptable.

const fs = require("fs");
const path = require("path");

const MANIFEST_NAME = "install-manifest.json";

// Runtime-mutable paths that must NOT be inventoried: Next's standalone server
// writes its ISR/image cache under .next/cache, so recording those files would
// make a healthy install verify as "damaged" later.
const EXCLUDE_RE = /(^|\/)\.next\/cache(\/|$)/;

function manifestPath(resourcesDir) {
  return path.join(resourcesDir, MANIFEST_NAME);
}

function walkFiles(dir, rel, files) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const abs = path.join(dir, entry.name);
    const key = rel ? `${rel}/${entry.name}` : entry.name;
    if (EXCLUDE_RE.test(key)) continue;
    if (entry.isDirectory()) {
      walkFiles(abs, key, files);
    } else if (entry.isFile()) {
      files[key] = fs.statSync(abs).size;
    }
  }
}

// Inventory the given subdirs of resourcesDir. Keys are resources-relative
// with forward slashes ("dashboard/node_modules/next/package.json").
function buildManifest(resourcesDir, subdirs, version) {
  const files = {};
  for (const sub of subdirs) {
    const dir = path.join(resourcesDir, sub);
    if (fs.existsSync(dir)) walkFiles(dir, sub, files);
  }
  return { version: version || null, files };
}

function realNative(p) {
  try {
    return typeof fs.realpathSync.native === "function"
      ? fs.realpathSync.native(p)
      : fs.realpathSync(p);
  } catch {
    return null;
  }
}

async function realNativeAsync(p) {
  try {
    return await fs.promises.realpath(p);
  } catch {
    return null;
  }
}

function isInsideDir(child, parent) {
  const cmp = (v) => (process.platform === "win32" ? v.toLowerCase() : v);
  const c = cmp(child);
  const p = cmp(parent);
  const prefix = p.endsWith(path.sep) ? p : p + path.sep;
  return c.startsWith(prefix);
}

function normalizedManifestEntries(manifest) {
  if (!manifest || typeof manifest !== "object") return null;
  const files = manifest.files;
  if (!files || typeof files !== "object" || Array.isArray(files)) return null;
  const entries = Object.entries(files);
  if (entries.length === 0) return null;
  return entries;
}

function resolveConfinedTarget(rootLex, key) {
  if (typeof key !== "string" || !key || key.includes("\0")) return null;
  if (
    key.startsWith("/") ||
    key.startsWith("\\") ||
    /^[A-Za-z]:/.test(key) ||
    path.isAbsolute(key) ||
    path.win32.isAbsolute(key) ||
    path.posix.isAbsolute(key)
  ) {
    return null;
  }
  const segs = key.split(/[\\/]+/);
  if (segs.some((s) => s === "" || s === "." || s === "..")) return null;
  const target = path.resolve(rootLex, key);
  if (!isInsideDir(target, rootLex)) return null;
  return target;
}

// Check every manifest entry against disk. Files that APPEARED since packing
// (runtime caches) are ignored — only recorded files can fail the check.
function verifyManifest(resourcesDir, manifest) {
  const entries = normalizedManifestEntries(manifest);
  if (!entries) {
    return { ok: false, checked: 0, missing: [MANIFEST_NAME], mismatched: [] };
  }
  const missing = [];
  const mismatched = [];
  let checked = 0;
  const rootLex = path.resolve(resourcesDir);
  const rootReal = realNative(rootLex);
  for (const [key, size] of entries) {
    checked += 1;
    const target = resolveConfinedTarget(rootLex, key);
    if (!target) {
      missing.push(key);
      continue;
    }
    let st;
    try {
      st = fs.statSync(target);
    } catch {
      missing.push(key);
      continue;
    }
    if (!st.isFile()) {
      missing.push(key);
      continue;
    }
    const targetReal = realNative(target);
    if (!rootReal || !targetReal || !isInsideDir(targetReal, rootReal)) {
      missing.push(key);
      continue;
    }
    if (typeof size !== "number" || !Number.isFinite(size) || size < 0 || st.size !== size) {
      mismatched.push(key);
    }
  }
  return { ok: missing.length === 0 && mismatched.length === 0, checked, missing, mismatched };
}

// Asynchronous non-blocking equivalent for background verification on repeat
// boots whose install stamp already passed a full synchronous check.
async function verifyManifestAsync(resourcesDir, manifest, concurrency = 64) {
  const entries = normalizedManifestEntries(manifest);
  if (!entries) {
    return { ok: false, checked: 0, missing: [MANIFEST_NAME], mismatched: [] };
  }
  const missing = [];
  const mismatched = [];
  const checked = entries.length;
  const rootLex = path.resolve(resourcesDir);
  const rootReal = await realNativeAsync(rootLex);
  const limit = Math.max(1, concurrency || 64);
  for (let i = 0; i < entries.length; i += limit) {
    const slice = entries.slice(i, i + limit);
    const results = await Promise.all(
      slice.map(async ([key, size]) => {
        const target = resolveConfinedTarget(rootLex, key);
        if (!target) return { key, status: "missing" };
        let st;
        try {
          st = await fs.promises.stat(target);
        } catch {
          return { key, status: "missing" };
        }
        if (!st.isFile()) return { key, status: "missing" };
        const targetReal = await realNativeAsync(target);
        if (!rootReal || !targetReal || !isInsideDir(targetReal, rootReal)) {
          return { key, status: "missing" };
        }
        if (typeof size !== "number" || !Number.isFinite(size) || size < 0 || st.size !== size) {
          return { key, status: "mismatched" };
        }
        return { key, status: "ok" };
      })
    );
    for (const r of results) {
      if (r.status === "missing") missing.push(r.key);
      else if (r.status === "mismatched") mismatched.push(r.key);
    }
  }
  return { ok: missing.length === 0 && mismatched.length === 0, checked, missing, mismatched };
}

module.exports = { MANIFEST_NAME, manifestPath, buildManifest, verifyManifest, verifyManifestAsync };
