/**
 * Next leaps 07-a (review S7): the chat page's approval card never offers
 * "Allow for this tab" for a call in the Jarvis browser. The daemon keeps no
 * tab grant there (`tab_grant_covers` answers False for it, and each change
 * in it asks every time), so the button would promise what is never kept.
 * The same call in Your browser still offers it.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  ApiError: class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  },
  post: async () => ({ ok: true }),
}));

import { ApprovalCard } from "@/components/chat/ApprovalCard";

const IN_JARVIS = {
  id: "apr_j",
  callId: "c1",
  tool: "browser_scroll",
  args: { direction: "down", browser: "jarvis" },
};
const IN_YOURS = { ...IN_JARVIS, id: "apr_y", args: { direction: "down", browser: "yours" } };

afterEach(() => cleanup());

describe("Allow for this tab is never offered in the Jarvis browser (07-a)", () => {
  it("a Jarvis browser call shows no tab button and no tab note", () => {
    render(<ApprovalCard approval={IN_JARVIS} />);
    expect(screen.queryByTestId("approval-tab")).toBeNull();
    expect(screen.queryByTestId("approval-tab-note")).toBeNull();
    expect(screen.getByRole("button", { name: /allow once/i })).toBeTruthy();
  });

  it("the same call in Your browser still offers it", () => {
    render(<ApprovalCard approval={IN_YOURS} />);
    expect(screen.getByTestId("approval-tab").textContent).toContain("Allow for this tab");
  });
});
