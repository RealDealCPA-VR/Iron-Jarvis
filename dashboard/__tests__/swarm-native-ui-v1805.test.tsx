/**
 * v1.805.0 — Iron Jarvis Native Swarm UI tests.
 *
 * Proves:
 * 1. `encodeGif89a` produces standards-compliant GIF89a binaries (magic header,
 *    256-color GCT, Netscape 2.0 loop block, per-frame GCE + Image Descriptor,
 *    variable-width 9..12-bit LZW with clear-code resets, and 0x3B trailer),
 *    verified via a real independent GIF89a/LZW round-trip decoder!
 * 2. `SwarmRoleAvatar`, `SwarmRoleAvatarSvg`, and `inferSwarmRole` map all 5
 *    roles (`lead`, `doer`, `reviewer`, `researcher`, `integrator`) distinctly
 *    with accessible titles and non-color state cues.
 * 3. `mentionsTreeLayout` and `buildSwarmMentionStats` guarantee zero-overlap
 *    top-down layouts, exact directed mention counts, `@all` edge expansion,
 *    and `noMentionMembers` tracking.
 * 4. `SwarmPane` renders custom role avatars, top-down Mentions counts &
 *    `Expand @all` & dotted no-mention rings, Stream Gauge Strip, hover/select
 *    telemetry card, `Even pacing` / `Real-time` + `1x` / `2x`, offline
 *    `Export GIF` trigger, custom `endpoint`, `liveSnapshot`, and `onSelectWorker`.
 * 5. `TeamControl` (`HarnessTeam.tsx`) + `sessionTeam.ts` toggle `Standard` ↔
 *    `Swarm`, send `mode: "swarm"` when enabled, omit `mode` when `Standard`,
 *    and persist `mode` with folder team defaults.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    FakeApiError,
    gets: {} as Record<string, unknown>,
    calls: [] as { method: string; path: string; body?: unknown }[],
    answers: {} as Record<string, unknown | ((body: unknown) => unknown)>,
  };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    const hit = method === "GET" ? api.gets[path] : api.answers[`${method} ${path}`];
    const val = typeof hit === "function" ? (hit as (arg: unknown) => unknown)(method === "GET" ? path : body) : hit;
    if (val instanceof Error) return Promise.reject(val);
    if (val === undefined && method === "GET") return Promise.reject(new api.FakeApiError(`unmocked ${path}`, 404));
    return Promise.resolve(val ?? {});
  };
  return {
    ApiError: api.FakeApiError,
    API_BASE: "http://127.0.0.1:8787",
    ijToken: () => "",
    get: (p: string) => answer("GET", p),
    post: (p: string, b?: unknown) => answer("POST", p, b),
    put: (p: string, b?: unknown) => answer("PUT", p, b),
    patch: (p: string, b?: unknown) => answer("PATCH", p, b),
    del: (p: string) => answer("DELETE", p),
  };
});

import {
  buildSwarmMentionStats,
  decodeSwarmSnapshot,
  inferSwarmRole,
  mentionsLayout,
  mentionsTreeLayout,
  mergeSwarmIncrement,
  swarmPlaybackDelayMs,
  type SwarmMember,
  type SwarmRoleKind,
  type SwarmSnapshot,
} from "@/lib/buildSwarm";
import {
  SWARM_ROLE_SPECS,
  SwarmRoleAvatar,
  SwarmRoleAvatarSvg,
} from "@/components/buildCode/SwarmRoleAvatar";
import {
  SWARM_GIF_MAX_FRAMES,
  encodeGif89a,
  selectExportSteps,
  swarmGifFilename,
  type GifFrame,
} from "@/lib/swarmGifExport";
import { SWARM_LIVE_POLL_MS, SwarmPane } from "@/components/buildCode/SwarmPane";
import {
  TEAM_MODE_STANDARD_HINT,
  TEAM_MODE_SWARM_HINT,
  decodeSessionTeam,
  decodeTeamNames,
  sameTeam,
  teamMode,
  teamNamesOf,
  teamPatch,
  type SessionTeam,
  type TeamNames,
} from "@/lib/sessionTeam";
import { TeamControl } from "@/components/harness/HarnessTeam";

// ── Independent GIF89a + Variable-Width LZW Decoder for round-trip proofs ───

interface DecodedGif {
  header: string;
  width: number;
  height: number;
  gctColors: number;
  hasNetscapeLoop: boolean;
  loopCount: number | null;
  frames: Array<{
    delayCs: number;
    width: number;
    height: number;
    pixels: Uint8Array;
    clearCodeCount: number;
  }>;
  hasTrailer: boolean;
}

function decodeGif89a(bytes: Uint8Array): DecodedGif {
  const header = String.fromCharCode(...bytes.subarray(0, 6));
  const width = bytes[6] | (bytes[7] << 8);
  const height = bytes[8] | (bytes[9] << 8);
  const packed = bytes[10];
  const hasGct = (packed & 0x80) !== 0;
  const gctColors = hasGct ? 1 << ((packed & 0x07) + 1) : 0;

  let pos = 13 + gctColors * 3;
  let hasNetscapeLoop = false;
  let loopCount: number | null = null;
  let pendingDelayCs = 0;
  let hasTrailer = false;
  const frames: DecodedGif["frames"] = [];

  while (pos < bytes.length) {
    const intro = bytes[pos++];
    if (intro === 0x3b) {
      hasTrailer = true;
      break;
    }
    if (intro === 0x21) {
      const label = bytes[pos++];
      if (label === 0xff) {
        const blockSize = bytes[pos++];
        const appId = String.fromCharCode(...bytes.subarray(pos, pos + blockSize));
        pos += blockSize;
        const subLen = bytes[pos++];
        if (appId === "NETSCAPE2.0" && subLen === 3 && bytes[pos] === 1) {
          hasNetscapeLoop = true;
          loopCount = bytes[pos + 1] | (bytes[pos + 2] << 8);
        }
        pos += subLen;
        while (pos < bytes.length) {
          const skip = bytes[pos++];
          if (skip === 0) break;
          pos += skip;
        }
      } else if (label === 0xf9) {
        const blockSize = bytes[pos++];
        expect(blockSize).toBe(4);
        pendingDelayCs = bytes[pos + 1] | (bytes[pos + 2] << 8);
        pos += blockSize;
        expect(bytes[pos++]).toBe(0);
      } else {
        while (pos < bytes.length) {
          const skip = bytes[pos++];
          if (skip === 0) break;
          pos += skip;
        }
      }
    } else if (intro === 0x2c) {
      pos += 4; // left, top
      const fw = bytes[pos] | (bytes[pos + 1] << 8);
      const fh = bytes[pos + 2] | (bytes[pos + 3] << 8);
      const imgPacked = bytes[pos + 4];
      pos += 5;
      if (imgPacked & 0x80) {
        pos += (1 << ((imgPacked & 0x07) + 1)) * 3;
      }
      const minCodeSize = bytes[pos++];
      const subChunks: number[] = [];
      while (pos < bytes.length) {
        const len = bytes[pos++];
        if (len === 0) break;
        for (let i = 0; i < len; i += 1) subChunks.push(bytes[pos++]);
      }

      // Decode LZW stream strictly per GIF89a spec.
      const clearCode = 1 << minCodeSize;
      const eoiCode = clearCode + 1;
      let codeSize = minCodeSize + 1;
      let nextCode = clearCode + 2;
      let bitPos = 0;
      const readCode = (): number => {
        let code = 0;
        for (let b = 0; b < codeSize; b += 1) {
          const byteIdx = bitPos >> 3;
          const bitIdx = bitPos & 7;
          if (byteIdx < subChunks.length && (subChunks[byteIdx] & (1 << bitIdx))) {
            code |= 1 << b;
          }
          bitPos += 1;
        }
        return code;
      };

      const dict: number[][] = [];
      const resetDict = () => {
        dict.length = 0;
        for (let i = 0; i < clearCode; i += 1) dict.push([i]);
        dict.push([]); // clear
        dict.push([]); // eoi
        codeSize = minCodeSize + 1;
        nextCode = clearCode + 2;
      };
      resetDict();

      const out: number[] = [];
      let prevEntry: number[] | null = null;
      let clearCodeCount = 0;

      while (true) {
        const code = readCode();
        if (code === clearCode) {
          clearCodeCount += 1;
          resetDict();
          prevEntry = null;
          continue;
        }
        if (code === eoiCode) break;
        let entry: number[];
        if (code < dict.length) {
          entry = dict[code];
        } else if (code === nextCode && prevEntry) {
          entry = [...prevEntry, prevEntry[0]];
        } else {
          throw new Error(`Invalid LZW code ${code} (dict=${dict.length}, next=${nextCode}, codeSize=${codeSize})`);
        }
        for (const px of entry) out.push(px);
        if (prevEntry && nextCode < 4096) {
          dict.push([...prevEntry, entry[0]]);
          nextCode += 1;
          if (nextCode === 1 << codeSize && codeSize < 12) {
            codeSize += 1;
          }
        }
        prevEntry = entry;
      }

      frames.push({
        delayCs: pendingDelayCs,
        width: fw,
        height: fh,
        pixels: new Uint8Array(out),
        clearCodeCount,
      });
    } else {
      throw new Error(`Unexpected GIF block introducer 0x${intro.toString(16)} at offset ${pos - 1}`);
    }
  }

  return { header, width, height, gctColors, hasNetscapeLoop, loopCount, frames, hasTrailer };
}

// ── Fixtures ────────────────────────────────────────────────────────────────

const NATIVE_RAW_SWARM = {
  active: true,
  source: "native",
  title: "Native Swarm Release",
  live: true,
  goal: {
    title: "Parallel build & review",
    line: "Run specialized local workers in parallel with shared board handoffs.",
  },
  threads: [
    {
      id: "core",
      title: "Core Engine",
      goal: "Build & check stream scheduler",
      tasks: ["doer-core", "rev-core"],
    },
    {
      id: "research",
      title: "Audit & Merge",
      goal: "Scout edge cases and integrate",
      tasks: ["scout-docs", "integrator-main"],
    },
  ],
  streams: [
    {
      endpoint_key: "deepseek-v4.1",
      provider: "ollama",
      label: "DeepSeek V4.1",
      model: "deepseek-v4.1",
      active: 6,
      max_streams: 32,
      queued: 0,
      cache_pct: 96,
    },
    {
      endpoint_key: "glm-5.3",
      provider: "ollama",
      label: "GLM-5.3",
      model: "glm-5.3",
      active: 4,
      max_streams: 4,
      queued: 1,
      cache_pct: 84,
    },
  ],
  members: [
    {
      name: "coordinator",
      role: "coordinator",
      swarm_role: "lead",
      harness: "",
      provider: "ollama",
      model: "deepseek-v4.1",
      state: "working",
      killed: false,
      task: "Lead native swarm run",
      last_read_seq: 5,
      last_post_seq: 4,
      last_post_time: "2026-12-25 14:04:00",
      tokens_in: 12400,
      tokens_out: 2100,
      cache_pct: 96,
      steps: 4,
    },
    {
      name: "doer-core",
      role: "worker",
      swarm_role: "doer",
      harness: "",
      provider: "ollama",
      model: "deepseek-v4.1",
      state: "working",
      killed: false,
      task: "Implement scheduler",
      last_read_seq: 5,
      last_post_seq: 2,
      last_post_time: "2026-12-25 14:01:30",
      tokens_in: 28000,
      tokens_out: 4500,
      cache_pct: 95,
      steps: 11,
      worktree_branch: "ij/swarm-doer-core",
      stream_state: "active",
      child_session_id: "child_doer_1",
    },
    {
      name: "rev-core",
      role: "worker",
      harness: "",
      provider: "ollama",
      model: "glm-5.3",
      state: "waiting",
      killed: false,
      task: "Review scheduler diff",
      last_read_seq: 5,
      last_post_seq: 3,
      last_post_time: "2026-12-25 14:03:00",
      tokens_in: 8200,
      tokens_out: 1100,
      cache_pct: 84,
      steps: 3,
      stream_state: "queued",
      stream_note: "Waiting for GLM-5.3 stream slot",
      child_session_id: "child_rev_1",
    },
    {
      name: "scout-docs",
      role: "worker",
      harness: "",
      provider: "ollama",
      model: "deepseek-v4.1",
      state: "done",
      killed: false,
      task: "Audit existing rules",
      last_read_seq: 5,
      last_post_seq: 5,
      last_post_time: "2026-12-25 14:05:00",
      steps: 5,
    },
    {
      name: "integrator-main",
      role: "worker",
      harness: "",
      provider: "ollama",
      model: "deepseek-v4.1",
      state: "waiting",
      killed: false,
      task: "Merge verified slices",
      last_read_seq: 5,
      last_post_seq: 0,
      last_post_time: "",
    },
  ],
  messages: [
    {
      seq: 1,
      agent: "coordinator",
      text: "@doer-core @scout-docs Kick off scheduler and audit.",
      mentions: ["doer-core", "scout-docs"],
      time: "2026-12-25 14:00:00",
      done: false,
    },
    {
      seq: 2,
      agent: "doer-core",
      text: "@rev-core Please review scheduler implementation.",
      mentions: ["rev-core"],
      time: "2026-12-25 14:01:30",
      done: false,
    },
    {
      seq: 3,
      agent: "rev-core",
      text: "@doer-core Looks solid, add edge test.",
      mentions: ["doer-core"],
      time: "2026-12-25 14:03:00",
      done: false,
    },
    {
      seq: 4,
      agent: "coordinator",
      text: "@all Checkpoints due in 5 minutes.",
      mentions: ["all"],
      time: "2026-12-25 14:04:00",
      done: false,
    },
    {
      seq: 5,
      agent: "scout-docs",
      text: "Audit report landed in docs/audit.md (no mention needed).",
      mentions: [],
      time: "2026-12-25 14:05:00",
      done: true,
    },
  ],
  head: 5,
  truncated: false,
  updated_at: 1735135500,
};

beforeEach(() => {
  api.calls = [];
  api.gets = {};
  api.answers = {};
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

// ── 1. Pure GIF89a animated encoder tests ───────────────────────────────────

describe("lib/swarmGifExport pure GIF89a encoder", () => {
  it("encodes a valid multi-frame GIF89a with Netscape loop, GCE delays, LZW blocks, and 0x3B trailer — round-trip verified", () => {
    const w = 16;
    const h = 12;
    const makeSolidFrame = (r: number, g: number, b: number, delayMs: number): GifFrame => {
      const rgba = new Uint8Array(w * h * 4);
      for (let i = 0; i < w * h; i += 1) {
        rgba[i * 4] = r;
        rgba[i * 4 + 1] = g;
        rgba[i * 4 + 2] = b;
        rgba[i * 4 + 3] = 255;
      }
      return { rgba, delayMs };
    };

    // Frame 0: ink-950 (#070809 -> palette index 0), Frame 1: emerald-400 (#34d399 -> palette index 17),
    // Frame 2: checker of cyan (#22d3ee -> 21) and amber (#fbbf24 -> 25).
    const f0 = makeSolidFrame(7, 8, 9, 600);
    const f1 = makeSolidFrame(52, 211, 153, 1200);
    const f2Rgba = new Uint8Array(w * h * 4);
    for (let y = 0; y < h; y += 1) {
      for (let x = 0; x < w; x += 1) {
        const idx = (y * w + x) * 4;
        const even = (x + y) % 2 === 0;
        f2Rgba[idx] = even ? 34 : 251;
        f2Rgba[idx + 1] = even ? 211 : 191;
        f2Rgba[idx + 2] = even ? 238 : 36;
        f2Rgba[idx + 3] = 255;
      }
    }

    const bytes = encodeGif89a([f0, f1, { rgba: f2Rgba, delayMs: 1800 }], w, h);

    // Structural magic bytes + trailer
    expect(String.fromCharCode(...bytes.subarray(0, 6))).toBe("GIF89a");
    expect(bytes[bytes.length - 1]).toBe(0x3b);

    // Independent full GIF89a + LZW round-trip decode!
    const decoded = decodeGif89a(bytes);
    expect(decoded.header).toBe("GIF89a");
    expect(decoded.width).toBe(w);
    expect(decoded.height).toBe(h);
    expect(decoded.gctColors).toBe(256);
    expect(decoded.hasNetscapeLoop).toBe(true);
    expect(decoded.loopCount).toBe(0);
    expect(decoded.hasTrailer).toBe(true);
    expect(decoded.frames).toHaveLength(3);

    expect(decoded.frames[0].delayCs).toBe(60);
    expect(decoded.frames[1].delayCs).toBe(120);
    expect(decoded.frames[2].delayCs).toBe(180);

    expect(decoded.frames[0].pixels).toHaveLength(w * h);
    expect(decoded.frames[0].pixels.every((p) => p === 0)).toBe(true);
    expect(decoded.frames[1].pixels.every((p) => p === 17)).toBe(true);
    for (let y = 0; y < h; y += 1) {
      for (let x = 0; x < w; x += 1) {
        expect(decoded.frames[2].pixels[y * w + x]).toBe((x + y) % 2 === 0 ? 21 : 25);
      }
    }
  });

  it("handles high-entropy frames crossing 9->10->11->12-bit LZW transitions AND clear-code table resets cleanly", () => {
    const w = 128;
    const h = 96; // 12,288 pixels -> forces multiple 4096-entry LZW clear-code resets!
    const rgba = new Uint8Array(w * h * 4);
    const steps = [0, 51, 102, 153, 204, 255];
    let seed = 0x13579bdf;
    for (let i = 0; i < w * h; i += 1) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      const r = steps[seed % 6];
      const g = steps[(seed >>> 4) % 6];
      const b = steps[(seed >>> 8) % 6];
      rgba[i * 4] = r;
      rgba[i * 4 + 1] = g;
      rgba[i * 4 + 2] = b;
      rgba[i * 4 + 3] = 255;
    }

    const bytes = encodeGif89a([{ rgba, delayMs: 100 }], w, h);
    const decoded = decodeGif89a(bytes);
    expect(decoded.hasTrailer).toBe(true);
    expect(decoded.frames).toHaveLength(1);
    expect(decoded.frames[0].pixels).toHaveLength(w * h);
    // Must have emitted more than 1 CLEAR code (initial + at least one 4096-overflow reset).
    expect(decoded.frames[0].clearCodeCount).toBeGreaterThan(1);
  });

  it("downsamples >120 swarm steps cleanly with even stride preserving first and last steps, and formats filenames", () => {
    const msgs = Array.from({ length: 250 }, (_, i) => ({
      seq: i + 1,
      agent: "coordinator",
      text: `msg ${i + 1}`,
      mentions: [],
      time: "",
      done: false,
    }));
    const picked = selectExportSteps(msgs, 120);
    expect(picked).toHaveLength(120);
    expect(picked[0].seq).toBe(1);
    expect(picked[picked.length - 1].seq).toBe(250);
    // Strictly increasing sequence numbers
    for (let i = 1; i < picked.length; i += 1) {
      expect(picked[i].seq).toBeGreaterThan(picked[i - 1].seq);
    }

    expect(swarmGifFilename("Native Swarm Release!", "mentions")).toBe("native-swarm-release-swarm-mentions.gif");
    expect(swarmGifFilename("   ", "hive")).toBe("swarm-swarm-hive.gif");
  });

  it("guards NaN/zero/negative dimensions (never hangs), clamps NaN delayMs >= 2cs, and clamps NaN/non-positive/huge maxFrames", () => {
    const validFrame: GifFrame = { rgba: new Uint8Array(4 * 4 * 4).fill(255), delayMs: 100 };
    expect(() => encodeGif89a([validFrame], Number.NaN, 4)).toThrow(/Invalid GIF dimensions/);
    expect(() => encodeGif89a([validFrame], 4, Number.NaN)).toThrow(/Invalid GIF dimensions/);
    expect(() => encodeGif89a([validFrame], Number.POSITIVE_INFINITY, 4)).toThrow(/Invalid GIF dimensions/);
    expect(() => encodeGif89a([validFrame], 0, 4)).toThrow(/Invalid GIF dimensions/);
    expect(() => encodeGif89a([validFrame], -8, 4)).toThrow(/Invalid GIF dimensions/);
    expect(() => encodeGif89a([], 4, 4)).toThrow(/zero frames/);

    // NaN or negative delayMs clamps cleanly to 2cs (20ms), never 0cs.
    const nanDelayBytes = encodeGif89a(
      [
        { rgba: new Uint8Array(4 * 4 * 4).fill(255), delayMs: Number.NaN },
        { rgba: new Uint8Array(4 * 4 * 4).fill(255), delayMs: -500 },
      ],
      4,
      4,
    );
    const decoded = decodeGif89a(nanDelayBytes);
    expect(decoded.frames).toHaveLength(2);
    expect(decoded.frames[0].delayCs).toBe(2);
    expect(decoded.frames[1].delayCs).toBe(2);

    // selectExportSteps handles NaN, <=0, and >SWARM_GIF_MAX_FRAMES safely.
    const msgs = Array.from({ length: 150 }, (_, i) => ({
      seq: i + 1,
      agent: "coordinator",
      text: `step ${i + 1}`,
      mentions: [],
      time: "",
      done: false,
    }));
    expect(selectExportSteps(msgs, Number.NaN)).toHaveLength(SWARM_GIF_MAX_FRAMES);
    expect(selectExportSteps(msgs, 0)).toHaveLength(SWARM_GIF_MAX_FRAMES);
    expect(selectExportSteps(msgs, -10)).toHaveLength(SWARM_GIF_MAX_FRAMES);
    expect(selectExportSteps(msgs, 999)).toHaveLength(SWARM_GIF_MAX_FRAMES);
    expect(selectExportSteps(msgs, 1)).toEqual([msgs[149]]);
  });
});

// ── 2. SwarmRoleAvatar & inferSwarmRole ─────────────────────────────────────

describe("SwarmRoleAvatar & inferSwarmRole", () => {
  it("inferSwarmRole maps explicit swarmRole, coordinator, and naming prefixes cleanly across all 5 roles", () => {
    expect(inferSwarmRole({ name: "coordinator", role: "coordinator" })).toBe("lead");
    expect(inferSwarmRole({ name: "lead-main", role: "worker" })).toBe("lead");
    expect(inferSwarmRole({ name: "custom", role: "worker", swarmRole: "integrator" })).toBe("integrator");
    expect(inferSwarmRole({ name: "rev-backend", role: "worker" })).toBe("reviewer");
    expect(inferSwarmRole({ name: "ui-reviewer", role: "worker" })).toBe("reviewer");
    expect(inferSwarmRole({ name: "verif-gate", role: "worker" })).toBe("reviewer");
    expect(inferSwarmRole({ name: "research-api", role: "worker" })).toBe("researcher");
    expect(inferSwarmRole({ name: "audit-security", role: "worker" })).toBe("researcher");
    expect(inferSwarmRole({ name: "explorer-1", role: "worker" })).toBe("researcher");
    expect(inferSwarmRole({ name: "scout-db", role: "worker" })).toBe("researcher");
    expect(inferSwarmRole({ name: "integrator", role: "worker" })).toBe("integrator");
    expect(inferSwarmRole({ name: "merge-bot", role: "worker" })).toBe("integrator");
    expect(inferSwarmRole({ name: "ship-release", role: "worker" })).toBe("integrator");
    expect(inferSwarmRole({ name: "be-doer", role: "worker" })).toBe("doer");
    expect(inferSwarmRole({ name: "worker-2", role: "worker" })).toBe("doer");
  });

  it("renders distinct SVG emblems, accessible titles, and non-color state cues for all 5 roles", () => {
    const roles: SwarmRoleKind[] = ["lead", "doer", "reviewer", "researcher", "integrator"];
    const labels: Record<SwarmRoleKind, string> = {
      lead: "Lead",
      doer: "Doer",
      reviewer: "Reviewer",
      researcher: "Researcher",
      integrator: "Integrator",
    };

    const accents = new Set<string>();
    for (const role of roles) {
      accents.add(SWARM_ROLE_SPECS[role].accent);
      const { container, unmount } = render(
        <SwarmRoleAvatar role={role} state={role === "reviewer" ? "done" : "working"} />,
      );
      const svg = screen.getByTestId(`swarm-role-avatar-${role}`);
      expect(svg.getAttribute("aria-label")).toContain(labels[role]);
      expect(svg.querySelector("title")?.textContent).toContain(labels[role]);
      expect(svg.querySelector(`[data-role-emblem="${role}"]`)).not.toBeNull();
      expect(container.querySelector(`[data-swarm-state-cue="${role === "reviewer" ? "done" : "working"}"]`)).not.toBeNull();
      unmount();
    }
    // Every role has its own distinct accent color.
    expect(accents.size).toBe(5);

    // Queued & retired state cues in SVG <g> renderer
    const { container } = render(
      <svg>
        <SwarmRoleAvatarSvg role="doer" cx={30} cy={30} state="waiting" streamState="queued" />
        <SwarmRoleAvatarSvg role="integrator" cx={80} cy={30} state="killed" />
      </svg>,
    );
    expect(container.querySelector('[data-swarm-state-cue="queued"]')).not.toBeNull();
    expect(container.querySelector('[data-swarm-state-cue="killed"]')).not.toBeNull();
  });
});

// ── 3. mentionsTreeLayout & buildSwarmMentionStats ──────────────────────────

describe("mentionsTreeLayout & buildSwarmMentionStats", () => {
  it("places Coordinator centered on row 0 and workers in balanced zero-overlap rows underneath", () => {
    for (const workerCount of [0, 1, 2, 3, 4, 5, 6, 8, 12, 30]) {
      const members = [
        { name: "coordinator", role: "coordinator" as const },
        ...Array.from({ length: workerCount }, (_, i) => ({ name: `w-${i + 1}`, role: "worker" as const })),
      ];
      const layout = mentionsTreeLayout(members);
      expect(layout.nodes).toHaveLength(workerCount + 1);
      const coord = layout.nodes.find((n) => n.name === "coordinator")!;
      expect(coord.cx).toBe(0);
      expect(coord.cy).toBe(0);
      expect(coord.row).toBe(0);
      expect(coord.isCenter).toBe(true);

      // Coordinator must remain horizontally centered in viewBox even for 0–1 workers!
      const vbCenterX = layout.viewBox.x + layout.viewBox.width / 2;
      expect(Math.abs(vbCenterX - coord.cx)).toBeLessThan(0.1);

      // Every worker sits strictly below Coordinator.
      for (const n of layout.nodes) {
        if (n.name === "coordinator") continue;
        expect(n.cy).toBeGreaterThan(coord.cy);
        expect(n.row).toBeGreaterThanOrEqual(1);
      }

      // Pairwise non-overlap across ALL nodes (center-to-center >= sum of radii + 30px margin).
      for (let i = 0; i < layout.nodes.length; i += 1) {
        for (let j = i + 1; j < layout.nodes.length; j += 1) {
          const a = layout.nodes[i];
          const b = layout.nodes[j];
          const dist = Math.hypot(a.cx - b.cx, a.cy - b.cy);
          expect(dist, `overlap at workerCount=${workerCount} between ${a.name} & ${b.name}`).toBeGreaterThanOrEqual(
            a.radius + b.radius + 30,
          );
        }
      }
    }

    // Empty member list handled cleanly with positive viewBox.
    const emptyLayout = mentionsTreeLayout([]);
    expect(emptyLayout.nodes).toEqual([]);
    expect(emptyLayout.rows).toBe(0);
    expect(emptyLayout.viewBox.width).toBeGreaterThan(0);
    expect(emptyLayout.viewBox.height).toBeGreaterThan(0);

    // Legacy radial mentionsLayout remains exported and intact.
    const radial = mentionsLayout([
      { name: "coordinator", role: "coordinator" },
      { name: "w-1", role: "worker" },
    ]);
    expect(radial.nodes).toHaveLength(2);
  });

  it("buildSwarmMentionStats computes exact directed counts, @all edges (excluding killed), and noMentionMembers", () => {
    const snap = decodeSwarmSnapshot({
      ...NATIVE_RAW_SWARM,
      members: [
        ...NATIVE_RAW_SWARM.members,
        {
          name: "retired-worker",
          role: "worker",
          harness: "",
          model: "",
          state: "killed",
          killed: true,
          task: "",
          last_read_seq: 0,
          last_post_seq: 0,
          last_post_time: "",
        },
      ],
      messages: [
        ...NATIVE_RAW_SWARM.messages,
        {
          seq: 6,
          agent: "doer-core",
          text: "@rev-core Updated with edge test.",
          mentions: ["rev-core"],
          time: "2026-12-25 14:06:00",
          done: true,
        },
      ],
      head: 6,
    })!;

    const stats = buildSwarmMentionStats(snap.messages, snap.members);
    expect(stats.directEdges.find((e) => e.from === "doer-core" && e.to === "rev-core")?.count).toBe(2);
    expect(stats.directEdges.find((e) => e.from === "rev-core" && e.to === "doer-core")?.count).toBe(1);
    expect(stats.directEdges.find((e) => e.from === "coordinator" && e.to === "doer-core")?.count).toBe(1);
    expect(stats.allBroadcastCount).toBe(1);
    // `@all` from coordinator reaches non-killed workers, never retired-worker or coordinator itself.
    const allTargets = stats.allEdges.filter((e) => e.from === "coordinator").map((e) => e.to);
    expect(allTargets).toContain("doer-core");
    expect(allTargets).toContain("rev-core");
    expect(allTargets).not.toContain("retired-worker");
    expect(allTargets).not.toContain("coordinator");
    // scout-docs posted #5 with mentions: [] -> marked in noMentionMembers.
    expect(stats.noMentionMembers.has("scout-docs")).toBe(true);
    expect(stats.noMentionCounts["scout-docs"]).toBe(1);
    expect(stats.noMentionMembers.has("doer-core")).toBe(false);

    // Realtime vs even playback delay helper
    expect(swarmPlaybackDelayMs(snap.messages[0], snap.messages[1], "even", 1)).toBe(1200);
    expect(swarmPlaybackDelayMs(snap.messages[0], snap.messages[1], "even", 2)).toBe(600);
    const rt1 = swarmPlaybackDelayMs(snap.messages[0], snap.messages[1], "realtime", 1);
    const rt2 = swarmPlaybackDelayMs(snap.messages[0], snap.messages[1], "realtime", 2);
    expect(rt1).toBeGreaterThanOrEqual(350);
    expect(rt2).toBeLessThanOrEqual(rt1);
  });

  it("ignores malformed mention tokens and self-mention-only posts without inflating totalDirectMentions, and records them in noMentionMembers", () => {
    const members = [
      { name: "coordinator", killed: false },
      { name: "doer-1", killed: false },
      { name: "rev-1", killed: false },
    ];
    const stats = buildSwarmMentionStats(
      [
        {
          seq: 1,
          agent: "doer-1",
          text: "malformed tokens",
          mentions: ["@", "  ", "@@bad", "user@example.com", "not a valid!"],
          time: "14:00:00",
          done: false,
        },
        {
          seq: 2,
          agent: "rev-1",
          text: "self mention only",
          mentions: ["rev-1"],
          time: "14:01:00",
          done: false,
        },
      ],
      members,
    );
    expect(stats.directEdges).toEqual([]);
    expect(stats.totalDirectMentions).toBe(0);
    expect(stats.allEdges).toEqual([]);
    expect(stats.allBroadcastCount).toBe(0);
    expect(stats.noMentionMembers.has("doer-1")).toBe(true);
    expect(stats.noMentionMembers.has("rev-1")).toBe(true);
    expect(stats.noMentionCounts["doer-1"]).toBe(1);
    expect(stats.noMentionCounts["rev-1"]).toBe(1);
  });

  it("decodes optional Native Swarm telemetry fields and streams cleanly with empty defaults", () => {
    const snap = decodeSwarmSnapshot(NATIVE_RAW_SWARM)!;
    expect(snap.source).toBe("native");
    expect(snap.streams).toHaveLength(2);
    expect(snap.streams![0]).toMatchObject({
      endpointKey: "deepseek-v4.1",
      label: "DeepSeek V4.1",
      active: 6,
      maxStreams: 32,
      queued: 0,
      cachePct: 96,
    });
    const doer = snap.members.find((m) => m.name === "doer-core")!;
    expect(doer.swarmRole).toBe("doer");
    expect(doer.tokensIn).toBe(28000);
    expect(doer.tokensOut).toBe(4500);
    expect(doer.cachePct).toBe(95);
    expect(doer.steps).toBe(11);
    expect(doer.worktreeBranch).toBe("ij/swarm-doer-core");
    expect(doer.childSessionId).toBe("child_doer_1");

    // Snapshot without `streams` decodes with empty array default.
    const legacy = decodeSwarmSnapshot({ ...NATIVE_RAW_SWARM, streams: undefined })!;
    expect(legacy.streams).toEqual([]);

    // mergeSwarmIncrement preserves stream pools on empty-streams delta tick.
    const merged = mergeSwarmIncrement(snap, { ...legacy, head: 5, messages: [] });
    expect(merged.streams).toHaveLength(2);
  });
});

// ── 4. SwarmPane v1.805 UI upgrades ─────────────────────────────────────────

describe("SwarmPane v1.805 Native Swarm upgrades", () => {
  it("renders role avatars, Stream Gauge Strip, telemetry card, top-down Mentions counts + Expand @all + no-mention ring, custom endpoint, and onSelectWorker", async () => {
    const customEndpoint = "/build/sessions/thread_native_1/swarm";
    api.gets[customEndpoint] = NATIVE_RAW_SWARM;
    const onSelectWorker = vi.fn();

    render(
      <SwarmPane
        sessionId="thread_native_1"
        endpoint={customEndpoint}
        visible
        onSelectWorker={onSelectWorker}
      />,
    );

    const hive = await screen.findByTestId("swarm-hive-svg");
    // Fetched custom endpoint, NEVER Build › Code's /build/app/sessions/... URL.
    expect(api.calls.some((c) => c.path === customEndpoint)).toBe(true);
    expect(api.calls.some((c) => c.path.includes("/build/app/sessions/"))).toBe(false);

    // Stream Gauge Strip shows both DeepSeek and GLM pools with cache & queue counts.
    const strip = screen.getByTestId("swarm-stream-strip");
    expect(strip.textContent).toContain("DeepSeek V4.1");
    expect(strip.textContent).toContain("6/32 streams");
    expect(strip.textContent).toContain("96% cached");
    expect(strip.textContent).toContain("GLM-5.3");
    expect(strip.textContent).toContain("4/4 streams");
    expect(strip.textContent).toContain("1 queued");

    // Role avatars inside Hive hexes (lead, doer, reviewer, researcher, integrator).
    expect(hive.querySelector('[data-swarm-role="lead"]')).not.toBeNull();
    expect(hive.querySelector('[data-swarm-role="doer"]')).not.toBeNull();
    expect(hive.querySelector('[data-swarm-role="reviewer"]')).not.toBeNull();
    expect(hive.querySelector('[data-swarm-role="researcher"]')).not.toBeNull();
    expect(hive.querySelector('[data-swarm-role="integrator"]')).not.toBeNull();
    // Queued badge on rev-core in Hive hex.
    expect(within(hive).getByTestId("swarm-member-queued-rev-core").textContent).toBe("queued");

    // Clicking a worker selects it, fires onSelectWorker with SwarmMember, and shows telemetry card!
    fireEvent.click(within(hive).getByTestId("swarm-member-node-doer-core"));
    expect(onSelectWorker).toHaveBeenCalledTimes(1);
    expect((onSelectWorker.mock.calls[0][0] as SwarmMember).name).toBe("doer-core");
    expect((onSelectWorker.mock.calls[0][0] as SwarmMember).childSessionId).toBe("child_doer_1");

    const telemetry = screen.getByTestId("swarm-member-telemetry");
    expect(telemetry.textContent).toContain("deepseek-v4.1");
    expect(telemetry.textContent).toContain("28k in / 4.5k out");
    expect(telemetry.textContent).toContain("95% cached");
    expect(telemetry.textContent).toContain("11 steps");
    expect(telemetry.textContent).toContain("Branch: ij/swarm-doer-core");

    // Hive legend shows Tasks done, Message just sent, Waiting on.
    const hiveLegend = screen.getByTestId("swarm-legend");
    expect(hiveLegend.textContent).toContain("Tasks done");
    expect(hiveLegend.textContent).toContain("Message just sent");
    expect(hiveLegend.textContent).toContain("Waiting on");

    // Even pacing / Real-time toggle + 1x / 2x controls.
    const pacingBtn = screen.getByTestId("swarm-pacing-toggle");
    expect(pacingBtn.textContent).toBe("Even pacing");
    fireEvent.click(pacingBtn);
    expect(pacingBtn.textContent).toBe("Real-time");
    fireEvent.click(pacingBtn);
    expect(pacingBtn.textContent).toBe("Even pacing");

    const speedBtn = screen.getByTestId("swarm-play-speed");
    expect(speedBtn.textContent).toBe("1x");
    fireEvent.click(speedBtn);
    expect(speedBtn.textContent).toBe("2x");

    // Switch to Mentions: top-down layout with counts, Expand @all toggle, dotted no-mention ring!
    fireEvent.click(screen.getByTestId("swarm-graph-mode-mentions"));
    const mentions = screen.getByTestId("swarm-mentions-svg");
    expect(within(mentions).getByTestId("swarm-mention-node-coordinator").getAttribute("data-row")).toBe("0");
    expect(Number(within(mentions).getByTestId("swarm-mention-node-doer-core").getAttribute("data-row"))).toBeGreaterThanOrEqual(1);
    expect(within(mentions).getByTestId("swarm-mention-count-doer-core-rev-core").textContent).toBe("1");
    // Dotted ring for scout-docs (posted #5 with no mention).
    expect(within(mentions).getByTestId("swarm-no-mention-ring-scout-docs")).toBeInTheDocument();
    expect(within(mentions).queryByTestId("swarm-no-mention-ring-doer-core")).toBeNull();

    // @all edges are hidden until Expand @all is toggled on!
    expect(mentions.querySelectorAll('[data-testid="swarm-mention-all-edge"]')).toHaveLength(0);
    fireEvent.click(screen.getByTestId("swarm-expand-all-toggle"));
    expect(screen.getByTestId("swarm-expand-all-toggle").getAttribute("aria-pressed")).toBe("true");
    expect(mentions.querySelectorAll('[data-testid="swarm-mention-all-edge"]').length).toBeGreaterThan(0);
  });

  it("accepts externally pushed liveSnapshot updates and triggers offline Export GIF download", async () => {
    const initialSnap = decodeSwarmSnapshot({
      ...NATIVE_RAW_SWARM,
      messages: NATIVE_RAW_SWARM.messages.slice(0, 2),
      head: 2,
    })!;
    const pushedSnap = decodeSwarmSnapshot({
      ...NATIVE_RAW_SWARM,
      messages: [NATIVE_RAW_SWARM.messages[2]],
      head: 3,
    })!;
    api.gets["/build/sessions/live_1/swarm"] = initialSnap;

    // Mock 2D Canvas context + ObjectURL so real exportSwarmGif -> encodeGif89a runs in jsdom!
    const fakeCtx = new Proxy(
      {
        measureText: (t: string) => ({ width: t.length * 7 }),
        getImageData: (_x: number, _y: number, w: number, h: number) => ({
          data: new Uint8ClampedArray(w * h * 4).fill(18),
        }),
      },
      {
        get(target, prop) {
          if (prop in target) return (target as Record<string | symbol, unknown>)[prop];
          return () => {};
        },
        set() {
          return true;
        },
      },
    );
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(fakeCtx as unknown as CanvasRenderingContext2D);

    let exportedBlob: Blob | null = null;
    const origCreateObjectURL = URL.createObjectURL;
    const origRevokeObjectURL = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn((blob: Blob | MediaSource) => {
      exportedBlob = blob as Blob;
      return "blob:mock-swarm-gif";
    });
    URL.revokeObjectURL = vi.fn();
    const anchorClickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    try {
      const { rerender } = render(
        <SwarmPane
          sessionId="live_1"
          endpoint="/build/sessions/live_1/swarm"
          visible
          liveSnapshot={initialSnap}
        />,
      );

      expect(screen.getByTestId("swarm-step-readout").textContent).toContain("2 of 2 · #2");

      // Push live SSE snapshot -> merges cleanly to 3 messages!
      rerender(
        <SwarmPane
          sessionId="live_1"
          endpoint="/build/sessions/live_1/swarm"
          visible
          liveSnapshot={pushedSnap}
        />,
      );
      await waitFor(() => expect(screen.getByTestId("swarm-step-readout").textContent).toContain("3 of 3 · #3"));

      // Click Export GIF -> encodes a real GIF89a Blob and triggers anchor download!
      const exportBtn = screen.getByTestId("swarm-export-gif") as HTMLButtonElement;
      expect(exportBtn.disabled).toBe(false);
      fireEvent.click(exportBtn);

      await waitFor(() => expect(anchorClickSpy).toHaveBeenCalledTimes(1));
      expect(exportedBlob).not.toBeNull();
      expect(exportedBlob!.type).toBe("image/gif");
      const rawBytes = new Uint8Array(await exportedBlob!.arrayBuffer());
      expect(String.fromCharCode(...rawBytes.subarray(0, 6))).toBe("GIF89a");
      expect(rawBytes[rawBytes.length - 1]).toBe(0x3b);
    } finally {
      URL.createObjectURL = origCreateObjectURL;
      URL.revokeObjectURL = origRevokeObjectURL;
    }
  });

  it("disables Export GIF when there are 0 messages and shows an honest inline error if export fails", async () => {
    const emptyMsgSnap: SwarmSnapshot = {
      ...decodeSwarmSnapshot(NATIVE_RAW_SWARM)!,
      messages: [],
      head: 0,
    };
    api.gets["/build/sessions/empty_1/swarm"] = { ...NATIVE_RAW_SWARM, messages: [], head: 0 };

    const { rerender } = render(
      <SwarmPane
        sessionId="empty_1"
        endpoint="/build/sessions/empty_1/swarm"
        visible
        liveSnapshot={emptyMsgSnap}
      />,
    );
    expect((screen.getByTestId("swarm-export-gif") as HTMLButtonElement).disabled).toBe(true);

    // Non-empty snapshot with unavailable canvas -> honest inline alert, no throw!
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    rerender(
      <SwarmPane
        sessionId="empty_1"
        endpoint="/build/sessions/empty_1/swarm"
        visible
        liveSnapshot={decodeSwarmSnapshot(NATIVE_RAW_SWARM)!}
      />,
    );
    fireEvent.click(screen.getByTestId("swarm-export-gif"));
    const err = await screen.findByTestId("swarm-export-error");
    expect(err.textContent).toContain("Canvas 2D context is not available");
  });

  it("prevents in-flight full and incremental polls from clobbering or wiping a newer liveSnapshot, resets cleanly on session/endpoint switch, and guards Export GIF against rapid double-click", async () => {
    const endpointA = "/build/sessions/race_a/swarm";
    const endpointB = "/build/sessions/race_b/swarm";
    let resolveFull!: (v: unknown) => void;
    let resolveInc!: (v: unknown) => void;

    const snapHead2 = decodeSwarmSnapshot({
      ...NATIVE_RAW_SWARM,
      messages: NATIVE_RAW_SWARM.messages.slice(0, 2),
      head: 2,
    })!;
    const snapHead3 = decodeSwarmSnapshot({
      ...NATIVE_RAW_SWARM,
      messages: NATIVE_RAW_SWARM.messages.slice(0, 3),
      head: 3,
    })!;
    const snapB = decodeSwarmSnapshot({
      ...NATIVE_RAW_SWARM,
      title: "Second Swarm B",
      messages: [NATIVE_RAW_SWARM.messages[0]],
      head: 1,
    })!;

    api.gets[endpointA] = () => new Promise((r) => { resolveFull = r; });
    api.gets[`${endpointA}?after=2`] = () => new Promise((r) => { resolveInc = r; });
    api.gets[endpointB] = snapB;

    // 1) Mount without liveSnapshot -> full fetch (after=0) is now in flight.
    const { rerender } = render(
      <SwarmPane sessionId="race_a" endpoint={endpointA} visible liveSnapshot={null} />,
    );
    await waitFor(() => expect(resolveFull).toBeTypeOf("function"));

    // Push liveSnapshot at head=3 while full fetch is still pending.
    rerender(
      <SwarmPane sessionId="race_a" endpoint={endpointA} visible liveSnapshot={snapHead3} />,
    );
    expect(screen.getByTestId("swarm-step-readout").textContent).toContain("3 of 3 · #3");

    // Older full fetch (head=2) resolves AFTER liveSnapshot -> MUST NOT clobber head=3!
    resolveFull({ ...NATIVE_RAW_SWARM, messages: NATIVE_RAW_SWARM.messages.slice(0, 2), head: 2 });
    await waitFor(() => expect(screen.getByTestId("swarm-step-readout").textContent).toContain("3 of 3 · #3"));

    // 2) Test incremental poll (after=2) resolving with empty head=2 AFTER liveSnapshot advanced to head=3!
    cleanup();
    api.calls = [];
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const r2 = render(
        <SwarmPane sessionId="race_a" endpoint={endpointA} visible liveSnapshot={snapHead2} />,
      );
      await waitFor(() => expect(resolveInc).toBeTypeOf("function"));
      // SSE pushes head=3 while `?after=2` poll is still in flight.
      r2.rerender(
        <SwarmPane sessionId="race_a" endpoint={endpointA} visible liveSnapshot={snapHead3} />,
      );
      expect(screen.getByTestId("swarm-step-readout").textContent).toContain("3 of 3 · #3");

      // Stale `?after=2` poll resolves with `{ active: true, head: 2, messages: [] }` -> MUST NOT wipe messages!
      resolveInc({ ...NATIVE_RAW_SWARM, head: 2, messages: [] });
      await waitFor(() => expect(screen.getByTestId("swarm-step-readout").textContent).toContain("3 of 3 · #3"));

      // Next poll tick MUST query `?after=3`, never `?after=2`.
      api.gets[`${endpointA}?after=3`] = { ...NATIVE_RAW_SWARM, head: 3, messages: [] };
      vi.advanceTimersByTime(SWARM_LIVE_POLL_MS + 100);
      await waitFor(() => expect(api.calls.some((c) => c.path === `${endpointA}?after=3`)).toBe(true));

      // 3) Switching sessionId/endpoint resets cleanly to Swarm B.
      r2.rerender(
        <SwarmPane sessionId="race_b" endpoint={endpointB} visible liveSnapshot={null} />,
      );
      expect(await screen.findByTestId("swarm-title")).toHaveTextContent("Second Swarm B");
      expect(screen.getByTestId("swarm-step-readout").textContent).toContain("1 of 1 · #1");
    } finally {
      vi.useRealTimers();
    }

    // 4) Rapid synchronous double-click on Export GIF triggers strictly ONE export!
    const fakeCtx = new Proxy(
      {
        measureText: (t: string) => ({ width: t.length * 7 }),
        getImageData: (_x: number, _y: number, w: number, h: number) => ({
          data: new Uint8ClampedArray(w * h * 4).fill(18),
        }),
      },
      {
        get(target, prop) {
          if (prop in target) return (target as Record<string | symbol, unknown>)[prop];
          return () => {};
        },
        set() {
          return true;
        },
      },
    );
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(fakeCtx as unknown as CanvasRenderingContext2D);
    const origCreate = URL.createObjectURL;
    const origRevoke = URL.revokeObjectURL;
    const createSpy = vi.fn(() => "blob:single-export");
    URL.createObjectURL = createSpy;
    URL.revokeObjectURL = vi.fn();
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      const btn = screen.getByTestId("swarm-export-gif");
      fireEvent.click(btn);
      fireEvent.click(btn);
      await waitFor(() => expect(clickSpy).toHaveBeenCalledTimes(1));
      expect(createSpy).toHaveBeenCalledTimes(1);
    } finally {
      URL.createObjectURL = origCreate;
      URL.revokeObjectURL = origRevoke;
    }
  });
});

// ── 5. TeamControl Standard ↔ Swarm mode toggle & persistence ───────────────

describe("sessionTeam & TeamControl Standard ↔ Swarm mode", () => {
  const FOLDER = "C:\\work\\native-swarm";
  const FOLDER_PATH = `/build/folders/team?folder=${encodeURIComponent(FOLDER)}`;
  const GLM = {
    name: "glm-5-3",
    provider: "ollama",
    model: "glm-5.3",
    label: "GLM-5.3",
    state: "ready" as const,
  };
  const CODEX = {
    name: "codex",
    provider: "codex-cli",
    model: "gpt-6",
    label: "Codex",
    state: "ready" as const,
  };
  const MODELS = [
    { provider: "ollama", model: "glm-5.3", label: "GLM-5.3", available: true, on_this_network: true },
    { provider: "codex-cli", model: "gpt-6", label: "Codex", available: true, on_this_network: false },
  ];

  it("pure sessionTeam mode helpers default to standard, preserve swarm, and omit mode when standard", () => {
    expect(teamMode(null)).toBe("standard");
    expect(teamMode({ workers: ["w1"], reviewer: "" })).toBe("standard");
    expect(teamMode({ workers: ["w1"], reviewer: "", mode: "swarm" })).toBe("swarm");

    // Standard omits `mode` key completely (100% backward compatible with v1.403 pins!).
    expect(decodeTeamNames({ workers: ["w1"], reviewer: "", mode: "standard" })).toEqual({
      workers: ["w1"],
      reviewer: "",
    });
    expect(decodeTeamNames({ workers: ["w1"], reviewer: "r1", mode: "swarm" })).toEqual({
      workers: ["w1"],
      reviewer: "r1",
      mode: "swarm",
    });

    const stTeam = decodeSessionTeam({ lead: null, workers: [GLM], reviewer: null, mode: "swarm" })!;
    expect(stTeam.mode).toBe("swarm");
    expect(teamNamesOf(stTeam)).toEqual({ workers: ["glm-5-3"], reviewer: "", mode: "swarm" });

    expect(teamPatch({ workers: ["glm-5-3"], reviewer: "" })).toEqual({
      team: { workers: ["glm-5-3"], reviewer: "" },
    });
    expect(teamPatch({ workers: ["glm-5-3"], reviewer: "", mode: "standard" })).toEqual({
      team: { workers: ["glm-5-3"], reviewer: "" },
    });
    expect(teamPatch({ workers: ["glm-5-3"], reviewer: "codex", mode: "swarm" })).toEqual({
      team: { workers: ["glm-5-3"], reviewer: "codex", mode: "swarm" },
    });

    // sameTeam distinguishes Standard vs Swarm!
    expect(
      sameTeam(
        { workers: ["glm-5-3"], reviewer: "" },
        { workers: ["glm-5-3"], reviewer: "", mode: "swarm" },
      ),
    ).toBe(false);
    expect(
      sameTeam(
        { workers: ["glm-5-3"], reviewer: "", mode: "swarm" },
        { workers: ["glm-5-3"], reviewer: "", mode: "swarm" },
      ),
    ).toBe(true);
  });

  it("hides mode toggle with 0 workers, toggles Standard ↔ Swarm with >=1 worker, PATCHes mode accurately, and persists with folder default", async () => {
    api.gets[FOLDER_PATH] = { folder: FOLDER, team: null };
    api.answers["PUT /build/folders/team"] = (body: unknown) => body;

    let activeTeam: SessionTeam | null = null;
    api.answers["PATCH /build/sessions/s1"] = (body: unknown) => {
      const next = (body as { team: { workers: string[]; reviewer: string; mode?: "swarm" } | null }).team;
      if (!next) {
        activeTeam = null;
      } else {
        activeTeam = {
          lead: { provider: "ollama", model: "deepseek-v4.1", label: "DeepSeek V4.1" },
          workers: [GLM],
          reviewer: next.reviewer ? CODEX : null,
          ...(next.mode === "swarm" ? { mode: "swarm" } : {}),
        };
      }
      return {
        id: "s1",
        title: "Swarm Session",
        updated_at: "2026-12-25T14:00:00Z",
        running: false,
        waiting: false,
        archived: false,
        folder: FOLDER,
        folder_name: "native-swarm",
        is_project: false,
        project_id: null,
        mode: "act",
        plan: null,
        setup: { provider: "ollama", model: "deepseek-v4.1", team: next },
        team: activeTeam,
        messages: [],
        session_id: "build:s1",
        queued: [],
        turn_id: "",
      };
    };

    const Harness = () => {
      const [teamState, setTeamState] = React.useState<SessionTeam | null>(activeTeam);
      return (
        <TeamControl
          threadId="s1"
          folder={FOLDER}
          noFolder={false}
          team={teamState}
          teamSetup={teamNamesOf(teamState)}
          leadWords="DeepSeek V4.1"
          models={MODELS}
          localOnly={false}
          onView={(v) => setTeamState(v.team)}
        />
      );
    };

    // 0 workers -> mode toggle renders disabled with 1-line hint (Cycle 1 P1-1).
    const { rerender } = render(<Harness />);
    const chip = await screen.findByTestId("harness-team");
    fireEvent.click(chip);
    await screen.findByTestId("harness-team-panel");
    expect(screen.getByTestId("team-mode-standard")).toBeDisabled();
    expect(screen.getByTestId("team-mode-swarm")).toBeDisabled();
    expect(screen.getByTestId("harness-team-mode-hint").textContent).toContain("Add a worker to turn on Swarm");
    cleanup();

    // >= 1 worker -> mode toggle renders in Standard mode first.
    activeTeam = {
      lead: { provider: "ollama", model: "deepseek-v4.1", label: "DeepSeek V4.1" },
      workers: [GLM],
      reviewer: CODEX,
    };
    render(<Harness />);
    fireEvent.click(await screen.findByTestId("harness-team"));
    await screen.findByTestId("harness-team-panel");

    const stdBtn = screen.getByTestId("team-mode-standard");
    const swarmBtn = screen.getByTestId("team-mode-swarm");
    expect(stdBtn.getAttribute("aria-pressed")).toBe("true");
    expect(swarmBtn.getAttribute("aria-pressed")).toBe("false");
    expect(screen.getByTestId("harness-team-mode-hint").textContent).toBe(TEAM_MODE_STANDARD_HINT);

    // Toggle to Swarm -> PATCH includes mode: "swarm" and hint updates!
    fireEvent.click(swarmBtn);
    await waitFor(() =>
      expect(api.calls.filter((c) => c.method === "PATCH" && c.path === "/build/sessions/s1")).toHaveLength(1),
    );
    expect(api.calls.filter((c) => c.method === "PATCH")[0].body).toEqual({
      team: { workers: ["glm-5-3"], reviewer: "codex", mode: "swarm" },
    });
    await waitFor(() => expect(screen.getByTestId("team-mode-swarm").getAttribute("aria-pressed")).toBe("true"));
    expect(screen.getByTestId("harness-team-mode-hint").textContent).toBe(TEAM_MODE_SWARM_HINT);

    // Persist as folder default -> PUT carries mode: "swarm"!
    fireEvent.click(screen.getByTestId("harness-team-folder-default"));
    await waitFor(() =>
      expect(api.calls.filter((c) => c.method === "PUT" && c.path === "/build/folders/team")).toHaveLength(1),
    );
    expect(api.calls.filter((c) => c.method === "PUT")[0].body).toEqual({
      folder: FOLDER,
      team: { workers: ["glm-5-3"], reviewer: "codex", mode: "swarm" },
    });
    expect(await screen.findByTestId("harness-team-folder-note")).toBeInTheDocument();

    // Toggle back to Standard -> PATCH OMITS `mode` key completely!
    fireEvent.click(screen.getByTestId("team-mode-standard"));
    await waitFor(() =>
      expect(api.calls.filter((c) => c.method === "PATCH" && c.path === "/build/sessions/s1")).toHaveLength(2),
    );
    const secondPatchBody = api.calls.filter((c) => c.method === "PATCH")[1].body as {
      team: Record<string, unknown>;
    };
    expect(secondPatchBody).toEqual({
      team: { workers: ["glm-5-3"], reviewer: "codex" },
    });
    expect("mode" in secondPatchBody.team).toBe(false);
    await waitFor(() => expect(screen.getByTestId("team-mode-standard").getAttribute("aria-pressed")).toBe("true"));
    // Because folder default has mode: "swarm" and current is now "standard",
    // "Use this team for new sessions in this folder" reappears!
    expect(screen.getByTestId("harness-team-folder-default")).toBeInTheDocument();

    void rerender;
  });

  it("supports Standard ↔ Swarm toggle in draft mode, preserves swarm across member edits, omits mode on Standard, and inherits folderTeam swarm mode", async () => {
    api.gets[FOLDER_PATH] = {
      folder: FOLDER,
      team: { workers: ["glm-5-3"], reviewer: "codex", mode: "swarm" },
    };
    api.answers["POST /team/members/from-model"] = {
      name: "codex",
      provider: "codex-cli",
      model: "gpt-6",
      label: "Codex",
      roles: ["code", "review"],
      created: false,
    };

    const changes: Array<TeamNames | null> = [];
    const DraftHost = () => {
      const [draftTeam, setDraftTeam] = React.useState<TeamNames | null | undefined>(undefined);
      return (
        <TeamControl
          threadId=""
          folder={FOLDER}
          noFolder={false}
          team={null}
          teamSetup={null}
          leadWords="DeepSeek V4.1"
          models={MODELS}
          localOnly={false}
          onView={() => {}}
          draft={{
            team: draftTeam,
            onChange: (next) => {
              changes.push(next);
              setDraftTeam(next);
            },
          }}
        />
      );
    };

    render(<DraftHost />);
    fireEvent.click(await screen.findByTestId("harness-team"));
    await screen.findByTestId("harness-team-panel");

    // Inherits folderTeam with mode: "swarm" when draft.team === undefined!
    expect(screen.getByTestId("team-mode-swarm").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("harness-team-mode-hint").textContent).toBe(TEAM_MODE_SWARM_HINT);

    // Removing reviewer while in Swarm mode preserves mode: "swarm"!
    fireEvent.click(screen.getByTestId("harness-team-remove-reviewer"));
    await waitFor(() => expect(changes).toHaveLength(1));
    expect(changes[0]).toEqual({ workers: ["glm-5-3"], reviewer: "", mode: "swarm" });

    // Adding a reviewer back while in Swarm mode preserves mode: "swarm"!
    fireEvent.click(screen.getByTestId("harness-team-add-reviewer"));
    const picker = await screen.findByTestId("harness-team-picker");
    const groupBtn = within(picker)
      .getAllByTestId("harness-team-group")
      .find((g) => g.getAttribute("data-group") === "codex-cli")!;
    fireEvent.click(groupBtn);
    const modelBtn = within(picker)
      .getAllByTestId("harness-team-model")
      .find((m) => m.getAttribute("data-model") === "gpt-6")!;
    fireEvent.click(modelBtn);
    await waitFor(() => expect(changes).toHaveLength(2));
    expect(changes[1]).toEqual({ workers: ["glm-5-3"], reviewer: "codex", mode: "swarm" });

    // Toggling to Standard emits team WITHOUT `mode` key!
    fireEvent.click(screen.getByTestId("team-mode-standard"));
    await waitFor(() => expect(changes).toHaveLength(3));
    expect(changes[2]).toEqual({ workers: ["glm-5-3"], reviewer: "codex" });
    expect("mode" in (changes[2] as unknown as Record<string, unknown>)).toBe(false);

    // Toggling back to Swarm emits mode: "swarm"!
    fireEvent.click(screen.getByTestId("team-mode-swarm"));
    await waitFor(() => expect(changes).toHaveLength(4));
    expect(changes[3]).toEqual({ workers: ["glm-5-3"], reviewer: "codex", mode: "swarm" });

    // Zero PATCH /build/sessions calls in draft mode!
    expect(api.calls.filter((c) => c.method === "PATCH")).toHaveLength(0);
  });
});
