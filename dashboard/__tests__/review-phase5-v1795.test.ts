import { describe, expect, it } from "vitest";
import { chatLabel, kindLabel, kindTone } from "@/lib/fleet";

describe("v1.795.0 first-class local engine badges (oMLX, TensorFold, Strata)", () => {
  it("maps kindLabel, kindTone, and chatLabel cleanly for omlx, tensorfold, and strata", () => {
    expect(kindLabel("omlx")).toBe("oMLX");
    expect(kindLabel("tensorfold")).toBe("TensorFold");
    expect(kindLabel("strata")).toBe("Strata");

    expect(kindTone("omlx")).toBe("violet");
    expect(kindTone("tensorfold")).toBe("cyan");
    expect(kindTone("strata")).toBe("cyan");

    expect(chatLabel({ protocol: "openai", kind: "omlx" })).toBe("oMLX");
    expect(chatLabel({ protocol: "openai", kind: "tensorfold" })).toBe("TensorFold");
    expect(chatLabel({ protocol: "openai", kind: "strata" })).toBe("Strata");

    // Saved Anthropic protocol still wins over detected kind.
    expect(chatLabel({ protocol: "anthropic", kind: "omlx" })).toBe("Anthropic");
  });
});
