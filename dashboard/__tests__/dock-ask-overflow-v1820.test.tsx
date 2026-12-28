/**
 * Regression pins for the large-batch DockAsk overflow bug:
 *
 * A 17-item `apply_changes` batch (with long wrapped Windows paths) inside
 * DockAsk expanded past the chat-card viewport, crushing the transcript
 * (`chat-scroll`) to 0px of visible content height and clipping the Allow /
 * Deny buttons completely off the bottom of the window.
 *
 * Pins:
 *  1. DockAsk bounds its height (`max-h-[min(55vh,520px)]`) with `flex-col`
 *     + `overflow-hidden`, keeps header (`Stop`) and footer (`dock-ask-box-note`)
 *     `shrink-0`, and scrolls its inner card inside `dock-ask-body`.
 *  2. ApprovalPreview caps long `PlanSteps` (`batch`/`plan`/`form`),
 *     `DiffBlock`, and `ContentBlock` lists with `max-h-56 overflow-y-auto`
 *     (matching CommandLine / CodeLines) while leaving short 2-3 row legacy
 *     cards untouched.
 *  3. `BatchSuggestCard` in `dashboard/app/chat/page.tsx` steps aside while
 *     `askInDock` is true so an unrelated pre-send banner does not eat vertical
 *     space above an active approval card.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const H = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock("@/lib/api", async (orig) => {
  const real = await orig<typeof import("@/lib/api")>();
  return { ...real, API_BASE: "http://localhost", ijToken: () => "", post: H.post };
});

import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { DockAsk } from "@/components/chat/DockAsk";
import { BATCH_TOOL, PREVIEW_LINES } from "@/lib/approvalPreview";
import type { DockAskItem } from "@/lib/dockAsk";

afterEach(() => {
  cleanup();
  H.post.mockReset();
});

function batchItem(count: number): DockAskItem {
  const changes = Array.from(
    { length: count },
    (_, i) =>
      `Rename C:\\Users\\Owner\\Downloads\\Review\\12.28.26-Client\\1099S_p${i + 1}_r90.jpg to ...\\Review\\12.28.26-Client\\_scratch\\1099S_p${i + 1}_r90.jpg`,
  );
  return {
    kind: "approval",
    id: "ap_batch_17",
    approval: {
      id: "ap_batch_17",
      callId: "call_17",
      tool: BATCH_TOOL,
      args: { changes, total: count },
      onceOnly: true,
      canAlways: false,
      why: "This moves 17 files in one batch.",
      reversible: true,
    },
  };
}

describe("DockAsk and ApprovalPreview height bounds", () => {
  it("bounds DockAsk with a scrollable body and keeps Stop, footer, and Allow/Deny reachable on a 17-item batch", () => {
    render(
      <DockAsk
        asks={[batchItem(17)]}
        onAnswerElicitation={vi.fn(async () => ({ ok: true }))}
        onDecideSampling={vi.fn(async () => true)}
        onStop={vi.fn()}
      />,
    );

    const dock = screen.getByTestId("dock-ask");
    expect(dock.className).toContain("flex-col");
    expect(dock.className).toContain("overflow-hidden");
    expect(dock.className).toMatch(/max-h-\[min\(55vh,520px\)\]/);

    const body = screen.getByTestId("dock-ask-body");
    expect(body.className).toContain("min-h-0");
    expect(body.className).toContain("flex-1");
    expect(body.className).toContain("overflow-y-auto");

    const stopRow = screen.getByTestId("dock-ask-stop").parentElement!;
    expect(stopRow.className).toContain("shrink-0");
    expect(screen.getByTestId("dock-ask-box-note").className).toContain("shrink-0");

    // Preview list scrolls internally both collapsed (12 items) and expanded (17 items).
    const plan = within(body).getByTestId("approval-plan");
    const list = within(plan).getByRole("list");
    expect(list.className).toContain("max-h-56");
    expect(list.className).toContain("overflow-y-auto");
    expect(within(list).getAllByTestId("approval-plan-step")).toHaveLength(PREVIEW_LINES);

    // Expanding to all 17 keeps the list bounded and keeps Allow / Deny buttons present.
    fireEvent.click(within(plan).getByTestId("approval-plan-toggle"));
    expect(within(list).getAllByTestId("approval-plan-step")).toHaveLength(17);
    expect(list.className).toContain("max-h-56");
    expect(list.className).toContain("overflow-y-auto");

    expect(within(body).getByRole("button", { name: "Allow once" })).toBeTruthy();
    expect(within(body).getByRole("button", { name: "Deny" })).toBeTruthy();
  });

  it("scroll-caps long diffs and file writes while leaving short 2-3 row previews unchanged", () => {
    const longLines = Array.from({ length: 14 }, (_, i) => `line ${i + 1}`).join("\n");
    const { rerender } = render(
      <ApprovalCard
        approval={{
          id: "ap_write_long",
          callId: "c_wl",
          tool: "write_file",
          args: { path: "notes.txt", content: longLines },
          why: "Saves a note.",
        }}
      />,
    );
    const longPre = screen.getByTestId("approval-content").querySelector("pre")!;
    expect(longPre.className).toContain("max-h-56");
    expect(longPre.className).toContain("overflow-y-auto");

    rerender(
      <ApprovalCard
        approval={{
          id: "ap_edit_long",
          callId: "c_el",
          tool: "edit_file",
          args: {
            path: "notes.txt",
            old: Array.from({ length: 10 }, (_, i) => `old ${i}`).join("\n"),
            new: Array.from({ length: 10 }, (_, i) => `new ${i}`).join("\n"),
          },
          why: "Edits a note.",
        }}
      />,
    );
    const diffGroup = screen.getByTestId("approval-diff").querySelector('[role="group"]')!;
    expect(diffGroup.className).toContain("max-h-56");
    expect(diffGroup.className).toContain("overflow-y-auto");

    // Short 2-step plan keeps the legacy non-scrolling classes untouched.
    rerender(
      <ApprovalCard
        approval={{
          id: "ap_plan_short",
          callId: "c_ps",
          tool: "approve_plan",
          args: { steps: ["Read", "Write"] },
        }}
      />,
    );
    const shortList = within(screen.getByTestId("approval-plan")).getByRole("list");
    expect(shortList.className).not.toContain("max-h-56");
    expect(shortList.className).not.toContain("overflow-y-auto");
  });

  it("steps BatchSuggestCard aside while an approval/question is active in DockAsk", () => {
    const src = readFileSync(
      join(__dirname, "..", "app", "chat", "page.tsx"),
      "utf8",
    ).replace(/\r\n/g, "\n");
    expect(src).toMatch(/batchPreview\s*&&\s*batchDismissed\s*!==\s*batchPreview\.folder\s*&&\s*!askInDock/);
  });
});
