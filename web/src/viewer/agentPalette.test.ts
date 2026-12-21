// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  AGENT_FALLBACK,
  AGENT_PALETTE,
  AGENT_TYPE_ORDER,
  agentColors,
  agentInk,
  agentOrder,
  compareAgentIds,
} from "./agentPalette.ts";
import { CLASSIC_LIGHT, contrastRatio, VIEWER_STYLE_TOKENS } from "./viewerStyle.ts";

type Agent = { agent_id: string; agent_type: string };

function vehicles(...ids: string[]): Agent[] {
  return ids.map((id) => ({ agent_id: id, agent_type: "vehicle" }));
}

const V2V4REAL: Agent[] = vehicles("0", "1");
const V2XSET_LIKE: Agent[] = [{ agent_id: "-1", agent_type: "infrastructure" }, ...vehicles("650", "659", "668")];
const EIGHT: Agent[] = [
  ...vehicles("3", "1", "2"),
  { agent_id: "drone_a", agent_type: "uav" },
  { agent_id: "drone_b", agent_type: "uav" },
  { agent_id: "rsu_0", agent_type: "infrastructure" },
  { agent_id: "-1", agent_type: "infrastructure" },
  { agent_id: "ped", agent_type: "other" },
];

function cssOf(agents: readonly Agent[]): Record<string, string> {
  const inks = agentColors(agents);
  return Object.fromEntries([...inks].map(([id, ink]) => [id, ink.css]));
}

// ---- Colour maths, hand-rolled (no dependency) ------------------------------------------

type Rgb = readonly [number, number, number];
type Matrix = readonly [Rgb, Rgb, Rgb];

function toLinear(hex: string): Rgb {
  const channel = (offset: number) => {
    const value = Number.parseInt(hex.slice(1 + offset, 3 + offset), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return [channel(0), channel(2), channel(4)];
}

/** Machado, Oliveira & Fernandes (2009), severity 1.0, applied to linear RGB. */
const MACHADO: Record<"protan" | "deutan" | "tritan", Matrix> = {
  protan: [
    [0.152286, 1.052583, -0.204868],
    [0.114503, 0.786281, 0.099216],
    [-0.003882, -0.048116, 1.051998],
  ],
  deutan: [
    [0.367322, 0.860646, -0.227968],
    [0.280085, 0.672501, 0.047413],
    [-0.01182, 0.04294, 0.968881],
  ],
  tritan: [
    [1.255528, -0.076749, -0.178779],
    [-0.078411, 0.930809, 0.147602],
    [0.004733, 0.691367, 0.3039],
  ],
};

type Vision = "none" | keyof typeof MACHADO;
const VISIONS: readonly Vision[] = ["none", "protan", "deutan", "tritan"];

function simulate(rgb: Rgb, vision: Vision): Rgb {
  if (vision === "none") return rgb;
  const clamp = (value: number) => Math.min(1, Math.max(0, value));
  const [r0, r1, r2] = MACHADO[vision];
  const row = (m: Rgb) => clamp(m[0] * rgb[0] + m[1] * rgb[1] + m[2] * rgb[2]);
  return [row(r0), row(r1), row(r2)];
}

/** Linear sRGB to OKLab (Ottosson 2020). */
function oklab([r, g, b]: Rgb): Rgb {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}

function distance(a: string, b: string, vision: Vision): number {
  const p = oklab(simulate(toLinear(a), vision));
  const q = oklab(simulate(toLinear(b), vision));
  return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
}

/** The closest pair of `colors` under the worst of the four visions. */
function worstDistance(colors: readonly string[]): number {
  let worst = Infinity;
  for (let i = 0; i < colors.length; i += 1) {
    for (let j = i + 1; j < colors.length; j += 1) {
      for (const vision of VISIONS) worst = Math.min(worst, distance(colors[i]!, colors[j]!, vision));
    }
  }
  return worst;
}

/** `rgba(r, g, b, alpha)` over an opaque background, as `#rrggbb`. */
function over(rgb: Rgb, alpha: number, background: string): string {
  const back = [1, 3, 5].map((offset) => Number.parseInt(background.slice(offset, offset + 2), 16));
  const mixed = rgb.map((value, index) => Math.round(alpha * value + (1 - alpha) * back[index]!));
  return `#${mixed.map((value) => value.toString(16).padStart(2, "0")).join("")}`;
}

// ---- Slots ------------------------------------------------------------------------------

test("each agent of a 2-, 4- or 8-agent scene gets its own palette colour", () => {
  for (const agents of [V2V4REAL, V2XSET_LIKE, EIGHT]) {
    const inks = agentColors(agents);
    assert.equal(inks.size, agents.length);
    const colours = [...inks.values()].map((ink) => ink.css);
    assert.equal(new Set(colours).size, agents.length, "all distinct");
    assert.ok(!colours.includes(AGENT_FALLBACK), "nobody is grey within eight");
    assert.deepEqual(
      [...inks.values()].map((ink) => ink.slot).sort((a, b) => (a ?? 99) - (b ?? 99)),
      agents.map((_, index) => index),
    );
  }
});

test("the V2V4Real pair {0, 1} gets two different colours, the same in every scene", () => {
  const first = cssOf(V2V4REAL);
  assert.notEqual(first["0"], first["1"]);
  assert.equal(first["0"], AGENT_PALETTE[0]);
  assert.equal(first["1"], AGENT_PALETTE[1]);
  assert.deepEqual(cssOf([...V2V4REAL].reverse()), first);
});

test("colours are a function of the agent set: any input order, every frame", () => {
  const expected = cssOf(EIGHT);
  const orders = [
    [...EIGHT].reverse(),
    [...EIGHT.slice(3), ...EIGHT.slice(0, 3)],
    [...EIGHT].sort((a, b) => (a.agent_id < b.agent_id ? 1 : -1)),
  ];
  for (const agents of orders) assert.deepEqual(cssOf(agents), expected);
  // Frames list only the agents with data at that sample; the scene's map is read per id.
  const inks = agentColors(EIGHT);
  const frames = [["1", "2"], ["2", "drone_b"], ["ped", "1", "-1"]];
  for (const frame of frames) {
    for (const id of frame) assert.equal(agentInk(inks, id).css, expected[id]);
  }
  // A V2XSet-like scene: vehicles before the RSU, ids numerically.
  assert.deepEqual(cssOf(V2XSET_LIKE), {
    "650": AGENT_PALETTE[0],
    "659": AGENT_PALETTE[1],
    "668": AGENT_PALETTE[2],
    "-1": AGENT_PALETTE[3],
  });
});

test("slot order is type, then id the way naming.py _order_key sorts", () => {
  const ids = ["10", "b", "2", "-1", "a", "+3"];
  assert.deepEqual([...ids].sort(compareAgentIds), ["-1", "2", "+3", "10", "a", "b"]);
  const mixed: Agent[] = [
    { agent_id: "r", agent_type: "infrastructure" },
    { agent_id: "z", agent_type: "mystery" },
    { agent_id: "u", agent_type: "uav" },
    { agent_id: "o", agent_type: "other" },
    { agent_id: "v", agent_type: "vehicle" },
  ];
  assert.deepEqual(
    agentOrder(mixed).map((agent) => agent.agent_id),
    ["v", "u", "r", "o", "z"],
  );
  // A repeated id takes one slot.
  assert.deepEqual(agentOrder([...vehicles("1", "1", "0")]).map((agent) => agent.agent_id), ["0", "1"]);
});

test("agents nine and later share the fallback grey, and an unknown id is grey too", () => {
  const ten = vehicles("0", "1", "2", "3", "4", "5", "6", "7", "8", "9");
  const inks = agentColors(ten);
  for (let index = 0; index < 8; index += 1) {
    const ink = inks.get(String(index))!;
    assert.equal(ink.css, AGENT_PALETTE[index]);
    assert.equal(ink.slot, index);
  }
  for (const id of ["8", "9"]) {
    assert.equal(inks.get(id)!.css, AGENT_FALLBACK);
    assert.equal(inks.get(id)!.slot, null);
  }
  const unknown = agentInk(inks, "not-in-scene");
  assert.equal(unknown.css, AGENT_FALLBACK);
  assert.equal(unknown.slot, null);
  assert.ok(!AGENT_PALETTE.includes(AGENT_FALLBACK));
});

test("the number and the CSS string of an ink are the same colour", () => {
  for (const ink of agentColors(EIGHT).values()) {
    assert.match(ink.css, /^#[0-9A-Fa-f]{6}$/);
    assert.equal(ink.hex, Number.parseInt(ink.css.slice(1), 16));
  }
  assert.equal(agentInk(new Map(), "x").hex, Number.parseInt(AGENT_FALLBACK.slice(1), 16));
});

// ---- Contrast and colour vision -----------------------------------------------------------

test("every agent colour is at least 3:1 on every dark surface it is drawn on", () => {
  const surfaces = new Set<string>([
    "#141414", // classic canvas (both themes) and the radar
    "#141415", // dark theme --bg
    "#1a1a1c", // dark theme --panel
    over([14, 14, 14], 0.72, "#141414"), // the 3D legend's glass over the classic canvas
  ]);
  for (const tokens of Object.values(VIEWER_STYLE_TOKENS)) {
    surfaces.add(tokens.background);
    surfaces.add(tokens.panel);
  }
  for (const colour of [...AGENT_PALETTE, AGENT_FALLBACK]) {
    for (const surface of surfaces) {
      const ratio = contrastRatio(colour, surface);
      assert.ok(ratio >= 3, `${colour} on ${surface} is ${ratio.toFixed(2)}:1`);
    }
  }
});

test("on the light theme the swatch ring is at least 3:1 on the panel and the page", () => {
  // index.css: --swatch-ring is --text-secondary in the light theme, CLASSIC_LIGHT.secondary here.
  assert.ok(contrastRatio(CLASSIC_LIGHT.secondary, CLASSIC_LIGHT.panel) >= 3);
  assert.ok(contrastRatio(CLASSIC_LIGHT.secondary, CLASSIC_LIGHT.page) >= 3);
});

test("the colours stay apart under protan, deutan and tritan vision, fallback included", () => {
  const colours = [...AGENT_PALETTE, AGENT_FALLBACK];
  for (const vision of VISIONS) {
    for (let i = 0; i < colours.length; i += 1) {
      for (let j = i + 1; j < colours.length; j += 1) {
        const gap = distance(colours[i]!, colours[j]!, vision);
        assert.ok(gap >= 0.07, `${vision}: ${colours[i]} vs ${colours[j]} is ${gap.toFixed(3)} OKLab`);
      }
    }
  }
});

test("the palette varies in lightness, not only in hue", () => {
  const lightness = [...AGENT_PALETTE, AGENT_FALLBACK].map((colour) => oklab(toLinear(colour))[0]);
  const range = Math.max(...lightness) - Math.min(...lightness);
  assert.ok(range >= 0.25, `OKLab L range ${range.toFixed(3)}`);
});

test("the first two slots are the best-separated pair, and the first 3 and 4 stay well apart", () => {
  let bestPair = 0;
  for (let i = 0; i < AGENT_PALETTE.length; i += 1) {
    for (let j = i + 1; j < AGENT_PALETTE.length; j += 1) {
      bestPair = Math.max(bestPair, worstDistance([AGENT_PALETTE[i]!, AGENT_PALETTE[j]!]));
    }
  }
  assert.equal(worstDistance(AGENT_PALETTE.slice(0, 2)), bestPair);
  const whole = worstDistance(AGENT_PALETTE);
  const three = worstDistance(AGENT_PALETTE.slice(0, 3));
  const four = worstDistance(AGENT_PALETTE.slice(0, 4));
  assert.ok(three >= 0.2, `first three ${three.toFixed(3)}`);
  assert.ok(four >= 0.15, `first four ${four.toFixed(3)}`);
  assert.ok(four > whole, "the first four are further apart than the whole palette");
});

// ---- One source, shared with the exports ---------------------------------------------------

type PaletteFile = { type_order: string[]; slots: string[]; fallback: string };
type VectorCase = {
  name: string;
  agents: Agent[];
  order: string[];
  slots: Record<string, number | null>;
};

const PALETTE_FILE = "../../../coperceive/agent_palette.json";
const VECTORS_FILE = "../../../tests/fixtures/agent_palette/vectors.json";

function readJson<T>(relative: string): T {
  return JSON.parse(readFileSync(new URL(relative, import.meta.url), "utf8")) as T;
}

test("the palette is exactly coperceive/agent_palette.json, the file the exports read", () => {
  const file = readJson<PaletteFile>(PALETTE_FILE);
  assert.deepEqual(Object.keys(file).sort(), ["fallback", "slots", "type_order"]);
  assert.deepEqual([...AGENT_PALETTE], file.slots);
  assert.equal(AGENT_FALLBACK, file.fallback);
  assert.deepEqual([...AGENT_TYPE_ORDER], file.type_order);
  assert.equal(AGENT_PALETTE.length, 8);
  const source = readFileSync(new URL("./agentPalette.ts", import.meta.url), "utf8");
  assert.equal(/#[0-9A-Fa-f]{6}\b/.test(source), false, "agentPalette.ts must not spell a colour out");
});

test("shared vectors: every agent gets the slot and colour the exports give it", () => {
  const file = readJson<PaletteFile>(PALETTE_FILE);
  const { cases } = readJson<{ cases: VectorCase[] }>(VECTORS_FILE);
  assert.ok(cases.length >= 10, "the vector file is the one tests/test_agent_palette.py reads");
  for (const item of cases) {
    assert.deepEqual(agentOrder(item.agents).map((agent) => agent.agent_id), item.order, item.name);
    for (const agents of [item.agents, [...item.agents].reverse()]) {
      const inks = agentColors(agents);
      assert.deepEqual([...inks.keys()], item.order, item.name);
      assert.equal(inks.size, Object.keys(item.slots).length, item.name);
      for (const [agentId, slot] of Object.entries(item.slots)) {
        const ink = inks.get(agentId);
        assert.ok(ink, `${item.name}: ${agentId} has no colour`);
        assert.equal(ink.slot, slot, `${item.name}: slot of ${agentId}`);
        const expected = slot === null ? file.fallback : file.slots[slot];
        assert.equal(ink.css, expected, `${item.name}: colour of ${agentId}`);
      }
    }
  }
});
