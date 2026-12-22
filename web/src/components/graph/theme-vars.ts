/**
 * React Flow's colours from the theme, shared by the graph editors (Flow and the Visualizer's nodes). Moved here from
 * components/flow/editor/canvas.tsx unchanged.
 */
import type { CSSProperties } from "react";

/** React Flow's colours, from the theme. */
export const GRAPH_THEME_VARS = {
  "--xy-background-color": "transparent",
  "--xy-background-pattern-dots-color": "color-mix(in oklab, var(--foreground) 22%, transparent)",
  "--xy-edge-stroke": "color-mix(in oklab, var(--foreground) 45%, transparent)",
  "--xy-edge-stroke-selected": "var(--ring)",
  "--xy-edge-stroke-width": "2",
  "--xy-connectionline-stroke": "var(--ring)",
  "--xy-connectionline-stroke-width": "2",
  "--xy-handle-background-color": "var(--card)",
  "--xy-handle-border-color": "var(--foreground)",
  "--xy-minimap-background-color": "var(--card)",
  "--xy-minimap-mask-background-color": "color-mix(in oklab, var(--background) 60%, transparent)",
  "--xy-minimap-mask-stroke-color": "var(--ring)",
  "--xy-controls-button-background-color": "var(--card)",
  "--xy-controls-button-background-color-hover": "var(--muted)",
  "--xy-controls-button-color": "var(--foreground)",
  "--xy-controls-button-color-hover": "var(--foreground)",
  "--xy-controls-button-border-color": "var(--border)",
  "--xy-controls-box-shadow": "0 1px 2px rgb(0 0 0 / 0.15)",
  "--xy-selection-background-color": "color-mix(in oklab, var(--ring) 12%, transparent)",
  "--xy-selection-border": "1px dashed var(--ring)",
  "--xy-node-boxshadow-selected": "none",
  "--xy-node-border-radius": "0.75rem",
  "--xy-attribution-background-color": "color-mix(in oklab, var(--card) 70%, transparent)",
  "--xy-resize-background-color": "var(--ring)",
} as CSSProperties;
