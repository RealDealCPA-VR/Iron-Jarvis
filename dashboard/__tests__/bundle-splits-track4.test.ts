/**
 * Track W1-D static reachability & backwards-compatible re-export pins.
 *
 * Uses the same static-value-import walker idiom as
 * `chat-wave3-deferred-v1311.test.ts` (CRLF-normalized, comments stripped) to
 * guarantee that extracted pure modules and deferred dynamic boundaries stay
 * off the initial route graphs permanently.
 */

import { existsSync, readFileSync } from "node:fs";
import { dirname, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import * as buildApp from "@/lib/buildApp";
import * as buildAppLinks from "@/lib/buildAppLinks";
import * as receiptWords from "@/lib/receiptWords";
import * as TurnReceipt from "@/components/chat/TurnReceipt";

const ROOT = resolve(__dirname, "..");

function code(abs: string): string {
  return readFileSync(abs, "utf8")
    .replace(/\r\n/g, "\n")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");
}

const EXTS = [".tsx", ".ts", "/index.tsx", "/index.ts"];

function resolveSpec(fromFile: string, spec: string): string | null {
  let base: string;
  if (spec.startsWith("@/")) base = resolve(ROOT, spec.slice(2));
  else if (spec.startsWith(".")) base = resolve(dirname(fromFile), spec);
  else return null;
  if (/\.(tsx?|jsx?)$/.test(base) && existsSync(base)) return base;
  for (const e of EXTS) if (existsSync(base + e)) return base + e;
  return null;
}

function typeOnly(clause: string): boolean {
  const c = clause.trim();
  if (c.startsWith("type ")) return true;
  const m = /^\{([\s\S]*)\}$/.exec(c);
  if (!m) return false;
  const names = m[1].split(",").map((s) => s.trim()).filter(Boolean);
  return names.length > 0 && names.every((n) => n.startsWith("type "));
}

function staticValueImports(abs: string): string[] {
  const src = code(abs);
  const out: string[] = [];
  const re = /(?:^|[\n;])\s*(?:import|export)\s+([^'"`;]*?)\s*from\s*["']([^"']+)["']/g;
  for (const m of src.matchAll(re)) {
    if (!typeOnly(m[1])) out.push(m[2]);
  }
  for (const m of src.matchAll(/(?:^|[\n;])\s*import\s*["']([^"']+)["']/g)) out.push(m[1]);
  return out;
}

function reach(roots: string[]): Map<string, string> {
  const seen = new Map<string, string>();
  const queue = roots.map((r) => resolve(ROOT, r));
  for (const r of queue) seen.set(r, "(root)");
  while (queue.length) {
    const file = queue.shift()!;
    for (const spec of staticValueImports(file)) {
      const hit = resolveSpec(file, spec);
      if (hit && !seen.has(hit)) {
        seen.set(hit, relative(ROOT, file).replace(/\\/g, "/"));
        queue.push(hit);
      }
    }
  }
  return seen;
}

describe("Batch A: pure module splits stay off /layout, /agents, and /sessions/[id]", () => {
  it("lib/buildAppLinks.ts has zero static repo imports and lib/buildApp.ts re-exports its functions", () => {
    expect(staticValueImports(resolve(ROOT, "lib/buildAppLinks.ts"))).toEqual([]);
    expect(buildApp.buildCodeHref).toBe(buildAppLinks.buildCodeHref);
    expect(buildApp.announceBuildCodeLink).toBe(buildAppLinks.announceBuildCodeLink);
    expect(buildApp.toolLabel).toBe(buildAppLinks.toolLabel);
    expect(buildApp.codeSessionFromSearch).toBe(buildAppLinks.codeSessionFromSearch);
    expect(buildApp.codeSessionOfHref).toBe(buildAppLinks.codeSessionOfHref);
  });

  it("app/layout.tsx never statically reaches lib/buildApp.ts (anti-vacuity: reaches NotificationBell & buildAppLinks)", () => {
    const layoutGraph = reach(["app/layout.tsx"]);
    expect(layoutGraph.has(resolve(ROOT, "components/NotificationBell.tsx"))).toBe(true);
    expect(layoutGraph.has(resolve(ROOT, "lib/buildAppLinks.ts"))).toBe(true);
    const via = layoutGraph.get(resolve(ROOT, "lib/buildApp.ts"));
    expect(via, `app/layout.tsx still reaches lib/buildApp.ts via ${via}`).toBeUndefined();
  });

  it("TurnReceipt.tsx re-exports receiptWords functions identically", () => {
    expect(TurnReceipt.wordChange).toBe(receiptWords.wordChange);
    expect(TurnReceipt.replyWhere).toBe(receiptWords.replyWhere);
    expect(TurnReceipt.isPeerProvider).toBe(receiptWords.isPeerProvider);
    expect(TurnReceipt.wherePeerTitle).toBe(receiptWords.wherePeerTitle);
    expect(TurnReceipt.WHERE_LOCAL_TITLE).toBe(receiptWords.WHERE_LOCAL_TITLE);
  });

  it("/agents, MissionOutput, and /sessions/[id] never statically reach components/chat/TurnReceipt.tsx", () => {
    const agentsGraph = reach(["app/agents/page.tsx"]);
    expect(agentsGraph.has(resolve(ROOT, "components/agents/mission/AgentCards.tsx"))).toBe(true);
    expect(agentsGraph.has(resolve(ROOT, "lib/durationWords.ts"))).toBe(true);
    const agentsVia = agentsGraph.get(resolve(ROOT, "components/chat/TurnReceipt.tsx"));
    expect(agentsVia, `/agents still reaches TurnReceipt.tsx via ${agentsVia}`).toBeUndefined();

    const missionOutputGraph = reach(["components/agents/mission/MissionOutput.tsx"]);
    expect(missionOutputGraph.has(resolve(ROOT, "lib/receiptWords.ts"))).toBe(true);
    const missionVia = missionOutputGraph.get(resolve(ROOT, "components/chat/TurnReceipt.tsx"));
    expect(missionVia, `MissionOutput still reaches TurnReceipt.tsx via ${missionVia}`).toBeUndefined();

    const sessionGraph = reach(["app/sessions/[id]/page.tsx"]);
    expect(sessionGraph.has(resolve(ROOT, "components/sessions/runPageWords.ts"))).toBe(true);
    expect(sessionGraph.has(resolve(ROOT, "lib/receiptWords.ts"))).toBe(true);
    expect(sessionGraph.has(resolve(ROOT, "lib/durationWords.ts"))).toBe(true);
    const sessionVia = sessionGraph.get(resolve(ROOT, "components/chat/TurnReceipt.tsx"));
    expect(sessionVia, `/sessions/[id] still reaches TurnReceipt.tsx via ${sessionVia}`).toBeUndefined();
  });
});

describe("Batch C: deferred route & conditional card splits stay off static route graphs", () => {
  it("app/chat/page.tsx never statically reaches the 7 deferred conditional cards or ChartCard", () => {
    const chatGraph = reach(["app/chat/page.tsx"]);
    // Anti-vacuity: core chat modules (including always-present RegenerateMenu) remain static
    expect(chatGraph.has(resolve(ROOT, "components/Markdown.tsx"))).toBe(true);
    expect(chatGraph.has(resolve(ROOT, "components/chat/TurnReceipt.tsx"))).toBe(true);
    expect(chatGraph.has(resolve(ROOT, "components/chat/RegenerateMenu.tsx"))).toBe(true);
    for (const mod of [
      "components/chat/ConfigCards.tsx",
      "components/chat/DockAsk.tsx",
      "components/chat/LiveRunCard.tsx",
      "components/memory/MeaningSearch.tsx",
      "components/chat/PreferenceSuggestion.tsx",
      "components/chat/WorkNotice.tsx",
      "components/chat/InFrontStrip.tsx",
      "components/chat/ChartCard.tsx",
      "components/chat/SendToComputer.tsx",
    ]) {
      const via = chatGraph.get(resolve(ROOT, mod));
      expect(via, `app/chat/page.tsx still statically reaches ${mod} via ${via}`).toBeUndefined();
    }
  });

  it("components/Markdown.tsx never statically reaches ChartCard.tsx", () => {
    const mdGraph = reach(["components/Markdown.tsx"]);
    expect(mdGraph.has(resolve(ROOT, "components/chat/CodeBlock.tsx"))).toBe(true);
    const via = mdGraph.get(resolve(ROOT, "components/chat/ChartCard.tsx"));
    expect(via, `Markdown.tsx still statically reaches ChartCard.tsx via ${via}`).toBeUndefined();
  });

  it("/memory never statically reaches non-default tabs (LongTerm, Lessons, MemoryGraph)", () => {
    const memGraph = reach(["app/memory/page.tsx"]);
    expect(memGraph.has(resolve(ROOT, "components/memory/WorkingMemory.tsx"))).toBe(true);
    for (const mod of [
      "components/memory/LongTerm.tsx",
      "components/memory/Lessons.tsx",
      "components/memory/MemoryGraph.tsx",
    ]) {
      const via = memGraph.get(resolve(ROOT, mod));
      expect(via, `/memory still statically reaches ${mod} via ${via}`).toBeUndefined();
    }
  });

  it("/projects/[id] never statically reaches KanbanBoard or CodingBoard", () => {
    const projGraph = reach(["app/projects/[id]/page.tsx"]);
    expect(projGraph.has(resolve(ROOT, "components/project/ProjectWorkspaceTabs.tsx"))).toBe(true);
    for (const mod of [
      "components/kanban/KanbanBoard.tsx",
      "components/kanban/CodingBoard.tsx",
    ]) {
      const via = projGraph.get(resolve(ROOT, mod));
      expect(via, `/projects/[id] still statically reaches ${mod} via ${via}`).toBeUndefined();
    }
  });

  it("/plugins never statically reaches SourcesDoor (AddPack) or PluginScreenFrame, and PluginsList defers FilePickerModal", () => {
    const pluginsGraph = reach(["app/plugins/page.tsx"]);
    expect(pluginsGraph.has(resolve(ROOT, "components/plugins/PluginsExtras.tsx"))).toBe(true);
    for (const mod of [
      "components/tools/AddPack.tsx",
      "components/plugins/PluginScreenFrame.tsx",
    ]) {
      const via = pluginsGraph.get(resolve(ROOT, mod));
      expect(via, `/plugins still statically reaches ${mod} via ${via}`).toBeUndefined();
    }
    const listSrc = code(resolve(ROOT, "components/plugins/PluginsList.tsx"));
    expect(listSrc).not.toMatch(/import\s*\{[^}]*\bFilePickerModal\b[^}]*\}\s*from/);
    expect(listSrc).toContain('import("@/components/FilePickerModal")');
  });
});
