/**
 * The skill tryouts plan, release D1: "Teach this to Iron Jarvis" on a
 * Claude Code or Codex chat. The daemon's own words say what happens next.
 */
import { describe, expect, it } from "vitest";
import { TEACH_LABEL, TEACH_PATH, teachNote } from "@/lib/otherTools";

describe("teach this chat", () => {
  it("posts to the teach route under its plain name", () => {
    expect(TEACH_PATH).toBe("/skills/teach");
    expect(TEACH_LABEL).toBe("Teach this to Iron Jarvis");
  });

  it("shows the daemon's own words, and nothing for an answer without them", () => {
    expect(teachNote({ note: " Iron Jarvis will write a skill from this chat tonight. " })).toBe(
      "Iron Jarvis will write a skill from this chat tonight.",
    );
    expect(teachNote({ ok: true })).toBe("");
    expect(teachNote(null)).toBe("");
  });
});
