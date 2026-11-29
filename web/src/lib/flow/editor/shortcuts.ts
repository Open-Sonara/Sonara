/** The editor's keyboard shortcuts: one list for the matcher and for the "Keyboard shortcuts" dialog. */

export type ShortcutId =
  | "delete"
  | "copy"
  | "cut"
  | "paste"
  | "duplicate"
  | "undo"
  | "redo"
  | "selectAll"
  | "fitView"
  | "search"
  | "fullscreen"
  | "group"
  | "ungroup"
  | "note"
  | "arrange"
  | "help"
  | "escape";

export interface ShortcutInfo {
  id: ShortcutId;
  /** Key combinations as shown; "Mod" is Ctrl (or ⌘ on a Mac). */
  keys: string[];
  label: string;
}

export const SHORTCUTS: ShortcutInfo[] = [
  { id: "undo", keys: ["Mod+Z"], label: "Undo" },
  { id: "redo", keys: ["Mod+Shift+Z", "Mod+Y"], label: "Redo" },
  { id: "copy", keys: ["Mod+C"], label: "Copy the selection" },
  { id: "cut", keys: ["Mod+X"], label: "Cut the selection" },
  { id: "paste", keys: ["Mod+V"], label: "Paste" },
  { id: "duplicate", keys: ["Mod+D"], label: "Duplicate the selection" },
  { id: "delete", keys: ["Delete", "Backspace"], label: "Delete the selection" },
  { id: "selectAll", keys: ["Mod+A"], label: "Select everything" },
  { id: "group", keys: ["Mod+G"], label: "Group the selected steps" },
  { id: "ungroup", keys: ["Mod+Shift+G"], label: "Ungroup" },
  { id: "note", keys: ["Shift+N"], label: "Add a note" },
  { id: "arrange", keys: ["Shift+L"], label: "Arrange automatically" },
  { id: "fitView", keys: ["Shift+1"], label: "Fit the workflow in view" },
  { id: "search", keys: ["Mod+K", "/"], label: "Search steps to add" },
  { id: "fullscreen", keys: ["Shift+F"], label: "Full screen on or off" },
  { id: "escape", keys: ["Escape"], label: "Clear the selection, leave full screen" },
  { id: "help", keys: ["?"], label: "Show these shortcuts" },
];

export interface KeyInput {
  key: string;
  code?: string;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
}

/**
 * The shortcut a key press means, or null. Copy, cut and paste are listed but handled through the browser's own
 * clipboard events (so they work without clipboard permissions), so they never match here.
 */
export function matchShortcut(e: KeyInput): ShortcutId | null {
  if (e.altKey) return null;
  const mod = e.ctrlKey || e.metaKey;
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (mod) {
    if (key === "z") return e.shiftKey ? "redo" : "undo";
    if (key === "y" && !e.shiftKey) return "redo";
    if (key === "d" && !e.shiftKey) return "duplicate";
    if (key === "a" && !e.shiftKey) return "selectAll";
    if (key === "g") return e.shiftKey ? "ungroup" : "group";
    if (key === "k" && !e.shiftKey) return "search";
    return null;
  }
  if (key === "Delete" || key === "Backspace") return "delete";
  if (key === "Escape") return "escape";
  if (e.shiftKey && (e.code === "Digit1" || key === "!")) return "fitView";
  if (e.shiftKey && key === "f") return "fullscreen";
  if (e.shiftKey && key === "n") return "note";
  if (e.shiftKey && key === "l") return "arrange";
  if (key === "?") return "help";
  if (key === "/" && !e.shiftKey) return "search";
  return null;
}

/** "Mod+Shift+Z" → "Ctrl+Shift+Z" (or "⌘⇧Z" on a Mac). */
export function formatKeys(keys: string, mac: boolean): string {
  if (!mac) return keys.replace("Mod", "Ctrl");
  return keys
    .replace("Mod+", "⌘")
    .replace("Shift+", "⇧")
    .replace("Backspace", "⌫");
}
