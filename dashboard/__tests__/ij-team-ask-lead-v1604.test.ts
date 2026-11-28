/**
 * v1.604.0 (the team talks): a worker's question to its team lead is a step
 * in the worker's row, in plain words (never the tool's name).
 */
import { describe, expect, it } from "vitest";

import { BUILTIN_CARD_WORDS } from "@/lib/builtinToolWords";
import { AGENT_TOOL_NAMES } from "@/lib/runWords";
import { builtinStepWords } from "@/lib/stepWords";

describe("a worker's question to the team lead, on screen", () => {
  it("is a step in plain words", () => {
    expect(builtinStepWords("ask_lead")).toEqual([
      "Asked the team lead a question",
      "Asking the team lead a question",
    ]);
  });

  it("has the same words in the run log and on a card", () => {
    expect(AGENT_TOOL_NAMES).toContain("ask_lead");
    expect(BUILTIN_CARD_WORDS.ask_lead).toBe("ask the team lead a question");
  });

  // v1.606.0: a worker's note for the rest of its team.
  it("words a note for the team the same way", () => {
    expect(builtinStepWords("tell_team")).toEqual([
      "Added a note for the team",
      "Adding a note for the team",
    ]);
    expect(AGENT_TOOL_NAMES).toContain("tell_team");
    expect(BUILTIN_CARD_WORDS.tell_team).toBe("add a note for the team");
  });
});
