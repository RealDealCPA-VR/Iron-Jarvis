/**
 * Next leaps 07-b: the sidebar's review asks "What shows it worked?", and
 * Save sends those checks with the steps (`record_save`'s `proof`), so a
 * schedule's run can say Done only when every one is true on the last page.
 *
 *  - a blank check is left out, a button check names its role, at most
 *    PROOF_MAX are sent, and each is cut to PROOF_VALUE_CHARS;
 *  - the review's own controls: Add a check, the kind, the words, Remove;
 *  - the page's sidebar has the section, labelled in plain words.
 *
 * Pinned against the add-on's own source (extensions/chrome/src/sidepanel).
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";

(globalThis as unknown as { chrome: unknown }).chrome = {
  runtime: { id: "test", sendMessage: async () => ({}) },
};

import {
  PROOF_MAX,
  PROOF_VALUE_CHARS,
  proofChecks,
  RecordingPanel,
} from "../../extensions/chrome/src/sidepanel/recording";

const HTML = readFileSync(resolve(__dirname, "../../extensions/chrome/src/sidepanel/sidepanel.html"), "utf8");

describe("what shows it worked (the checks sent with a recording)", () => {
  it("keeps the filled checks, names a button's role, and caps the list", () => {
    const out = proofChecks([
      { kind: "text_present", value: "  Report   sent " },
      { kind: "address_contains", value: "" },
      { kind: "element_present", value: "Download" },
      { kind: "not_a_kind", value: "x" },
    ]);
    expect(out).toEqual([
      { kind: "text_present", value: "Report sent" },
      { kind: "element_present", value: "Download", role: "button" },
    ]);
    const many = Array.from({ length: PROOF_MAX + 3 }, (_v, i) => ({ kind: "text_present", value: `w${i}` }));
    expect(proofChecks(many)).toHaveLength(PROOF_MAX);
    expect(proofChecks([{ kind: "text_present", value: "a".repeat(PROOF_VALUE_CHARS + 50) }])[0]!.value).toHaveLength(
      PROOF_VALUE_CHARS,
    );
  });

  it("the sidebar's review has the section in plain words", () => {
    expect(HTML).toContain("What shows it worked?");
    expect(HTML).toContain('id="review-proof-add"');
    expect(HTML).toContain(">Add a check<");
  });
});

describe("the review sends the checks with the steps", () => {
  beforeEach(() => {
    document.body.innerHTML = `
      <section id="review" hidden>
        <input id="review-name" /><input id="review-description" />
        <ol id="review-steps"></ol>
        <fieldset id="review-proof"><div id="review-proof-rows"></div>
          <button id="review-proof-add" type="button">Add a check</button></fieldset>
        <p id="review-note"></p>
        <button id="review-save" type="button">Save skill</button>
        <button id="review-discard" type="button">Discard</button>
      </section>`;
  });

  it("Add a check, its words, and Save send them as proof", async () => {
    const saved: Record<string, unknown>[] = [];
    const panel = new RecordingPanel({
      save: async (params) => {
        saved.push(params);
        return true;
      },
      say: () => {},
    });
    panel.openReview([
      { kind: "navigate", url: "https://reports.example/weekly" },
      { kind: "click", target: { role: "button", name: "Export" } },
    ]);
    (document.getElementById("review-name") as HTMLInputElement).value = "Export my report";
    (document.getElementById("review-proof-add") as HTMLButtonElement).click();
    (document.getElementById("review-proof-add") as HTMLButtonElement).click();
    const inputs = document.querySelectorAll<HTMLInputElement>("#review-proof-rows input");
    expect(inputs).toHaveLength(2);
    inputs[0]!.value = "Saved";
    inputs[0]!.dispatchEvent(new Event("input"));
    const kinds = document.querySelectorAll<HTMLSelectElement>("#review-proof-rows select");
    kinds[1]!.value = "address_contains";
    kinds[1]!.dispatchEvent(new Event("change"));
    inputs[1]!.value = "/done";
    inputs[1]!.dispatchEvent(new Event("input"));
    await panel.save();
    expect(saved).toHaveLength(1);
    expect(saved[0]!["proof"]).toEqual([
      { kind: "text_present", value: "Saved" },
      { kind: "address_contains", value: "/done" },
    ]);
  });

  it("Remove takes a check out, and Add a check stops at the cap", () => {
    const panel = new RecordingPanel({ save: async () => true, say: () => {} });
    panel.openReview([{ kind: "navigate", url: "https://reports.example/weekly" }]);
    const add = document.getElementById("review-proof-add") as HTMLButtonElement;
    for (let i = 0; i < PROOF_MAX + 2; i++) panel.addCheck();
    expect(document.querySelectorAll("#review-proof-rows .proof-row")).toHaveLength(PROOF_MAX);
    expect(add.disabled).toBe(true);
    (document.querySelector("#review-proof-rows .proof-row button") as HTMLButtonElement).click();
    expect(document.querySelectorAll("#review-proof-rows .proof-row")).toHaveLength(PROOF_MAX - 1);
    expect(add.disabled).toBe(false);
  });
});
