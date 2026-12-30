/**
 * Permanent static UI safety invariants across `dashboard/{app,components,lib}/**`.
 *
 * Enforces three security invariants with anti-vacuity floors and mutation-control
 * self-tests (runs in <50ms, CRLF-normalized at the reader):
 *
 *   (a) Every JSX opening tag with `target="_blank"` includes `noopener` in `rel`.
 *   (b) Every dynamic `${API_BASE}${var}...token=` URL guards `var` through
 *       `safeDaemonMediaPath(...)` or `safeDaemonAvatarPath(...)`.
 *   (c) Every `<iframe ... srcDoc=...>` sets `sandbox=` (never combining
 *       `allow-scripts` with `allow-same-origin`) and its defining file injects
 *       a `<meta http-equiv="Content-Security-Policy" ...>` tag.
 */

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const ROOT = resolve(__dirname, "..");
const SOURCE_DIRS = ["app", "components", "lib"] as const;
const SKIP_DIRS = new Set(["__tests__", "node_modules", ".next"]);

function readNormalized(abs: string): string {
  return readFileSync(abs, "utf8").replace(/\r\n/g, "\n");
}

function walkSourceFiles(): string[] {
  const out: string[] = [];
  function visit(dir: string) {
    for (const entry of readdirSync(dir)) {
      if (SKIP_DIRS.has(entry)) continue;
      const full = join(dir, entry);
      const st = statSync(full);
      if (st.isDirectory()) {
        visit(full);
      } else if (/\.(ts|tsx)$/.test(entry)) {
        out.push(full);
      }
    }
  }
  for (const d of SOURCE_DIRS) visit(join(ROOT, d));
  return out.sort();
}

/** Strip block and line comments while preserving line count and URLs in strings. */
function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "))
    .replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");
}

function lineNumberAt(src: string, index: number): number {
  let line = 1;
  for (let i = 0; i < index; i++) {
    if (src.charCodeAt(i) === 10) line += 1;
  }
  return line;
}

interface JsxTagMatch {
  tagName: string;
  raw: string;
  index: number;
}

/**
 * Scan JSX opening tags (`<tag ...>` / `<tag .../>`) respecting quoted strings,
 * template literals, and nested `{...}` JS expressions so arrow functions (`=>`)
 * or comparisons inside props never prematurely terminate a tag.
 */
function findJsxOpeningTags(src: string): JsxTagMatch[] {
  const tags: JsxTagMatch[] = [];
  const n = src.length;
  for (let i = 0; i < n; i++) {
    if (src[i] !== "<") continue;
    const prev = i > 0 ? src[i - 1] : " ";
    // Skip TypeScript generic arguments like `useState<string>()` or `Map<K, V>`.
    if (/[A-Za-z0-9_$)\]]/.test(prev)) continue;
    const nameMatch = /^<([A-Za-z][A-Za-z0-9_.-]*)(?=[\s/>])/.exec(src.slice(i, i + 80));
    if (!nameMatch) continue;
    const tagName = nameMatch[1];
    let j = i + nameMatch[0].length;
    let braceDepth = 0;
    let quote: string | null = null;
    let closed = false;
    while (j < n) {
      const ch = src[j];
      if (quote) {
        if (ch === "\\" && j + 1 < n) {
          j += 2;
          continue;
        }
        if (ch === quote) quote = null;
        j += 1;
        continue;
      }
      if (ch === '"' || ch === "'" || ch === "`") {
        quote = ch;
        j += 1;
        continue;
      }
      if (ch === "{") {
        braceDepth += 1;
        j += 1;
        continue;
      }
      if (ch === "}") {
        if (braceDepth > 0) braceDepth -= 1;
        j += 1;
        continue;
      }
      if (ch === ">" && braceDepth === 0) {
        closed = true;
        j += 1;
        break;
      }
      if (ch === "<" && braceDepth === 0) {
        // Not a valid JSX opening tag (e.g. comparison `a < b`).
        break;
      }
      j += 1;
    }
    if (closed) {
      tags.push({
        tagName,
        raw: src.slice(i, j),
        index: i,
      });
    }
  }
  return tags;
}

/** Invariant (a): every JSX opening tag with `target="_blank"` includes `noopener` in `rel`. */
export function scanTargetBlank(src: string): { total: number; violations: number[] } {
  if (!src.includes("_blank")) return { total: 0, violations: [] };
  const clean = stripComments(src);
  if (!clean.includes("_blank")) return { total: 0, violations: [] };
  let total = 0;
  const violations: number[] = [];
  for (const tag of findJsxOpeningTags(clean)) {
    if (!/\btarget\s*=\s*(?:"_blank"|'_blank'|\{[^}]*["']_blank["'][^}]*\})/.test(tag.raw)) {
      continue;
    }
    total += 1;
    const relMatch = /\brel\s*=\s*(?:"([^"]*)"|'([^']*)'|\{([^}]*)\})/.exec(tag.raw);
    const relVal = relMatch ? (relMatch[1] ?? relMatch[2] ?? relMatch[3] ?? "") : "";
    if (!/\bnoopener\b/.test(relVal)) {
      violations.push(lineNumberAt(clean, tag.index));
    }
  }
  return { total, violations };
}

/** Extract top-level template literals (keeping nested `${...}` intact). */
function findTemplateLiterals(src: string): Array<{ raw: string; index: number; line: number }> {
  const out: Array<{ raw: string; index: number; line: number }> = [];
  const n = src.length;
  let i = 0;
  while (i < n) {
    const ch = src[i];
    if (ch === '"' || ch === "'") {
      const q = ch;
      i += 1;
      while (i < n && src[i] !== q) {
        if (src[i] === "\\") i += 2;
        else i += 1;
      }
      i += 1;
      continue;
    }
    if (ch === "`") {
      const start = i;
      i += 1;
      const stack: number[] = [];
      while (i < n) {
        const c = src[i];
        if (c === "\\" && i + 1 < n) {
          i += 2;
          continue;
        }
        if (stack.length === 0) {
          if (c === "`") {
            i += 1;
            out.push({ raw: src.slice(start, i), index: start, line: lineNumberAt(src, start) });
            break;
          }
          if (c === "$" && src[i + 1] === "{") {
            stack.push(1);
            i += 2;
            continue;
          }
          i += 1;
        } else {
          if (stack[stack.length - 1] === -1) {
            if (c === "`") {
              stack.pop();
              i += 1;
              continue;
            }
            if (c === "$" && src[i + 1] === "{") {
              stack.push(1);
              i += 2;
              continue;
            }
            i += 1;
            continue;
          }
          if (c === '"' || c === "'") {
            const q = c;
            i += 1;
            while (i < n && src[i] !== q) {
              if (src[i] === "\\") i += 2;
              else i += 1;
            }
            i += 1;
            continue;
          }
          if (c === "`") {
            // Nested template literal inside ${...}
            stack.push(-1);
            i += 1;
            continue;
          }
          if (c === "{") {
            stack[stack.length - 1] += 1;
            i += 1;
            continue;
          }
          if (c === "}") {
            stack[stack.length - 1] -= 1;
            if (stack[stack.length - 1] === 0) stack.pop();
            i += 1;
            continue;
          }
          i += 1;
        }
      }
      continue;
    }
    i += 1;
  }
  return out;
}

/**
 * Invariant (b): every dynamic `${API_BASE}${expr}...token=` URL guards `expr`
 * with `safeDaemonMediaPath(` or `safeDaemonAvatarPath(` in its enclosing helper.
 * Static hardcoded daemon routes like `${API_BASE}/documents/file?...token=` are
 * distinct and unaffected.
 */
export function scanDynamicTokenUrls(src: string): { total: number; violations: number[] } {
  if (!src.includes("API_BASE") || !src.includes("token=")) return { total: 0, violations: [] };
  const clean = stripComments(src);
  if (!clean.includes("API_BASE") || !clean.includes("token=")) return { total: 0, violations: [] };
  let total = 0;
  const violations: number[] = [];
  for (const tpl of findTemplateLiterals(clean)) {
    const dynMatch = /\$\{\s*API_BASE\s*\}\$\{([^}]+)\}/.exec(tpl.raw);
    if (!dynMatch) continue;
    if (!/[?&]token=|\btoken=/.test(tpl.raw)) continue;
    total += 1;
    const expr = dynMatch[1].trim();
    // Case 1: inline guard `${API_BASE}${safeDaemonMediaPath(u)}...token=`
    if (/\bsafeDaemon(?:Media|Avatar)Path\s*\(/.test(expr)) continue;
    // Case 2: variable bound from guard within enclosing helper context (preceding 30 lines)
    const before = clean.slice(0, tpl.index);
    const prevLines = before.split("\n").slice(-30).join("\n");
    const identMatch = /^([A-Za-z_$][A-Za-z0-9_$]*)$/.exec(expr);
    if (identMatch) {
      const ident = identMatch[1].replace(/\$/g, "\\$");
      const assignRx = new RegExp(
        `(?:\\b(?:const|let|var)\\s+)?(?<![A-Za-z0-9_$])${ident}\\s*=\\s*safeDaemon(?:Media|Avatar)Path\\s*\\(`,
      );
      if (assignRx.test(prevLines)) continue;
    }
    violations.push(tpl.line);
  }
  return { total, violations };
}

/**
 * Invariant (c): every `<iframe ... srcDoc=...>` sets `sandbox=` (never combining
 * `allow-scripts` with `allow-same-origin`) and its file injects a CSP `<meta>`.
 */
export function scanSrcDocIframes(src: string): { total: number; violations: string[] } {
  if (!src.includes("srcDoc")) return { total: 0, violations: [] };
  const clean = stripComments(src);
  if (!clean.includes("srcDoc")) return { total: 0, violations: [] };
  let total = 0;
  const violations: string[] = [];
  const hasCspMeta =
    /<meta\b[^>]*http-equiv\s*=\s*["']Content-Security-Policy["']/i.test(clean);
  for (const tag of findJsxOpeningTags(clean)) {
    if (tag.tagName !== "iframe") continue;
    if (!/\bsrcDoc\s*=/.test(tag.raw)) continue;
    total += 1;
    const sandboxMatch = /\bsandbox\s*=\s*(?:"([^"]*)"|'([^']*)'|\{([^}]*)\})/.exec(tag.raw);
    if (!sandboxMatch) {
      violations.push(`line ${lineNumberAt(clean, tag.index)}: <iframe srcDoc> missing sandbox attribute`);
      continue;
    }
    const sandboxVal = sandboxMatch[1] ?? sandboxMatch[2] ?? sandboxMatch[3] ?? "";
    if (/\ballow-scripts\b/.test(sandboxVal) && /\ballow-same-origin\b/.test(sandboxVal)) {
      violations.push(`line ${lineNumberAt(clean, tag.index)}: <iframe srcDoc> combines allow-scripts with allow-same-origin`);
    }
    if (!hasCspMeta) {
      violations.push(`line ${lineNumberAt(clean, tag.index)}: file with <iframe srcDoc> missing Content-Security-Policy <meta>`);
    }
  }
  return { total, violations };
}

describe("UI safety invariants across dashboard/{app,components,lib}", () => {
  const files = walkSourceFiles();
  const sources = files.map((abs) => ({
    rel: relative(ROOT, abs).replace(/\\/g, "/"),
    src: readNormalized(abs),
  }));

  it("ANTI-VACUITY: walks production dashboard source files", () => {
    expect(sources.length).toBeGreaterThanOrEqual(800);
  });

  it('(a) every target="_blank" JSX tag includes rel="noopener"', () => {
    let total = 0;
    const violations: string[] = [];
    for (const { rel, src } of sources) {
      const res = scanTargetBlank(src);
      total += res.total;
      for (const line of res.violations) violations.push(`${rel}:${line}`);
    }
    expect(total, "anti-vacuity: expected >= 40 target=_blank sites").toBeGreaterThanOrEqual(40);
    expect(violations, `target="_blank" missing rel="noopener":\n${violations.join("\n")}`).toEqual([]);
  });

  it("(b) every dynamic ${API_BASE}${path}...token= URL is guarded by safeDaemonMediaPath / safeDaemonAvatarPath", () => {
    let total = 0;
    const violations: string[] = [];
    for (const { rel, src } of sources) {
      const res = scanDynamicTokenUrls(src);
      total += res.total;
      for (const line of res.violations) violations.push(`${rel}:${line}`);
    }
    expect(total, "anti-vacuity: expected >= 6 dynamic API_BASE token= sites").toBeGreaterThanOrEqual(6);
    expect(violations, `unguarded dynamic API_BASE token URLs:\n${violations.join("\n")}`).toEqual([]);
  });

  it("(c) every <iframe srcDoc> sets sandbox and defines a Content-Security-Policy <meta>", () => {
    let total = 0;
    const violations: string[] = [];
    for (const { rel, src } of sources) {
      const res = scanSrcDocIframes(src);
      total += res.total;
      for (const v of res.violations) violations.push(`${rel} (${v})`);
    }
    expect(total, "anti-vacuity: expected >= 2 <iframe srcDoc> sites").toBeGreaterThanOrEqual(2);
    expect(violations, `unsafe <iframe srcDoc> sites:\n${violations.join("\n")}`).toEqual([]);
  });
});

describe("mutation-control self-tests (prove every check catches real regressions)", () => {
  it("catches target=_blank without noopener (including multi-line tags, arrow handlers, and conditional expressions)", () => {
    const badMissingRel = `<a href={u} target="_blank" onClick={() => track()}>open</a>`;
    const badOnlyNoReferrer = `<a href={u}\n  target="_blank"\n  rel="noreferrer"\n>open</a>`;
    const badConditional = `<a href={u} target={ext ? "_blank" : undefined}>open</a>`;
    const goodWithArrow = `<a href={u} onClick={() => track()} target="_blank" rel="noopener noreferrer">open</a>`;
    const goodConditional = `<a href={u} target={ext ? "_blank" : undefined} rel={ext ? "noopener noreferrer" : undefined}>open</a>`;
    expect(scanTargetBlank(badMissingRel)).toEqual({ total: 1, violations: [1] });
    expect(scanTargetBlank(badOnlyNoReferrer)).toEqual({ total: 1, violations: [1] });
    expect(scanTargetBlank(badConditional)).toEqual({ total: 1, violations: [1] });
    expect(scanTargetBlank(goodWithArrow)).toEqual({ total: 1, violations: [] });
    expect(scanTargetBlank(goodConditional)).toEqual({ total: 1, violations: [] });
  });

  it("catches unguarded dynamic API_BASE token URLs and ignores static daemon routes", () => {
    const badRaw = "function f(u: string, t: string) { return `${API_BASE}${u}?token=${t}`; }";
    const badNested =
      "function f(u: string, t: string) {\n  return `${API_BASE}${u}?v=1${\n    t ? `&token=${t}` : ''\n  }`;\n}";
    const badBypassed =
      "function f(u: string, t: string) { const safe = safeDaemonMediaPath(u); return `${API_BASE}${u}?token=${t}`; }";
    const staticRoute =
      "function f(id: string, t: string) { return `${API_BASE}/documents/file?id=${id}&token=${t}`; }";
    const goodGuarded =
      "function f(u: string, t: string) { const safe = safeDaemonMediaPath(u); return `${API_BASE}${safe}?token=${t}`; }";
    const goodDollarIdent =
      "function f(u: string, t: string) { const $safe = safeDaemonMediaPath(u); return `${API_BASE}${$safe}?token=${t}`; }";

    expect(scanDynamicTokenUrls(badRaw).violations.length).toBe(1);
    expect(scanDynamicTokenUrls(badNested).violations.length).toBe(1);
    expect(scanDynamicTokenUrls(badBypassed).violations.length).toBe(1);
    expect(scanDynamicTokenUrls(staticRoute)).toEqual({ total: 0, violations: [] });
    expect(scanDynamicTokenUrls(goodGuarded)).toEqual({ total: 1, violations: [] });
    expect(scanDynamicTokenUrls(goodDollarIdent)).toEqual({ total: 1, violations: [] });
  });

  it("catches <iframe srcDoc> missing sandbox, unsafe sandbox combo, or missing CSP meta", () => {
    const missingSandbox = `<iframe srcDoc={html} />`;
    const missingCsp = `<iframe srcDoc={html} sandbox="allow-scripts" />`;
    const badCombo =
      `const csp = '<meta http-equiv="Content-Security-Policy" content="default-src \\'none\\'">';\n` +
      `<iframe srcDoc={html} sandbox="allow-scripts allow-same-origin" />`;
    const goodStrict =
      `const csp = '<meta http-equiv="Content-Security-Policy" content="default-src \\'none\\'">';\n` +
      `<iframe srcDoc={html} sandbox="" />`;

    expect(scanSrcDocIframes(missingSandbox).violations.length).toBe(1);
    expect(scanSrcDocIframes(missingCsp).violations.length).toBe(1);
    expect(scanSrcDocIframes(badCombo).violations.length).toBe(1);
    expect(scanSrcDocIframes(goodStrict)).toEqual({ total: 1, violations: [] });
  });
});
