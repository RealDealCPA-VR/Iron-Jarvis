/**
 * ONE "Local models" row in the chat's model menu (2026-12-15).
 *
 * The owner, a screenshot of the chat's menu: two "Your model server" rows,
 * "Custom endpoint", a Mac Studio row and OpenCode, all local. "All local
 * models should simply be behind one option." The catalog below has the
 * shape the installed app's GET /models sent that day: the Settings slot
 * `custom` and its model-server twin `fleet-custom` (the same server, read
 * twice), two more model servers, OpenCode, and the cloud rows.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import {
  LOCAL_GROUP_ID,
  LOCAL_GROUP_LABEL,
  ModelMenu,
  foldLocalRepeats,
  localGroupRows,
  providersWithLocalGroup,
} from "@/components/chat/ModelMenu";
import type { ModelOption } from "@/lib/types";

const row = (provider: string, model: string, extra: Partial<ModelOption> = {}): ModelOption =>
  ({ provider, model, kind: "local", available: true, inherited_from: null, on_this_network: true, ...extra }) as ModelOption;

const MAC = "fleet-deepseek-v4-1-flash-mac-studio";
const RTX = "fleet-swift-qwen4-35b-a3b-rtx";

const CATALOG: ModelOption[] = [
  row("claude-cli", "claude-opus-5-5", { kind: "cli", label: "Opus 5.5", on_this_network: false }),
  row("custom", "glm-5.3-flash"),
  row("opencode-cli", "spark/fleet"),
  row("custom", "vision"),
  row("custom", "frontier", { on_this_network: false }),
  row("fleet-custom", "glm-5.3-flash", { name: "Custom endpoint", source: "endpoint" }),
  row("fleet-custom", "vision", { name: "Custom endpoint", source: "endpoint" }),
  row("fleet-custom", "frontier", { name: "Custom endpoint", source: "endpoint", on_this_network: false }),
  row(RTX, "Swift-Qwen4-35B-A3B (RTX)", { name: "Swift-Qwen4-35B-A3B (RTX)", source: "endpoint" }),
  row(MAC, "deepseek-v4.1-flash", { name: "DeepSeek V4.1 Flash (Mac Studio)", source: "endpoint" }),
  row("openrouter", "minimax/minimax-m4", { kind: "api", on_this_network: false }),
];

afterEach(() => cleanup());

function menu(extra: { choice?: string; oneLocalGroup?: boolean; onPick?: (v: string) => void } = {}) {
  render(
    <ModelMenu
      open
      onOpenChange={() => {}}
      choice={extra.choice ?? ""}
      models={CATALOG}
      trigger={{ text: "default model", raw: "", isDefault: false }}
      onPick={extra.onPick ?? (() => {})}
      oneLocalGroup={extra.oneLocalGroup ?? true}
    />,
  );
  return screen.getByTestId("model-menu-list");
}

describe("the chat's model menu: one row for your own models", () => {
  it("lists each local model once: a model server's copy of a Settings slot and OpenCode are left out", () => {
    const { models, alias, hidden } = foldLocalRepeats(CATALOG);
    const values = models.map((m) => `${m.provider}::${m.model}`);
    expect(values.filter((v) => v.startsWith("fleet-custom::"))).toEqual([]);
    expect(values).not.toContain("opencode-cli::spark/fleet");
    expect(alias["fleet-custom::glm-5.3-flash"]).toBe("custom::glm-5.3-flash");
    expect(hidden.has("opencode-cli::spark/fleet")).toBe(true);
    // The rest are untouched.
    expect(values).toContain(`${MAC}::deepseek-v4.1-flash`);
    expect(values).toContain("openrouter::minimax/minimax-m4");
  });

  it("keeps OpenCode when it is the only way to a local model", () => {
    const only = [row("opencode-cli", "spark/fleet"), CATALOG[0]];
    expect(foldLocalRepeats(only).models.map((m) => m.provider)).toContain("opencode-cli");
  });

  it("keeps OpenCode set up with a cloud model: it repeats none of your own", () => {
    const cloud = [...CATALOG.filter((m) => m.provider !== "opencode-cli"), row("opencode-cli", "lan/qwen3", { kind: "api", on_this_network: false })];
    const { models, hidden } = foldLocalRepeats(cloud);
    expect(models.map((m) => m.provider)).toContain("opencode-cli");
    expect(hidden.size).toBe(0);
    expect(providersWithLocalGroup(models).map((p) => p.label)).toContain("OpenCode");
  });

  it("finds a model by the machine name only its removed server copy carried", () => {
    const named = [
      row("custom", "fleet"),
      row("fleet-custom", "fleet", { name: "DGX Spark", source: "endpoint" }),
    ];
    render(
      <ModelMenu
        open
        onOpenChange={() => {}}
        choice=""
        models={named}
        trigger={{ text: "default model", raw: "", isDefault: false }}
        onPick={() => {}}
        oneLocalGroup
      />,
    );
    fireEvent.change(screen.getByTestId("model-filter"), { target: { value: "DGX" } });
    const hits = screen.getAllByTestId("model-match");
    expect(hits).toHaveLength(1);
    expect(hits[0].textContent).toContain("DGX Spark");
  });

  it("one 'Local models' row first; no two rows share a name; off-network rows keep their own row", () => {
    const rows = providersWithLocalGroup(foldLocalRepeats(CATALOG).models);
    expect(rows[0]).toMatchObject({ id: LOCAL_GROUP_ID, label: LOCAL_GROUP_LABEL, available: true });
    const labels = rows.map((p) => p.label);
    expect(new Set(labels).size).toBe(labels.length);
    expect(labels).not.toContain("OpenCode");
    expect(labels).not.toContain("Custom endpoint");
    // `frontier` is at an address off the user's network: cloud, not local.
    const custom = rows.find((p) => p.id === "custom");
    expect(custom?.kind).toBe("endpoint");
    expect(localGroupRows(foldLocalRepeats(CATALOG).models).map((m) => m.model)).not.toContain("frontier");
  });

  it("draws one row in place of five, and its panel picks a model on its own server", () => {
    const onPick = vi.fn();
    const list = menu({ onPick });
    const text = list.textContent ?? "";
    expect(text).not.toContain("OpenCode");
    expect(text).not.toContain("Custom endpoint");
    expect(within(list).getAllByTestId("model-local-group")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("model-local-group"));
    const panel = screen.getByTestId("model-sub");
    const picks = within(panel).getAllByRole("button");
    // glm-5.3-flash, vision, the RTX model and the Mac Studio model: once each.
    expect(picks).toHaveLength(4);
    // More than one place: each row says where it runs.
    const where = within(panel).getAllByTestId("model-where").map((n) => n.textContent);
    expect(where).toContain("DeepSeek V4.1 Flash (Mac Studio)");
    fireEvent.click(within(panel).getByText("DeepSeek V4.1 Flash (Mac Studio)"));
    expect(onPick).toHaveBeenCalledWith(`${MAC}::deepseek-v4.1-flash`);
  });

  it("a saved pick of the dropped copy is marked on the row that stands for it", () => {
    menu({ choice: "fleet-custom::glm-5.3-flash" });
    expect(screen.getByTestId("model-local-group").className).toContain("text-accent-soft");
    fireEvent.click(screen.getByTestId("model-local-group"));
    const marked = within(screen.getByTestId("model-sub"))
      .getAllByRole("button")
      .filter((b) => b.className.includes("text-accent-soft"));
    expect(marked).toHaveLength(1);
  });

  it("without the switch the menu is one row per provider, as before", () => {
    const list = menu({ oneLocalGroup: false });
    expect(within(list).queryByTestId("model-local-group")).toBeNull();
    expect(list.textContent).toContain("OpenCode");
  });

  it("the chat composer turns it on", () => {
    const src = readFileSync(join(__dirname, "..", "app", "chat", "page.tsx"), "utf8").replace(/\r\n/g, "\n");
    const at = src.indexOf("<ModelMenu\n");
    expect(at).toBeGreaterThan(-1);
    expect(src.slice(at, src.indexOf("/>", at))).toContain("oneLocalGroup");
  });
});
