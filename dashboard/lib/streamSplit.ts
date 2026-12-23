/**
 * Where the FINISHED markdown of a streaming reply ends (v1.250.0, S-03).
 *
 * A streamed reply used to be re-parsed in full on every update, so the cost
 * of one more word grew with the length of the answer. Everything before the
 * last blank line that sits OUTSIDE a code fence is settled markdown and can
 * be rendered once (memoized); only the tail after it keeps changing.
 *
 * Returns the index where the tail begins, or 0 when nothing has settled.
 *
 * Two rules keep the rendering identical to a single parse:
 *   - the cut is always a BLANK LINE, so no block (a list, a table, a fenced
 *     code block) is ever split across the two renders;
 *   - the tail must hold real text, because the streaming caret is an
 *     `::after` on the last child and an empty tail would hang it on a blank
 *     line of its own.
 *
 * Lives in lib/ rather than in the chat page because a Next page module may
 * only export its route's own symbols.
 */
export function settledSplit(content: string): number {
  const len = content.length;
  if (len === 0) return 0;

  // Find the start offset of the last non-blank line without allocating an
  // array of every line on every 16ms streaming frame.
  let lastTextStart = -1;
  let lineEnd = len;
  while (lineEnd >= 0) {
    const nl = lineEnd === 0 ? -1 : content.lastIndexOf("\n", lineEnd - 1);
    const lineStart = nl + 1;
    let nonBlank = false;
    for (let j = lineStart; j < lineEnd; j += 1) {
      const ch = content.charCodeAt(j);
      if (ch !== 32 && ch !== 9 && ch !== 13) {
        nonBlank = true;
        break;
      }
    }
    if (nonBlank) {
      lastTextStart = lineStart;
      break;
    }
    if (nl < 0) break;
    lineEnd = nl;
  }
  if (lastTextStart <= 0) return 0;

  let fence = false;
  let lastBlank = 0;
  let lineStart = 0;
  let lineIndex = 0;
  while (lineStart <= len) {
    let nl = content.indexOf("\n", lineStart);
    const hasNl = nl >= 0;
    if (!hasNl) nl = len;
    // Skip leading whitespace (spaces/tabs/CR)
    let p = lineStart;
    while (p < nl) {
      const ch = content.charCodeAt(p);
      if (ch !== 32 && ch !== 9 && ch !== 13) break;
      p += 1;
    }
    const isBlank = p === nl;
    if (!isBlank && nl - p >= 3) {
      const c0 = content.charCodeAt(p);
      if ((c0 === 96 || c0 === 126) && content.charCodeAt(p + 1) === c0 && content.charCodeAt(p + 2) === c0) {
        fence = !fence;
      }
    }
    if (!fence && isBlank && lineIndex > 0 && lineStart < lastTextStart) {
      lastBlank = nl + 1;
    }
    if (!hasNl) break;
    lineStart = nl + 1;
    lineIndex += 1;
  }
  return lastBlank;
}

/** Special fence languages rendered as rich cards (DraftCard / ChartCard) by
 *  MarkdownPre rather than plain CodeBlock — never bypass Markdown for these. */
const SPECIAL_FENCE_LANGS = new Set(["chart", "draft", "email", "letter", "memo", "message", "reply", "slack", "note"]);

export interface OpenFenceSplit {
  /** Markdown lines before the opening fence (empty when the fence leads). */
  before: string;
  /** Info-string language token (e.g. "ts", "python", or ""). */
  lang: string;
  /** Raw code text streamed inside the unclosed fence so far. */
  code: string;
}

/**
 * If a streaming tail ends inside an UNCLOSED fenced code block (at least one
 * newline after the opening fence line), split it into `{ before, lang, code }`
 * so the caller can render `code` directly via `CodeBlock` without re-parsing
 * hundreds of streaming code lines through `remarkGfm` on every 16ms frame.
 *
 * Returns `null` when no code fence is open, when the fence is closed, or for
 * special card fences (`draft`, `chart`, `email`, etc.).
 */
export function splitOpenFence(tail: string): OpenFenceSplit | null {
  const len = tail.length;
  if (len < 4) return null;
  let openChar = 0;
  let openLen = 0;
  let openLineStart = -1;
  let codeStart = -1;
  let openLang = "";

  let lineStart = 0;
  while (lineStart <= len) {
    let nl = tail.indexOf("\n", lineStart);
    const hasNl = nl >= 0;
    if (!hasNl) nl = len;

    // Leading spaces (up to 3 per CommonMark fenced code block spec)
    let p = lineStart;
    while (p < nl && p - lineStart < 3 && tail.charCodeAt(p) === 32) p += 1;
    const ch = p < nl ? tail.charCodeAt(p) : 0;

    if (openChar === 0) {
      if ((ch === 96 || ch === 126) && nl - p >= 3) {
        let end = p;
        while (end < nl && tail.charCodeAt(end) === ch) end += 1;
        const run = end - p;
        if (run >= 3) {
          const info = tail.slice(end, nl).trim();
          // CommonMark: backtick info strings cannot contain backticks.
          if (ch !== 96 || !info.includes("`")) {
            openChar = ch;
            openLen = run;
            openLineStart = lineStart;
            codeStart = hasNl ? nl + 1 : -1;
            const firstToken = info.split(/\s+/)[0]?.toLowerCase() ?? "";
            openLang = firstToken;
          }
        }
      }
    } else if (ch === openChar) {
      let end = p;
      while (end < nl && tail.charCodeAt(end) === openChar) end += 1;
      if (end - p >= openLen) {
        let rest = end;
        while (rest < nl && (tail.charCodeAt(rest) === 32 || tail.charCodeAt(rest) === 9 || tail.charCodeAt(rest) === 13)) {
          rest += 1;
        }
        if (rest === nl) {
          // Properly closed fence — reset.
          openChar = 0;
          openLen = 0;
          openLineStart = -1;
          codeStart = -1;
          openLang = "";
        }
      }
    }

    if (!hasNl) break;
    lineStart = nl + 1;
  }

  if (openChar === 0 || codeStart < 0) return null;
  if (openLang && SPECIAL_FENCE_LANGS.has(openLang)) return null;
  const before = openLineStart > 0 ? tail.slice(0, openLineStart) : "";
  const code = tail.slice(codeStart);
  return { before, lang: openLang, code };
}
