/**
 * Cycle 8 Track 8C (`doer-c8-devices`) — Chrome add-on runtime pins for `C8-C9`.
 *
 * Verifies that the real Chrome add-on (`extensions/chrome/src/protocol.ts` +
 * `extensions/chrome/src/background/tabs.ts`) refuses `javascript:`, `data:`,
 * and `vbscript:` URLs — including mixed case, leading whitespace/tabs, and
 * embedded tabs/newlines — in `unsupportedScheme()`, `navigate()`, `createTab()`,
 * and `tabRow()`.
 */

import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const ADDON_DIR = resolve(process.cwd(), "..", "extensions", "chrome");
const ESBUILD_JS = join(ADDON_DIR, "node_modules", "esbuild", "lib", "main.js");
const BUILT_BG = join(ADDON_DIR, "dist", "background.js");

const BUILD_HINT =
  "Run `pnpm install --frozen-lockfile && node scripts/build.mjs` in extensions/chrome " +
  "(CI runs this before the dashboard suite).";

function bundleAddonModule(rel: string): Record<string, unknown> {
  expect(existsSync(ESBUILD_JS), `extensions/chrome esbuild missing. ${BUILD_HINT}`).toBe(true);
  expect(existsSync(BUILT_BG), `extensions/chrome/dist/background.js missing. ${BUILD_HINT}`).toBe(true);

  const req = createRequire(import.meta.url);
  const code = execFileSync(
    process.execPath,
    [
      "-e",
      [
        "const esbuild = require(process.argv[1]);",
        "const res = esbuild.buildSync({",
        "  entryPoints: [process.argv[2]],",
        "  bundle: true,",
        "  write: false,",
        "  format: 'cjs',",
        "  platform: 'node',",
        "  define: {",
        "    __IJ_DAEMON_WS__: JSON.stringify('ws://127.0.0.1:8787/browser/ws'),",
        "    __IJ_JARVIS_URL__: JSON.stringify('http://127.0.0.1:8788/computeruse'),",
        "  },",
        "});",
        "process.stdout.write(res.outputFiles[0].text);",
      ].join("\n"),
      ESBUILD_JS,
      join(ADDON_DIR, rel),
    ],
    { encoding: "utf8" },
  );
  const mod: { exports: Record<string, unknown> } = { exports: {} };
  new Function("require", "module", "exports", code)(req, mod, mod.exports);
  return mod.exports;
}

describe("C8-C9: Chrome add-on refuses javascript:, data:, and vbscript: schemes", () => {
  it("unsupportedScheme() and protocol.ts UNSUPPORTED_SCHEMES block executable and data schemes", () => {
    const protocolMod = bundleAddonModule("src/protocol.ts") as {
      UNSUPPORTED_SCHEMES: readonly string[];
    };
    const tabsMod = bundleAddonModule("src/background/tabs.ts") as {
      unsupportedScheme: (url: string) => string;
      tabRow: (tab: Record<string, unknown>, hostPermission: boolean) => { supported: boolean };
    };

    expect(protocolMod.UNSUPPORTED_SCHEMES).toContain("javascript:");
    expect(protocolMod.UNSUPPORTED_SCHEMES).toContain("data:");
    expect(protocolMod.UNSUPPORTED_SCHEMES).toContain("vbscript:");

    const cases: Array<[string, string]> = [
      ["javascript:alert(1)", "javascript:"],
      ["JAVASCRIPT:void(0)", "javascript:"],
      [" \t JavaScript:alert(1)", "javascript:"],
      ["java\tscript:alert(1)", "javascript:"],
      ["data:text/html,<script>alert(1)</script>", "data:"],
      ["\n\tDATA:text/html,hi", "data:"],
      ["vbscript:msgbox(1)", "vbscript:"],
      ["  VbScript:msgbox(1)", "vbscript:"],
    ];

    for (const [url, expected] of cases) {
      expect(tabsMod.unsupportedScheme(url)).toBe(expected);
      expect(tabsMod.tabRow({ id: 1, url, title: "x", active: true, windowId: 1, status: "complete" }, true).supported).toBe(
        false,
      );
    }

    // Ordinary web URL remains supported
    expect(tabsMod.unsupportedScheme("https://example.com/page")).toBe("");
    expect(
      tabsMod.tabRow(
        { id: 2, url: "https://example.com/page", title: "Example", active: true, windowId: 1, status: "complete" },
        true,
      ).supported,
    ).toBe(true);
  });

  it("navigate() and createTab() throw UNSUPPORTED_PAGE before calling chrome.tabs APIs", async () => {
    const g = globalThis as Record<string, unknown>;
    const savedChrome = g.chrome;
    try {
      let createCalls = 0;
      let updateCalls = 0;

      g.chrome = {
        tabs: {
          create: async () => {
            createCalls += 1;
            return { id: 1 };
          },
          update: async () => {
            updateCalls += 1;
            return { id: 1 };
          },
          get: async () => ({ id: 1, url: "https://example.com/", status: "complete" }),
          query: async () => [{ id: 1, url: "https://example.com/", active: true, status: "complete" }],
        },
      };

      const tabsMod = bundleAddonModule("src/background/tabs.ts") as {
        navigate: (params: Record<string, unknown>, hostPermission: boolean) => Promise<Record<string, unknown>>;
        createTab: (params: Record<string, unknown>, hostPermission: boolean) => Promise<Record<string, unknown>>;
      };

      for (const badUrl of [
        "javascript:alert(1)",
        " \t JavaScript:void(0)",
        "data:text/html,<script>alert(1)</script>",
        "DATA:text/plain,hello",
        "vbscript:msgbox(1)",
      ]) {
        await expect(tabsMod.navigate({ tab_id: 1, url: badUrl }, true)).rejects.toMatchObject({
          code: "UNSUPPORTED_PAGE",
        });
        await expect(tabsMod.createTab({ url: badUrl }, true)).rejects.toMatchObject({
          code: "UNSUPPORTED_PAGE",
        });
      }

      expect(createCalls).toBe(0);
      expect(updateCalls).toBe(0);
    } finally {
      g.chrome = savedChrome;
    }
  });
});
