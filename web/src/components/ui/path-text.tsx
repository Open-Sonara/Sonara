import { cn } from "@/lib/utils";

/**
 * A filesystem path that never widens its container: truncated with the full
 * value in a tooltip, or wrapped anywhere when `wrap` is set.
 */
export function PathText({ path, wrap = false, className }: { path: string; wrap?: boolean; className?: string }) {
  return (
    <span
      title={path}
      data-testid="path-text"
      className={cn("block min-w-0 max-w-full font-mono text-xs text-muted-foreground", wrap ? "break-all" : "truncate", className)}
    >
      {path}
    </span>
  );
}
