/**
 * 2026-12-17 (the owner: "fix the thick bar above Other tools too").
 *
 * The bar was the app's own scrollbar lying SIDEWAYS under the coding-session
 * list. After an archive, the glow around "Archived (N)" (`.archive-ring`)
 * stayed in the page at `inset: -1px`, one pixel past the list's right edge
 * (measured: content 240 px in a 239 px box), so the list scrolled sideways.
 *
 * jsdom does no layout, so this pins the two causes in the source: the ring
 * sits inside its row and never grows past it, and the sidebar's list boxes
 * never scroll sideways whatever a row does.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const root = join(__dirname, "..");
// CI's Windows runners check out with CRLF: normalize at the reader.
const read = (p: string) => readFileSync(join(root, p), "utf8").replace(/\r\n/g, "\n");

function block(css: string, head: string): string {
  const at = css.indexOf(`${head} {`);
  expect(at, `${head} is in globals.css`).toBeGreaterThanOrEqual(0);
  return css.slice(at, css.indexOf("\n}", at));
}

describe("no sideways bar in the sidebar", () => {
  const css = read("app/globals.css");

  it("the Archived glow sits inside its row", () => {
    const ring = block(css, ".archive-ring");
    expect(ring).toMatch(/\n\s*inset:\s*0;/);
    expect(ring).not.toMatch(/inset:\s*-/);
  });

  it("the glow's animation never grows the ring past its row", () => {
    const frames = block(css, "@keyframes archive-ring");
    const scales = [...frames.matchAll(/scale\(([\d.]+)\)/g)].map((m) => Number(m[1]));
    expect(scales.length).toBeGreaterThan(0);
    for (const s of scales) expect(s).toBeLessThanOrEqual(1);
  });

  it("the coding-session list never scrolls sideways", () => {
    const src = read("components/harness/HarnessSidebar.tsx");
    const line = src.split("\n").find((l) => l.includes('data-testid="harness-session-groups"'));
    expect(line).toBeDefined();
    expect(line).toContain("overflow-x-hidden");
  });

  it("the sidebar's lists never scroll sideways", () => {
    const src = read("components/AppSidebar.tsx");
    const at = src.indexOf('data-testid="sidebar-lists"');
    expect(at).toBeGreaterThanOrEqual(0);
    // The className sits on the line just above the test id.
    const before = src.slice(src.lastIndexOf("<div", at), at);
    expect(before).toContain("overflow-y-auto");
    expect(before).toContain("overflow-x-hidden");
  });
});
