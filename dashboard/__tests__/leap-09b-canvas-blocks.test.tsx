/**
 * Idea 09, phase 09-b: drag the blocks on the canvas.
 *
 * Through the REAL canvas (WorkflowCanvas, its panels and its Save): "If"
 * and "For each" are in the add menu; a step is dragged into a box, out of
 * one, and along its list (React Flow's own drag ends in the canvas's
 * onNodeDragStop, which this test calls the way React Flow does, with the
 * node where it was let go); the panel's presses make the same moves from
 * the keyboard; Save sends the nested steps, and a reload gives the same
 * nested steps back.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import type { Node, NodeProps } from "@xyflow/react";

const { getMock, postMock, rf } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  rf: { props: null as null | Record<string, unknown> },
}));

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: getMock,
    post: postMock,
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    put: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});
vi.mock("@/lib/useApi", () => ({
  useApi: () => ({ data: null, error: null, loading: false, reload: () => {} }),
}));
vi.mock("@/components/VoiceInput", () => ({
  VoiceInput: () => null,
  appendDictation: (text: string, chunk: string) => (text ? `${text} ${chunk}` : chunk),
}));
vi.mock("@xyflow/react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@xyflow/react")>();
  const { createElement } = await import("react");
  return {
    ...actual,
    // The canvas's props are kept, so the test can end a drag the way React
    // Flow does: onNodeDragStop(event, the node where it was let go, [it]).
    // Each node gets the wrapper React Flow draws around it (class
    // react-flow__node, data-id, focusable): where Tab lands and where Enter,
    // Space and Escape are pressed.
    ReactFlow: (props: Record<string, unknown> & { children?: ReactNode }) => {
      rf.props = props;
      const wrappers = ((props.nodes as Node[] | undefined) ?? []).map((n) =>
        createElement("div", {
          key: n.id,
          className: "react-flow__node",
          "data-id": n.id,
          "data-testid": `rf__node-${n.id}`,
          tabIndex: 0,
          role: "group",
        }),
      );
      return createElement("div", { "data-testid": "rf-canvas" }, ...wrappers, props.children);
    },
    ReactFlowProvider: ({ children }: { children?: ReactNode }) => createElement("div", null, children),
    Background: () => null,
    Controls: () => null,
    MiniMap: () => null,
    Handle: () => null,
    useReactFlow: () => ({ fitView: async () => false }),
  };
});
vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

import WorkflowCanvas, { type CanvasStep } from "@/components/workflow/WorkflowCanvas";
import { EachNode } from "@/components/workflow/EachNode";
import { IfNode } from "@/components/workflow/IfNode";
import { MOVE_TOO_DEEP, absPosition, centerOf } from "@/components/workflow/moves";
import { savedStepCount } from "@/components/workflow/SavedWorkflows";
import { STEP_H, STEP_W, isBlockNode } from "@/components/workflow/blocks";

afterEach(() => {
  cleanup();
  getMock.mockReset();
  postMock.mockReset();
  rf.props = null;
  localStorage.clear();
});

const FIXTURE = join(__dirname, "..", "..", "tests", "fixtures", "leap09b_dragged_steps.json");
const fixture = JSON.parse(readFileSync(FIXTURE, "utf-8")) as { dragged: CanvasStep[] };

const leaf = (name: string, over: Partial<CanvasStep> = {}): CanvasStep => ({
  name,
  agent: "builder",
  task: "",
  tool: null,
  kind: "agent",
  on_failure: "halt",
  group: null,
  args: {},
  message: "",
  ...over,
});

const nodes = () => (rf.props!.nodes as Node[]) ?? [];
const byName = (name: string) => nodes().find((n) => (n.data as { name?: string }).name === name)!;

async function load(steps: CanvasStep[], name = "dragged") {
  await act(async () => {
    window.dispatchEvent(
      new CustomEvent("ij:load-workflow", { detail: { name, description: "", steps, project_id: null } }),
    );
  });
  await screen.findByDisplayValue(name);
}

/** Where the middle of a list of box `boxName` is: at its start or its end. */
function laneSpot(boxName: string, lane: string, where: "start" | "end" = "start") {
  const all = nodes();
  const box = byName(boxName);
  const d = box.data as { laneTops: Record<string, number>; w: number };
  const p = absPosition(all, box.id);
  return { x: where === "start" ? p.x + 12 : p.x + d.w - 12, y: p.y + d.laneTops[lane] + 20 };
}

/** React Flow's drag: start on the node, let go with its middle at `spot`. */
async function drag(name: string, spot: { x: number; y: number }, opts: { during?: boolean } = {}) {
  const all = nodes();
  const node = all.find((n) => (n.data as { name?: string }).name === name)!;
  const d = node.data as { w?: number; h?: number };
  const w = isBlockNode(node) ? Number(d.w) : STEP_W;
  const h = isBlockNode(node) ? Number(d.h) : STEP_H;
  const parent = node.parentId ? absPosition(all, node.parentId) : { x: 0, y: 0 };
  const dropped = { ...node, position: { x: spot.x - w / 2 - parent.x, y: spot.y - h / 2 - parent.y } };
  const ev = {} as unknown;
  await act(async () => {
    (rf.props!.onNodeDragStart as (e: unknown, n: Node) => void)(ev, node);
  });
  // React Flow moves the node in the canvas's state as it is dragged.
  await moveOnCanvas(node.id, dropped.position);
  if (opts.during) {
    await act(async () => {
      (rf.props!.onNodeDrag as (e: unknown, n: Node) => void)(ev, dropped);
    });
    return dropped;
  }
  // At the end React Flow sends the last place with `dragging` false, then
  // calls onNodeDragStop.
  await moveOnCanvas(node.id, dropped.position, false);
  await act(async () => {
    (rf.props!.onNodeDragStop as (e: unknown, n: Node, ns: Node[]) => void)(ev, dropped, [dropped]);
  });
  return dropped;
}

/** What React Flow tells the canvas while a node is dragged (`dragging`
 *  true), or when an arrow key moves a selected node 5 px (moveSelectedNodes:
 *  `dragging` false, and no drag start or stop). */
async function moveOnCanvas(id: string, position: { x: number; y: number }, dragging = true) {
  await act(async () => {
    (rf.props!.onNodesChange as (c: unknown[]) => void)([{ type: "position", id, position, dragging }]);
  });
}

async function select(name: string) {
  const node = byName(name);
  await act(async () => {
    (rf.props!.onNodeClick as (e: unknown, n: Node) => void)({}, node);
  });
}

async function saveBody(): Promise<CanvasStep[]> {
  postMock.mockClear();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(postMock).toHaveBeenCalled());
  const [path, body] = postMock.mock.calls[0] as [string, { steps: CanvasStep[] }];
  expect(path).toBe("/workflows");
  return body.steps;
}

function addFromMenu(item: "Step" | "If" | "For each") {
  fireEvent.click(screen.getByRole("button", { name: "Add an If or a For each" }));
  const menu = screen.getByRole("menu", { name: "Add" });
  fireEvent.click(within(menu).getByRole("menuitem", { name: item }));
}

/** The five plain steps, as if added with Add step and filled in. */
const FLAT: CanvasStep[] = [
  fixture.dragged[0],
  fixture.dragged[2],
  fixture.dragged[1].steps![0],
  fixture.dragged[1].steps![1].steps![0],
  fixture.dragged[1].steps![1].else_steps![0],
];

describe("the add menu", () => {
  it("has Step, If and For each, and closes on Escape", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    render(<WorkflowCanvas />);
    fireEvent.click(screen.getByRole("button", { name: "Add an If or a For each" }));
    const menu = screen.getByRole("menu", { name: "Add" });
    expect(within(menu).getAllByRole("menuitem").map((b) => b.getAttribute("aria-label"))).toEqual([
      "Step",
      "If",
      "For each",
    ]);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu", { name: "Add" })).toBeNull();
  });

  it("adds a box at the end, opens its panel, and the toolbar counts it", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    postMock.mockImplementation(async () => ({}));
    render(<WorkflowCanvas />);
    expect(screen.getByText("3 steps")).toBeTruthy();
    addFromMenu("For each");
    expect(screen.getByTestId("block-inspector")).toBeTruthy();
    expect(screen.getByText("Edit For each")).toBeTruthy();
    expect(screen.getByText("4 steps")).toBeTruthy();
    // With the box selected, Add step puts a step inside it, counted too.
    fireEvent.click(screen.getByRole("button", { name: "Add step" }));
    expect(screen.getByText("5 steps")).toBeTruthy();
    const steps = await saveBody();
    expect(steps.map((s) => s.kind)).toEqual(["agent", "agent", "agent", "for_each"]);
    expect(steps[3].steps!.map((s) => s.kind)).toEqual(["agent"]);
  });
});

describe("a workflow built only by dragging", () => {
  it("saves the same nested steps as the one made from chat, and a reload gives them back", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    postMock.mockImplementation(async () => ({}));
    render(<WorkflowCanvas />);
    await load(FLAT);
    expect(screen.getByText("5 steps")).toBeTruthy();

    // A For each from the add menu, filled in on its panel.
    addFromMenu("For each");
    fireEvent.change(screen.getByLabelText("For each name"), { target: { value: "Each name" } });
    fireEvent.change(screen.getByLabelText("Work through"), { target: { value: "from" } });
    fireEvent.change(screen.getByLabelText("The list"), { target: { value: "{{List.data.names}}" } });
    // An If, with the For each selected: it goes inside.
    addFromMenu("If");
    fireEvent.change(screen.getByLabelText("If name"), { target: { value: "Big?" } });
    fireEvent.change(screen.getByLabelText("The value to check"), { target: { value: "{{Read.data.total}}" } });
    fireEvent.change(screen.getByLabelText("Comparison"), { target: { value: "over" } });
    fireEvent.change(screen.getByLabelText("Compared with"), { target: { value: "5,000" } });

    // Drag Read into the For each, before the If.
    await drag("Read", laneSpot("Each name", "body", "start"));
    expect(byName("Read").parentId).toBe(byName("Each name").id);
    // While Flag is over the If's Then lane, that lane is outlined.
    await drag("Flag", laneSpot("Big?", "then"), { during: true });
    expect((byName("Big?").data as { dropLane?: string }).dropLane).toBe("then");
    await drag("Flag", laneSpot("Big?", "then"));
    expect((byName("Big?").data as { dropLane?: string }).dropLane).toBeUndefined();
    await drag("File", laneSpot("Big?", "else"));

    // Tell: into the box from the keyboard, then out of it, after the box.
    await select("Tell");
    const moveThere = () => screen.getByRole("button", { name: "Move it there" }) as HTMLButtonElement;
    expect(moveThere().disabled).toBe(true);
    // Choosing in the list only chooses (an arrow key on a closed list
    // changes its value at once in Chromium on Windows); the button moves.
    fireEvent.change(screen.getByLabelText("Put it inside"), { target: { value: `${byName("Each name").id}:body` } });
    expect(byName("Tell").parentId).toBeUndefined();
    expect(moveThere().disabled).toBe(false);
    // A choice belongs to the step it was made for: another step's panel
    // (here Flag's, whose list offers the same box) starts with none chosen.
    await select("Flag");
    expect((screen.getByLabelText("Put it inside") as HTMLSelectElement).value).toBe("");
    expect(moveThere().disabled).toBe(true);
    await select("Tell");
    fireEvent.change(screen.getByLabelText("Put it inside"), { target: { value: `${byName("Each name").id}:body` } });
    fireEvent.click(moveThere());
    expect(byName("Tell").parentId).toBe(byName("Each name").id);
    fireEvent.click(screen.getByRole("button", { name: "Take it out of “Each name”" }));
    expect(byName("Tell").parentId).toBeUndefined();

    expect(screen.getByText("7 steps")).toBeTruthy();
    const saved = await saveBody();
    expect(saved).toEqual(fixture.dragged);
    // (H-9) The note is set after the awaited post, and drawn in React's own
    // later task: wait for the note itself, never for the post (Release
    // 47661445298 passed only on its retry).
    expect(await screen.findByText("Saved “dragged”: 7 steps. It’s in the Load list.")).toBeTruthy();

    // Reload under its own name: the same boxes in the same places.
    const top = () =>
      nodes()
        .filter((n) => !n.parentId)
        .map((n) => [(n.data as { name?: string; label?: string }).name ?? "start", n.position]);
    const placed = top();
    await load(JSON.parse(JSON.stringify(saved)), "dragged");
    expect(top()).toEqual(placed);
    // Reload what was saved: the same nested steps, and Save sends them again.
    await load(JSON.parse(JSON.stringify(saved)), "dragged again");
    expect(screen.getByText("Loaded “dragged again”: 7 steps.")).toBeTruthy();
    expect(await saveBody()).toEqual(fixture.dragged);
    // The layout is kept under the ids a reload gives (written after the
    // awaited post too: the wait holds the read).
    await waitFor(() => {
      const kept = JSON.parse(localStorage.getItem("ij.wf.layout.dragged again") ?? "{}");
      expect(Object.keys(kept).sort()).toEqual(["s1", "s2", "s3", "trigger"]);
    });
  });

  it("drags a step out of a box onto the canvas, and along its list", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    postMock.mockImplementation(async () => ({}));
    render(<WorkflowCanvas />);
    await load(fixture.dragged);
    // Flag out of the If, dropped right of everything: the last step.
    const tell = centerOf(nodes(), byName("Tell").id);
    await drag("Flag", { x: tell.x + 400, y: tell.y });
    let steps = await saveBody();
    expect(steps.map((s) => s.name)).toEqual(["List", "Each name", "Tell", "Flag"]);
    expect(steps[1].steps![1].steps).toEqual([]);
    // The If along its own list, to before Read.
    await drag("Big?", laneSpot("Each name", "body", "start"));
    steps = await saveBody();
    expect(steps[1].steps!.map((s) => s.name)).toEqual(["Big?", "Read"]);
    // And Move later puts it back.
    await select("Big?");
    fireEvent.click(screen.getByRole("button", { name: "Move later" }));
    steps = await saveBody();
    expect(steps[1].steps!.map((s) => s.name)).toEqual(["Read", "Big?"]);
    fireEvent.click(screen.getByRole("button", { name: "Move earlier" }));
    steps = await saveBody();
    expect(steps[1].steps!.map((s) => s.name)).toEqual(["Big?", "Read"]);
    // A step at the top dropped on no box only moves on the canvas.
    const list = centerOf(nodes(), byName("List").id);
    await drag("List", { x: list.x + 5000, y: list.y + 900 });
    expect(centerOf(nodes(), byName("List").id).x).toBeGreaterThan(list.x + 4000);
    expect((await saveBody()).map((s) => s.name)).toEqual(steps.map((s) => s.name));
  });

  it("a drop the engine would refuse is said, and the box goes back where it was", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    postMock.mockImplementation(async () => ({}));
    render(<WorkflowCanvas />);
    await load([
      { ...leaf("Outer", { kind: "for_each" }), over: { from: "{{x}}" }, steps: [
        { ...leaf("Mid", { kind: "for_each" }), over: { from: "{{item}}" }, steps: [leaf("M")] },
      ] },
      { ...leaf("Pair", { kind: "if" }), condition: { left: "{{a}}", op: "empty" }, steps: [
        { ...leaf("Pair in", { kind: "if" }), condition: { left: "{{a}}", op: "empty" }, steps: [
          { ...leaf("Deepest", { kind: "if" }), condition: { left: "{{a}}", op: "empty" }, steps: [leaf("P")] },
        ] },
      ] },
    ]);
    const before = { ...byName("Pair").position };
    const inside = { ...byName("Pair in").position };
    const was = await saveBody();
    // Over a list it may not go into, nothing is outlined.
    await drag("Pair", laneSpot("Mid", "body"), { during: true });
    expect((byName("Mid").data as { dropLane?: string }).dropLane).toBeUndefined();
    // (That drag is carried back to where it started before the real one.)
    await moveOnCanvas(byName("Pair").id, before);
    await drag("Pair", laneSpot("Mid", "body"));
    expect(screen.getByTestId("edge-notice").textContent).toContain(MOVE_TOO_DEEP);
    expect(byName("Pair").parentId).toBeUndefined();
    expect(byName("Pair").position).toEqual(before);
    expect(await saveBody()).toEqual(was);
    // A box inside a box goes back into its place in its box.
    await drag("Pair in", laneSpot("Mid", "body"));
    expect(screen.getByTestId("edge-notice").textContent).toContain(MOVE_TOO_DEEP);
    expect(byName("Pair in").parentId).toBe(byName("Pair").id);
    expect(byName("Pair in").position).toEqual(inside);
    expect(await saveBody()).toEqual(was);
  });

  it("several dragged at once move on the canvas only, and a step out of its box goes back", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    postMock.mockImplementation(async () => ({}));
    render(<WorkflowCanvas />);
    await load(fixture.dragged);
    const read = byName("Read");
    const home = { ...read.position };
    const moved = { ...read, position: { x: home.x + 900, y: home.y + 900 } };
    await act(async () => {
      (rf.props!.onNodeDragStart as (e: unknown, n: Node) => void)({}, read);
    });
    await moveOnCanvas(read.id, moved.position);
    expect(byName("Read").position).toEqual(moved.position);
    await act(async () => {
      (rf.props!.onNodeDragStop as (e: unknown, n: Node, ns: Node[]) => void)({}, moved, [moved, byName("List")]);
    });
    expect(byName("Read").parentId).toBe(byName("Each name").id);
    expect(byName("Read").position).toEqual(home);
    expect(await saveBody()).toEqual(fixture.dragged);
  });
});

describe("a step in a box moved with the arrow keys stays in its box (09-b review)", () => {
  it("goes back to its place in its box, and Save sends what the canvas shows", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    postMock.mockImplementation(async () => ({}));
    render(<WorkflowCanvas />);
    await load(fixture.dragged);
    await select("Read");
    const home = { ...byName("Read").position };
    // ArrowDown twenty times: React Flow's moveSelectedNodes, 5 px a press,
    // with no drag start or stop.
    for (let k = 1; k <= 20; k += 1) {
      await moveOnCanvas(byName("Read").id, { x: home.x, y: home.y + 5 * k }, false);
    }
    expect(byName("Read").parentId).toBe(byName("Each name").id);
    expect(byName("Read").position).toEqual(home);
    // So does a box inside a box.
    const ifHome = { ...byName("Big?").position };
    await moveOnCanvas(byName("Big?").id, { x: ifHome.x + 300, y: ifHome.y + 300 }, false);
    expect(byName("Big?").position).toEqual(ifHome);
    expect(await saveBody()).toEqual(fixture.dragged);
    // A step at the top still moves on the canvas with the arrow keys.
    const list = { ...byName("List").position };
    await moveOnCanvas(byName("List").id, { x: list.x, y: list.y + 5 }, false);
    expect(byName("List").position).toEqual({ x: list.x, y: list.y + 5 });
  });
});

describe("the keyboard reaches Where it sits (09-b review)", () => {
  /** What React Flow does on a focused node: the key lands on its wrapper. */
  const press = (name: string, key: string) => {
    const id = name === "start" ? "trigger" : byName(name).id;
    fireEvent.keyDown(screen.getByTestId(`rf__node-${id}`), { key });
  };

  it("Enter on a step, Space on a box open their panels with the moves; Escape closes", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    postMock.mockImplementation(async () => ({}));
    render(<WorkflowCanvas />);
    await load(fixture.dragged);
    expect(screen.queryByTestId("move-controls")).toBeNull();

    // A step inside a box, reached with Tab: Enter opens its panel.
    press("Read", "Enter");
    expect(screen.getByText("Edit step")).toBeTruthy();
    expect(within(screen.getByTestId("move-controls")).getByText("Where it sits")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Move later" }));
    const steps = await saveBody();
    expect(steps[1].steps!.map((s) => s.name)).toEqual(["Big?", "Read"]);
    fireEvent.click(screen.getByRole("button", { name: "Take it out of “Each name”" }));
    expect(byName("Read").parentId).toBeUndefined();
    // Escape on it lets it go.
    press("Read", "Escape");
    expect(screen.queryByTestId("move-controls")).toBeNull();

    // A box: Space opens its panel, with the same moves.
    press("Big?", " ");
    expect(screen.getByTestId("block-inspector")).toBeTruthy();
    expect(within(screen.getByTestId("move-controls")).getByText("Where it sits")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Take it out of “Each name”" }));
    expect(byName("Big?").parentId).toBeUndefined();

    // The start: Enter opens its own panel, no moves.
    press("start", "Enter");
    expect(screen.queryByTestId("move-controls")).toBeNull();
    expect(screen.queryByTestId("block-inspector")).toBeNull();
  });

  it("another key, or a key from inside a node, opens nothing", async () => {
    getMock.mockImplementation(async () => ({ workflows: [] }));
    render(<WorkflowCanvas />);
    await load(fixture.dragged);
    press("Read", "a");
    expect(screen.queryByTestId("move-controls")).toBeNull();
    // A key typed in a field inside the node's wrapper is not a selection.
    const wrapper = screen.getByTestId(`rf__node-${byName("Read").id}`);
    const field = document.createElement("input");
    wrapper.appendChild(field);
    fireEvent.keyDown(field, { key: "Enter" });
    expect(screen.queryByTestId("move-controls")).toBeNull();
  });
});

describe("the count says every step, the steps inside a box too", () => {
  it("in the Load list and in Saved workflows", async () => {
    getMock.mockImplementation(async () => ({
      workflows: [{ id: "w1", name: "nested", description: "", steps_json: JSON.stringify(fixture.dragged) }],
    }));
    render(<WorkflowCanvas />);
    fireEvent.click(screen.getByRole("button", { name: /Load/ }));
    const row = await screen.findByRole("group", { name: "nested" });
    expect(within(row).getByText("7 steps")).toBeTruthy();
    expect(savedStepCount(JSON.stringify(fixture.dragged))).toBe(7);
  });
});

const asProps = (data: Record<string, unknown>) => ({ data }) as unknown as NodeProps;

describe("the boxes outline the list a step would drop into", () => {
  it("a For each and an If draw the outline only for that list", () => {
    const data = { name: "Each", kind: "for_each", w: 300, h: 200, laneTops: { body: 72 }, laneHeights: { body: 112 } };
    const { rerender } = render(<EachNode {...asProps({ ...data, dropLane: "body" })} />);
    expect(screen.getByTestId("drop-lane-body")).toBeTruthy();
    rerender(<EachNode {...asProps(data)} />);
    expect(screen.queryByTestId("drop-lane-body")).toBeNull();
    cleanup();
    render(
      <IfNode
        {...asProps({
          name: "If", kind: "if", w: 300, h: 300, dropLane: "else",
          laneTops: { then: 94, else: 252 }, laneHeights: { then: 112, else: 112 }, laneCounts: { then: 1, else: 1 },
        })}
      />,
    );
    expect(screen.getByTestId("drop-lane-else")).toBeTruthy();
    expect(screen.queryByTestId("drop-lane-then")).toBeNull();
  });
});
