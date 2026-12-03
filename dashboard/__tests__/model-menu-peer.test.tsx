/**
 * Next leaps 42-a (build-out plan R3.30): a paired computer's models in your
 * model menu.
 *
 * With "Use my models" on at the desk, the daemon lists the desk's models in
 * the laptop's catalog (GET /models) as rows with `source: "peer"`, `peer:
 * "desk"`, `label: "qwen3-coder · on desk"`, under the provider
 * `fleet-peer-<10 hex>` named "desk". Here: the menu says so ("qwen3-coder ·
 * on desk", under "your network"), a pick sends that provider and model, the
 * receipt says where it ran ("on desk · your network"), the live line reads
 * the daemon's wait words, and the Model servers page calls it a paired
 * computer's server, changed on that computer.
 */

import { afterEach, describe, expect, it } from "vitest";
import { useState } from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import {
  KIND_BADGE,
  ModelMenu,
  PROVIDER_RANK,
  modelProvidersOf,
  modelTriggerOf,
  rowKind,
} from "@/components/chat/ModelMenu";
import { modelText } from "@/components/ModelRowBits";
import { TurnReceipt, isPeerProvider, replyWhere, wherePeerTitle } from "@/components/chat/TurnReceipt";
import { answeredModelName } from "@/lib/answeredModel";
import { cloudAskFor } from "@/lib/localOnly";
import { decodeSSE } from "@/lib/useChatStream";
import { PEER_NODE_NOTE, isPeerNode, nodeName } from "@/lib/fleet";
import { MODELS_HINT } from "@/lib/otherComputers";
import type { ModelOption } from "@/lib/types";

const PEER = "fleet-peer-a929898a6c";

const row = (provider: string, model: string, extra: Partial<ModelOption> = {}): ModelOption =>
  ({ provider, model, kind: "local", available: true, inherited_from: null, ...extra }) as ModelOption;

/** What the daemon sends for the desk's model (routes/connections). */
const deskRow = (extra: Partial<ModelOption> = {}) =>
  row(PEER, "qwen3-coder", {
    name: "desk",
    source: "peer",
    peer: "desk",
    label: "qwen3-coder · on desk",
    on_this_network: true,
    ...extra,
  });

const CATALOG: ModelOption[] = [
  row("claude-cli", "claude-opus-4-8", { kind: "cli", label: "Opus 4.8" }),
  row("ollama", "qwen3:8b", { on_this_network: true, size_b: 8 }),
  deskRow(),
];

afterEach(() => cleanup());

describe("the model menu: a paired computer's model", () => {
  it("reads 'qwen3-coder · on desk' and ranks with your own hardware under 'your network'", () => {
    const desk = deskRow();
    expect(modelText(desk, CATALOG)).toBe("qwen3-coder · on desk");
    expect(rowKind(desk)).toBe("network");
    expect(KIND_BADGE.network.text).toBe("your network");
    expect(PROVIDER_RANK.network).toBe(PROVIDER_RANK.local);
    const groups = modelProvidersOf(CATALOG);
    const g = groups.find((p) => p.id === PEER);
    expect(g).toMatchObject({ label: "desk", kind: "network", available: true });
    // Your own hardware first, the plans after it.
    expect(groups.findIndex((p) => p.id === PEER)).toBeLessThan(groups.findIndex((p) => p.id === "claude-cli"));
  });

  it("at a public address it is never 'your network': the daemon said cloud, the badge says cloud", () => {
    const off = deskRow({ on_this_network: false });
    expect(rowKind(off)).toBe("endpoint");
    expect(KIND_BADGE[rowKind(off)].text).toBe("cloud");
  });

  it("a desk the laptop cannot reach is listed offline, never picked", () => {
    const g = modelProvidersOf([deskRow({ available: false })]).find((p) => p.id === PEER);
    expect(g?.available).toBe(false);
  });

  it("the menu shows the desk with its badge, its model in its words, and a pick sends that provider and model", () => {
    const picks: string[] = [];
    function Menu() {
      const [open, setOpen] = useState(false);
      const [choice, setChoice] = useState("");
      return (
        <ModelMenu
          open={open}
          onOpenChange={setOpen}
          choice={choice}
          models={CATALOG}
          trigger={modelTriggerOf(choice, CATALOG, "", "")}
          onPick={(v) => {
            picks.push(v);
            setChoice(v);
          }}
          onMakeDefault={() => {}}
        />
      );
    }
    render(<Menu />);
    fireEvent.click(screen.getByTitle("Switch model"));
    const menu = screen.getByTestId("model-menu");
    const deskButton = within(menu).getByText("desk").closest("button") as HTMLButtonElement;
    expect(within(deskButton).getByTestId("model-kind-badge").textContent).toBe("your network");
    expect(within(deskButton).getByTestId("model-kind-badge").getAttribute("title")).toMatch(/paired computer/);
    fireEvent.click(deskButton);
    const panel = screen.getByTestId("model-sub");
    const pickRow = within(panel).getByText("qwen3-coder · on desk").closest("button") as HTMLButtonElement;
    fireEvent.click(pickRow);
    expect(picks).toEqual([`${PEER}::qwen3-coder`]);
  });
});

describe("the receipt: where it ran", () => {
  it("says 'on desk · your network' for a reply the desk's model wrote", () => {
    expect(isPeerProvider(PEER)).toBe(true);
    expect(isPeerProvider("fleet-gpu")).toBe(false);
    expect(isPeerProvider("fleet-peer-box")).toBe(false);
    const where = replyWhere({ provider: PEER, model: "qwen3-coder", label: "desk", on_this_network: true });
    expect(where).toEqual({ on: "on desk", tail: "your network", title: wherePeerTitle("desk") });
    expect(where?.title).toBe("Ran on desk, a paired computer on your network. Nothing left your network.");
  });

  it("the whole line reads 'answered by qwen3-coder on desk · your network', the computer said once", () => {
    // The chat page names who answered from the catalog row, whose label is
    // the menu's "qwen3-coder · on desk" (seen doubled at 390 px in review).
    const who = answeredModelName({ provider: PEER, model: "qwen3-coder", label: "desk" }, [
      { provider: PEER, model: "qwen3-coder", label: "qwen3-coder · on desk" },
    ]);
    expect(who).toBe("qwen3-coder");
    render(
      <TurnReceipt
        inline
        route={{ provider: PEER, model: "qwen3-coder", label: "desk", reason: "default", on_this_network: true }}
        modelName={who}
      />,
    );
    expect(screen.getByTestId("turn-answered-by").textContent).toBe("answered by qwen3-coder on desk");
    expect(screen.getByTestId("turn-where").textContent).toBe("your network");
    expect(screen.getByTestId("turn-receipt").textContent).not.toMatch(/on desk.*on desk/);
  });

  it("a desk model that went off the network reads cloud, as any server does", () => {
    const where = replyWhere({ provider: PEER, model: "qwen3-coder", label: "desk", on_this_network: false });
    expect(where?.tail).toBe("cloud");
  });

  it("a server of your own is unchanged", () => {
    const where = replyWhere({ provider: "fleet-gpu", model: "m", label: "DGX Spark", on_this_network: true });
    expect(where).toMatchObject({ on: "on DGX Spark", tail: null });
  });
});

describe("the live line: a message that waits says so", () => {
  it("decodes the daemon's wait and its end, and drops anything else", () => {
    const words = "desk is busy with its own work. This message waits for a free slot there.";
    expect(decodeSSE("provider_wait", JSON.stringify({ state: "waiting", words, attempt: 1, of: 1 }))).toEqual({
      type: "provider_wait",
      words,
    });
    expect(decodeSSE("provider_wait", JSON.stringify({ state: "trying", attempt: 1, of: 1 }))).toEqual({
      type: "provider_wait",
      words: null,
    });
    expect(decodeSSE("provider_wait", JSON.stringify({ state: "waiting" }))).toBeNull();
    expect(decodeSSE("provider_wait", "not json")).toBeNull();
  });
});

describe("Local only: the ask-first card (review round 6)", () => {
  it("never asks to send to a paired computer that stopped sharing: the daemon's refusal says so", () => {
    // The desk stopped sharing: the catalog no longer lists its model.
    const without = CATALOG.filter((r) => r.provider !== PEER);
    expect(cloudAskFor(PEER, "qwen3-coder", without)).toBeNull();
    expect(cloudAskFor(PEER, "", without)).toBeNull();
  });

  it("still asks about a desk at a public address, and about any other model the catalog does not list", () => {
    expect(cloudAskFor(PEER, "qwen3-coder", [deskRow({ on_this_network: false })])).toEqual({
      provider: PEER,
      model: "qwen3-coder",
      name: "qwen3-coder",
    });
    expect(cloudAskFor(PEER, "qwen3-coder", CATALOG)).toBeNull();
    expect(cloudAskFor("fleet-gpu", "m", [])?.provider).toBe("fleet-gpu");
    expect(cloudAskFor("fleet-peer-box", "m", [])?.provider).toBe("fleet-peer-box");
  });
});

describe("Model servers and Your other computers", () => {
  it("a paired computer's server is named so, and says where it is changed", () => {
    const node = { id: "peer-a929898a6c", label: "desk", base_url: "http://10.0.0.2:8787/peer/v1/models/gpu", kind: "openai-compat", source: "peer" };
    expect(isPeerNode(node)).toBe(true);
    expect(nodeName(node)).toBe("desk (paired computer)");
    expect(nodeName({ ...node, source: "user" })).toBe("desk");
    expect(PEER_NODE_NOTE).toBe("Shared by a paired computer. What it shares is changed on that computer.");
  });

  it("the card says what Use my models lets the other computer do", () => {
    expect(MODELS_HINT).toMatch(/never a cloud one/);
    expect(MODELS_HINT).toMatch(/Your own work goes first/);
  });
});
