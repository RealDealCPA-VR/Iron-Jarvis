/**
 * v1.604.0 (the team talks): a worker's question to its team lead is a step
 * in the worker's row, in plain words (never the tool's name).
 */
import { describe, expect, it } from "vitest";

import { BUILTIN_CARD_WORDS } from "@/lib/builtinToolWords";
import { RUN_TOOL_WORDS } from "@/lib/runWords";
import { builtinStepWords } from "@/lib/stepWords";

describe("a worker's question to the team lead, on screen", () => {
  it("is a step in plain words", () => {
    expect(builtinStepWords("ask_lead")).toEqual([
      "Asked the team lead a question",
      "Asking the team lead a question",
    ]);
  });

  it("has the same words in the run log and on a card", () => {
    expect(RUN_TOOL_WORDS.ask_lead?.did).toBe("Asked the team lead a question");
    expect(BUILTIN_CARD_WORDS.ask_lead).toBe("ask the team lead a question");
  });
});
