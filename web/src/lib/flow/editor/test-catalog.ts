/** A small node catalogue and graph builders for the editor's unit tests (not used by the app). */
import type { FlowCatalog, FlowField, FlowGraph, FlowNode, FlowNodeType } from "../types";

export function field(key: string, type: FlowField["type"], extra: Partial<FlowField> = {}): FlowField {
  return {
    key,
    label: key[0].toUpperCase() + key.slice(1).replace(/_/g, " "),
    type,
    required: false,
    expressions: false,
    help: null,
    default: null,
    options: null,
    min: null,
    max: null,
    placeholder: null,
    secret: false,
    show_if: null,
    ...extra,
  };
}

export function nodeType(type: string, category: FlowNodeType["category"], extra: Partial<FlowNodeType> = {}): FlowNodeType {
  const trigger = category === "trigger";
  return {
    type,
    category,
    group: "General",
    label: type,
    description: "",
    icon: null,
    inputs: trigger ? [] : ["in"],
    outputs: [{ id: "out", label: "Done" }],
    fields: [],
    produces: [],
    permission: null,
    scopes: ["personal", "shared", "system"],
    destructive: false,
    idempotent: true,
    emits: [],
    available: true,
    unavailable_reason: null,
    module: null,
    dry_run: "simulated",
    ...extra,
  };
}

export const CATALOG: FlowCatalog = {
  nodes: [
    nodeType("trigger.track.imported", "trigger", {
      label: "Track imported",
      produces: [
        { path: "track.title", type: "text", label: "Title" },
        { path: "track.id", type: "text", label: "Track id" },
      ],
    }),
    nodeType("trigger.manual", "trigger", { label: "Run by hand", fields: [field("entity", "select", { options: [{ value: "none", label: "Nothing" }, { value: "track", label: "A track" }], default: "none" })] }),
    nodeType("logic.if", "logic", {
      label: "If",
      outputs: [
        { id: "true", label: "Yes" },
        { id: "false", label: "No" },
      ],
      fields: [field("condition", "condition", { required: true })],
    }),
    nodeType("logic.switch", "logic", { label: "Switch", outputs: [{ id: "default", label: "Otherwise" }], fields: [field("value", "template"), field("cases", "list")] }),
    nodeType("logic.foreach", "logic", {
      label: "For each",
      outputs: [
        { id: "item", label: "Each item" },
        { id: "done", label: "Done" },
      ],
      produces: [{ path: "results", type: "list", label: "Results" }],
    }),
    nodeType("logic.wait", "delay", { label: "Wait", fields: [field("seconds", "duration", { default: 60 })] }),
    nodeType("variable.set", "variable", { label: "Set variable", fields: [field("name", "variable_name"), field("value", "template")] }),
    nodeType("action.playlist.add_track", "action", {
      label: "Add to playlist",
      group: "Playlists",
      outputs: [
        { id: "out", label: "Done" },
        { id: "error", label: "Failed", optional: true },
      ],
      fields: [field("playlist_id", "playlist", { required: true, expressions: true }), field("skip_duplicates", "boolean", { default: true })],
      produces: [{ path: "added", type: "boolean", label: "Added" }],
    }),
    nodeType("action.notify.in_app", "action", {
      label: "Send notification",
      group: "Notifications",
      fields: [field("message", "template", { expressions: true, required: true }), field("token", "text", { secret: true })],
    }),
  ],
  fields: [
    { id: "track.genre", label: "Genre", group: "Music", type: "text", operators: ["eq", "contains"], entity: null },
    { id: "track.bpm", label: "BPM", group: "Audio", type: "number", operators: ["eq", "gt", "lt", "between"], entity: null },
    { id: "track.added", label: "Added", group: "Library", type: "date", operators: [], entity: null },
    { id: "track.explicit", label: "Explicit", group: "Music", type: "boolean", operators: ["eq"], entity: null },
    { id: "system.free_bytes", label: "Free space", group: "System", type: "bytes", operators: ["lt", "gt"], entity: null },
  ],
  operators: { date: ["in_last", "not_in_last"] },
  filters: ["lower", "upper", "default"],
};

export function node(id: string, type: string, extra: Partial<FlowNode> = {}): FlowNode {
  return { id, type, label: null, position: { x: 0, y: 0 }, config: {}, group: null, disabled: false, ...extra };
}

export function graphOf(nodes: FlowNode[], edges: [string, string, string, string?][] = [], extra: Partial<FlowGraph> = {}): FlowGraph {
  return {
    schema: 1,
    nodes,
    edges: edges.map(([source, sourcePort, target, targetPort], i) => ({ id: `e${i + 1}`, source, source_port: sourcePort, target, target_port: targetPort ?? "in" })),
    groups: [],
    notes: [],
    variables: [],
    ...extra,
  };
}

/** A predictable id factory: n1, n2, e1… per prefix, skipping taken ids. */
export function countingIds(taken: Iterable<string> = []) {
  const used = new Set(taken);
  const counters = new Map<string, number>();
  return (prefix: string) => {
    let i = counters.get(prefix) ?? 0;
    let id: string;
    do id = `${prefix}${++i}`;
    while (used.has(id));
    counters.set(prefix, i);
    used.add(id);
    return id;
  };
}
