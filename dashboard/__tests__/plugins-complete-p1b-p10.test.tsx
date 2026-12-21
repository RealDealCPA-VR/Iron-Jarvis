/**
 * Plug-in plan P1b–P10 UI verification:
 *  - Per-project scope selector flips switches via PATCH /plugins/scope.
 *  - Add box inspects read-only, shows approval card, adds on confirm.
 *  - Installed bundle/screen opens in sealed iframe, removes with Undo banner.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";

const H = vi.hoisted(() => ({
  gets: [] as string[],
  patches: [] as { path: string; body: unknown }[],
  posts: [] as { path: string; body: unknown }[],
  read: {} as unknown,
  inspectRes: {} as unknown,
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    apiUrl: (p: string) => `http://127.0.0.1:8787${p}`,
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      return JSON.parse(JSON.stringify(H.read));
    }),
    patch: vi.fn(async (path: string, body: unknown) => {
      H.patches.push({ path, body });
      return { ok: true };
    }),
    post: vi.fn(async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      if (path === "/plugins/inspect") return H.inspectRes;
      if (path === "/plugins/add") return { added: true, name: "Tax Calc" };
      if (path.endsWith("/remove")) return { removed: true, undo_id: "tax-calc__123" };
      if (path.startsWith("/plugins/undo/")) return { restored: true };
      return { ok: true };
    }),
  };
});

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import type React from "react";
import PluginsPage from "@/app/plugins/page";

beforeEach(() => {
  H.gets = [];
  H.patches = [];
  H.posts = [];
  H.read = {
    plugins: [
      { kind: "extension", id: "ledger", name: "ledger", origin: "yours", on: true, switch: true, place: "/tools" },
    ],
    kinds: [{ kind: "extension", more: false }],
    skills_elsewhere: 0,
    skills_place: "/skills",
    unreadable: [],
    projects: [{ id: "proj-alpha", name: "Alpha Tax" }],
    kits: [
      {
        id: "tax-calc",
        name: "Tax Calc",
        version: "1.0.0",
        description: "Saved mini-app screen.",
        enabled: true,
        units: [{ kind: "screen", name: "tax-calc", path: "screens/tax-calc.html" }],
        reach: "sealed",
        has_previous_version: true,
      },
    ],
    screens: [
      {
        kit_id: "tax-calc",
        name: "tax-calc",
        kind: "saved_html",
        sandbox: "allow-scripts",
      },
    ],
    notices: [{ kind: "extension", id: "flaky", message: "'flaky' failed 5 times in a row.", created_at: "2026-12-21T00:00:00Z" }],
    popular: [],
  };
  H.inspectRes = {
    target: "C:/tmp/tax-calc.html",
    detected_kind: "artifact_screen",
    supported: true,
    id: "tax-calc",
    name: "Tax Calc",
    what_it_is: "Saved interactive mini-app screen.",
    gives: ["A sealed screen"],
    needs: [],
    installs_packages: 0,
    reach: { level: "sealed", hosts: [] },
    logins: "none",
    warnings: [],
  };
});
afterEach(() => cleanup());

describe("Plug-ins P1b-P10 UI controls", () => {
  it("switches an extension per project via PATCH /plugins/scope when a project is chosen", async () => {
    render(<PluginsPage />);
    const select = await screen.findByTestId("plugins-project-select");
    await act(async () => {
      fireEvent.change(select, { target: { value: "proj-alpha" } });
    });
    expect(H.gets).toContain("/plugins?project=proj-alpha");

    const sw = screen.getByRole("switch", { name: "Use ledger" });
    await act(async () => {
      fireEvent.click(sw);
    });
    expect(H.patches).toContainEqual({
      path: "/plugins/scope",
      body: { kind: "extension", id: "ledger", scope: "proj-alpha", enabled: false },
    });
  });

  it("inspects a target read-only, shows approval card, and adds only after confirm", async () => {
    render(<PluginsPage />);
    const input = await screen.findByTestId("plugin-inspect-input");
    fireEvent.change(input, { target: { value: "C:/tmp/tax-calc.html" } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("plugin-inspect-submit"));
    });

    const card = await screen.findByTestId("plugin-inspect-card");
    expect(card.textContent).toContain("Tax Calc");
    expect(card.textContent).toContain("Nothing has been installed or run yet.");

    await act(async () => {
      fireEvent.click(screen.getByTestId("plugin-confirm-add"));
    });
    expect(H.posts).toContainEqual({
      path: "/plugins/add",
      body: { target: "C:/tmp/tax-calc.html", approved: true },
    });
  });

  it("opens a saved screen in a sealed iframe and supports Remove + Undo", async () => {
    render(<PluginsPage />);
    const openBtn = await screen.findByTestId("plugin-open-screen-tax-calc");
    fireEvent.click(openBtn);
    const iframe = screen.getByTestId("plugin-screen-iframe");
    expect(iframe.getAttribute("sandbox")).toBe("allow-scripts");

    fireEvent.click(screen.getByRole("button", { name: "Close screen" }));

    await act(async () => {
      fireEvent.click(screen.getByTestId("plugin-remove-tax-calc"));
    });
    expect(await screen.findByTestId("plugins-undo-banner")).toBeTruthy();

    await act(async () => {
      fireEvent.click(screen.getByTestId("plugins-undo-btn"));
    });
    expect(H.posts).toContainEqual({ path: "/plugins/undo/tax-calc__123", body: {} });
  });
});
