/**
 * Track 3 (M3.1 / M3.2): Managed Portable Runtimes UI and honest Sealed vs This PC reach copy.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  epoch: 0,
}));

vi.mock("@/lib/api", async (orig) => ({
  ...(await orig<object>()),
  get: H.get,
  post: H.post,
  patch: H.patch,
}));
vi.mock("@/lib/daemonEpoch", () => ({
  useDaemonEpoch: () => H.epoch,
}));

import { ApiError } from "@/lib/api";
import { PluginRuntimesCard } from "@/components/plugins/PluginRuntimesCard";
import { PluginsList } from "@/components/plugins/PluginsList";

const RUNTIMES_INITIAL = {
  runtimes: [
    {
      id: "node",
      label: "Node.js",
      status: "missing",
      version: null,
      pinned_version: "22.14.0",
      sha256_verified: false,
      managed_path: null,
      detail: "Not installed yet.",
    },
    {
      id: "python",
      label: "Python",
      status: "managed",
      version: "3.12.9",
      pinned_version: "3.12.9",
      sha256_verified: true,
      managed_path: "C:\\App\\runtimes\\python-3.12.9",
      detail: "Ready for plug-in scripts.",
    },
  ],
};

const RUNTIMES_AFTER_INSTALL = {
  runtimes: [
    {
      id: "node",
      label: "Node.js",
      status: "managed",
      version: "22.14.0",
      pinned_version: "22.14.0",
      sha256_verified: true,
      managed_path: "C:\\App\\runtimes\\node-22.14.0",
      detail: "Ready for plug-in scripts.",
    },
    RUNTIMES_INITIAL.runtimes[1],
  ],
};

beforeEach(() => {
  H.get.mockReset();
  H.post.mockReset();
  H.patch.mockReset();
  H.epoch = 0;
});

afterEach(() => {
  cleanup();
});

describe("PluginRuntimesCard (Track 3 M3.1)", () => {
  it("stays collapsed with zero network fetch on mount, then loads once on expand", async () => {
    const src = readFileSync(
      join(__dirname, "..", "components/plugins/PluginRuntimesCard.tsx"),
      "utf-8",
    );
    expect(src).not.toContain("@/app/chat/page");
    expect(src).not.toMatch(/ [—–] /);

    H.get.mockResolvedValueOnce(RUNTIMES_INITIAL);
    render(<PluginRuntimesCard />);

    // Collapsed by default: zero mount fetch (preserves /plugins 1-request mount contract).
    expect(H.get).not.toHaveBeenCalled();
    expect(screen.getByTestId("plugin-runtimes-toggle").getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByTestId("plugin-runtime-row-node")).toBeNull();
    expect(screen.getByText(/never changes your system PATH/i)).toBeTruthy();

    fireEvent.click(screen.getByTestId("plugin-runtimes-toggle"));
    expect(await screen.findByTestId("plugin-runtime-row-node")).toBeTruthy();
    expect(screen.getByTestId("plugin-runtime-status-node").textContent).toContain("Missing");
    expect(screen.getByTestId("plugin-runtime-status-python").textContent).toContain("Ready (managed)");
    expect(screen.getByText("SHA-256 verified")).toBeTruthy();
    expect(H.get).toHaveBeenCalledTimes(1);
    expect(H.get).toHaveBeenCalledWith("/plugins/runtimes");
  });

  it("requires explicit two-step approval before calling POST /plugins/runtimes/install", async () => {
    H.get
      .mockResolvedValueOnce(RUNTIMES_INITIAL)
      .mockResolvedValueOnce(RUNTIMES_AFTER_INSTALL);
    H.post.mockResolvedValueOnce({
      ok: true,
      version: "22.14.0",
      runtime: RUNTIMES_AFTER_INSTALL.runtimes[0],
    });

    render(<PluginRuntimesCard />);
    fireEvent.click(screen.getByTestId("plugin-runtimes-toggle"));
    fireEvent.click(await screen.findByTestId("plugin-runtime-install-open-node"));

    // Opening the approval card must NEVER trigger installation silently.
    const approval = await screen.findByTestId("plugin-runtime-approval-node");
    expect(approval.textContent).toContain("22.14.0");
    expect(approval.textContent).toContain("Verified by pinned SHA-256");
    expect(H.post).not.toHaveBeenCalled();

    // Cancel closes without calling POST.
    fireEvent.click(screen.getByTestId("plugin-runtime-install-cancel-node"));
    expect(screen.queryByTestId("plugin-runtime-approval-node")).toBeNull();
    expect(H.post).not.toHaveBeenCalled();

    // Confirm sends explicit approved: true and refreshes.
    fireEvent.click(screen.getByTestId("plugin-runtime-install-open-node"));
    fireEvent.click(await screen.findByTestId("plugin-runtime-install-confirm-node"));

    await waitFor(() =>
      expect(H.post).toHaveBeenCalledWith("/plugins/runtimes/install", {
        runtime: "node",
        approved: true,
      }),
    );
    expect((await screen.findByTestId("plugin-runtimes-success")).textContent).toContain(
      "Installed Node.js 22.14.0 (verified by pinned SHA-256).",
    );
    await waitFor(() =>
      expect(screen.getByTestId("plugin-runtime-status-node").textContent).toContain("Ready (managed)"),
    );
  });

  it("surfaces SHA-256 mismatch and paired-phone 403 refusals honestly", async () => {
    H.get.mockResolvedValueOnce(RUNTIMES_INITIAL);
    H.post
      .mockRejectedValueOnce(new ApiError("Open this on your PC.", 403, false, { code: "phone_refused" }))
      .mockResolvedValueOnce({ ok: false, error: "SHA-256 digest mismatch; staging files deleted." });

    render(<PluginRuntimesCard />);
    fireEvent.click(screen.getByTestId("plugin-runtimes-toggle"));
    fireEvent.click(await screen.findByTestId("plugin-runtime-install-open-node"));
    fireEvent.click(await screen.findByTestId("plugin-runtime-install-confirm-node"));

    expect((await screen.findByTestId("plugin-runtimes-error")).textContent).toContain(
      "Open this on your PC.",
    );

    fireEvent.click(screen.getByTestId("plugin-runtime-install-confirm-node"));
    await waitFor(() =>
      expect(screen.getByTestId("plugin-runtimes-error").textContent).toContain(
        "SHA-256 digest mismatch; staging files deleted.",
      ),
    );
  });

  it("recovers automatically on daemon epoch bump only while expanded", async () => {
    H.get
      .mockRejectedValueOnce(new Error("Iron Jarvis isn't responding"))
      .mockResolvedValueOnce(RUNTIMES_INITIAL);

    const { rerender } = render(<PluginRuntimesCard />);
    // While collapsed, an epoch bump must NOT issue a background fetch.
    H.epoch = 1;
    rerender(<PluginRuntimesCard />);
    expect(H.get).not.toHaveBeenCalled();

    // Expand -> first read fails -> next epoch bump recovers automatically.
    fireEvent.click(screen.getByTestId("plugin-runtimes-toggle"));
    expect(await screen.findByText("Iron Jarvis isn't responding")).toBeTruthy();

    H.epoch = 2;
    rerender(<PluginRuntimesCard />);
    expect(await screen.findByTestId("plugin-runtime-row-node")).toBeTruthy();
  });
});

describe("PluginsList honest Sealed vs This PC reach copy (Track 3 M3.2)", () => {
  it("explains OS-enforced Sealed room and This PC desktop automation honestly in the reach dialog", async () => {
    H.get.mockImplementation((url: string) => {
      if (url === "/plugins") {
        return Promise.resolve({
          plugins: [
            {
              kind: "extension",
              id: "tax-helper",
              name: "Tax Helper",
              origin: "yours",
              on: true,
              switch: true,
              place: "/tools",
              reach: "sealed",
              reach_hosts: [],
            },
          ],
          kinds: [{ kind: "extension", count: 1, more: false }],
          unreadable: [],
          skills_outside: 0,
          projects: [],
          kits: [],
          popular: [],
        });
      }
      if (url.startsWith("/plugins/")) return Promise.resolve({ items: [], keys: [], logs: [], entries: [] });
      return Promise.resolve({});
    });

    render(<PluginsList />);
    const reachBtn = await screen.findByTestId("plugin-row-reach-extension-tax-helper");
    fireEvent.click(reachBtn);

    const sealedNote = await screen.findByTestId("plugin-reach-sealed-note");
    expect(sealedNote.textContent).toContain("sealed room");
    expect(sealedNote.textContent).toContain("approved folder");
    expect(sealedNote.textContent).toContain("no internet");
    expect(sealedNote.textContent).toContain("refuse to run");

    fireEvent.change(screen.getByTestId("plugin-reach-modal-level"), { target: { value: "this_pc" } });
    const thisPcNote = await screen.findByTestId("plugin-reach-this-pc-note");
    expect(thisPcNote.textContent).toContain("not shut in");
    expect(thisPcNote.textContent).toContain("Excel or Word");
  });
});
