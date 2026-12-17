"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { errorMessage } from "@/lib/api/errors";
import { accessEnded, guestApi } from "@/lib/blend/guest-client";
import type { GuestSession } from "@/lib/blend/guest-session";

/** Sonara Blend (Phase 42), guests (BQ): "Leave and delete", wherever it's offered. */
export function LeaveButton({ session, onGone }: { session: GuestSession; onGone: (how: "left" | "ended") => void }) {
  const [asking, setAsking] = useState(false);
  const leave = useMutation({
    mutationFn: () => guestApi.leave(session.token),
    onSuccess: () => onGone("left"),
    onError: (error) => (accessEnded(error) ? onGone("ended") : toast.error(errorMessage(error, "Couldn’t leave the Blend."))),
  });
  return (
    <>
      <Button variant="destructive" onClick={() => setAsking(true)}>
        Leave and delete what I entered
      </Button>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={`Leave “${session.name}”?`}
        description="Your name, what you entered, your ratings and your votes are deleted now. This can’t be undone, and coming back needs a link that still works."
        confirmLabel="Leave and delete"
        destructive
        onConfirm={() => leave.mutateAsync()}
      />
    </>
  );
}
