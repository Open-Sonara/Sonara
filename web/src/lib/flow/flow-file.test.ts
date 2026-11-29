import { describe, expect, it } from "vitest";
import { flowExportFileName, MAX_FLOW_FILE_BYTES, parseFlowFile, readFlowFile } from "./flow-file";

const valid = {
  format: "sonara-flow",
  format_version: 1,
  name: "Gym playlist",
  description: null,
  version: "1.0.0",
  author: null,
  min_sonara: "1.2.0",
  scope: "personal",
  graph: { schema: 1, nodes: [{ id: "n1", type: "trigger.track.imported" }], edges: [], groups: [], notes: [], variables: [] },
  options: {},
  requires: { permissions: ["playlists.create"], modules: [] },
};

describe("parseFlowFile", () => {
  it("accepts a sonara-flow file", () => {
    const check = parseFlowFile(JSON.stringify(valid));
    expect(check.ok).toBe(true);
    if (check.ok) expect(check.file.name).toBe("Gym playlist");
  });

  it("refuses what isn't a workflow file, saying why", () => {
    const fail = (data: unknown) => {
      const check = parseFlowFile(typeof data === "string" ? data : JSON.stringify(data));
      return check.ok ? null : check.error;
    };
    expect(fail("{nope")).toMatch(/isn’t valid JSON/);
    expect(fail([1, 2])).toMatch(/doesn’t contain a workflow/);
    expect(fail({ ...valid, format: "n8n" })).toMatch(/isn’t a Sonara workflow file/);
    expect(fail({ ...valid, format_version: 2 })).toMatch(/newer Sonara \(format version 2\)/);
    expect(fail({ ...valid, format_version: "1" })).toMatch(/format version/);
    expect(fail({ ...valid, name: "  " })).toMatch(/no name/);
    expect(fail({ ...valid, graph: { nodes: [] } })).toMatch(/no workflow graph/);
    expect(fail({ ...valid, scope: "shared" })).toMatch(/personal or system/);
  });

  it("refuses files too large to be a workflow before reading them", async () => {
    const big = { size: MAX_FLOW_FILE_BYTES + 1, text: () => Promise.reject(new Error("should not be read")) } as unknown as Blob;
    expect(await readFlowFile(big)).toEqual({ ok: false, error: expect.stringMatching(/too large/) });
    const small = new Blob([JSON.stringify(valid)], { type: "application/json" });
    expect((await readFlowFile(small)).ok).toBe(true);
  });
});

describe("flowExportFileName", () => {
  it("names the file after the workflow, without characters file systems refuse", () => {
    expect(flowExportFileName("Gym playlist")).toBe("Gym playlist.sonara-flow.json");
    expect(flowExportFileName('Tidy: "inbox" / moves?')).toBe("Tidy inbox moves.sonara-flow.json");
    expect(flowExportFileName("...")).toBe("workflow.sonara-flow.json");
    expect(flowExportFileName("")).toBe("workflow.sonara-flow.json");
    expect(flowExportFileName("x".repeat(300))).toBe(`${"x".repeat(100)}.sonara-flow.json`);
  });
});
