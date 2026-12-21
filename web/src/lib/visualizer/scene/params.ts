/**
 * Values of a parameter list while a scene runs: what the document says (`base`) and what mappings, the graph and the
 * timeline made of it for this frame. Layers and effects read through this and never look at the document.
 */
import type { Rgba } from "./color";
import { toCss } from "./color";
import { GradientTable, type PaletteState } from "./palette";
import { cleanValue, cloneValue, type BandRange, type GradientStop, type KeyOf, type NumberParam, type ParamList, type ParamSpec, type ParamValue, type ParamValues } from "./schema";

interface ColorEntry {
  ref: string;
  version: number;
  rgba: Float32Array;
  css: string | null;
  /** Written by the graph for this frame. */
  forced: boolean;
}

export class ParamReader<P extends ParamList = ParamList> {
  /** Goes up when somebody edits a value (not when a mapping moves one). */
  revision = 0;
  private readonly specs = new Map<string, ParamSpec>();
  private readonly base: ParamValues = {};
  private readonly live: ParamValues = {};
  private readonly colors = new Map<string, ColorEntry>();
  private readonly tables = new Map<string, GradientTable>();

  constructor(
    readonly list: P,
    values: ParamValues | undefined,
    private readonly palette: PaletteState,
  ) {
    for (const spec of list) {
      this.specs.set(spec.key, spec);
      this.base[spec.key] = cloneValue(values?.[spec.key] ?? spec.default);
      this.live[spec.key] = this.base[spec.key];
    }
  }

  num(key: KeyOf<P, "number" | "integer">): number {
    return this.live[key] as number;
  }
  bool(key: KeyOf<P, "boolean">): boolean {
    return this.live[key] as boolean;
  }
  /** A choice, a text, an image reference or code. */
  str(key: KeyOf<P, "choice" | "text" | "image" | "code">): string {
    return this.live[key] as string;
  }
  band(key: KeyOf<P, "band">): BandRange {
    return this.live[key] as BandRange;
  }
  stops(key: KeyOf<P, "gradient">): GradientStop[] {
    return this.live[key] as GradientStop[];
  }

  /** The color for this frame, sRGB 0–1, not premultiplied. The array is reused. */
  color(key: KeyOf<P, "color">): Float32Array {
    return this.entry(key).rgba;
  }
  /** The same for Canvas 2D and CSS. */
  css(key: KeyOf<P, "color">): string {
    const entry = this.entry(key);
    entry.css ??= toCss(entry.rgba);
    return entry.css;
  }
  /** A gradient as 256 texels. `version` says when it changed. */
  gradient(key: KeyOf<P, "gradient">): GradientTable {
    let table = this.tables.get(key);
    if (!table) this.tables.set(key, (table = new GradientTable()));
    return table.refresh(this.live[key] as GradientStop[], this.palette);
  }

  private entry(key: string): ColorEntry {
    let entry = this.colors.get(key);
    if (!entry) this.colors.set(key, (entry = { ref: "", version: -1, rgba: new Float32Array(4), css: null, forced: false }));
    if (entry.forced) return entry;
    const ref = this.live[key] as string;
    if (entry.ref !== ref || (entry.version !== this.palette.version && ref.charCodeAt(0) === 112)) {
      this.palette.resolve(ref, entry.rgba);
      entry.ref = ref;
      entry.version = this.palette.version;
      entry.css = null;
    }
    return entry;
  }

  // For the stage ----------------------------------------------------------------------------------------------------

  has(key: string): boolean {
    return this.specs.has(key);
  }
  spec(key: string): ParamSpec | null {
    return this.specs.get(key) ?? null;
  }
  values(): ParamValues {
    return this.live;
  }
  baseNumber(key: string): number {
    const value = this.base[key];
    return typeof value === "number" ? value : value ? 1 : 0;
  }
  baseValue(key: string): ParamValue {
    return this.base[key];
  }

  /** Back to the document's value (before this frame's mappings). */
  restore(key: string): void {
    this.live[key] = this.base[key];
    const entry = this.colors.get(key);
    if (entry?.forced) {
      entry.forced = false;
      entry.version = -1;
      entry.ref = "";
    }
  }

  /** What a mapping makes of it, for this frame: kept inside the parameter's range. */
  write(key: string, value: number): void {
    const spec = this.specs.get(key);
    if (!spec || !(value === value)) return;
    if (spec.type === "boolean") this.live[key] = value >= 0.5;
    else if (spec.type === "number" || spec.type === "integer") {
      const { min, max } = spec as NumberParam;
      const x = value < min ? min : value > max ? max : value;
      this.live[key] = spec.type === "integer" ? Math.round(x) : x;
    }
  }

  writeColor(key: string, rgba: Rgba): void {
    if (this.specs.get(key)?.type !== "color") return;
    const entry = this.entry(key);
    entry.forced = true;
    for (let i = 0; i < 4; i += 1) entry.rgba[i] = Math.max(0, Math.min(1, rgba[i]));
    entry.css = null;
  }

  /** An edit: becomes the value until the next edit. Anything goes in; only what fits is kept. */
  edit(key: string, value: unknown): boolean {
    const spec = this.specs.get(key);
    if (!spec) return false;
    this.base[key] = cleanValue(spec, value);
    this.restore(key);
    this.revision += 1;
    return true;
  }
}
