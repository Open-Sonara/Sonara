#!/usr/bin/env node
/**
 * Writes what the server and the documentation need to know about the engine (see export.ts). Run it after every
 * change of a layer's, effect's, node's or preset's data: `node scripts/visualizer-lab/export-catalog.mjs` (from web/).
 * A vitest fails while the files are stale.
 */
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { bundle } from "./lab.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const repository = path.resolve(here, "../../..");
const folder = mkdtempSync(path.join(tmpdir(), "visualizer-export-"));
try {
  for (const file of await bundle(path.join(here, "export.ts"), { ssr: true })) if (file.type === "chunk") writeFileSync(path.join(folder, file.fileName), file.code);
  writeFileSync(path.join(folder, "package.json"), '{"type":"module"}');
  const { exportedFiles } = await import(pathToFileURL(path.join(folder, "entry.js")).href);
  for (const [name, content] of Object.entries(await exportedFiles())) {
    const file = path.join(repository, name);
    let before = "";
    try {
      before = readFileSync(file, "utf8").replaceAll("\r\n", "\n");
    } catch {
      mkdirSync(path.dirname(file), { recursive: true });
    }
    if (before !== content) writeFileSync(file, content);
    console.log(`${before === content ? "unchanged" : "written  "} ${name} (${(content.length / 1024).toFixed(1)} KB)`);
  }
} finally {
  rmSync(folder, { recursive: true, force: true });
}
