/**
 * The scenes draw with the values of `design/language.dtcg.json`.
 *
 * `src/api/` and `src/primitives/` state their values as literals, because an
 * import would change the bytes of the packed player (`pnpm embed:pack`). So
 * these tests compare each literal with the compiled source, in both
 * directions where the source records the value as `in_use`.
 */
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { ASPECTS, layoutFor } from "../../src/api/layout";
import { cubicBezier, durations, easings } from "../../src/api/motion";
import { tokens as drawn } from "../../src/api/tokens";
import { fontStack, fontWeights, typeScale } from "../../src/api/typography";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
/** The code that draws a frame. */
const DRAWING = ["src/primitives", "src/scenes"];
const read = (file: string) => readFileSync(path.join(ROOT, file), "utf8");

interface Compiled {
  look: { main_colours: { path: string }[] };
  leaves: { path: string; css: string | null; value: unknown }[];
}
const compiled = JSON.parse(read("design/compiled.json")) as Compiled;
const css = new Map(compiled.leaves.map((leaf) => [leaf.path, leaf.css]));
/** The compiled leaves under `prefix`, keyed by the rest of their path. */
const under = (prefix: string) =>
  Object.fromEntries([...css].flatMap(([p, v]) => (p.startsWith(`${prefix}.`) ? [[p.slice(prefix.length + 1), v]] : [])));

/** `{ a: { b: "x" } }` as `{ "a.b": "x" }`. */
function flat(value: object, prefix = ""): Record<string, string> {
  return Object.fromEntries(
    Object.entries(value).flatMap(([key, v]) =>
      typeof v === "object" && v !== null ? Object.entries(flat(v as object, `${prefix}${key}.`)) : [[`${prefix}${key}`, String(v)]],
    ),
  );
}

/** Every capture of `pattern` in the code under `dirs`, without repeats. */
function literals(dirs: string[], pattern: RegExp): string[] {
  const found = new Set<string>();
  for (const dir of dirs) {
    for (const file of readdirSync(path.join(ROOT, dir), { recursive: true }).map(String)) {
      if (!/\.tsx?$/.test(file)) continue;
      for (const match of read(path.join(dir, file)).matchAll(pattern)) found.add(match[1] as string);
    }
  }
  return [...found].sort();
}

describe("the scenes draw with the values of the design source", () => {
  it("colours", () => {
    const want = under("color");
    for (const [name, value] of Object.entries(flat(drawn))) expect(value, `color.${name}`).toBe(want[name]);
  });

  it("type: family, scale and weights", () => {
    expect(fontStack).toBe(css.get("type.family.sans"));
    for (const [role, size] of Object.entries(typeScale)) expect(`${size}px`, `type.scale.${role}`).toBe(css.get(`type.scale.${role}`));
    expect(Object.fromEntries(Object.entries(fontWeights).map(([k, v]) => [k, String(v)]))).toEqual(under("type.weight"));
    // The scale is drawn at a 1080-pixel short edge, which every frame has.
    for (const aspect of ASPECTS) expect(String(layoutFor(aspect).unit), aspect).toBe(css.get("type.unit"));
  });

  it("type: sizes the code derives from a step, such as typeScale.caption * 0.85", () => {
    const sizes = literals(DRAWING, /typeScale\.(\w+ \* [\d.]+)/g).map((product) => {
      const [step, factor] = product.split(" * ") as [keyof typeof typeScale, string];
      return `${Math.round(typeScale[step] * Number(factor))}px`;
    });
    expect(sizes.sort()).toEqual(["detail", "status", "title-card-body"].map((name) => css.get(`type.scale.${name}`)).sort());
  });

  it("scene titles, line heights and letter spacing", () => {
    const titles = [css.get("type.scale.scene-title"), css.get("type.scale.scene-title-square")];
    // `titleSize: 48` in a scene, `titleSize = 48` as the default of SceneHeader.
    expect(literals(DRAWING, /titleSize(?::| =) (\d+)/g).map((n) => `${n}px`).sort()).toEqual(titles.sort());
    const heights = Object.values(under("type.leading"));
    const drawnHeights = literals(DRAWING, /lineHeight: ([\d.]+)/g);
    for (const n of drawnHeights) expect(heights, `line height ${n}`).toContain(n);
    expect(drawnHeights, "type.leading.pill").toContain(css.get("type.leading.pill"));
    const spacings = Object.values(under("type.tracking"));
    for (const em of literals(DRAWING, /letterSpacing: "([^"]+)"/g)) expect(spacings, `letter spacing ${em}`).toContain(em);
  });

  it("motion: durations and easings", () => {
    expect(Object.fromEntries(Object.entries(durations).map(([k, v]) => [k, `${v}ms`]))).toEqual(under("motion.duration"));
    for (const leaf of compiled.leaves.filter((l) => l.path.startsWith("motion.easing."))) {
      const name = leaf.path.slice("motion.easing.".length) as keyof typeof easings;
      const declared = cubicBezier(...(leaf.value as [number, number, number, number]));
      for (let t = 0; t <= 1; t += 0.05) expect(easings[name](t), `${name}(${t.toFixed(2)})`).toBeCloseTo(declared(t), 5);
    }
  });

  it("corners and the safe margin", () => {
    const corners = literals(DRAWING, /borderRadius: Math\.round\((\d+) \* /g).map((n) => `${n}px`);
    expect(corners.sort()).toEqual(Object.values(under("space.radius")).sort());
    for (const aspect of ASPECTS) expect(`${layoutFor(aspect).safe.x}px`, aspect).toBe(css.get("layout.safe.margin"));
  });
});

describe("the style guide stays the authority", () => {
  it("names the token behind every main colour", () => {
    // style/guide.yaml says which tokens the studio uses; this source names no other as a main colour.
    const guide = read("../style/guide.yaml").split(/\r?\n/).map((line) => line.trim());
    for (const { path: p } of compiled.look.main_colours) {
      expect(guide).toContain(`- token: --qontinui-${p.replace(/^color\./, "").replaceAll(".", "-")}`);
    }
  });
});
