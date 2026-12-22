"use client";

/**
 * Sonara Visualizer (Phase 44), U5: what a theme gives the visualizer, on the theme pages (Settings → Themes for
 * administrators, Appearance for everyone). One sentence, or nothing when the theme sets nothing for it. The name of a
 * built-in preset comes from the server while the Visualizer is on for the person; nothing of the engine is loaded.
 */
import { useQuery } from "@tanstack/react-query";
import { registryApi } from "@/lib/api/endpoints";
import { cn } from "@/lib/utils";
import { useVisualizerOnForMe } from "@/lib/viz-app/on-for-me";
import { type ThemeNowPlaying, themeVisualizer, themeVisualizerParts } from "@/lib/viz-app/theme-words";
import { usePreset } from "@/lib/viz-app/use-visualizer";

export function ThemeVisualizer({ nowPlaying, mine = false, className }: { nowPlaying: ThemeNowPlaying; mine?: boolean; className?: string }) {
  const facts = themeVisualizer(nowPlaying);
  const on = useVisualizerOnForMe();
  const preset = usePreset(on && facts?.preset ? facts.preset : null);
  const template = useQuery({ queryKey: ["registry", "template", facts?.template ?? ""], queryFn: () => registryApi.template(facts!.template!), enabled: Boolean(facts?.template), retry: false, staleTime: 10 * 60_000 });
  if (!facts) return null;
  const parts = themeVisualizerParts(facts, preset.data?.name ?? null, template.data?.name ?? null);
  return (
    <p className={cn("text-sm text-pretty", className)} data-testid="theme-visualizer">
      <span className="font-medium">Visualizer:</span> {parts.join(", ")}.{" "}
      <span className="text-muted-foreground">{mine ? "What you choose in the visualizer comes first." : "What people choose in the visualizer comes first."}</span>
    </p>
  );
}
