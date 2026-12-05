/**
 * Idea 09, phase 09-b: the canvas-to-steps serializer and its inverse, both
 * ways, with steps moved in and out of the "If" and "For each" boxes.
 *
 * Every move goes through ONE pure function, moves.moveNode (a drag's drop
 * place comes from moves.dropPlace, the panel's presses from
 * moves.moveChoices), so these pins reach every door a move comes through.
 *
 * The workflow built here only by adding and moving boxes is the fixture's
 * `dragged` steps (`tests/fixtures/leap09b_dragged_steps.json`), and the
 * fixture's `chat` steps (what a model sends to workflow_create) loaded on the
 * canvas read as the same `dragged` steps. tests/test_leap09b_dragged_runs_same.py
 * saves `chat` through the real workflow_create and runs what it stored
 * against `dragged` through the real engine.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { Edge, Node } from "@xyflow/react";

import {
  addStepInside,
  buildGraph,
  layoutForSave,
  stepsFromGraph,
  type CanvasStep,
} from "@/components/workflow/WorkflowCanvas";
import {
  MOVE_INTO_ITSELF,
  MOVE_TOO_DEEP,
  addBlockNode,
  centerOf,
  dropPlace,
  freshBlockName,
  moveChoices,
  moveNode,
  moveRefusal,
  orderedSteps,
  placeOf,
  topIndexAt,
  type Place,
} from "@/components/workflow/moves";
import { countSteps, isBlockKind } from "@/components/workflow/blocks";
import { STARTERS, starterKindSummary } from "@/components/workflow/starters";

const FIXTURE = join(__dirname, "..", "..", "tests", "fixtures", "leap09b_dragged_steps.json");
const fixture = JSON.parse(readFileSync(FIXTURE, "utf-8")) as {
  chat: CanvasStep[];
  dragged: CanvasStep[];
  starter: CanvasStep[];
};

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

const nameOf = (nodes: Node[], id: string) => String((nodes.find((n) => n.id === id)!.data as { name: string }).name);
const idOf = (nodes: Node[], name: string) => nodes.find((n) => (n.data as { name?: string }).name === name)!.id;
const patch = (nodes: Node[], id: string, data: Record<string, unknown>): Node[] =>
  nodes.map((n) => (n.id === id ? { ...n, data: { ...n.data, ...data } } : n));

/** What a drag does: the step's middle lands at `point`; into the box under
 *  it, or (from a box) out to the top, linked in by how far right it is. */
function drag(g: { nodes: Node[]; edges: Edge[] }, id: string, point: { x: number; y: number }) {
  const place = dropPlace(g.nodes, id, point);
  const n = g.nodes.find((x) => x.id === id)!;
  if (!place) {
    if (!n.parentId) return g;
    return moveNode(g.nodes, g.edges, id, { parentId: null, branch: "", index: topIndexAt(g.nodes, g.edges, id, point.x) }, point);
  }
  expect(moveRefusal(g.nodes, id, place)).toBeNull();
  return moveNode(g.nodes, g.edges, id, place);
}

/** A point inside `lane` of the box `boxId`: at its start, or at its end. */
function inLane(nodes: Node[], boxId: string, lane: string, where: "start" | "end" = "start") {
  const box = nodes.find((n) => n.id === boxId)!;
  const d = box.data as { laneTops: Record<string, number>; w: number; h: number };
  const c = centerOf(nodes, boxId);
  const left = c.x - d.w / 2;
  const top = c.y - d.h / 2;
  return { x: where === "start" ? left + 12 : left + d.w - 12, y: top + d.laneTops[lane] + 20 };
}

/** The steps chat makes for "List the names; for each, read its total; if
 *  it is over 5,000 flag it, otherwise file it; then tell me." */
function buildByDragging() {
  // Five steps added with Add step and filled in, one after another.
  let g = buildGraph(
    fixture.dragged
      .flatMap((s) => (isBlockKind(s.kind) ? [] : [s]))
      .concat(
        fixture.dragged[1].steps!.filter((s) => !isBlockKind(s.kind)),
        fixture.dragged[1].steps![1].steps!,
        fixture.dragged[1].steps![1].else_steps!,
      ),
  );
  expect(orderedSteps(g.nodes, g.edges).map((n) => nameOf(g.nodes, n.id))).toEqual([
    "List", "Tell", "Read", "Flag", "File",
  ]);
  // The add menu: a For each, then an If, at the end.
  let a = addBlockNode(g.nodes, g.edges, "for_each", "step-20", null);
  a = addBlockNode(a.nodes, a.edges, "if", "step-21", null);
  g = { nodes: a.nodes, edges: a.edges };
  // Their panels.
  g.nodes = patch(g.nodes, "step-20", { name: "Each name", over: { from: "{{List.data.names}}" } });
  g.nodes = patch(g.nodes, "step-21", {
    name: "Big?",
    condition: { left: "{{Read.data.total}}", op: "over", right: "5,000" },
  });
  // Drag Read into the For each, then the If after it.
  g = drag(g, idOf(g.nodes, "Read"), inLane(g.nodes, "step-20", "body"));
  g = drag(g, "step-21", inLane(g.nodes, "step-20", "body", "end"));
  // Flag under Then, File under Otherwise.
  g = drag(g, idOf(g.nodes, "Flag"), inLane(g.nodes, "step-21", "then"));
  g = drag(g, idOf(g.nodes, "File"), inLane(g.nodes, "step-21", "else"));
  // Tell is still before the box: drag it into the box, then out to its right.
  g = drag(g, idOf(g.nodes, "Tell"), inLane(g.nodes, "step-20", "body", "end"));
  const box = centerOf(g.nodes, "step-20");
  g = drag(g, idOf(g.nodes, "Tell"), { x: box.x + 5000, y: box.y });
  return g;
}

describe("a workflow built only by dragging", () => {
  it("is the fixture's dragged steps, which the engine test runs", () => {
    const g = buildByDragging();
    const steps = stepsFromGraph(g.nodes, g.edges);
    expect(steps).toEqual(fixture.dragged);
  });

  it("the steps chat stores, loaded on the canvas, read as the same steps", () => {
    // What a model sends to workflow_create (no canvas fields), as chat
    // saves it: on the canvas it is the workflow built by dragging.
    const chat = buildGraph(JSON.parse(JSON.stringify(fixture.chat)));
    expect(stepsFromGraph(chat.nodes, chat.edges)).toEqual(fixture.dragged);
    expect(JSON.stringify(fixture.chat)).not.toContain('"agent"');
  });

  it("saves and reloads to the same nested steps", () => {
    const g = buildByDragging();
    const saved = stepsFromGraph(g.nodes, g.edges);
    const again = buildGraph(JSON.parse(JSON.stringify(saved)));
    expect(stepsFromGraph(again.nodes, again.edges)).toEqual(saved);
  });

  it("keeps the layout under the ids a reload gives, so no box takes another's place", () => {
    const g = buildByDragging();
    const pos = layoutForSave(g.nodes, g.edges);
    expect(Object.keys(pos).sort()).toEqual(["s1", "s2", "s3", "trigger"]);
    const top = orderedSteps(g.nodes, g.edges);
    expect(pos.s2).toEqual(top[1].position);
    // The box is s2 after a reload; s2 is where the box was saved.
    const again = buildGraph(stepsFromGraph(g.nodes, g.edges));
    expect(again.nodes.find((n) => n.id === "s2")!.type).toBe("each");
  });
});

/* ---- every kind of move, and the inverse -------------------------------- */

const FLAT: CanvasStep[] = [leaf("A"), leaf("B"), leaf("C")];
const NESTED: CanvasStep[] = [
  leaf("A"),
  {
    ...leaf("Each", { kind: "for_each" }),
    over: { from: "{{A.data}}" },
    steps: [
      leaf("In 1"),
      {
        ...leaf("Check", { kind: "if" }),
        condition: { left: "{{item}}", op: "is", right: "x" },
        steps: [leaf("Yes")],
        else_steps: [leaf("No")],
      },
      leaf("In 2"),
    ],
  },
  leaf("Z"),
];

describe("one move for every door", () => {
  it("into a box: out of the chain, its neighbours linked up", () => {
    let g = buildGraph(NESTED);
    const at: Place = { parentId: "s2", branch: "body", index: 1 };
    g = moveNode(g.nodes, g.edges, "s1", at);
    const steps = stepsFromGraph(g.nodes, g.edges);
    expect(steps.map((s) => s.name)).toEqual(["Each", "Z"]);
    expect(steps[0].steps!.map((s) => s.name)).toEqual(["In 1", "A", "Check", "In 2"]);
    // No link reaches a step in a box, and the chain runs start → Each → Z.
    const top = g.edges.filter((e) => !(e.data as { inner?: boolean } | undefined)?.inner);
    expect(top.map((e) => `${e.source}->${e.target}`).sort()).toEqual(["s2->s3", "trigger->s2"]);
    // React Flow needs every box before what is in it.
    const pos = (id: string) => g.nodes.findIndex((n) => n.id === id);
    for (const n of g.nodes) if (n.parentId) expect(pos(n.parentId)).toBeLessThan(pos(n.id));
  });

  it("out of a box: linked into the chain where it lands, and the box closes up", () => {
    let g = buildGraph(NESTED);
    const w = (g.nodes.find((n) => n.id === "s2")!.data as { w: number }).w;
    g = moveNode(g.nodes, g.edges, "s2.b3", { parentId: null, branch: "", index: 2 });
    const steps = stepsFromGraph(g.nodes, g.edges);
    expect(steps.map((s) => s.name)).toEqual(["A", "Each", "In 2", "Z"]);
    expect(steps[1].steps!.map((s) => s.name)).toEqual(["In 1", "Check"]);
    expect((g.nodes.find((n) => n.id === "s2")!.data as { w: number }).w).toBeLessThan(w);
    // Lands just right of the box, and what was right of it moved along.
    const box = g.nodes.find((n) => n.id === "s2")!;
    const out = g.nodes.find((n) => n.id === "s2.b3")!;
    const z = g.nodes.find((n) => n.id === "s3")!;
    expect(out.parentId).toBeUndefined();
    expect(out.position.x).toBeGreaterThanOrEqual(box.position.x + w);
    expect(z.position.x).toBeGreaterThan(out.position.x);
    expect(out.data).not.toHaveProperty("branch");
    // One chain, no fork: Each now leads to the step, and the step to Z.
    const top = g.edges.filter((e) => !(e.data as { inner?: boolean } | undefined)?.inner);
    expect(top.map((e) => `${e.source}->${e.target}`).sort()).toEqual([
      "s1->s2", "s2->s2.b3", "s2.b3->s3", "trigger->s1",
    ]);
  });

  it("out to the very start, and to the very end", () => {
    let g = buildGraph(NESTED);
    g = moveNode(g.nodes, g.edges, "s2.b1", { parentId: null, branch: "", index: 0 });
    expect(stepsFromGraph(g.nodes, g.edges).map((s) => s.name)).toEqual(["In 1", "A", "Each", "Z"]);
    g = moveNode(g.nodes, g.edges, "s2.b3", { parentId: null, branch: "", index: 99 });
    expect(stepsFromGraph(g.nodes, g.edges).map((s) => s.name)).toEqual(["In 1", "A", "Each", "Z", "In 2"]);
  });

  it("along its own list, and from one lane of an If to the other", () => {
    let g = buildGraph(NESTED);
    g = moveNode(g.nodes, g.edges, "s2.b1", { parentId: "s2", branch: "body", index: 2 });
    expect(stepsFromGraph(g.nodes, g.edges)[1].steps!.map((s) => s.name)).toEqual(["Check", "In 2", "In 1"]);
    g = moveNode(g.nodes, g.edges, "s2.b2.t1", { parentId: "s2.b2", branch: "else", index: 0 });
    const check = stepsFromGraph(g.nodes, g.edges)[1].steps![0];
    expect(check.steps).toEqual([]);
    expect(check.else_steps!.map((s) => s.name)).toEqual(["Yes", "No"]);
  });

  it("a box moves with everything inside it", () => {
    let g = buildGraph(NESTED);
    g = moveNode(g.nodes, g.edges, "s2.b2", { parentId: null, branch: "", index: 3 });
    const steps = stepsFromGraph(g.nodes, g.edges);
    expect(steps.map((s) => s.name)).toEqual(["A", "Each", "Z", "Check"]);
    expect(steps[3].steps!.map((s) => s.name)).toEqual(["Yes"]);
    expect(steps[3].else_steps!.map((s) => s.name)).toEqual(["No"]);
    // And back in.
    g = moveNode(g.nodes, g.edges, "s2.b2", { parentId: "s2", branch: "body", index: 0 });
    expect(stepsFromGraph(g.nodes, g.edges)[1].steps![0].else_steps!.map((s) => s.name)).toEqual(["No"]);
  });

  it("refuses a box inside itself, and blocks deeper than three, in words, and changes nothing", () => {
    const g = buildGraph(NESTED);
    expect(moveRefusal(g.nodes, "s2", { parentId: "s2.b2", branch: "then", index: 0 })).toBe(MOVE_INTO_ITSELF);
    expect(moveRefusal(g.nodes, "s2", { parentId: "s2", branch: "body", index: 0 })).toBe(MOVE_INTO_ITSELF);
    const same = moveNode(g.nodes, g.edges, "s2", { parentId: "s2.b2", branch: "then", index: 0 });
    expect(same.nodes).toBe(g.nodes);
    // Three deep is the most: an If (2 deep) in a For each in another For each.
    let deep = buildGraph([
      { ...leaf("Outer", { kind: "for_each" }), over: { from: "{{x}}" }, steps: [
        { ...leaf("Mid", { kind: "for_each" }), over: { from: "{{item}}" }, steps: [leaf("M")] },
      ] },
      { ...leaf("Pair", { kind: "if" }), condition: { left: "{{a}}", op: "empty" }, steps: [
        { ...leaf("Pair in", { kind: "if" }), condition: { left: "{{a}}", op: "empty" }, steps: [leaf("P")] },
      ] },
      { ...leaf("Lone", { kind: "if" }), condition: { left: "{{a}}", op: "empty" }, steps: [leaf("L")] },
    ]);
    const mid = idOf(deep.nodes, "Mid");
    // A one-deep If into the 2-deep Mid: 3 deep, allowed.
    expect(moveRefusal(deep.nodes, "s3", { parentId: mid, branch: "body", index: 0 })).toBeNull();
    // A two-deep If into Mid: 4 deep, refused.
    expect(moveRefusal(deep.nodes, "s2", { parentId: mid, branch: "body", index: 0 })).toBe(MOVE_TOO_DEEP);
    // A plain step can go into the deepest box.
    deep = moveNode(deep.nodes, deep.edges, "s3", { parentId: mid, branch: "body", index: 0 });
    expect(moveRefusal(deep.nodes, idOf(deep.nodes, "P"), { parentId: "s3", branch: "then", index: 0 })).toBeNull();
    // The trigger is not a step.
    expect(moveRefusal(deep.nodes, "trigger", { parentId: mid, branch: "body", index: 0 })).not.toBeNull();
    // A lane a box does not have.
    expect(moveRefusal(deep.nodes, idOf(deep.nodes, "M"), { parentId: "s1", branch: "else", index: 0 })).not.toBeNull();
  });
});

describe("where a drag lands", () => {
  it("the deepest box under the point, the lane under it, the place by how far right", () => {
    const g = buildGraph(NESTED);
    // Over the If's Otherwise lane, inside the For each: the If wins.
    expect(dropPlace(g.nodes, "s1", inLane(g.nodes, "s2.b2", "else"))).toEqual({
      parentId: "s2.b2", branch: "else", index: 0,
    });
    expect(dropPlace(g.nodes, "s1", inLane(g.nodes, "s2.b2", "then", "end"))).toEqual({
      parentId: "s2.b2", branch: "then", index: 1,
    });
    // Over the For each's own list, between In 1 and Check.
    const mid = (centerOf(g.nodes, "s2.b1").x + centerOf(g.nodes, "s2.b2").x) / 2;
    expect(dropPlace(g.nodes, "s1", { x: mid, y: inLane(g.nodes, "s2", "body").y })).toEqual({
      parentId: "s2", branch: "body", index: 1,
    });
    // Nowhere near a box.
    expect(dropPlace(g.nodes, "s1", { x: -5000, y: -5000 })).toBeNull();
    // A box is never its own target, nor a box inside it.
    expect(dropPlace(g.nodes, "s2", inLane(g.nodes, "s2.b2", "then"))).toBeNull();
  });

  it("a step dragged along its own list counts its place without itself", () => {
    const g = buildGraph(NESTED);
    const last = centerOf(g.nodes, "s2.b3");
    expect(dropPlace(g.nodes, "s2.b1", { x: last.x + 10, y: last.y })).toEqual({
      parentId: "s2", branch: "body", index: 2,
    });
  });

  it("a step dropped on no box goes into the chain by how far right it landed", () => {
    const g = buildGraph(NESTED);
    const a = centerOf(g.nodes, "s1");
    const z = centerOf(g.nodes, "s3");
    expect(topIndexAt(g.nodes, g.edges, "s2.b1", a.x - 10)).toBe(0);
    expect(topIndexAt(g.nodes, g.edges, "s2.b1", centerOf(g.nodes, "s2").x - 1)).toBe(1);
    expect(topIndexAt(g.nodes, g.edges, "s2.b1", centerOf(g.nodes, "s2").x + 1)).toBe(2);
    expect(topIndexAt(g.nodes, g.edges, "s2.b1", z.x + 10)).toBe(3);
  });
});

describe("the same moves from the keyboard", () => {
  it("offers earlier, later, out, and every list it may go into", () => {
    const g = buildGraph(NESTED);
    const c = moveChoices(g.nodes, g.edges, "s2.b2");
    expect(c.earlier).toEqual({ parentId: "s2", branch: "body", index: 0 });
    expect(c.later).toEqual({ parentId: "s2", branch: "body", index: 2 });
    expect(c.out).toEqual({ place: { parentId: null, branch: "", index: 2 }, boxName: "Each" });
    // Never into itself or its own list.
    expect(c.into.map((x) => x.label)).toEqual([]);
    const step = moveChoices(g.nodes, g.edges, "s2.b2.t1");
    expect(step.earlier).toBeNull();
    expect(step.later).toBeNull();
    expect(step.out).toEqual({ place: { parentId: "s2", branch: "body", index: 2 }, boxName: "Check" });
    expect(step.into.map((x) => x.label)).toEqual(["Each", "Check · Otherwise"]);
    // A step at the top: only into a box.
    const top = moveChoices(g.nodes, g.edges, "s1");
    expect([top.earlier, top.later, top.out]).toEqual([null, null, null]);
    expect(top.into.map((x) => x.label)).toEqual(["Each", "Check · Then", "Check · Otherwise"]);
  });

  it("the offered places are the moves a drag makes", () => {
    let g = buildGraph(NESTED);
    const c = moveChoices(g.nodes, g.edges, "s2.b2.t1");
    g = moveNode(g.nodes, g.edges, "s2.b2.t1", c.out!.place);
    expect(placeOf(g.nodes, g.edges, "s2.b2.t1")).toEqual({ parentId: "s2", branch: "body", index: 2 });
    expect(stepsFromGraph(g.nodes, g.edges)[1].steps!.map((s) => s.name)).toEqual(["In 1", "Check", "Yes", "In 2"]);
    const back = moveChoices(g.nodes, g.edges, "s2.b2.t1").into.find((x) => x.label === "Check · Then")!;
    g = moveNode(g.nodes, g.edges, "s2.b2.t1", back.place);
    expect(stepsFromGraph(g.nodes, g.edges)).toEqual(stepsFromGraph(buildGraph(NESTED).nodes, buildGraph(NESTED).edges));
  });

  it("a box that would go too deep is not offered", () => {
    const g = buildGraph([
      { ...leaf("Outer", { kind: "for_each" }), over: { from: "{{x}}" }, steps: [
        { ...leaf("Mid", { kind: "for_each" }), over: { from: "{{item}}" }, steps: [leaf("M")] },
      ] },
      { ...leaf("Pair", { kind: "if" }), condition: { left: "{{a}}", op: "empty" }, steps: [
        { ...leaf("Pair in", { kind: "if" }), condition: { left: "{{a}}", op: "empty" }, steps: [leaf("P")] },
      ] },
    ]);
    expect(moveChoices(g.nodes, g.edges, "s2").into.map((x) => x.label)).toEqual(["Outer"]);
  });
});

describe("the add menu's boxes", () => {
  it("a new box goes at the end, empty, with a name no step has", () => {
    const g = buildGraph(FLAT);
    const a = addBlockNode(g.nodes, g.edges, "if", "step-9", null);
    const steps = stepsFromGraph(a.nodes, a.edges);
    expect(steps.map((s) => [s.name, s.kind])).toEqual([["A", "agent"], ["B", "agent"], ["C", "agent"], ["If", "if"]]);
    expect(steps[3]).toMatchObject({ condition: {}, steps: [], else_steps: [] });
    const b = addBlockNode(a.nodes, a.edges, "if", "step-10", null);
    expect(freshBlockName(b.nodes, "if")).toBe("If 3");
    expect(stepsFromGraph(b.nodes, b.edges).map((s) => s.name).slice(-2)).toEqual(["If", "If 2"]);
    const each = addBlockNode(b.nodes, b.edges, "for_each", "step-11", null);
    expect(stepsFromGraph(each.nodes, each.edges).at(-1)).toMatchObject({ name: "For each", kind: "for_each", over: {}, steps: [] });
  });

  it("a new box goes inside the box picked, and is refused past three deep", () => {
    const g = buildGraph(NESTED);
    const a = addBlockNode(g.nodes, g.edges, "for_each", "step-9", { parentId: "s2.b2", branch: "else", index: 1 });
    expect(a.refused).toBeUndefined();
    expect(stepsFromGraph(a.nodes, a.edges)[1].steps![1].else_steps!.map((s) => s.kind)).toEqual(["agent", "for_each"]);
    const b = addBlockNode(a.nodes, a.edges, "if", "step-10", { parentId: "step-9", branch: "body", index: 0 });
    expect(b.refused).toBe(MOVE_TOO_DEEP);
    expect(b.nodes).toBe(a.nodes);
  });

  it("a step added inside a box can be dragged: it is not held in its box", () => {
    const g = buildGraph(NESTED);
    const next = addStepInside(g.nodes, "s2", "body", "step-9");
    for (const n of next.filter((x) => x.parentId)) {
      expect(n.extent, n.id).toBeUndefined();
      expect(n.draggable, n.id).not.toBe(false);
    }
  });
});

describe("the step count counts the steps inside a box", () => {
  it("countSteps, and the starter cards", () => {
    // A, Each, In 1, Check, Yes, No, In 2, Z.
    expect(countSteps(NESTED)).toBe(8);
    expect(countSteps(FLAT)).toBe(3);
    expect(countSteps([1, 2, 3])).toBe(3);
    expect(countSteps("nope")).toBe(0);
    // A kind that is not a block keeps its list to itself.
    expect(countSteps([{ kind: "agent", steps: [{}, {}] }])).toBe(1);
    const looked = STARTERS.find((s) => s.name === "look-at-every-file")!;
    expect(starterKindSummary(looked)).toBe("5 steps · notifies you");
  });
});

describe("the starter with each block", () => {
  it("has a For each with an If inside, and goes through the canvas unchanged", () => {
    const s = STARTERS.find((x) => x.name === "look-at-every-file")!;
    // The engine test saves and runs these very steps.
    expect(s.steps).toEqual(fixture.starter);
    expect(s.steps[0].kind).toBe("for_each");
    expect(s.steps[0].steps![0].kind).toBe("if");
    const g = buildGraph(s.steps as CanvasStep[]);
    const back = stepsFromGraph(g.nodes, g.edges);
    const again = buildGraph(back);
    expect(stepsFromGraph(again.nodes, again.edges)).toEqual(back);
    expect(back[0].steps![0].steps!.map((x) => x.name)).toEqual(["Read it", "One line on it"]);
    expect(back[0].over).toEqual({ files: { folder: ".", glob: "*" } });
  });
});
