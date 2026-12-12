/**
 * Line diff (v1.297.0 — lifted out of `components/chat/DocPreview.tsx`, where
 * it was born in v1.166.0 as "changes since you last previewed").
 *
 * Three surfaces now read it: the document preview's refresh/compare views,
 * an agent's instructions history (`AgentFiles`) and the reflection coach's
 * before→after proposals (`AgentCoach`). A pure module, no React, so the
 * agents room does not drag the preview panel (and react-markdown) into its
 * chunk just to draw two colours of line.
 */

/** One line of the diff view. `same` lines are kept for reading context. */
export interface DiffLine {
  kind: "same" | "added" | "removed";
  text: string;
}

/** The most lines either side of the quadratic LCS table may hold. */
const LCS_MAX = 1500;

/** Line diff: unchanged lines interleaved with removed (prev-only) and added
 *  (next-only) lines, in document order. Every line of both sides appears
 *  exactly once.
 *
 *  34-b review: a long text is no longer all "changed". The lines the two
 *  sides share at the start and at the end are set aside first as `same`; a
 *  middle of at most 1500 lines a side goes through the classic LCS table; a
 *  longer middle is cut at the lines that occur exactly once on each side and
 *  in the same order (the longest such chain), and each piece between them is
 *  diffed the same way. Only a piece over 1500 lines a side with no such line
 *  in it degrades to remove-all/add-all — coarser, never wrong. The canvas
 *  compares whole versions of long documents this way, and every other
 *  caller gets the same. */
export function diffLines(prev: string[], next: string[]): DiffLine[] {
  let head = 0;
  while (head < prev.length && head < next.length && prev[head] === next[head]) head++;
  let tail = 0;
  while (
    tail < prev.length - head &&
    tail < next.length - head &&
    prev[prev.length - 1 - tail] === next[next.length - 1 - tail]
  ) {
    tail++;
  }
  const out: DiffLine[] = [];
  for (let i = 0; i < head; i++) out.push({ kind: "same", text: prev[i] });
  append(out, middleLines(prev.slice(head, prev.length - tail), next.slice(head, next.length - tail)));
  for (let i = prev.length - tail; i < prev.length; i++) out.push({ kind: "same", text: prev[i] });
  return out;
}

/** Push every line of `more` onto `out` (no spread: a long text would pass
 *  too many arguments). */
function append(out: DiffLine[], more: DiffLine[]): void {
  for (const l of more) out.push(l);
}

/** Remove-all/add-all: the coarse answer, still every line once. */
function coarseLines(prev: string[], next: string[]): DiffLine[] {
  return [
    ...prev.map((text) => ({ kind: "removed" as const, text })),
    ...next.map((text) => ({ kind: "added" as const, text })),
  ];
}

/** The diff of the middle `diffLines` could not set aside. */
function middleLines(prev: string[], next: string[]): DiffLine[] {
  if (!prev.length || !next.length) return coarseLines(prev, next);
  if (prev.length <= LCS_MAX && next.length <= LCS_MAX) return lcsLines(prev, next);
  return anchoredLines(prev, next);
}

/** A long middle, cut at the lines that occur once on each side, in order. */
function anchoredLines(prev: string[], next: string[]): DiffLine[] {
  const once = (lines: string[]) => {
    const at = new Map<string, number>();
    lines.forEach((l, i) => at.set(l, at.has(l) ? -1 : i));
    return at;
  };
  const inPrev = once(prev);
  const inNext = once(next);
  const pairs: Array<[number, number]> = [];
  prev.forEach((l, i) => {
    const j = inNext.get(l);
    if (inPrev.get(l) === i && j !== undefined && j >= 0) pairs.push([i, j]);
  });
  const chain = risingChain(pairs);
  if (!chain.length) return coarseLines(prev, next);
  const out: DiffLine[] = [];
  let i0 = 0;
  let j0 = 0;
  for (const [i, j] of chain) {
    append(out, diffLines(prev.slice(i0, i), next.slice(j0, j)));
    out.push({ kind: "same", text: prev[i] });
    i0 = i + 1;
    j0 = j + 1;
  }
  append(out, diffLines(prev.slice(i0), next.slice(j0)));
  return out;
}

/** The longest chain of pairs (ordered by their first index) whose second
 *  index rises too: patience sorting, O(n log n). */
function risingChain(pairs: Array<[number, number]>): Array<[number, number]> {
  const tails: number[] = [];
  const before = new Int32Array(pairs.length).fill(-1);
  pairs.forEach(([, j], p) => {
    let lo = 0;
    let hi = tails.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (pairs[tails[mid]][1] < j) lo = mid + 1;
      else hi = mid;
    }
    if (lo > 0) before[p] = tails[lo - 1];
    tails[lo] = p;
  });
  const chain: Array<[number, number]> = [];
  for (let p = tails.length ? tails[tails.length - 1] : -1; p >= 0; p = before[p]) chain.push(pairs[p]);
  return chain.reverse();
}

/** Classic LCS over two short texts (at most LCS_MAX lines a side). */
function lcsLines(prev: string[], next: string[]): DiffLine[] {
  const m = prev.length;
  const n = next.length;
  // lcs[i][j] = LCS length of prev[i:] vs next[j:]
  const lcs: Uint32Array[] = Array.from(
    { length: m + 1 },
    () => new Uint32Array(n + 1),
  );
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      lcs[i][j] =
        prev[i] === next[j]
          ? lcs[i + 1][j + 1] + 1
          : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (prev[i] === next[j]) {
      out.push({ kind: "same", text: prev[i] });
      i++;
      j++;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      out.push({ kind: "removed", text: prev[i] });
      i++;
    } else {
      out.push({ kind: "added", text: next[j] });
      j++;
    }
  }
  while (i < m) out.push({ kind: "removed", text: prev[i++] });
  while (j < n) out.push({ kind: "added", text: next[j++] });
  return out;
}

/** Split a text into the lines `diffLines` compares — CRLF-tolerant, so an
 *  instructions file saved on Windows diffs against one typed in a browser
 *  textarea without every line reading as changed. */
export function textLines(text: string | null | undefined): string[] {
  return (text ?? "").split(/\r?\n/);
}

/** The diff of two texts, line by line. */
export function diffTexts(before: string | null | undefined, after: string | null | undefined): DiffLine[] {
  return diffLines(textLines(before), textLines(after));
}
