/**
 * H-33 part C1 (38-c's validator): a row pointed at is named by the first
 * words of its first cell, but the cell ITSELF was never checked against the
 * page capture's skip rules: a first cell marked `aria-hidden`, `hidden`,
 * `display: none` or `data-no-page-context` named the row with the words
 * inside it (a code, say), read through its children. Now a skipped first
 * cell never names the row; the next cell does.
 */
import { afterEach, describe, expect, it } from "vitest";
import { pointedFrom } from "@/lib/pageContext";

const HIDDEN = "HIDDEN-H33-WORDS";

afterEach(() => {
  document.body.innerHTML = "";
});

function row(firstCell: string): HTMLTableRowElement {
  document.body.innerHTML = `
    <main>
      <h1>Schedules</h1>
      <table><tbody>
        <tr id="the-row">${firstCell}<td><span>Weekly report</span><span>Mondays at 9</span></td></tr>
      </tbody></table>
    </main>`;
  return document.getElementById("the-row") as HTMLTableRowElement;
}

describe("a row's skipped first cell never names it", () => {
  it.each([
    ["aria-hidden", `<td aria-hidden="true"><span>${HIDDEN}</span></td>`],
    ["hidden", `<td hidden><span>${HIDDEN}</span></td>`],
    ["display: none", `<td style="display: none"><span>${HIDDEN}</span></td>`],
    ["data-no-page-context", `<td data-no-page-context><span>${HIDDEN}</span></td>`],
  ])("%s", (_how, cell) => {
    const pointed = pointedFrom(row(cell), document);
    expect(pointed).not.toBeNull();
    expect(pointed!.name).toBe("Weekly report");
    expect(JSON.stringify(pointed)).not.toContain(HIDDEN);
  });

  it("a first cell that is shown names the row (control)", () => {
    const pointed = pointedFrom(row(`<td><span>Shown first</span></td>`), document);
    expect(pointed!.name).toBe("Shown first");
  });
});
