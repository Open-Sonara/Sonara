/** The files the engine writes for the server and the documentation are up to date, and the schema is one. */
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { builtinPresets, exportedFiles, presetSchema, type Schema } from "../../../../scripts/visualizer-lab/export";
import { buildCatalog } from "./catalog";

/** The part of JSON Schema that `presetSchema` uses. */
function problems(schema: Schema, value: unknown, root: Schema, at = "$"): string[] {
  const out: string[] = [];
  const s = schema as {
    $ref?: string;
    type?: string;
    const?: unknown;
    enum?: unknown[];
    pattern?: string;
    minimum?: number;
    maximum?: number;
    maxLength?: number;
    maxItems?: number;
    minItems?: number;
    items?: Schema;
    properties?: Record<string, Schema>;
    required?: string[];
    additionalProperties?: boolean;
    allOf?: Schema[];
    if?: Schema;
    then?: Schema;
  };
  if (s.$ref) out.push(...problems((root.$defs as Record<string, Schema>)[s.$ref.split("/").pop()!], value, root, at));
  const kind = Array.isArray(value) ? "array" : value === null ? "null" : typeof value;
  if (s.type && s.type !== kind && !(s.type === "integer" && Number.isInteger(value))) return [...out, `${at}: ${kind} instead of ${s.type}`];
  if (s.const !== undefined && s.const !== value) out.push(`${at}: not ${JSON.stringify(s.const)}`);
  if (s.enum && !s.enum.includes(value)) out.push(`${at}: ${JSON.stringify(value)} isn't allowed`);
  if (typeof value === "string" && ((s.pattern && !new RegExp(s.pattern).test(value)) || value.length > (s.maxLength ?? Infinity))) out.push(`${at}: "${value.slice(0, 40)}"`);
  if (typeof value === "number" && (value < (s.minimum ?? -Infinity) || value > (s.maximum ?? Infinity))) out.push(`${at}: ${value}`);
  if (Array.isArray(value)) {
    if (value.length > (s.maxItems ?? Infinity) || value.length < (s.minItems ?? 0)) out.push(`${at}: ${value.length} items`);
    if (s.items) value.forEach((item, i) => out.push(...problems(s.items!, item, root, `${at}[${i}]`)));
  } else if (kind === "object") {
    const object = value as Record<string, unknown>;
    for (const key of s.required ?? []) if (!(key in object)) out.push(`${at}.${key} is missing`);
    for (const [key, item] of Object.entries(object)) {
      const known = s.properties?.[key];
      if (known) out.push(...problems(known, item, root, `${at}.${key}`));
      else if (s.additionalProperties === false) out.push(`${at}.${key} is unknown`);
    }
  }
  for (const part of s.allOf ?? []) out.push(...problems(part, value, root, at));
  if (s.if && problems(s.if, value, root, at).length === 0) out.push(...problems(s.then ?? {}, value, root, at));
  return out;
}

describe("exported files", () => {
  it("are what the engine has now (else: node scripts/visualizer-lab/export-catalog.mjs)", async () => {
    for (const [name, content] of Object.entries(await exportedFiles())) {
      const written = readFileSync(path.join(process.cwd(), "..", name), "utf8").replaceAll("\r\n", "\n");
      expect(written === content, `${name} is stale`).toBe(true);
    }
  });

  it("hold a schema that every built-in preset fits, and that notices mistakes", async () => {
    const builtin = await builtinPresets();
    const schema = presetSchema(buildCatalog(builtin));
    for (const [id, doc] of Object.entries(builtin)) expect(problems(schema, JSON.parse(JSON.stringify(doc)), schema), id).toEqual([]);
    const wrong = JSON.parse(JSON.stringify(builtin.spectrum));
    wrong.scene.layers[1].params.bars = "many";
    wrong.scene.layers[1].params.unknown = 1;
    wrong.scene.palette.colors = ["red", "#000000"];
    expect(problems(schema, wrong, schema)).toHaveLength(3);
  });
});
