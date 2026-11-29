/**
 * Sonara Flow (Phase 29): the portable workflow file (`<name>.sonara-flow.json`, API.md "Sonara Flow"). The file is
 * read and checked here before it's sent; the server validates it again and reviews it.
 */
import type { FlowFile } from "./types";

/** Files larger than this aren't workflows (a graph is at most 1 MB). */
export const MAX_FLOW_FILE_BYTES = 2 * 1024 * 1024;

export type FlowFileCheck = { ok: true; file: FlowFile } | { ok: false; error: string };

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Parses and checks the text of a workflow file: JSON, `format: "sonara-flow"`, a version this Sonara reads, a graph. */
export function parseFlowFile(text: string): FlowFileCheck {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return { ok: false, error: "This file isn’t valid JSON, so it can’t be a Sonara workflow." };
  }
  if (!isObject(data)) return { ok: false, error: "This file doesn’t contain a workflow." };
  if (data.format !== "sonara-flow") return { ok: false, error: "This isn’t a Sonara workflow file (it should say \"format\": \"sonara-flow\")." };
  if (typeof data.format_version !== "number") return { ok: false, error: "The file doesn’t say which format version it uses." };
  if (data.format_version > 1) return { ok: false, error: `This workflow was made with a newer Sonara (format version ${data.format_version}). Update Sonara to import it.` };
  if (data.format_version < 1) return { ok: false, error: "The file’s format version isn’t one Sonara knows." };
  if (typeof data.name !== "string" || !data.name.trim()) return { ok: false, error: "The workflow in this file has no name." };
  const graph = data.graph;
  if (!isObject(graph) || !Array.isArray(graph.nodes) || !Array.isArray(graph.edges)) return { ok: false, error: "The file has no workflow graph (nodes and connections)." };
  if (data.scope !== undefined && data.scope !== "personal" && data.scope !== "system") return { ok: false, error: "The file’s scope must be personal or system." };
  return { ok: true, file: data as unknown as FlowFile };
}

/** Reads a picked file and checks it. */
export async function readFlowFile(file: Blob): Promise<FlowFileCheck> {
  if (file.size > MAX_FLOW_FILE_BYTES) return { ok: false, error: "This file is too large to be a workflow (at most 2 MB)." };
  let text: string;
  try {
    text = await file.text();
  } catch {
    return { ok: false, error: "Couldn’t read the file." };
  }
  return parseFlowFile(text);
}

/** `<name>.sonara-flow.json`, without characters file systems refuse. */
export function flowExportFileName(name: string): string {
  const safe = name
    .replace(/[\u0000-\u001f\u007f<>:"/\\|?*]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/^\.+|\.+$/g, "")
    .slice(0, 100)
    .trim();
  return `${safe || "workflow"}.sonara-flow.json`;
}

/** Saves a workflow file in the browser. */
export function downloadFlowFile(file: FlowFile, name: string = file.name): void {
  const url = URL.createObjectURL(new Blob([`${JSON.stringify(file, null, 2)}\n`], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = flowExportFileName(name);
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
