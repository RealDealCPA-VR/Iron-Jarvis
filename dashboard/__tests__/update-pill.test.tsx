import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, act, waitFor } from "@testing-library/react";
import { UpdatePill, type UpdatePillState } from "@/components/UpdatePill";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { NEXT_STEP_WORDS } from "@/components/chat/HomeReadiness";

afterEach(() => {
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
});

describe("Phase A UX polish — UpdatePill, instant ThemeSwitcher & HomeReadiness copy", () => {
  it("UpdatePill renders nothing until status is 'downloaded', then calls apply() on click", async () => {
    let listener: ((s: UpdatePillState) => void) | null = null;
    const apply = vi.fn().mockResolvedValue(undefined);
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {
      update: {
        getState: vi.fn().mockResolvedValue({ status: "idle" }),
        onState: (cb: (s: UpdatePillState) => void) => {
          listener = cb;
          return () => {
            listener = null;
          };
        },
        apply,
      },
    };

    render(<UpdatePill variant="sidebar" />);
    await waitFor(() => expect(listener).not.toBeNull());
    expect(screen.queryByTestId("update-ready-pill")).toBeNull();

    // Update finishes downloading: pill appears quietly with version + Restart
    act(() => {
      listener?.({ status: "downloaded", version: "1.784.0" });
    });
    const pill = await screen.findByTestId("update-ready-pill");
    expect(pill.textContent).toContain("v1.784.0 ready");
    expect(pill.textContent).toContain("Restart");
    // No border-* class so placing it inside sidebar-footer preserves the single-line foot rule.
    expect(/(^|\s)border(-[tb])?(\s|$)/.test(pill.className)).toBe(false);

    fireEvent.click(pill);
    await waitFor(() => expect(apply).toHaveBeenCalledTimes(1));
  });

  it("ThemeSwitcher switches themes instantaneously without spawning a blocking viewport modal", () => {
    render(<ThemeSwitcher />);
    const buttons = screen.getAllByRole("button");
    expect(buttons.length).toBeGreaterThan(1);
    fireEvent.click(buttons[1]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText(/reactor online/i)).toBeNull();
  });

  it("HomeReadiness first_session points at the box above (matching layout below composer)", () => {
    expect(NEXT_STEP_WORDS.first_session).toContain("in the box above");
    expect(NEXT_STEP_WORDS.first_session).not.toContain("in the box below");
  });
});
