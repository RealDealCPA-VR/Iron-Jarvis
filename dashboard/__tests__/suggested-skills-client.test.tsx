/**
 * Next leaps 19-c, the review: a skill draft made for ONE client says whose
 * on the Skills page's Suggested skills card ("Used only in the folders of
 * Hartleys.", the daemon's own `client_line`), and a draft for everyone says
 * nothing of the kind. Driven through the REAL SuggestedSkills; only lib/api
 * is stubbed. Every name here is made up.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: vi.fn(async () => ({})),
    post: vi.fn(async () => ({})),
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});

import { SuggestedSkills } from "@/components/skills/SuggestedSkills";
import type { SkillProposal } from "@/lib/types";

afterEach(cleanup);

function proposal(extra: Partial<SkillProposal>): SkillProposal {
  return {
    id: "skp_1",
    kind: "create",
    skill_name: "survey-export-summary",
    description: "Turn a survey export into a summary sheet.",
    body_md: "---\nname: survey-export-summary\n---\n\n1. Read the export.\n",
    status: "pending",
    ...extra,
  };
}

function show(p: SkillProposal) {
  render(
    <SuggestedSkills
      overview={{ enabled: true, auto_approve: false, proposals: [p], stats: [] }}
      onRefresh={() => {}}
      onSkillsChanged={() => {}}
    />,
  );
}

describe("a skill draft for one client", () => {
  it("says whose, in the daemon's own words", () => {
    show(proposal({ client_line: "Used only in the folders of Hartleys." }));
    expect(screen.getByTestId("skill-client-line").textContent).toBe("Used only in the folders of Hartleys.");
  });

  it("a draft for everyone says nothing of the kind", () => {
    show(proposal({}));
    expect(screen.queryByTestId("skill-client-line")).toBeNull();
  });
});
