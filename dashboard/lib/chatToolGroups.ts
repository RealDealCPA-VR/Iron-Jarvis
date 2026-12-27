/**
 * Pure tool-picker grouping helpers for Chat's composer tool catalog.
 *
 * Custom script tools are recognized via `source === "custom_script"`,
 * `permission_key` starting with `"custom_script:"`, or a legacy
 * `"custom_script:"` name prefix, and are always prioritized ahead of
 * `TOOL_LIST_CAP` so they are never hidden behind the 100-tool cap.
 */

export interface ToolOption {
  name: string;
  description: string;
  source?: string;
  permission_key?: string;
}

export type ToolCategory =
  | "custom"
  | "integrations"
  | "files"
  | "web"
  | "media"
  | "documents"
  | "other";

export const TOOL_LIST_CAP = 100;

export const TOOL_CATEGORY_ORDER: ToolCategory[] = [
  "custom",
  "integrations",
  "files",
  "web",
  "media",
  "documents",
  "other",
];

// Checked in order — first match wins. Custom script tools come first, then
// Integrations (external MCP tools, named mcp__server__tool) so a connected
// Gmail/Drive tool never lands in a generic bucket. Media/documents precede
// the broad Files bucket so "read_pdf" / "image_convert" don't fall into it.
const TOOL_CATEGORY_RULES: { cat: ToolCategory; rx: RegExp }[] = [
  { cat: "custom", rx: /^custom_script:/ },
  { cat: "integrations", rx: /^mcp__/ },
  {
    cat: "media",
    rx: /(image|video|audio|media|pixio|vision|song|music|photo|picture|render|\bsfx\b|\btts\b|\bvoice\b|speech)/,
  },
  {
    cat: "documents",
    rx: /(pdf|docx|xlsx|pptx|spreadsheet|\bdocument\b|\bdoc\b|slide|presentation|\bsheet\b)/,
  },
  { cat: "web", rx: /(\bweb\b|http|\burl\b|fetch|browse|scrape|crawl|\bsearch\b)/ },
  {
    cat: "files",
    rx: /(file|directory|folder|\bpath\b|glob|grep|\bread\b|\bwrite\b|\blist\b|\bfs\b)/,
  },
];

export function isCustomScriptTool(t: ToolOption): boolean {
  return (
    t.source === "custom_script" ||
    Boolean(t.permission_key?.startsWith("custom_script:")) ||
    t.name.startsWith("custom_script:")
  );
}

export function categorizeTool(t: ToolOption): ToolCategory {
  if (isCustomScriptTool(t)) return "custom";
  const hay = `${t.name} ${t.description || ""}`.toLowerCase();
  for (const { cat, rx } of TOOL_CATEGORY_RULES) {
    if (rx.test(hay)) return cat;
  }
  return "other";
}

export function groupChatTools(
  toolMatches: readonly ToolOption[],
  cap = TOOL_LIST_CAP,
): { cat: ToolCategory; tools: ToolOption[] }[] {
  const customFirst: ToolOption[] = [];
  const rest: ToolOption[] = [];
  for (const t of toolMatches) {
    if (isCustomScriptTool(t)) customFirst.push(t);
    else rest.push(t);
  }
  const visible = [...customFirst, ...rest.slice(0, Math.max(0, cap - customFirst.length))];
  const buckets = new Map<ToolCategory, ToolOption[]>();
  for (const t of visible) {
    const cat = categorizeTool(t);
    const arr = buckets.get(cat);
    if (arr) arr.push(t);
    else buckets.set(cat, [t]);
  }
  return TOOL_CATEGORY_ORDER.filter((c) => buckets.has(c)).map((c) => ({
    cat: c,
    tools: buckets.get(c)!,
  }));
}
