/**
 * Pure offline client-side animated GIF89a encoder & Swarm graph exporter (v1.805.0).
 *
 * ZERO external dependencies, ZERO network calls — works offline in Electron
 * and standard browsers.
 *
 * Architecture:
 * - `encodeGif89a(frames, width, height)`: pure Uint8Array GIF89a encoder
 *   (no DOM dependency, directly unit-testable in Vitest/Node):
 *   Header ("GIF89a") -> Logical Screen Descriptor -> Global 256-color palette
 *   (Iron Jarvis dark emerald/zinc UI palette + 6x6x6 RGB cube) -> Netscape 2.0
 *   infinite-loop Application Extension -> per-frame Graphic Control Extension
 *   + Image Descriptor + variable-width LZW (9..12 bits with clear-code resets)
 *   -> Trailer (0x3B).
 * - `renderSwarmFrameToCanvas(ctx, snapshot, frame, opts)`: draws a crisp
 *   high-contrast frame of the active `hive` or `mentions` graph, stream strip,
 *   legend, step counter, and active message card.
 * - `exportSwarmGif(snapshot, opts)` + `downloadSwarmGif(blob, filename)`:
 *   renders replay steps `1..N` (evenly downsampled if > 120 steps), encodes
 *   to an animated GIF Blob, and triggers a local browser download.
 */

import {
  buildSwarmMentionStats,
  clipLabel,
  hiveLayout,
  inferSwarmRole,
  memberPositionsInHex,
  mentionsTreeLayout,
  shortModelLabel,
  swarmPlaybackDelayMs,
  swarmShortTime,
  swarmStateAt,
  swarmStateLabel,
  type SwarmMember,
  type SwarmMemberState,
  type SwarmMessage,
  type SwarmPlaybackPacing,
  type SwarmRoleKind,
  type SwarmSnapshot,
  type SwarmStateFrame,
} from "./buildSwarm";

export interface GifFrame {
  /** RGBA pixel buffer of length `width * height * 4`. */
  rgba: Uint8Array | Uint8ClampedArray;
  /** Display duration in milliseconds (encoded as centiseconds, min 20ms). */
  delayMs: number;
}

export interface SwarmGifExportOptions {
  mode: "hive" | "mentions";
  width?: number;
  height?: number;
  pacing?: SwarmPlaybackPacing;
  speed?: 1 | 2;
  expandAll?: boolean;
  maxFrames?: number;
  signal?: AbortSignal;
  onProgress?: (current: number, total: number) => void;
}

export interface RenderSwarmCanvasOptions {
  mode: "hive" | "mentions";
  width: number;
  height: number;
  expandAll?: boolean;
}

export const SWARM_GIF_MAX_FRAMES = 120;

// ── Global 256-color palette (40 Iron Jarvis UI tones + 216 6x6x6 RGB cube) ─

const IJ_PALETTE_PREFIX: ReadonlyArray<readonly [number, number, number]> = [
  [7, 8, 9],       // 0: ink-950 background
  [11, 13, 17],    // 1: ink-900 card
  [15, 18, 23],    // 2: ink-875
  [19, 22, 29],    // 3: ink-850 hex fill
  [24, 28, 37],    // 4: ink-800 surface
  [31, 36, 48],    // 5: ink-750
  [39, 45, 59],    // 6: ink-700 border
  [52, 60, 78],    // 7: ink-600 border strong
  [250, 250, 250], // 8: zinc-50
  [244, 244, 245], // 9: zinc-100
  [228, 228, 231], // 10: zinc-200
  [212, 212, 216], // 11: zinc-300
  [161, 161, 170], // 12: zinc-400
  [145, 153, 168], // 13: zinc-500
  [118, 125, 140], // 14: zinc-600
  [63, 63, 70],    // 15: zinc-700
  [16, 185, 129],  // 16: emerald-500 (integrator / success)
  [52, 211, 153],  // 17: emerald-400 (lead)
  [110, 231, 183], // 18: tone-success
  [6, 78, 59],     // 19: emerald-900
  [6, 95, 70],     // 20: emerald-800
  [34, 211, 238],  // 21: accent cyan (doer)
  [103, 232, 249], // 22: accent-soft
  [8, 145, 178],   // 23: accent-deep
  [14, 116, 144],  // 24: accent-dim
  [251, 191, 36],  // 25: amber-400 (crown / warn)
  [252, 211, 77],  // 26: tone-warn
  [146, 64, 14],   // 27: amber-800
  [167, 139, 250], // 28: violet-400 (reviewer)
  [196, 181, 253], // 29: tone-violet
  [76, 29, 149],   // 30: violet-900
  [56, 189, 248],  // 31: sky-400 (researcher)
  [125, 211, 252], // 32: tone-info
  [45, 212, 191],  // 33: teal-400
  [251, 113, 133], // 34: rose-400 (killed)
  [253, 164, 175], // 35: tone-danger
  [136, 19, 55],   // 36: rose-900
  [12, 34, 42],    // 37: active cyan tint
  [12, 38, 30],    // 38: done emerald tint
  [38, 30, 14],    // 39: warn amber tint
];

let cachedPaletteBytes: Uint8Array | null = null;
let cachedLut: Int16Array | null = null;

function buildGlobalPalette(): Uint8Array {
  if (cachedPaletteBytes) return cachedPaletteBytes;
  const pal = new Uint8Array(256 * 3);
  let idx = 0;
  for (const [r, g, b] of IJ_PALETTE_PREFIX) {
    pal[idx * 3] = r;
    pal[idx * 3 + 1] = g;
    pal[idx * 3 + 2] = b;
    idx += 1;
  }
  const steps = [0, 51, 102, 153, 204, 255];
  for (let r = 0; r < 6; r += 1) {
    for (let g = 0; g < 6; g += 1) {
      for (let b = 0; b < 6; b += 1) {
        pal[idx * 3] = steps[r];
        pal[idx * 3 + 1] = steps[g];
        pal[idx * 3 + 2] = steps[b];
        idx += 1;
      }
    }
  }
  cachedPaletteBytes = pal;
  return pal;
}

function quantizeRgb(r: number, g: number, b: number, pal: Uint8Array): number {
  if (!cachedLut) {
    cachedLut = new Int16Array(32_768);
    cachedLut.fill(-1);
  }
  const key = ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3);
  const hit = cachedLut[key];
  if (hit >= 0) return hit;

  let bestIdx = 0;
  let bestDist = Infinity;
  for (let i = 0; i < 256; i += 1) {
    const dr = r - pal[i * 3];
    const dg = g - pal[i * 3 + 1];
    const db = b - pal[i * 3 + 2];
    const dist = dr * dr + dg * dg + db * db;
    if (dist < bestDist) {
      bestDist = dist;
      bestIdx = i;
      if (dist === 0) break;
    }
  }
  cachedLut[key] = bestIdx;
  return bestIdx;
}

function rgbaToIndexed(rgba: Uint8Array | Uint8ClampedArray, pixelCount: number, pal: Uint8Array): Uint8Array {
  const out = new Uint8Array(pixelCount);
  let lastR = -1;
  let lastG = -1;
  let lastB = -1;
  let lastIdx = 0;
  for (let i = 0; i < pixelCount; i += 1) {
    const off = i * 4;
    const a = rgba[off + 3];
    let r = rgba[off];
    let g = rgba[off + 1];
    let b = rgba[off + 2];
    // Composite semi-transparent pixels over ink-950 (#070809).
    if (a < 255) {
      const alpha = a / 255;
      const inv = 1 - alpha;
      r = Math.round(r * alpha + 7 * inv);
      g = Math.round(g * alpha + 8 * inv);
      b = Math.round(b * alpha + 9 * inv);
    }
    if (r === lastR && g === lastG && b === lastB) {
      out[i] = lastIdx;
    } else {
      lastIdx = quantizeRgb(r, g, b, pal);
      lastR = r;
      lastG = g;
      lastB = b;
      out[i] = lastIdx;
    }
  }
  return out;
}

// ── Growable Byte Writer ────────────────────────────────────────────────────

class ByteWriter {
  private buf: Uint8Array;
  private pos = 0;

  constructor(initialCapacity = 16_384) {
    const cap = Number.isFinite(initialCapacity) && initialCapacity >= 16 ? Math.floor(initialCapacity) : 16_384;
    this.buf = new Uint8Array(cap);
  }

  private ensure(extra: number): void {
    const needed = this.pos + extra;
    if (needed <= this.buf.length) return;
    let cap = Math.max(1, this.buf.length);
    while (cap < needed) cap *= 2;
    const next = new Uint8Array(cap);
    next.set(this.buf.subarray(0, this.pos));
    this.buf = next;
  }

  writeByte(b: number): void {
    this.ensure(1);
    this.buf[this.pos++] = b & 0xff;
  }

  writeUint16LE(v: number): void {
    this.ensure(2);
    this.buf[this.pos++] = v & 0xff;
    this.buf[this.pos++] = (v >> 8) & 0xff;
  }

  writeBytes(bytes: Uint8Array | readonly number[]): void {
    this.ensure(bytes.length);
    this.buf.set(bytes, this.pos);
    this.pos += bytes.length;
  }

  writeAscii(text: string): void {
    this.ensure(text.length);
    for (let i = 0; i < text.length; i += 1) {
      this.buf[this.pos++] = text.charCodeAt(i) & 0xff;
    }
  }

  toUint8Array(): Uint8Array {
    return this.buf.slice(0, this.pos);
  }
}

// ── Variable-Width GIF LZW Encoder (8-bit minCodeSize, 9..12-bit codes) ─────

const LZW_MIN_CODE_SIZE = 8;
const LZW_CLEAR_CODE = 1 << LZW_MIN_CODE_SIZE; // 256
const LZW_EOI_CODE = LZW_CLEAR_CODE + 1;       // 257
const LZW_FIRST_CODE = LZW_CLEAR_CODE + 2;     // 258
const LZW_MAX_TABLE = 4096;
const LZW_HASH_SIZE = 8192; // power of 2, > 2x 4096
const LZW_HASH_MASK = LZW_HASH_SIZE - 1;

function writeLzwImageData(writer: ByteWriter, indices: Uint8Array): void {
  writer.writeByte(LZW_MIN_CODE_SIZE);

  // Sub-block staging buffer (max 255 bytes per GIF sub-block).
  const block = new Uint8Array(255);
  let blockLen = 0;
  let bitBuf = 0;
  let bitCount = 0;

  const flushBlock = () => {
    if (blockLen === 0) return;
    writer.writeByte(blockLen);
    writer.writeBytes(block.subarray(0, blockLen));
    blockLen = 0;
  };

  const emitCode = (code: number, size: number) => {
    bitBuf |= code << bitCount;
    bitCount += size;
    while (bitCount >= 8) {
      block[blockLen++] = bitBuf & 0xff;
      bitBuf >>>= 8;
      bitCount -= 8;
      if (blockLen === 255) flushBlock();
    }
  };

  const tableKeys = new Int32Array(LZW_HASH_SIZE);
  const tableVals = new Int32Array(LZW_HASH_SIZE);
  tableKeys.fill(-1);

  let codeSize = LZW_MIN_CODE_SIZE + 1; // 9
  let nextCode = LZW_FIRST_CODE;        // 258

  const resetTable = () => {
    tableKeys.fill(-1);
    codeSize = LZW_MIN_CODE_SIZE + 1;
    nextCode = LZW_FIRST_CODE;
  };

  emitCode(LZW_CLEAR_CODE, codeSize);

  if (indices.length > 0) {
    let prefix = indices[0];
    for (let i = 1; i < indices.length; i += 1) {
      const k = indices[i];
      const composite = (prefix << 8) | k;
      let slot = ((composite * 2654435761) >>> 19) & LZW_HASH_MASK;
      let found = -1;
      while (true) {
        const existingKey = tableKeys[slot];
        if (existingKey === -1) break;
        if (existingKey === composite) {
          found = tableVals[slot];
          break;
        }
        slot = (slot + 1) & LZW_HASH_MASK;
      }

      if (found >= 0) {
        prefix = found;
      } else {
        emitCode(prefix, codeSize);
        if (nextCode < LZW_MAX_TABLE) {
          // Decoder inserts its matching entry AFTER reading the next code,
          // so encoder grows code width when nextCode reaches (1 << codeSize)
          // right before inserting the entry at `nextCode`.
          if (nextCode === (1 << codeSize) && codeSize < 12) {
            codeSize += 1;
          }
          tableKeys[slot] = composite;
          tableVals[slot] = nextCode;
          nextCode += 1;
        } else {
          emitCode(LZW_CLEAR_CODE, codeSize);
          resetTable();
        }
        prefix = k;
      }
    }
    emitCode(prefix, codeSize);
    if (nextCode === (1 << codeSize) && codeSize < 12) {
      codeSize += 1;
    }
  }

  emitCode(LZW_EOI_CODE, codeSize);
  if (bitCount > 0) {
    block[blockLen++] = bitBuf & 0xff;
    if (blockLen === 255) flushBlock();
  }
  flushBlock();
  writer.writeByte(0x00); // Block terminator
}

/**
 * Pure standards-compliant GIF89a animated encoder.
 * Accepts 1..N RGBA frames of dimensions `width × height` and returns a
 * self-contained GIF89a binary buffer with infinite Netscape 2.0 looping.
 */
export function encodeGif89a(frames: readonly GifFrame[], width: number, height: number): Uint8Array {
  if (!Number.isFinite(width) || !Number.isFinite(height)) {
    throw new Error(`Invalid GIF dimensions: ${width}x${height}`);
  }
  const w = Math.floor(width);
  const h = Math.floor(height);
  if (w <= 0 || h <= 0 || w > 65535 || h > 65535) {
    throw new Error(`Invalid GIF dimensions: ${width}x${height}`);
  }
  if (frames.length === 0) {
    throw new Error("Cannot encode an animated GIF with zero frames.");
  }

  const pixelCount = w * h;
  const expectedRgbaLen = pixelCount * 4;
  const pal = buildGlobalPalette();
  const writer = new ByteWriter(Math.max(16_384, frames.length * Math.min(pixelCount, 65_536)));

  // 1. Header ("GIF89a")
  writer.writeAscii("GIF89a");

  // 2. Logical Screen Descriptor
  writer.writeUint16LE(w);
  writer.writeUint16LE(h);
  writer.writeByte(0xf7); // GCT flag=1, color res=7 (8-bit), sort=0, GCT size=7 (256 colors)
  writer.writeByte(0x00); // Background color index 0 (#070809)
  writer.writeByte(0x00); // Pixel aspect ratio = 0

  // 3. Global Color Table (256 * 3 = 768 bytes)
  writer.writeBytes(pal);

  // 4. Netscape 2.0 Application Extension (infinite looping)
  writer.writeBytes([0x21, 0xff, 0x0b]);
  writer.writeAscii("NETSCAPE2.0");
  writer.writeBytes([0x03, 0x01, 0x00, 0x00, 0x00]);

  // 5. Frames: Graphic Control Extension + Image Descriptor + LZW Raster
  for (let i = 0; i < frames.length; i += 1) {
    const frame = frames[i];
    if (frame.rgba.length < expectedRgbaLen) {
      throw new Error(`GIF frame ${i} RGBA length ${frame.rgba.length} is smaller than ${expectedRgbaLen}`);
    }
    const rawDelayMs = Number.isFinite(frame.delayMs) ? frame.delayMs : 20;
    const delayCs = Math.max(2, Math.min(65535, Math.round(rawDelayMs / 10)));

    // Graphic Control Extension
    writer.writeBytes([0x21, 0xf9, 0x04, 0x04]); // Disposal=1 (do not dispose), no transparency
    writer.writeUint16LE(delayCs);
    writer.writeBytes([0x00, 0x00]);

    // Image Descriptor
    writer.writeByte(0x2c);
    writer.writeUint16LE(0);
    writer.writeUint16LE(0);
    writer.writeUint16LE(w);
    writer.writeUint16LE(h);
    writer.writeByte(0x00); // No local color table, non-interlaced

    // Indexed raster + LZW data
    const indexed = rgbaToIndexed(frame.rgba, pixelCount, pal);
    writeLzwImageData(writer, indexed);
  }

  // 6. Trailer
  writer.writeByte(0x3b);
  return writer.toUint8Array();
}

// ── Swarm Canvas Renderer & Exporter ────────────────────────────────────────

const ROLE_COLORS: Record<SwarmRoleKind, { accent: string; highlight: string; fill: string }> = {
  lead: { accent: "#34d399", highlight: "#fbbf24", fill: "#0c261e" },
  doer: { accent: "#22d3ee", highlight: "#34d399", fill: "#0c222a" },
  reviewer: { accent: "#a78bfa", highlight: "#fbbf24", fill: "#1f1833" },
  researcher: { accent: "#38bdf8", highlight: "#2dd4bf", fill: "#0d2233" },
  integrator: { accent: "#10b981", highlight: "#6ee7b7", fill: "#0b241c" },
};

function strokeForMemberState(role: SwarmRoleKind, state: SwarmMemberState, queued: boolean): string {
  if (queued) return "#fbbf24";
  switch (state) {
    case "done":
      return "#34d399";
    case "killed":
      return "#fb7185";
    case "stopped":
      return "#9199a8";
    default:
      return ROLE_COLORS[role].accent;
  }
}

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
): void {
  const rad = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.lineTo(x + w - rad, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
  ctx.lineTo(x + w, y + h - rad);
  ctx.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
  ctx.lineTo(x + rad, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - rad);
  ctx.lineTo(x, y + rad);
  ctx.quadraticCurveTo(x, y, x + rad, y);
  ctx.closePath();
}

function drawCanvasRoleGlyph(
  ctx: CanvasRenderingContext2D,
  role: SwarmRoleKind,
  cx: number,
  cy: number,
  radius: number,
): void {
  const c = ROLE_COLORS[role];
  const s = radius * 0.56;
  ctx.save();
  ctx.translate(cx, cy);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";

  if (role === "lead") {
    // Crown silhouette
    ctx.beginPath();
    ctx.moveTo(-s * 0.85, s * 0.55);
    ctx.lineTo(-s * 0.95, -s * 0.45);
    ctx.lineTo(-s * 0.35, s * 0.05);
    ctx.lineTo(0, -s * 0.72);
    ctx.lineTo(s * 0.35, s * 0.05);
    ctx.lineTo(s * 0.95, -s * 0.45);
    ctx.lineTo(s * 0.85, s * 0.55);
    ctx.closePath();
    ctx.fillStyle = c.highlight;
    ctx.fill();
  } else if (role === "reviewer") {
    // Shield + check
    ctx.beginPath();
    ctx.moveTo(0, -s * 0.92);
    ctx.lineTo(s * 0.82, -s * 0.52);
    ctx.lineTo(s * 0.82, s * 0.15);
    ctx.quadraticCurveTo(s * 0.72, s * 0.72, 0, s * 0.98);
    ctx.quadraticCurveTo(-s * 0.72, s * 0.72, -s * 0.82, s * 0.15);
    ctx.lineTo(-s * 0.82, -s * 0.52);
    ctx.closePath();
    ctx.strokeStyle = c.accent;
    ctx.lineWidth = Math.max(1.5, radius * 0.1);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(-s * 0.4, s * 0.05);
    ctx.lineTo(-s * 0.08, s * 0.38);
    ctx.lineTo(s * 0.45, -s * 0.28);
    ctx.strokeStyle = c.highlight;
    ctx.lineWidth = Math.max(1.8, radius * 0.12);
    ctx.stroke();
  } else if (role === "researcher") {
    // Compass diamond
    ctx.beginPath();
    ctx.arc(0, 0, s * 0.88, 0, Math.PI * 2);
    ctx.strokeStyle = c.accent;
    ctx.lineWidth = Math.max(1.4, radius * 0.09);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(0, -s * 0.7);
    ctx.lineTo(s * 0.32, 0);
    ctx.lineTo(0, s * 0.7);
    ctx.lineTo(-s * 0.32, 0);
    ctx.closePath();
    ctx.fillStyle = c.highlight;
    ctx.fill();
  } else if (role === "integrator") {
    // Git merge branch
    ctx.strokeStyle = c.accent;
    ctx.lineWidth = Math.max(1.6, radius * 0.11);
    ctx.beginPath();
    ctx.moveTo(-s * 0.45, -s * 0.55);
    ctx.lineTo(-s * 0.45, s * 0.55);
    ctx.stroke();
    ctx.strokeStyle = c.highlight;
    ctx.beginPath();
    ctx.moveTo(s * 0.48, -s * 0.45);
    ctx.quadraticCurveTo(s * 0.48, s * 0.18, -s * 0.45, s * 0.25);
    ctx.stroke();
    for (const [px, py, col] of [
      [-s * 0.45, -s * 0.58, c.accent],
      [s * 0.48, -s * 0.48, c.highlight],
      [-s * 0.45, s * 0.62, c.accent],
    ] as const) {
      ctx.beginPath();
      ctx.arc(px, py, Math.max(2, radius * 0.14), 0, Math.PI * 2);
      ctx.fillStyle = col;
      ctx.fill();
    }
  } else {
    // Doer wrench/hammer bar
    ctx.strokeStyle = c.accent;
    ctx.lineWidth = Math.max(2, radius * 0.15);
    ctx.beginPath();
    ctx.moveTo(-s * 0.62, s * 0.62);
    ctx.lineTo(s * 0.45, -s * 0.45);
    ctx.stroke();
    ctx.strokeStyle = c.highlight;
    ctx.lineWidth = Math.max(1.8, radius * 0.13);
    ctx.beginPath();
    ctx.arc(s * 0.42, -s * 0.42, s * 0.34, 0.3, Math.PI * 1.6);
    ctx.stroke();
  }
  ctx.restore();
}

function drawCurvedArrow(
  ctx: CanvasRenderingContext2D,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  opts: {
    bow?: number;
    trimStart?: number;
    trimEnd?: number;
    stroke: string;
    lineWidth: number;
    dashed?: boolean;
    countLabel?: string;
  },
): void {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const dist = Math.hypot(dx, dy);
  if (dist < 2) return;
  const ux = dx / dist;
  const uy = dy / dist;
  const ts = Math.min(opts.trimStart ?? 18, dist * 0.25);
  const te = Math.min(opts.trimEnd ?? 22, dist * 0.28);
  const sx = x1 + ux * ts;
  const sy = y1 + uy * ts;
  const ex = x2 - ux * te;
  const ey = y2 - uy * te;
  const bow = opts.bow ?? 18;
  const mx = (sx + ex) / 2 - uy * bow;
  const my = (sy + ey) / 2 + ux * bow;

  ctx.save();
  ctx.strokeStyle = opts.stroke;
  ctx.lineWidth = opts.lineWidth;
  if (opts.dashed) ctx.setLineDash([6, 4]);
  ctx.beginPath();
  ctx.moveTo(sx, sy);
  ctx.quadraticCurveTo(mx, my, ex, ey);
  ctx.stroke();
  ctx.setLineDash([]);

  // Arrowhead tangent at end of quadratic bezier (from control point m to end e)
  const adx = ex - mx;
  const ady = ey - my;
  const angle = Math.atan2(ady, adx);
  const headLen = Math.max(7, opts.lineWidth * 3.1);
  ctx.fillStyle = opts.stroke;
  ctx.beginPath();
  ctx.moveTo(ex, ey);
  ctx.lineTo(ex - headLen * Math.cos(angle - 0.42), ey - headLen * Math.sin(angle - 0.42));
  ctx.lineTo(ex - headLen * Math.cos(angle + 0.42), ey - headLen * Math.sin(angle + 0.42));
  ctx.closePath();
  ctx.fill();

  if (opts.countLabel) {
    // Midpoint of quadratic curve at t = 0.5
    const lx = 0.25 * sx + 0.5 * mx + 0.25 * ex;
    const ly = 0.25 * sy + 0.5 * my + 0.25 * ey;
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    const tw = Math.max(14, ctx.measureText(opts.countLabel).width + 8);
    drawRoundedRect(ctx, lx - tw / 2, ly - 8, tw, 16, 8);
    ctx.fillStyle = "#0b0d11";
    ctx.fill();
    ctx.strokeStyle = opts.stroke;
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = "#e4e4e7";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(opts.countLabel, lx, ly + 0.5);
  }
  ctx.restore();
}

function wrapLines(ctx: CanvasRenderingContext2D, text: string, maxWidth: number, maxLines: number): string[] {
  const clean = text.replace(/\s+/g, " ").trim();
  if (!clean) return [];
  const words = clean.split(" ");
  const lines: string[] = [];
  let cur = "";
  for (const word of words) {
    const candidate = cur ? `${cur} ${word}` : word;
    if (ctx.measureText(candidate).width <= maxWidth) {
      cur = candidate;
    } else {
      if (cur) lines.push(cur);
      if (lines.length >= maxLines) {
        const last = lines[maxLines - 1];
        lines[maxLines - 1] = last.length > 3 ? `${last.slice(0, last.length - 1)}…` : `${last}…`;
        return lines;
      }
      cur = word;
    }
  }
  if (cur && lines.length < maxLines) lines.push(cur);
  return lines;
}

/**
 * Render one Swarm replay frame (`hive` or `mentions` mode) cleanly onto a 2D canvas.
 */
export function renderSwarmFrameToCanvas(
  ctx: CanvasRenderingContext2D,
  snapshot: SwarmSnapshot,
  frame: SwarmStateFrame,
  opts: RenderSwarmCanvasOptions,
): void {
  const { width, height, mode, expandAll = false } = opts;
  const membersByName = new Map<string, SwarmMember>();
  for (const m of frame.visibleMembers) membersByName.set(m.name, m);

  // Canvas background
  ctx.fillStyle = "#070809";
  ctx.fillRect(0, 0, width, height);

  // Header strip
  const headerH = 46;
  ctx.fillStyle = "#0b0d11";
  ctx.fillRect(0, 0, width, headerH);
  ctx.strokeStyle = "#272d3b";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, headerH);
  ctx.lineTo(width, headerH);
  ctx.stroke();

  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  ctx.font = "600 15px system-ui, -apple-system, Segoe UI, sans-serif";
  ctx.fillStyle = "#f4f4f5";
  ctx.fillText(clipLabel(snapshot.title || "Swarm", 42), 18, 23);

  const stepMeta = frame.activeMessage
    ? `Step ${frame.stepIndex}/${frame.totalSteps} · #${frame.activeMessage.seq}${
        swarmShortTime(frame.activeMessage.time) ? ` · ${swarmShortTime(frame.activeMessage.time)}` : ""
      }`
    : `${frame.totalSteps} steps`;
  const progressMeta = `${frame.doneTasks}/${frame.totalTasks} done`;
  ctx.textAlign = "right";
  ctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.fillStyle = "#a1a1aa";
  ctx.fillText(`${mode === "hive" ? "Hive" : "Mentions"} · ${progressMeta} · ${stepMeta}`, width - 18, 23);

  // Layout stage region (between header and legend + message footer)
  const footerH = 104;
  const legendH = 26;
  const stageX = 16;
  const stageY = headerH + 10;
  const stageW = width - 32;
  const stageH = Math.max(160, height - headerH - footerH - legendH - 22);

  drawRoundedRect(ctx, stageX, stageY, stageW, stageH, 12);
  ctx.fillStyle = "#0b0d11";
  ctx.fill();
  ctx.strokeStyle = "#1f2430";
  ctx.lineWidth = 1;
  ctx.stroke();

  if (mode === "hive") {
    const layout = hiveLayout(frame.threads, { radius: 84, gap: 14, padding: 26 });
    const vb = layout.viewBox;
    const scale = Math.min((stageW - 20) / vb.width, (stageH - 16) / vb.height);
    const ox = stageX + stageW / 2 - (vb.x + vb.width / 2) * scale;
    const oy = stageY + stageH / 2 - (vb.y + vb.height / 2) * scale;
    const tx = (x: number) => ox + x * scale;
    const ty = (y: number) => oy + y * scale;

    const anchors = new Map<string, { x: number; y: number }>();
    anchors.set("coordinator", { x: tx(layout.coordinator.cx), y: ty(layout.coordinator.cy) });

    // Thread hexes
    for (const cell of layout.threads) {
      const thread = frame.threads[cell.threadIndex];
      if (!thread) continue;
      const pts = cell.points.split(" ").map((pair) => {
        const [px, py] = pair.split(",").map(Number);
        return [tx(px), ty(py)] as const;
      });
      ctx.beginPath();
      pts.forEach(([px, py], i) => (i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py)));
      ctx.closePath();
      ctx.fillStyle = thread.allDone ? "#0c261e" : thread.active ? "#0c222a" : "#13161d";
      ctx.fill();
      ctx.strokeStyle = thread.allDone ? "#34d399" : thread.active ? "#22d3ee" : "#343c4e";
      ctx.lineWidth = thread.active || thread.allDone ? 1.8 : 1.1;
      ctx.stroke();

      ctx.textAlign = "center";
      ctx.font = `600 ${Math.max(9, Math.round(10 * scale))}px system-ui, sans-serif`;
      ctx.fillStyle = "#f4f4f5";
      ctx.fillText(clipLabel(thread.title, 15), tx(cell.cx), ty(cell.cy - cell.radius * 0.56));
      ctx.font = `500 ${Math.max(8, Math.round(9 * scale))}px system-ui, sans-serif`;
      ctx.fillStyle = thread.allDone ? "#6ee7b7" : "#a1a1aa";
      ctx.fillText(`${thread.doneCount}/${thread.totalCount} done`, tx(cell.cx), ty(cell.cy - cell.radius * 0.38));

      const shown = thread.tasks.slice(0, 6);
      const mpts = memberPositionsInHex(cell.cx, cell.cy, cell.radius, shown.length);
      for (let i = 0; i < shown.length; i += 1) {
        const name = shown[i];
        const m = membersByName.get(name);
        const st: SwarmMemberState = frame.memberStates[name] ?? m?.state ?? "waiting";
        const role = inferSwarmRole(m ?? { name, role: "worker" });
        const mx = tx(mpts[i].x);
        const my = ty(mpts[i].y);
        anchors.set(name, { x: mx, y: my });
        const r = Math.max(10, (shown.length <= 2 ? 15 : 13) * scale);
        const queued = m?.streamState === "queued";

        ctx.beginPath();
        ctx.arc(mx, my, r, 0, Math.PI * 2);
        ctx.fillStyle = ROLE_COLORS[role].fill;
        ctx.fill();
        ctx.strokeStyle = strokeForMemberState(role, st, queued);
        ctx.lineWidth = 1.6;
        ctx.stroke();

        drawCanvasRoleGlyph(ctx, role, mx, my, r);

        ctx.font = `500 ${Math.max(8, Math.round(8.5 * scale))}px system-ui, sans-serif`;
        ctx.fillStyle = "#d4d4d8";
        ctx.fillText(clipLabel(name, 11), mx, my + r + Math.max(8, 10 * scale));
      }
    }

    // Coordinator center hex
    const ccell = layout.coordinator;
    const coordMember =
      membersByName.get("coordinator") ?? frame.visibleMembers.find((m) => m.role === "coordinator") ?? null;
    const coordState: SwarmMemberState = coordMember ? (frame.memberStates[coordMember.name] ?? "waiting") : "waiting";
    const cpts = ccell.points.split(" ").map((pair) => {
      const [px, py] = pair.split(",").map(Number);
      return [tx(px), ty(py)] as const;
    });
    ctx.beginPath();
    cpts.forEach(([px, py], i) => (i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py)));
    ctx.closePath();
    ctx.fillStyle = "#13161d";
    ctx.fill();
    ctx.strokeStyle = coordState === "working" ? "#34d399" : "#52607e";
    ctx.lineWidth = 2;
    ctx.stroke();

    const cr = Math.max(12, 16 * scale);
    ctx.beginPath();
    ctx.arc(tx(ccell.cx), ty(ccell.cy - 22), cr, 0, Math.PI * 2);
    ctx.fillStyle = ROLE_COLORS.lead.fill;
    ctx.fill();
    ctx.strokeStyle = ROLE_COLORS.lead.accent;
    ctx.lineWidth = 1.8;
    ctx.stroke();
    drawCanvasRoleGlyph(ctx, "lead", tx(ccell.cx), ty(ccell.cy - 22), cr);

    ctx.textAlign = "center";
    ctx.font = `600 ${Math.max(9, Math.round(11 * scale))}px system-ui, sans-serif`;
    ctx.fillStyle = "#fafafa";
    ctx.fillText("Coordinator", tx(ccell.cx), ty(ccell.cy + 10));
    ctx.font = `600 ${Math.max(8, Math.round(10 * scale))}px system-ui, sans-serif`;
    ctx.fillStyle = frame.totalTasks > 0 && frame.doneTasks === frame.totalTasks ? "#6ee7b7" : "#67e8f9";
    ctx.fillText(`${frame.doneTasks} of ${frame.totalTasks} done`, tx(ccell.cx), ty(ccell.cy + 25));

    // Edges
    for (const edge of frame.waitingEdges) {
      const a = anchors.get(edge.from);
      const b = anchors.get(edge.to);
      if (a && b) {
        drawCurvedArrow(ctx, a.x, a.y, b.x, b.y, {
          bow: 14,
          stroke: "#fcd34d",
          lineWidth: 1.4,
          dashed: true,
        });
      }
    }
    for (const edge of frame.activeEdges) {
      const a = anchors.get(edge.from);
      const b = anchors.get(edge.to);
      if (a && b) {
        drawCurvedArrow(ctx, a.x, a.y, b.x, b.y, {
          bow: -14,
          stroke: "#22d3ee",
          lineWidth: 2.3,
        });
      }
    }
  } else {
    // Top-down Mentions graph
    const layout = mentionsTreeLayout(frame.visibleMembers);
    const stats = buildSwarmMentionStats(frame.messagesUpTo, frame.visibleMembers);
    const vb = layout.viewBox;
    const scale = Math.min((stageW - 24) / vb.width, (stageH - 20) / vb.height);
    const ox = stageX + stageW / 2 - (vb.x + vb.width / 2) * scale;
    const oy = stageY + stageH / 2 - (vb.y + vb.height / 2) * scale;
    const tx = (x: number) => ox + x * scale;
    const ty = (y: number) => oy + y * scale;

    const posMap = new Map<string, { x: number; y: number; r: number }>();
    for (const n of layout.nodes) {
      posMap.set(n.name, { x: tx(n.cx), y: ty(n.cy), r: Math.max(13, n.radius * scale) });
    }
    const activePairs = new Set(frame.activeEdges.map((e) => `${e.from}->${e.to}`));

    // @all dashed edges when expanded
    if (expandAll) {
      for (const edge of stats.allEdges) {
        const a = posMap.get(edge.from);
        const b = posMap.get(edge.to);
        if (!a || !b) continue;
        drawCurvedArrow(ctx, a.x, a.y, b.x, b.y, {
          bow: 24,
          trimStart: a.r + 3,
          trimEnd: b.r + 6,
          stroke: "#9199a8",
          lineWidth: 1.3,
          dashed: true,
          countLabel: edge.count > 1 ? String(edge.count) : undefined,
        });
      }
    }

    // Directed mention edges with counts
    for (const edge of stats.directEdges) {
      const a = posMap.get(edge.from);
      const b = posMap.get(edge.to);
      if (!a || !b) continue;
      const isAct = activePairs.has(`${edge.from}->${edge.to}`);
      drawCurvedArrow(ctx, a.x, a.y, b.x, b.y, {
        bow: isAct ? -18 : 16,
        trimStart: a.r + 3,
        trimEnd: b.r + 6,
        stroke: isAct ? "#22d3ee" : "#767d8c",
        lineWidth: isAct ? 2.5 : Math.min(3.8, 1.3 + Math.log2(edge.count + 1) * 0.9),
        countLabel: String(edge.count),
      });
    }

    // Nodes
    for (const node of layout.nodes) {
      const pos = posMap.get(node.name);
      if (!pos) continue;
      const m = membersByName.get(node.name);
      const st: SwarmMemberState = frame.memberStates[node.name] ?? m?.state ?? "waiting";
      const role = inferSwarmRole(m ?? { name: node.name, role: node.isCenter ? "coordinator" : "worker" });
      const queued = m?.streamState === "queued";

      if (stats.noMentionMembers.has(node.name)) {
        ctx.save();
        ctx.setLineDash([3, 4]);
        ctx.beginPath();
        ctx.arc(pos.x, pos.y, pos.r + 6, 0, Math.PI * 2);
        ctx.strokeStyle = "#9199a8";
        ctx.lineWidth = 1.4;
        ctx.stroke();
        ctx.restore();
      }

      ctx.beginPath();
      ctx.arc(pos.x, pos.y, pos.r, 0, Math.PI * 2);
      ctx.fillStyle = ROLE_COLORS[role].fill;
      ctx.fill();
      ctx.strokeStyle = strokeForMemberState(role, st, queued);
      ctx.lineWidth = 1.9;
      ctx.stroke();

      drawCanvasRoleGlyph(ctx, role, pos.x, pos.y, pos.r);

      ctx.textAlign = "center";
      ctx.font = `600 ${Math.max(10, Math.round(11 * scale))}px system-ui, sans-serif`;
      ctx.fillStyle = "#e4e4e7";
      ctx.fillText(clipLabel(node.name, 14), pos.x, pos.y + pos.r + 13);
      if (m?.model) {
        ctx.font = "400 9px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.fillStyle = "#9199a8";
        ctx.fillText(shortModelLabel(m.model, 14), pos.x, pos.y + pos.r + 25);
      }
    }
  }

  // Legend row
  const legendY = stageY + stageH + 14;
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  ctx.font = "500 11px system-ui, sans-serif";
  const legendItems =
    mode === "hive"
      ? [
          { color: "#34d399", label: "Tasks done" },
          { color: "#22d3ee", label: "Message just sent" },
          { color: "#fcd34d", label: "Waiting on" },
          { color: "#fb7185", label: "Retired" },
        ]
      : [
          { color: "#767d8c", label: "Direct @mention (count)" },
          { color: "#22d3ee", label: "Message just sent" },
          { color: "#9199a8", label: "@all dashed / no-mention dotted ring" },
        ];
  let lx = 20;
  for (const item of legendItems) {
    ctx.beginPath();
    ctx.arc(lx + 4, legendY, 4, 0, Math.PI * 2);
    ctx.fillStyle = item.color;
    ctx.fill();
    ctx.fillStyle = "#a1a1aa";
    ctx.fillText(item.label, lx + 13, legendY);
    lx += ctx.measureText(item.label).width + 32;
  }

  // Active message bottom card
  const cardX = 16;
  const cardY = legendY + 14;
  const cardW = width - 32;
  const cardH = Math.max(72, height - cardY - 12);
  drawRoundedRect(ctx, cardX, cardY, cardW, cardH, 10);
  ctx.fillStyle = "#0b0d11";
  ctx.fill();
  ctx.strokeStyle = "#272d3b";
  ctx.lineWidth = 1;
  ctx.stroke();

  if (frame.activeMessage) {
    const msg = frame.activeMessage;
    const sender = membersByName.get(msg.agent);
    const senderRole = inferSwarmRole(sender ?? { name: msg.agent, role: msg.agent === "coordinator" ? "coordinator" : "worker" });
    ctx.textAlign = "left";
    ctx.font = "600 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.fillStyle = "#67e8f9";
    const seqStr = `#${msg.seq}`;
    ctx.fillText(seqStr, cardX + 14, cardY + 18);
    const seqW = ctx.measureText(seqStr).width;

    ctx.font = "600 12px system-ui, sans-serif";
    ctx.fillStyle = ROLE_COLORS[senderRole].accent;
    ctx.fillText(msg.agent, cardX + 22 + seqW, cardY + 18);

    if (msg.done) {
      const nameW = ctx.measureText(msg.agent).width;
      ctx.font = "600 10px system-ui, sans-serif";
      ctx.fillStyle = "#6ee7b7";
      ctx.fillText("[done]", cardX + 30 + seqW + nameW, cardY + 18);
    }

    if (msg.time) {
      ctx.textAlign = "right";
      ctx.font = "500 11px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillStyle = "#9199a8";
      ctx.fillText(swarmShortTime(msg.time), cardX + cardW - 14, cardY + 18);
    }

    ctx.textAlign = "left";
    ctx.font = "400 12px system-ui, sans-serif";
    ctx.fillStyle = "#d4d4d8";
    const lines = wrapLines(ctx, msg.text, cardW - 28, 3);
    lines.forEach((line, idx) => {
      ctx.fillText(line, cardX + 14, cardY + 38 + idx * 17);
    });
  } else {
    ctx.textAlign = "left";
    ctx.font = "400 12px system-ui, sans-serif";
    ctx.fillStyle = "#9199a8";
    ctx.fillText(
      `No board messages yet (${frame.visibleMembers.length} ${frame.visibleMembers.length === 1 ? "member" : "members"}).`,
      cardX + 14,
      cardY + 26,
    );
  }
}

/** Select up to `maxFrames` messages using an even stride while preserving first & last steps. */
export function selectExportSteps(
  messages: readonly SwarmMessage[],
  maxFrames = SWARM_GIF_MAX_FRAMES,
): SwarmMessage[] {
  const rawMax = Number.isFinite(maxFrames) && maxFrames > 0 ? Math.floor(maxFrames) : SWARM_GIF_MAX_FRAMES;
  const limit = Math.max(1, Math.min(SWARM_GIF_MAX_FRAMES, rawMax));
  if (messages.length <= limit) return [...messages];
  if (limit === 1) return [messages[messages.length - 1]];
  const out: SwarmMessage[] = [];
  const lastIdx = messages.length - 1;
  for (let i = 0; i < limit; i += 1) {
    const idx = i === limit - 1 ? lastIdx : Math.round((i * lastIdx) / (limit - 1));
    out.push(messages[idx]);
  }
  return out;
}

/** Clean `<title>-swarm-<mode>.gif` download filename. */
export function swarmGifFilename(title: string, mode: "hive" | "mentions"): string {
  const slug = title
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
  return `${slug || "swarm"}-swarm-${mode}.gif`;
}

/**
 * Render all replay steps of `snapshot` in `opts.mode` (`hive` or `mentions`),
 * encode into a standards-compliant animated `GIF89a` Blob entirely offline.
 */
export async function exportSwarmGif(
  snapshot: SwarmSnapshot,
  opts: SwarmGifExportOptions,
): Promise<Blob> {
  if (typeof document === "undefined") {
    throw new Error("GIF export requires a browser canvas.");
  }
  if (snapshot.messages.length === 0) {
    throw new Error("There are no swarm messages to export yet.");
  }

  const rawW = opts.width !== undefined && Number.isFinite(opts.width) ? opts.width : 840;
  const rawH = opts.height !== undefined && Number.isFinite(opts.height) ? opts.height : 560;
  const width = Math.max(320, Math.min(1600, Math.floor(rawW)));
  const height = Math.max(240, Math.min(1200, Math.floor(rawH)));
  const pacing = opts.pacing ?? "even";
  const speed = opts.speed ?? 1;
  const expandAll = opts.expandAll ?? false;
  const rawMaxFrames =
    opts.maxFrames !== undefined && Number.isFinite(opts.maxFrames) && opts.maxFrames > 0
      ? Math.floor(opts.maxFrames)
      : SWARM_GIF_MAX_FRAMES;
  const maxFrames = Math.max(1, Math.min(SWARM_GIF_MAX_FRAMES, rawMaxFrames));

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) {
    throw new Error("Canvas 2D context is not available for GIF export.");
  }

  const steps = selectExportSteps(snapshot.messages, maxFrames);
  const frames: GifFrame[] = [];

  const checkAborted = () => {
    if (opts.signal?.aborted) {
      const err = new Error("GIF export cancelled.");
      err.name = "AbortError";
      throw err;
    }
  };
  checkAborted();

  for (let i = 0; i < steps.length; i += 1) {
    checkAborted();
    const msg = steps[i];
    const nextMsg = i + 1 < steps.length ? steps[i + 1] : null;
    const stateFrame = swarmStateAt(snapshot, msg.seq);
    renderSwarmFrameToCanvas(ctx, snapshot, stateFrame, {
      mode: opts.mode,
      width,
      height,
      expandAll,
    });
    const imgData = ctx.getImageData(0, 0, width, height);
    const delayMs = nextMsg
      ? swarmPlaybackDelayMs(msg, nextMsg, pacing, speed)
      : Math.max(1_800, swarmPlaybackDelayMs(msg, msg, "even", speed));
    frames.push({ rgba: new Uint8Array(imgData.data), delayMs });
    opts.onProgress?.(i + 1, steps.length);
    // Yield periodically so large swarms keep the UI responsive.
    if (i > 0 && i % 8 === 0) {
      await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
      checkAborted();
    }
  }

  checkAborted();
  const bytes = encodeGif89a(frames, width, height);
  return new Blob([bytes.buffer as ArrayBuffer], { type: "image/gif" });
}

/** Trigger a client-side file download of the encoded GIF Blob. */
export function downloadSwarmGif(blob: Blob, filename: string): void {
  if (typeof document === "undefined" || typeof URL === "undefined") return;
  const url = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
  }
}
