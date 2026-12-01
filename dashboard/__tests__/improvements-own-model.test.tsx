/**
 * The skill tryouts plan, release C: the offer to use the owner's own model
 * for a skill. Its two answers are the daemon's own paths, and the page
 * accepts them (an address it did not list would be no button at all).
 */
import { describe, expect, it } from "vitest";
import { acceptedWords, isDecisionPath } from "@/lib/improvements";

describe("the own-model offer", () => {
  it("accepts the offer's own two addresses and nothing beside them", () => {
    expect(isDecisionPath("/skills/proposals/skp_0123456789ab/own-model/accept")).toBe(true);
    expect(isDecisionPath("/skills/proposals/skp_0123456789ab/own-model/decline")).toBe(true);
    expect(isDecisionPath("/skills/proposals/skp_0123456789ab/own-model/delete")).toBe(false);
    expect(isDecisionPath("/skills/proposals/a\..\b/own-model/accept")).toBe(false);
  });

  it("says what Yes did in plain words", () => {
    expect(acceptedWords("own_model")).toBe("The skill uses your own model now.");
  });
});
