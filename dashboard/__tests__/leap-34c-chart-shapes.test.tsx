/**
 * Next leaps 34-c: charts can be area, scatter, stacked or bar with line
 * (lib/chartSpec, components/chat/ChartCard), and a chart saved as a
 * `.chart.json` file opens on the canvas, can be selected for the chat and
 * looked back through by version (components/canvas/ChartCanvas).
 *
 * - The strict reader takes the four new shapes and nothing it would have to
 *   guess at: a scatter needs `x` (one number per label), no other shape takes
 *   it; a bar with a line needs two series at least.
 * - ChartCard draws each shape: an area under each line, points at their `x`
 *   for a scatter, segments stacked on each other, bars with the LAST series as
 *   a line over them; its summary and table say where a scatter's points sit.
 * - On the canvas, pressing the chart selects it: the chat sends
 *   `{path, chart: true, sha256}`; an earlier version is never what is sent.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<object>()), get: H.get, post: H.post }));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));

import { CHART_TYPES, chartToCsv, parseChartSpec, type ChartSpec } from "@/lib/chartSpec";
import { ChartCard, chartSummary, stackSegments, valueRange } from "@/components/chat/ChartCard";
import { ChartCanvas, CHART_SELECTED, SELECT_CHART } from "@/components/canvas/ChartCanvas";
import { DocCanvas } from "@/components/canvas/DocCanvas";
import { canvasForSend, isCanvasFile, resetCanvasSelectionForTests } from "@/lib/canvasSelection";

const BASE = {
  title: "Sales",
  labels: ["Q1", "Q2", "Q3"],
  series: [
    { name: "North", values: [10, 12, 9] },
    { name: "South", values: [4, -6, 7] },
  ],
};
const parse = (over: Record<string, unknown>) => parseChartSpec(JSON.stringify({ ...BASE, ...over }));

afterEach(() => cleanup());

describe("the four new shapes are read strictly", () => {
  it("names seven shapes", () => {
    expect([...CHART_TYPES]).toEqual(["bar", "line", "pie", "area", "scatter", "stacked", "bar_line"]);
  });

  it("takes area, stacked and bar with line as they are", () => {
    for (const type of ["area", "stacked", "bar_line"]) {
      expect(parse({ type })).toEqual({ type, ...BASE });
    }
  });

  it("a scatter needs one number per label for where its points sit, and no other shape takes it", () => {
    expect(parse({ type: "scatter", x: [1.5, 3, 4] })).toEqual({ type: "scatter", ...BASE, x: [1.5, 3, 4] });
    expect(parse({ type: "scatter" })).toBeNull();
    expect(parse({ type: "scatter", x: [1, 2] })).toBeNull();
    expect(parse({ type: "scatter", x: [1, "2", 3] })).toBeNull();
    expect(parse({ type: "scatter", x: [1, null, 3] })).toBeNull();
    expect(parse({ type: "bar", x: [1, 2, 3] })).toBeNull();
    expect(parse({ type: "area", x: [1, 2, 3] })).toBeNull();
  });

  it("a bar with a line needs a series for the bars and one for the line", () => {
    expect(parse({ type: "bar_line", series: [BASE.series[0]] })).toBeNull();
  });

  it("a scatter's table and copy carry where each point sits", () => {
    const s = parse({ type: "scatter", x: [1.5, 3, 4] })!;
    expect(chartToCsv(s).split("\r\n")[0]).toBe("Label,Position,North,South");
    expect(chartToCsv(s).split("\r\n")[1]).toBe("Q1,1.5,10,4");
    expect(chartSummary(s)).toContain("placed across from 1.5 to 4");
  });
});

describe("ChartCard draws each shape", () => {
  const draw = (spec: ChartSpec) => render(<ChartCard spec={spec} />);
  const svg = () => screen.getByTestId("chart-svg");

  it("an area chart fills under each line", () => {
    draw(parse({ type: "area" })!);
    expect(within(svg()).getAllByTestId("chart-area")).toHaveLength(2);
    expect(within(svg()).getAllByTestId("chart-line")).toHaveLength(2);
    expect(within(svg()).queryAllByTestId("chart-bar")).toHaveLength(0);
  });

  it("a stacked chart stacks each label's segments, what is below zero downwards", () => {
    const spec = parse({ type: "stacked" })!;
    expect(stackSegments(spec, 0)).toEqual([{ j: 0, from: 0, to: 10 }, { j: 1, from: 10, to: 14 }]);
    expect(stackSegments(spec, 1)).toEqual([{ j: 0, from: 0, to: 12 }, { j: 1, from: 0, to: -6 }]);
    expect(valueRange(spec)).toEqual([-6, 16]);
    draw(spec);
    const bars = within(svg()).getAllByTestId("chart-bar");
    expect(bars).toHaveLength(6);
    // Label Q1: the second segment sits ON the first (its bottom is the first's top).
    const q1 = bars.slice(0, 2).map((b) => ({ y: Number(b.getAttribute("y")), h: Number(b.getAttribute("height")) }));
    expect(q1[1].y + q1[1].h).toBeCloseTo(q1[0].y, 5);
    // Both segments of a label share one column.
    expect(bars[0].getAttribute("x")).toBe(bars[1].getAttribute("x"));
  });

  it("a bar with a line draws every series but the last as bars, and the last as a line", () => {
    draw(parse({ type: "bar_line", series: [...BASE.series, { name: "Total", values: [14, 6, 16] }] })!);
    expect(within(svg()).getAllByTestId("chart-bar")).toHaveLength(6);
    const lines = within(svg()).getAllByTestId("chart-line");
    expect(lines).toHaveLength(1);
    expect(lines[0].closest("[data-series]")?.getAttribute("data-series")).toBe("2");
  });

  it("a scatter puts each point across by its x, not by its order", () => {
    draw(parse({ type: "scatter", x: [10, 0, 5] })!);
    const pts = within(svg()).getAllByTestId("chart-point").filter((p) => p.closest("[data-series]")?.getAttribute("data-series") === "0");
    const cx = pts.map((p) => Number(p.getAttribute("cx")));
    expect(cx).toHaveLength(3);
    expect(cx[1]).toBeLessThan(cx[2]);
    expect(cx[2]).toBeLessThan(cx[0]);
    expect(within(svg()).queryAllByTestId("chart-line")).toHaveLength(0);
  });

  it("the table of a scatter says where each point sits", () => {
    draw(parse({ type: "scatter", x: [10, 0, 5] })!);
    fireEvent.click(screen.getByRole("button", { name: /table/i }));
    const table = screen.getByTestId("chart-table");
    expect(within(table).getByText("Position")).toBeTruthy();
    expect(within(table).getAllByText("10")).toHaveLength(2); // where Q1 sits, and North's Q1
  });
});

// ----------------------------------------------------------- the chart canvas --

const PATH = "C:\\work\\sales.chart.json";
const SHA = "c".repeat(64);
const FILE = { kind: "chart", path: PATH, name: "sales.chart.json", sha256: SHA, chart: { type: "area", ...BASE } };
const LISTING = {
  versions: [
    { id: "v1", n: 1, made_by: "jarvis", words: "made the chart", created_at: "" },
    { id: "v2", n: 2, made_by: "jarvis", words: "changed the chart", created_at: "" },
  ],
  current_sha256: SHA,
  current_n: 2,
};

beforeEach(() => {
  H.get.mockReset();
  H.get.mockImplementation((url: string) => {
    if (url.startsWith("/documents/chart?")) return Promise.resolve(FILE);
    if (url.startsWith("/documents/versions?")) return Promise.resolve(LISTING);
    if (url === "/documents/versions/v1/chart") return Promise.resolve({ kind: "chart", version: 1, chart: { type: "bar", ...BASE } });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
  H.post.mockReset();
  resetCanvasSelectionForTests();
});

describe("a chart on the canvas", () => {
  it("opens a .chart.json file on the canvas, drawn by the chart card", async () => {
    expect(isCanvasFile(PATH)).toBe(true);
    expect(isCanvasFile("C:\\work\\sales.json")).toBe(false);
    render(<DocCanvas path={PATH} onClose={() => {}} />);
    await screen.findByTestId("chart-canvas-chart");
    expect(within(screen.getByTestId("chart-svg")).getAllByTestId("chart-area")).toHaveLength(2);
    expect(H.get.mock.calls.some(([u]) => String(u).startsWith("/documents/blocks"))).toBe(false);
  });

  it("pressing the chart selects it for the chat; clearing it sends nothing", async () => {
    render(<ChartCanvas path={PATH} onClose={() => {}} />);
    await screen.findByTestId("chart-canvas-chart");
    expect(canvasForSend()).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: SELECT_CHART }));
    await screen.findByText(CHART_SELECTED);
    expect(canvasForSend()).toEqual({ path: PATH, block_ids: [], text: "", sha256: SHA, chart: true });
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(canvasForSend()).toBeNull());
    fireEvent.pointerDown(screen.getByTestId("chart-canvas-chart"));
    await waitFor(() => expect(canvasForSend()?.chart).toBe(true));
  });

  it("an earlier version is shown, never sent, and can be restored", async () => {
    render(<ChartCanvas path={PATH} onClose={() => {}} />);
    await screen.findByTestId("chart-canvas-chart");
    fireEvent.click(screen.getByRole("button", { name: SELECT_CHART }));
    await waitFor(() => expect(canvasForSend()).not.toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Earlier version" }));
    await screen.findByText("Version 1 of 2");
    await waitFor(() => expect(within(screen.getByTestId("chart-svg")).queryAllByTestId("chart-area")).toHaveLength(0));
    expect(within(screen.getByTestId("chart-svg")).getAllByTestId("chart-bar").length).toBeGreaterThan(0);
    expect(canvasForSend()).toBeNull();
    H.post.mockResolvedValue({ restored: true });
    fireEvent.click(screen.getByRole("button", { name: "Restore this version" }));
    await waitFor(() => expect(H.post).toHaveBeenCalledWith("/documents/versions/v1/restore", {}));
  });
});
