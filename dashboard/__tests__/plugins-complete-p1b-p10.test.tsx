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
      if (path.endsWith("/reach") && body && typeof body === "object" && !(body as { approved?: boolean }).approved) {
        return { needs_approval: true, changed: false, reason: "Widening requires approval." };
      }
      return { ok: true, changed: true };
    }),
    post: vi.fn(async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      if (path === "/plugins/inspect") return H.inspectRes;
      if (path === "/plugins/add") return { added: true, name: "Tax Calc" };
      if (path.endsWith("/remove")) return { removed: true, undo_id: "tax-calc__123" };
      if (path.startsWith("/plugins/undo/")) return { restored: true };
      if (path.endsWith("/check-update")) {
        return { has_update: true, available_version: "1.0.1", changed_count: 1, notice: "A newer version exists (1.0.1): 1 file changed." };
      }
      if (path.endsWith("/update")) return { version: "1.0.1" };
      if (path === "/plugins/export") {
        return { folder: "C:/out/month-end", units: 2, scrubbed: { secrets: 1, clients: 1, paths: 1 } };
      }
      if (path.endsWith("/screen-ask")) return { ok: true, output: "answer ok", data: { n: 42 } };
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
        can_check_updates: true,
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
    const iframe = await screen.findByTestId("plugin-screen-iframe", {}, { timeout: 5000 });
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

  it("reach dropdown offers sealed/may_reach/this_pc (no invalid folder) and requires approval dialog when widening", async () => {
    render(<PluginsPage />);
    const reachSel = (await screen.findByTestId("plugin-reach-select-tax-calc")) as HTMLSelectElement;
    const vals = Array.from(reachSel.options).map((o) => o.value);
    expect(vals).toEqual(["sealed", "may_reach", "this_pc"]);

    // Switching to may_reach opens the host + approval dialog rather than blindly sending approved: true.
    fireEvent.change(reachSel, { target: { value: "may_reach" } });
    const dlg = await screen.findByTestId("plugin-reach-dialog");
    expect(dlg).toBeTruthy();
    expect(H.patches).toEqual([]);

    fireEvent.change(screen.getByTestId("plugin-reach-modal-hosts"), { target: { value: "api.example.com" } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("plugin-reach-approve"));
    });
    expect(H.patches).toContainEqual({
      path: "/plugins/kit/tax-calc/reach",
      body: { level: "may_reach", hosts: ["api.example.com"], approved: true },
    });
  });

  it("PluginScreenFrame verifies message source and posts jarvis:answer back to the iframe", async () => {
    render(<PluginsPage />);
    fireEvent.click(await screen.findByTestId("plugin-open-screen-tax-calc"));
    const iframe = (await screen.findByTestId("plugin-screen-iframe", {}, { timeout: 5000 })) as HTMLIFrameElement;

    const postedBack: unknown[] = [];
    const fakeFrameWin = { postMessage: (msg: unknown) => postedBack.push(msg) } as unknown as Window;
    Object.defineProperty(iframe, "contentWindow", { configurable: true, value: fakeFrameWin });

    // Message from a foreign source MUST be ignored.
    await act(async () => {
      window.dispatchEvent(new MessageEvent("message", { data: { type: "jarvis:ask", id: "x", tool: "read_file", args: {} }, source: window }));
    });
    expect(H.posts.filter((p) => p.path.endsWith("/screen-ask"))).toEqual([]);

    // Message from this iframe's contentWindow routes to screen-ask and replies via postMessage.
    await act(async () => {
      window.dispatchEvent(new MessageEvent("message", { data: { type: "jarvis:ask", id: "req-1", tool: "plugin_list", args: {} }, source: fakeFrameWin }));
    });
    expect(H.posts).toContainEqual({ path: "/plugins/tax-calc/screen-ask", body: { tool: "plugin_list", args: {} } });
    expect(postedBack).toContainEqual({
      type: "jarvis:answer",
      id: "req-1",
      ok: true,
      output: "answer ok",
      error: "",
      data: { n: 42 },
    });
  });

  it("supports P7 Check updates -> Apply update and P8 Export bundle dialog", async () => {
    render(<PluginsPage />);
    const checkBtn = await screen.findByTestId("plugin-check-update-tax-calc");
    await act(async () => {
      fireEvent.click(checkBtn);
    });
    expect(await screen.findByTestId("plugin-update-banner-tax-calc")).toBeTruthy();

    await act(async () => {
      fireEvent.click(screen.getByTestId("plugin-apply-update-tax-calc"));
    });
    expect(H.posts).toContainEqual({ path: "/plugins/tax-calc/update", body: { approved: true } });

    fireEvent.click(screen.getByTestId("plugins-export-open"));
    expect(await screen.findByTestId("plugins-export-dialog")).toBeTruthy();
    fireEvent.change(screen.getByTestId("plugins-export-name"), { target: { value: "Month End" } });
    fireEvent.change(screen.getByTestId("plugins-export-dir"), { target: { value: "C:/out/month-end" } });
    fireEvent.change(screen.getByTestId("plugins-export-skills"), { target: { value: "close-books" } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("plugins-export-submit"));
    });
    expect(H.posts).toContainEqual({
      path: "/plugins/export",
      body: {
        name: "Month End",
        description: "",
        out_dir: "C:/out/month-end",
        skills: ["close-books"],
        workflows: [],
        extensions: [],
      },
    });
  });
});
