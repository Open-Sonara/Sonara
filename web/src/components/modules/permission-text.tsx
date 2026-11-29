import { permissionExplanation } from "@/lib/modules/modules";

/** A permission in a review: its id, its description and, where it needs more, what it means in plain words. */
export function PermissionText({ id, description }: { id: string; description: string }) {
  const more = permissionExplanation(id);
  return (
    <>
      <code className="font-mono text-xs">{id}</code> <span className="text-muted-foreground">{description}</span>
      {more && (
        <span className="mt-1 block rounded-lg border border-warning/40 bg-warning/10 px-2 py-1 text-xs text-pretty" data-testid="permission-explanation">
          {more}
        </span>
      )}
    </>
  );
}
