"use client";

/**
 * Sonara Blend (Phase 42), W1: "New Blend", beside "New playlist" and on the list of Blends. Shown only to people who may
 * start Blends while Blend is on (`GET /blends/options` → `can_create`).
 */
import { Plus } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useBlendOptions } from "@/lib/blend/use-blends";

function Shown({ variant }: { variant: "default" | "outline" }) {
  const options = useBlendOptions().data;
  if (!options?.can_create) return null;
  return (
    <Button asChild variant={variant}>
      <Link href="/blends/new" data-testid="blend-new-link">
        <Plus aria-hidden /> New Blend
      </Link>
    </Button>
  );
}

export function NewBlendLink({ variant = "default" }: { variant?: "default" | "outline" }) {
  // without the permission, don't even ask the server
  if (!hasPermission(useCurrentUser(), "blend.use")) return null;
  return <Shown variant={variant} />;
}
